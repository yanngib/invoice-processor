import { AlertCircle, FileText, Trash2, UploadCloud } from 'lucide-react'
import { useDropzone } from 'react-dropzone'
import type { FileEntry } from '../types'
import { RUNNING } from '../types'
import { StatusBadge } from './StatusBadge'

export function formatSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}

interface Props {
  files: FileEntry[]
  selectedId: string | null
  checked: Set<string>
  onToggle: (id: string) => void
  onSelect: (id: string) => void
  onAdd: (files: File[]) => void
  onRemove: (ids: string[]) => void
}

export function FileBrowser({ files, selectedId, checked, onToggle, onSelect, onAdd, onRemove }: Props) {
  const { getRootProps, getInputProps, isDragActive, fileRejections } = useDropzone({
    accept: { 'application/pdf': ['.pdf'] },
    multiple: true,
    onDrop: (accepted) => accepted.length && onAdd(accepted),
  })

  return (
    <div className="flex h-full flex-col">
      <div
        {...getRootProps()}
        className={`m-3 cursor-pointer rounded-lg border-2 border-dashed p-4 text-center text-sm transition ${
          isDragActive ? 'border-indigo-500 bg-indigo-50 text-indigo-700' : 'border-slate-300 text-slate-500 hover:border-slate-400'
        }`}
      >
        <input {...getInputProps()} aria-label="Add PDF files" />
        <UploadCloud className="mx-auto mb-1 h-6 w-6" aria-hidden />
        {isDragActive ? 'Drop PDFs here' : 'Drop PDFs or click to browse'}
      </div>
      {fileRejections.length > 0 && (
        <p className="mx-3 -mt-1 mb-2 text-xs text-rose-600">
          {fileRejections.length} file(s) ignored: only PDF files are accepted.
        </p>
      )}

      <ul className="flex-1 overflow-y-auto px-2 pb-2" aria-label="Files">
        {files.length === 0 && <li className="px-2 py-6 text-center text-sm text-slate-400">No files yet</li>}
        {files.map((f) => {
          const running = RUNNING.includes(f.status)
          const selected = f.id === selectedId
          return (
            <li key={f.id}>
              <div
                role="button"
                tabIndex={0}
                onClick={() => onSelect(f.id)}
                onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && onSelect(f.id)}
                className={`group mb-1 flex items-start gap-2 rounded-md px-2 py-2 outline-none ${
                  selected ? 'bg-indigo-50 ring-1 ring-indigo-200' : 'hover:bg-slate-50 focus-visible:bg-slate-50'
                }`}
              >
                <input
                  type="checkbox"
                  className="mt-1 accent-indigo-600"
                  checked={checked.has(f.id)}
                  onChange={() => onToggle(f.id)}
                  onClick={(e) => e.stopPropagation()}
                  aria-label={`Select ${f.name}`}
                />
                <FileText className="mt-0.5 h-4 w-4 shrink-0 text-slate-400" aria-hidden />
                <div className="min-w-0 flex-1">
                  <div className="truncate text-sm font-medium" title={f.name}>
                    {f.name}
                  </div>
                  <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-slate-500">
                    <span>{formatSize(f.size)}</span>
                    <StatusBadge status={f.status} />
                    {f.error && (
                      <span title={f.error} className="text-rose-600">
                        <AlertCircle className="h-3.5 w-3.5" aria-label={`Error: ${f.error}`} />
                      </span>
                    )}
                  </div>
                  {running && f.stage && (
                    <div className="mt-1 truncate text-xs text-sky-700">{f.stage.replaceAll('_', ' ')}…</div>
                  )}
                </div>
                <button
                  type="button"
                  disabled={running}
                  onClick={(e) => {
                    e.stopPropagation()
                    onRemove([f.id])
                  }}
                  className="rounded p-1 text-slate-400 opacity-0 group-hover:opacity-100 hover:bg-slate-200 hover:text-slate-700 focus:opacity-100 disabled:hidden"
                  aria-label={`Remove ${f.name}`}
                  title="Remove"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </div>
            </li>
          )
        })}
      </ul>
    </div>
  )
}
