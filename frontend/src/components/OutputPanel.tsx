import { Check, Copy, Download, FileJson, Loader2 } from 'lucide-react'
import { lazy, Suspense, useState } from 'react'
import type { FileEntry } from '../types'
import { RUNNING } from '../types'
import { AgentLog } from './AgentLog'
import { ValidationPanel } from './ValidationPanel'

const JSONViewer = lazy(() => import('./JSONViewer').then((m) => ({ default: m.JSONViewer })))

type Tab = 'json' | 'validation' | 'log'

export function downloadText(text: string, filename: string) {
  const url = URL.createObjectURL(new Blob([text], { type: 'application/json;charset=utf-8' }))
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export function OutputPanel({ file }: { file: FileEntry | null }) {
  const [tab, setTab] = useState<Tab>('json')
  const [copied, setCopied] = useState(false)

  if (!file) return <div className="flex h-full items-center justify-center text-sm text-slate-400">No file selected</div>

  const running = RUNNING.includes(file.status)
  const text = file.resultText
  const issueCount = file.result
    ? file.result.issues.length + file.result.invoices.reduce((n, i) => n + i.validation.issues.length, 0)
    : 0
  const tabCls = (t: Tab) =>
    `px-3 py-2 text-sm border-b-2 -mb-px ${tab === t ? 'border-indigo-600 text-indigo-700 font-medium' : 'border-transparent text-slate-500 hover:text-slate-800'}`

  const copy = async () => {
    if (!text) return
    await navigator.clipboard.writeText(text)
    setCopied(true)
    setTimeout(() => setCopied(false), 1500)
  }

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center border-b border-slate-200 bg-white px-2">
        <button className={tabCls('json')} onClick={() => setTab('json')}>
          JSON
        </button>
        <button className={tabCls('validation')} onClick={() => setTab('validation')}>
          Validation{issueCount ? <span className="ml-1 rounded-full bg-amber-100 px-1.5 text-xs text-amber-800">{issueCount}</span> : null}
        </button>
        <button className={tabCls('log')} onClick={() => setTab('log')}>
          Agent log{running && <Loader2 className="ml-1 inline h-3 w-3 animate-spin" />}
        </button>
        <div className="ml-auto flex gap-1">
          <button
            onClick={copy}
            disabled={!text}
            className="inline-flex items-center gap-1 rounded px-2 py-1 text-sm text-slate-600 hover:bg-slate-100 disabled:opacity-40"
            title="Copy JSON"
          >
            {copied ? <Check className="h-4 w-4 text-emerald-600" /> : <Copy className="h-4 w-4" />}
            {copied ? 'Copied' : 'Copy'}
          </button>
          <button
            onClick={() => text && downloadText(text, file.name.replace(/\.pdf$/i, '') + '.json')}
            disabled={!text}
            className="inline-flex items-center gap-1 rounded px-2 py-1 text-sm text-slate-600 hover:bg-slate-100 disabled:opacity-40"
            title="Download JSON"
          >
            <Download className="h-4 w-4" /> Download
          </button>
        </div>
      </div>

      {file.error && (
        <div className="border-b border-rose-200 bg-rose-50 px-4 py-2 text-sm text-rose-700" role="alert">
          {file.error}
        </div>
      )}
      {running && text && (
        <div className="border-b border-sky-200 bg-sky-50 px-4 py-1.5 text-xs text-sky-800">
          Showing the previous result while the new attempt runs.
        </div>
      )}

      <div className="min-h-0 flex-1 overflow-auto bg-white">
        {tab === 'log' ? (
          <AgentLog events={file.events} running={running} />
        ) : !text || !file.result ? (
          <div className="flex h-full flex-col items-center justify-center gap-2 p-6 text-center text-sm text-slate-400">
            <FileJson className="h-8 w-8" />
            {running ? 'Processing… results will appear here.' : 'No results yet. Process this file to extract invoice data.'}
          </div>
        ) : tab === 'json' ? (
          <Suspense fallback={<div className="p-6 text-sm text-slate-400">Loading viewer…</div>}>
            <JSONViewer text={text} />
          </Suspense>
        ) : (
          <ValidationPanel result={file.result} />
        )}
      </div>
    </div>
  )
}
