import { ChevronLeft, ChevronRight, Loader2, RotateCw, ZoomIn, ZoomOut } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Document, Page, pdfjs } from 'react-pdf'
import 'react-pdf/dist/Page/AnnotationLayer.css'
import 'react-pdf/dist/Page/TextLayer.css'
import type { FileEntry, ViewState } from '../types'

// Must be set in the module that renders react-pdf components.
pdfjs.GlobalWorkerOptions.workerSrc = new URL('pdfjs-dist/build/pdf.worker.min.mjs', import.meta.url).toString()

const ZOOMS = [0.5, 0.75, 1, 1.25, 1.5, 2, 3]

interface Props {
  file: FileEntry | null
  onView: (view: Partial<ViewState>) => void
}

export function PDFViewer({ file, onView }: Props) {
  const [numPages, setNumPages] = useState<number>(0)
  const [width, setWidth] = useState(600)
  const box = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const el = box.current
    if (!el) return
    const ro = new ResizeObserver(([entry]) => setWidth(Math.max(200, entry.contentRect.width - 48)))
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  if (!file) {
    return (
      <div ref={box} className="flex h-full items-center justify-center text-sm text-slate-400">
        Select a file to preview it
      </div>
    )
  }

  const { page, zoom, rotation } = file.view
  const zi = ZOOMS.indexOf(zoom)
  const btn =
    'rounded p-1.5 text-slate-600 hover:bg-slate-200 disabled:cursor-not-allowed disabled:opacity-40'

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center gap-1 border-b border-slate-200 bg-white px-3 py-1.5 text-sm">
        <button className={btn} disabled={page <= 1} onClick={() => onView({ page: page - 1 })} aria-label="Previous page">
          <ChevronLeft className="h-4 w-4" />
        </button>
        <span className="min-w-20 text-center tabular-nums text-slate-600">
          {numPages ? `${page} / ${numPages}` : '–'}
        </span>
        <button className={btn} disabled={!numPages || page >= numPages} onClick={() => onView({ page: page + 1 })} aria-label="Next page">
          <ChevronRight className="h-4 w-4" />
        </button>
        <div className="mx-2 h-5 w-px bg-slate-200" />
        <button className={btn} disabled={zi <= 0} onClick={() => onView({ zoom: ZOOMS[zi - 1] })} aria-label="Zoom out">
          <ZoomOut className="h-4 w-4" />
        </button>
        <span className="w-12 text-center tabular-nums text-slate-600">{Math.round(zoom * 100)}%</span>
        <button className={btn} disabled={zi >= ZOOMS.length - 1} onClick={() => onView({ zoom: ZOOMS[zi + 1] })} aria-label="Zoom in">
          <ZoomIn className="h-4 w-4" />
        </button>
        <button className={btn} onClick={() => onView({ rotation: (rotation + 90) % 360 })} aria-label="Rotate view" title="Rotate (view only)">
          <RotateCw className="h-4 w-4" />
        </button>
        <span className="ml-auto truncate text-xs text-slate-400" title={file.name}>
          {file.name}
        </span>
      </div>
      <div ref={box} className="flex-1 overflow-auto bg-slate-200/70 p-6">
        <Document
          key={file.id}
          file={file.url}
          onLoadSuccess={({ numPages: n }) => {
            setNumPages(n)
            if (page > n) onView({ page: 1 })
          }}
          loading={
            <div className="flex items-center justify-center gap-2 py-20 text-sm text-slate-500">
              <Loader2 className="h-4 w-4 animate-spin" /> Loading PDF…
            </div>
          }
          error={
            <div className="mx-auto max-w-sm rounded-md bg-rose-50 p-4 text-sm text-rose-700">
              This PDF cannot be previewed. It may be damaged or password-protected.
            </div>
          }
        >
          {numPages > 0 && (
            <Page
              pageNumber={Math.min(page, numPages)}
              width={width * zoom}
              rotate={rotation}
              className="mx-auto w-fit shadow-lg"
              loading={<div className="py-20 text-center text-sm text-slate-500">Rendering page…</div>}
            />
          )}
        </Document>
      </div>
    </div>
  )
}
