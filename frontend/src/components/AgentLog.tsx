import { AlertTriangle, Info, XCircle } from 'lucide-react'
import { useEffect, useRef } from 'react'
import type { JobEvent } from '../types'

const ICON = { info: Info, warning: AlertTriangle, error: XCircle }
const COLOR = { info: 'text-slate-400', warning: 'text-amber-500', error: 'text-rose-500' }

export function AgentLog({ events, running }: { events: JobEvent[]; running: boolean }) {
  const end = useRef<HTMLDivElement>(null)
  useEffect(() => {
    end.current?.scrollIntoView({ block: 'nearest' })
  }, [events.length])

  if (!events.length) {
    return <p className="p-6 text-sm text-slate-400">No agent activity yet. Process the file to see progress here.</p>
  }
  return (
    <ol className="space-y-1 p-3 font-mono text-xs" aria-live="polite">
      {events.map((e) => {
        const Icon = ICON[e.severity]
        return (
          <li key={e.seq} className="flex gap-2 rounded px-2 py-1 hover:bg-slate-50">
            <span className="w-16 shrink-0 tabular-nums text-slate-400">{e.time.slice(11, 19)}</span>
            <Icon className={`mt-px h-3.5 w-3.5 shrink-0 ${COLOR[e.severity]}`} aria-label={e.severity} />
            <span className="w-36 shrink-0 truncate text-slate-500">
              {e.stage.replaceAll('_', ' ')}
              {e.attempt ? ` #${e.attempt}` : ''}
            </span>
            <span className="text-slate-800">{e.message}</span>
          </li>
        )
      })}
      {running && <li className="animate-pulse px-2 py-1 text-slate-400">…</li>}
      <div ref={end} />
    </ol>
  )
}
