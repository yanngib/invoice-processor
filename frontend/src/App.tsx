import { Download, FilePlus2, Play, PlayCircle, ShieldAlert, Trash2 } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { getConfig } from './api'
import { FileBrowser } from './components/FileBrowser'
import { downloadText, OutputPanel } from './components/OutputPanel'
import { PDFViewer } from './components/PDFViewer'
import { useProcessing } from './hooks/useProcessing'
import type { FileEntry, ServerConfig } from './types'
import { RUNNING } from './types'

/** JSON array of finished results (valid, needs_review and failed); unfinished files are marked. */
function buildExport(files: FileEntry[]): string {
  const parts = files.map((f) => {
    if (f.resultText && !RUNNING.includes(f.status)) return f.resultText.trim()
    return JSON.stringify(
      {
        source_file: f.name,
        status: 'unfinished',
        processing_state: f.status,
        note: 'This file has no completed result; it is not included in the extracted data.',
        invoices: null,
      },
      null,
      2,
    )
  })
  return `[\n${parts.join(',\n')}\n]\n`
}

export default function App() {
  const { files, selected, select, setView, addFiles, removeFiles, process } = useProcessing()
  const [checkedRaw, setChecked] = useState<Set<string>>(new Set())
  // Ignore checks for files that were removed.
  const checked = new Set([...checkedRaw].filter((id) => files.some((f) => f.id === id)))
  const [config, setConfig] = useState<ServerConfig | null>(null)
  const [backendDown, setBackendDown] = useState(false)
  const input = useRef<HTMLInputElement>(null)

  useEffect(() => {
    getConfig().then(setConfig, () => setBackendDown(true))
  }, [])

  const targets = checked.size ? files.filter((f) => checked.has(f.id)) : selected ? [selected] : []
  const idle = (f: FileEntry) => !RUNNING.includes(f.status)
  const canProcessTargets = targets.some(idle)
  const allIdle = files.filter(idle)
  const finished = files.filter((f) => f.resultText)
  const unfinished = files.length - finished.filter(idle).length

  const btn =
    'inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-sm font-medium disabled:cursor-not-allowed disabled:opacity-40'

  return (
    <div className="flex h-full flex-col">
      <header className="flex flex-wrap items-center gap-2 border-b border-slate-200 bg-white px-4 py-2">
        <h1 className="mr-4 text-base font-semibold tracking-tight">Invoice Workbench</h1>
        <input
          ref={input}
          type="file"
          accept="application/pdf,.pdf"
          multiple
          hidden
          onChange={(e) => {
            const list = Array.from(e.target.files ?? []).filter((f) => /\.pdf$/i.test(f.name) || f.type === 'application/pdf')
            if (list.length) addFiles(list)
            e.target.value = ''
          }}
        />
        <button className={`${btn} border border-slate-300 bg-white hover:bg-slate-50`} onClick={() => input.current?.click()}>
          <FilePlus2 className="h-4 w-4" /> Select PDFs
        </button>
        <button
          className={`${btn} bg-indigo-600 text-white hover:bg-indigo-700`}
          disabled={!canProcessTargets}
          onClick={() => process(targets.filter(idle).map((f) => f.id))}
          title={checked.size ? 'Process checked files' : 'Process the selected file'}
        >
          <Play className="h-4 w-4" /> Process {checked.size ? `checked (${checked.size})` : 'selected'}
        </button>
        <button
          className={`${btn} border border-indigo-200 bg-indigo-50 text-indigo-700 hover:bg-indigo-100`}
          disabled={!allIdle.length}
          onClick={() => process(allIdle.filter((f) => f.status !== 'completed' && f.status !== 'needs_review').map((f) => f.id))}
          title="Process every file that has not been processed yet or has failed"
        >
          <PlayCircle className="h-4 w-4" /> Process all
        </button>
        <button
          className={`${btn} text-slate-600 hover:bg-slate-100`}
          disabled={!targets.some(idle)}
          onClick={() => removeFiles(targets.filter(idle).map((f) => f.id))}
        >
          <Trash2 className="h-4 w-4" /> Remove
        </button>
        <div className="ml-auto flex items-center gap-3">
          {finished.length > 0 && unfinished > 0 && (
            <span className="text-xs text-amber-700">{unfinished} unfinished file(s) will be marked in the export</span>
          )}
          <button
            className={`${btn} border border-slate-300 bg-white hover:bg-slate-50`}
            disabled={!finished.length}
            onClick={() => downloadText(buildExport(files), `invoices-export-${new Date().toISOString().slice(0, 10)}.json`)}
          >
            <Download className="h-4 w-4" /> Export all
          </button>
        </div>
      </header>

      {backendDown ? (
        <div className="flex items-center gap-2 border-b border-rose-200 bg-rose-50 px-4 py-1.5 text-xs text-rose-800">
          <ShieldAlert className="h-3.5 w-3.5" /> The processing server is not reachable. Start the backend, then reload.
        </div>
      ) : (
        <div className="flex items-center gap-2 border-b border-amber-100 bg-amber-50 px-4 py-1.5 text-xs text-amber-900">
          <ShieldAlert className="h-3.5 w-3.5 shrink-0" />
          Files stay in your browser until you process them. Processing uploads the PDF to the local server, which sends
          page images to the configured vision provider{config ? ` (${config.provider}, ${config.model})` : ''}.
          {config && ` Limits: ${config.max_file_mb} MB, ${config.max_pages} pages per file.`}
        </div>
      )}

      <main className="flex min-h-0 flex-1 flex-col overflow-y-auto lg:grid lg:grid-cols-[17rem_minmax(0,1fr)_minmax(26rem,40%)] lg:overflow-hidden">
        <aside className="max-h-72 border-b border-slate-200 bg-white lg:max-h-none lg:border-r lg:border-b-0">
          <FileBrowser
            files={files}
            selectedId={selected?.id ?? null}
            checked={checked}
            onToggle={(id) =>
              setChecked((prev) => {
                const next = new Set(prev)
                if (next.has(id)) next.delete(id)
                else next.add(id)
                return next
              })
            }
            onSelect={select}
            onAdd={addFiles}
            onRemove={removeFiles}
          />
        </aside>
        <section className="h-[70vh] shrink-0 border-b border-slate-200 lg:h-auto lg:min-h-0 lg:border-b-0" aria-label="PDF preview">
          <PDFViewer key={selected?.id ?? 'none'} file={selected} onView={(v) => selected && setView(selected.id, v)} />
        </section>
        <section className="h-[75vh] shrink-0 border-slate-200 bg-white lg:h-auto lg:min-h-0 lg:border-l" aria-label="Output">
          <OutputPanel file={selected} />
        </section>
      </main>
    </div>
  )
}
