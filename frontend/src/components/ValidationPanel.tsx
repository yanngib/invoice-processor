import { AlertTriangle, CheckCircle2, Info, MinusCircle, XCircle } from 'lucide-react'
import type { FileResult, Issue, ResultStatus } from '../types'

/** Plain-language wording for issue codes. The raw JSON is never changed. */
const PLAIN: Record<string, (i: Issue) => string> = {
  MISSING_FIELD: (i) => `The ${label(i.field)} could not be found on the document.`,
  TOTAL_MISMATCH: (i) =>
    `The total printed on the invoice (${i.observed}) does not match the subtotal, discounts, fees and tax added together (${i.expected}).`,
  SUBTOTAL_MISMATCH: (i) => `The line items add up to ${i.expected}, but the subtotal reads ${i.observed}.`,
  LINE_AMOUNT_MISMATCH: (i) =>
    `${i.message.split(':')[0]}: quantity × unit price gives ${i.expected}, but the line amount reads ${i.observed}.`,
  TAX_BREAKDOWN_MISMATCH: (i) => `The individual tax amounts add up to ${i.expected}, but the tax total reads ${i.observed}.`,
  TOTAL_UNVERIFIED: () => 'The total could not be checked because no tax amount was found.',
  LINE_ITEMS_INCOMPLETE: () => 'Some line items seem to be cut off or unreadable, so the subtotal was not checked.',
  INVALID_NUMBER: (i) => `The ${label(i.field)} was not a readable number and was left empty.`,
  INVALID_DATE: (i) => `The ${label(i.field)} was ambiguous or not a valid date and was left empty.`,
  AMBIGUOUS_GROUPING: (i) => `It is unclear which pages belong to this invoice. ${i.message.split(': ').slice(1).join(': ')}`,
  EXTRACTION_FAILED: (i) => `No data could be read for this invoice: ${i.message}`,
  DUE_BEFORE_INVOICE_DATE: () => 'The due date is earlier than the invoice date.',
  NEGATIVE_TOTAL: () => 'The total is negative; this may be a credit note.',
}

function label(field?: string | null) {
  return (field ?? 'value').replace('supplier.name', 'supplier name').replaceAll('_', ' ').replaceAll('.', ' ')
}

export function plain(i: Issue) {
  try {
    return PLAIN[i.code]?.(i) ?? i.message
  } catch {
    return i.message
  }
}

const SEV = {
  error: { Icon: XCircle, cls: 'text-rose-600' },
  warning: { Icon: AlertTriangle, cls: 'text-amber-500' },
  info: { Icon: Info, cls: 'text-slate-400' },
}

const STATUS: Record<ResultStatus, { text: string; cls: string }> = {
  valid: { text: 'Valid', cls: 'bg-emerald-50 text-emerald-700 ring-emerald-200' },
  needs_review: { text: 'Needs review', cls: 'bg-amber-50 text-amber-800 ring-amber-200' },
  failed: { text: 'Failed', cls: 'bg-rose-50 text-rose-700 ring-rose-200' },
}

function IssueList({ issues }: { issues: Issue[] }) {
  if (!issues.length) return null
  return (
    <ul className="mt-2 space-y-1.5">
      {issues.map((i, n) => {
        const { Icon, cls } = SEV[i.severity]
        return (
          <li key={n} className="flex gap-2 text-sm">
            <Icon className={`mt-0.5 h-4 w-4 shrink-0 ${cls}`} aria-label={i.severity} />
            <span>
              {plain(i)} <code className="ml-1 text-[10px] text-slate-400">{i.code}</code>
            </span>
          </li>
        )
      })}
    </ul>
  )
}

export function ValidationPanel({ result }: { result: FileResult }) {
  return (
    <div className="space-y-4 p-4">
      <div className="flex items-center gap-3">
        <span className={`rounded-full px-2.5 py-1 text-sm font-medium ring-1 ${STATUS[result.status].cls}`}>
          {STATUS[result.status].text}
        </span>
        <span className="text-sm text-slate-500">
          {result.invoice_count} invoice(s) · {result.page_count} page(s)
        </span>
      </div>
      {result.issues.length > 0 && (
        <section className="rounded-lg border border-slate-200 bg-white p-3">
          <h3 className="text-xs font-semibold tracking-wide text-slate-500 uppercase">File</h3>
          <IssueList issues={result.issues} />
        </section>
      )}
      {result.invoices.map((inv, n) => (
        <section key={n} className="rounded-lg border border-slate-200 bg-white p-3">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="font-medium">
              Invoice {n + 1}
              {inv.invoice_number ? ` · ${inv.invoice_number}` : ''}
            </h3>
            <span className={`rounded-full px-2 py-0.5 text-xs ring-1 ${STATUS[inv.validation.status].cls}`}>
              {STATUS[inv.validation.status].text}
            </span>
            <span className="text-xs text-slate-500">
              page{inv.source_pages.length > 1 ? 's' : ''} {inv.source_pages.join(', ')}
              {inv.validation.recovery_attempts > 0 && ` · ${inv.validation.recovery_attempts} recovery attempt(s)`}
            </span>
          </div>
          {inv.validation.issues.length === 0 ? (
            <p className="mt-2 flex items-center gap-2 text-sm text-emerald-700">
              <CheckCircle2 className="h-4 w-4" /> All checks passed.
            </p>
          ) : (
            <IssueList issues={inv.validation.issues} />
          )}
          {inv.validation.checks?.length > 0 && (
            <div className="mt-3 flex flex-wrap gap-1.5">
              {inv.validation.checks.map((c) => (
                <span
                  key={c.name}
                  title={c.reason ?? undefined}
                  className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-xs ${
                    c.result === 'passed'
                      ? 'bg-emerald-50 text-emerald-700'
                      : c.result === 'failed'
                        ? 'bg-rose-50 text-rose-700'
                        : 'bg-slate-100 text-slate-500'
                  }`}
                >
                  {c.result === 'passed' ? <CheckCircle2 className="h-3 w-3" /> : c.result === 'failed' ? <XCircle className="h-3 w-3" /> : <MinusCircle className="h-3 w-3" />}
                  {c.name.replaceAll('_', ' ')}
                  {c.result === 'skipped' && c.reason ? ` (skipped: ${c.reason})` : ''}
                </span>
              ))}
            </div>
          )}
        </section>
      ))}
    </div>
  )
}
