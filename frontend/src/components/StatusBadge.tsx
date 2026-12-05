import { AlertTriangle, CheckCircle2, CircleDashed, Clock, Loader2, TimerOff, Upload, XCircle } from 'lucide-react'
import type { FileStatus } from '../types'

const STYLES: Record<FileStatus, { label: string; cls: string; Icon: typeof Clock; spin?: boolean }> = {
  ready: { label: 'Ready', cls: 'bg-slate-100 text-slate-600', Icon: CircleDashed },
  uploading: { label: 'Uploading', cls: 'bg-sky-50 text-sky-700', Icon: Upload },
  queued: { label: 'Queued', cls: 'bg-sky-50 text-sky-700', Icon: Clock },
  processing: { label: 'Processing', cls: 'bg-sky-50 text-sky-700', Icon: Loader2, spin: true },
  completed: { label: 'Valid', cls: 'bg-emerald-50 text-emerald-700', Icon: CheckCircle2 },
  needs_review: { label: 'Needs review', cls: 'bg-amber-50 text-amber-800', Icon: AlertTriangle },
  failed: { label: 'Failed', cls: 'bg-rose-50 text-rose-700', Icon: XCircle },
  expired: { label: 'Expired', cls: 'bg-slate-100 text-slate-600', Icon: TimerOff },
}

export function StatusBadge({ status }: { status: FileStatus }) {
  const s = STYLES[status]
  return (
    <span className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium ${s.cls}`}>
      <s.Icon className={`h-3 w-3 ${s.spin ? 'animate-spin' : ''}`} aria-hidden />
      {s.label}
    </span>
  )
}
