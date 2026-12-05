import type { JobEvent, ServerConfig } from './types'

const BASE = '/api'

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

async function detail(res: Response): Promise<string> {
  try {
    const body = await res.json()
    return typeof body.detail === 'string' ? body.detail : `HTTP ${res.status}`
  } catch {
    return `HTTP ${res.status}`
  }
}

export async function getConfig(): Promise<ServerConfig> {
  const res = await fetch(`${BASE}/config`)
  if (!res.ok) throw new ApiError(res.status, await detail(res))
  return res.json()
}

export async function startJob(file: File): Promise<{ job_id: string; status: string }> {
  const form = new FormData()
  form.append('file', file, file.name)
  let res: Response
  try {
    res = await fetch(`${BASE}/process`, { method: 'POST', body: form })
  } catch {
    throw new ApiError(0, 'Cannot reach the processing server. Is the backend running?')
  }
  if (res.status !== 202) throw new ApiError(res.status, await detail(res))
  return res.json()
}

export async function getJob(id: string): Promise<{ status: string; stage: string; error: string | null }> {
  const res = await fetch(`${BASE}/jobs/${id}`)
  if (!res.ok) throw new ApiError(res.status, await detail(res))
  return res.json()
}

/** Returns the raw JSON text so copy/download match the API output byte for byte. */
export async function getResult(id: string): Promise<string> {
  const res = await fetch(`${BASE}/jobs/${id}/result`)
  if (!res.ok) throw new ApiError(res.status, await detail(res))
  return res.text()
}

export async function deleteJob(id: string): Promise<void> {
  await fetch(`${BASE}/jobs/${id}`, { method: 'DELETE' }).catch(() => undefined)
}

/** Subscribe to job progress. EventSource reconnects on its own and sends Last-Event-ID,
 *  so the server replays anything missed. */
export function subscribe(
  id: string,
  onEvent: (ev: JobEvent) => void,
  onError: () => void,
): EventSource {
  const es = new EventSource(`${BASE}/jobs/${id}/events`)
  es.addEventListener('progress', (msg) => {
    const ev = JSON.parse((msg as MessageEvent).data) as JobEvent
    onEvent(ev)
    if (ev.terminal) es.close()
  })
  es.onerror = onError
  return es
}
