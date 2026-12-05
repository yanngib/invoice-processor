export type Severity = 'error' | 'warning' | 'info'
export type ResultStatus = 'valid' | 'needs_review' | 'failed'

/** Client-side state of one file. */
export type FileStatus =
  | 'ready' // selected, not processed yet
  | 'uploading'
  | 'queued'
  | 'processing'
  | 'completed'
  | 'needs_review'
  | 'failed'
  | 'expired' // the server no longer knows the job (restart or retention)

export const RUNNING: FileStatus[] = ['uploading', 'queued', 'processing']
export const TERMINAL_JOB = ['completed', 'needs_review', 'failed'] as const

export interface JobEvent {
  seq: number
  time: string
  stage: string
  severity: Severity
  message: string
  terminal?: boolean
  attempt?: number
  invoice?: string
  action?: string
}

export interface Issue {
  code: string
  field?: string | null
  severity: Severity
  message: string
  observed?: string | null
  expected?: string | null
}

export interface Check {
  name: string
  result: 'passed' | 'failed' | 'skipped'
  reason?: string | null
}

export interface Invoice {
  source_pages: number[]
  invoice_number: string | null
  invoice_date: string | null
  supplier: { name: string | null }
  currency: string | null
  total: string | null
  validation: {
    status: ResultStatus
    issues: Issue[]
    recovery_attempts: number
    checks: Check[]
  }
}

export interface FileResult {
  schema_version: string
  source_file: string
  page_count: number
  status: ResultStatus
  invoice_count: number
  invoices: Invoice[]
  issues: Issue[]
}

export interface ViewState {
  page: number
  zoom: number
  rotation: number
}

export interface FileEntry {
  id: string
  file: File
  url: string // browser object URL for preview
  name: string
  size: number
  status: FileStatus
  stage?: string
  jobId?: string
  events: JobEvent[]
  /** Raw JSON text exactly as returned by the API (used for copy / download). */
  resultText?: string
  result?: FileResult
  error?: string
  view: ViewState
}

export interface ServerConfig {
  provider: string
  model: string
  max_file_mb: number
  max_pages: number
  max_recovery_attempts: number
  retention_minutes: number
}
