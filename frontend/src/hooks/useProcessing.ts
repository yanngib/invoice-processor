import { useCallback, useEffect, useLayoutEffect, useReducer, useRef } from 'react'
import { ApiError, deleteJob, getJob, getResult, startJob, subscribe } from '../api'
import type { FileEntry, FileResult, FileStatus, JobEvent, ViewState } from '../types'
import { RUNNING } from '../types'

type State = { files: FileEntry[]; selectedId: string | null }

type Action =
  | { type: 'add'; files: FileEntry[] }
  | { type: 'remove'; ids: string[] }
  | { type: 'select'; id: string | null }
  | { type: 'patch'; id: string; patch: Partial<FileEntry> }
  | { type: 'event'; id: string; event: JobEvent }
  | { type: 'view'; id: string; view: Partial<ViewState> }

const STAGE_STATUS: Record<string, FileStatus> = {
  queued: 'queued',
  completed: 'completed',
  needs_review: 'needs_review',
  failed: 'failed',
}

function reducer(state: State, action: Action): State {
  const map = (id: string, fn: (f: FileEntry) => FileEntry) => ({
    ...state,
    files: state.files.map((f) => (f.id === id ? fn(f) : f)),
  })
  switch (action.type) {
    case 'add':
      return {
        files: [...state.files, ...action.files],
        selectedId: state.selectedId ?? action.files[0]?.id ?? null,
      }
    case 'remove': {
      const files = state.files.filter((f) => !action.ids.includes(f.id))
      const selectedId =
        state.selectedId && action.ids.includes(state.selectedId) ? (files[0]?.id ?? null) : state.selectedId
      return { files, selectedId }
    }
    case 'select':
      return { ...state, selectedId: action.id }
    case 'patch':
      return map(action.id, (f) => ({ ...f, ...action.patch }))
    case 'view':
      return map(action.id, (f) => ({ ...f, view: { ...f.view, ...action.view } }))
    case 'event':
      return map(action.id, (f) => {
        if (f.events.some((e) => e.seq === action.event.seq)) return f // replayed after reconnect
        const ev = action.event
        // Terminal status is applied only once the result is fetched (see below).
        const status = ev.terminal ? f.status : (STAGE_STATUS[ev.stage] ?? 'processing')
        return { ...f, events: [...f.events, ev], stage: ev.stage, status }
      })
  }
}

let counter = 0
const newId = () => `f${Date.now().toString(36)}${(counter++).toString(36)}`

export function useProcessing() {
  const [state, dispatch] = useReducer(reducer, { files: [], selectedId: null })
  const streams = useRef(new Map<string, EventSource>())
  const filesRef = useRef(state.files)
  useLayoutEffect(() => {
    filesRef.current = state.files
  }, [state.files])

  // Close streams and revoke object URLs on unmount.
  useEffect(() => {
    const s = streams.current
    return () => {
      s.forEach((es) => es.close())
      filesRef.current.forEach((f) => URL.revokeObjectURL(f.url))
    }
  }, [])

  const addFiles = useCallback((files: File[]) => {
    const entries: FileEntry[] = files.map((file) => ({
      id: newId(),
      file,
      url: URL.createObjectURL(file), // preview immediately; upload happens only on processing
      name: file.name,
      size: file.size,
      status: 'ready',
      events: [],
      view: { page: 1, zoom: 1, rotation: 0 },
    }))
    dispatch({ type: 'add', files: entries })
  }, [])

  const removeFiles = useCallback((ids: string[]) => {
    for (const id of ids) {
      const f = filesRef.current.find((x) => x.id === id)
      if (!f || RUNNING.includes(f.status)) continue
      streams.current.get(id)?.close()
      streams.current.delete(id)
      URL.revokeObjectURL(f.url)
      if (f.jobId) void deleteJob(f.jobId)
    }
    dispatch({
      type: 'remove',
      ids: ids.filter((id) => {
        const f = filesRef.current.find((x) => x.id === id)
        return f && !RUNNING.includes(f.status)
      }),
    })
  }, [])

  const finish = useCallback(async (id: string, jobId: string) => {
    try {
      const text = await getResult(jobId)
      const result = JSON.parse(text) as FileResult
      const status: FileStatus =
        result.status === 'valid' ? 'completed' : result.status === 'needs_review' ? 'needs_review' : 'failed'
      const info = await getJob(jobId).catch(() => null)
      dispatch({
        type: 'patch',
        id,
        patch: { status, resultText: text, result, error: status === 'failed' ? (info?.error ?? undefined) : undefined },
      })
    } catch (e) {
      const expired = e instanceof ApiError && e.status === 404
      dispatch({
        type: 'patch',
        id,
        patch: {
          status: expired ? 'expired' : 'failed',
          error: expired ? 'The job expired or the server restarted. Process the file again.' : String((e as Error).message),
        },
      })
    }
  }, [])

  const watch = useCallback(
    (id: string, jobId: string) => {
      streams.current.get(id)?.close()
      const es = subscribe(
        jobId,
        (ev) => {
          dispatch({ type: 'event', id, event: ev })
          if (ev.terminal) {
            streams.current.delete(id)
            void finish(id, jobId)
          }
        },
        () => {
          // EventSource retries by itself; find out whether the job still exists.
          getJob(jobId).catch((e) => {
            if (e instanceof ApiError && e.status === 404) {
              es.close()
              streams.current.delete(id)
              dispatch({
                type: 'patch',
                id,
                patch: { status: 'expired', error: 'The job expired or the server restarted. Process the file again.' },
              })
            }
          })
        },
      )
      streams.current.set(id, es)
    },
    [finish],
  )

  const process = useCallback(
    async (ids: string[]) => {
      for (const id of ids) {
        const f = filesRef.current.find((x) => x.id === id)
        if (!f || RUNNING.includes(f.status)) continue // never start a file twice
        const previousJob = f.jobId
        // Keep the previous result visible until the new attempt completes.
        dispatch({ type: 'patch', id, patch: { status: 'uploading', events: [], error: undefined, stage: 'uploading' } })
        try {
          const { job_id } = await startJob(f.file)
          dispatch({ type: 'patch', id, patch: { jobId: job_id, status: 'queued' } })
          if (previousJob) void deleteJob(previousJob)
          watch(id, job_id)
        } catch (e) {
          dispatch({ type: 'patch', id, patch: { status: 'failed', error: (e as Error).message } })
        }
      }
    },
    [watch],
  )

  return {
    files: state.files,
    selected: state.files.find((f) => f.id === state.selectedId) ?? null,
    select: (id: string) => dispatch({ type: 'select', id }),
    setView: (id: string, view: Partial<ViewState>) => dispatch({ type: 'view', id, view }),
    addFiles,
    removeFiles,
    process,
  }
}
