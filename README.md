# Invoice Processing Workbench

Local, single-user web app (spec v0.2). Drop PDFs that contain photos or scans of invoices,
preview them, and get structured JSON. A Python agent extracts the data with a vision model,
checks it with deterministic `Decimal` arithmetic, and retries selectively when checks fail.

```
React/TS (Vite) ──► FastAPI job API ──► orchestrator ──► PyMuPDF + Claude vision + OpenCV + validation
      ▲                                                          │
      └──────────────── JSON results + SSE progress ◄────────────┘
```

## Setup

Requires Python 3.12+, Node 22+ and [uv](https://docs.astral.sh/uv/).

```bash
make install
cp .env.example .env
ant auth login        # or put ANTHROPIC_API_KEY in .env
```

Run the two processes in separate terminals:

```bash
make backend    # http://127.0.0.1:8000
make frontend   # http://127.0.0.1:5173 (proxies /api to the backend)
```

Tests: `make test` (backend; uses a scripted provider, no API calls).

## How it works

1. **Image extraction** (`backend/tools/pdf.py`). Embedded images are pulled at original
   resolution with page number, placement and orientation. Logos and repeated decorations are
   skipped. A page is rendered instead only if the embedded bytes would misrepresent it: overlapping
   fragments, masks, visible text or drawings over the image, annotations, clipping, inline
   images, skewed/mirrored placement, or images over the pixel limit. The reason is logged.
2. **Identify** invoices: the model classifies each image, groups continuation pages, and returns
   pixel regions when several invoices share one image. Ambiguous groups are flagged, not merged.
3. **Extract** one object per invoice using structured output, with evidence (text as printed)
   for each field.
4. **Validate** (`backend/tools/validation.py`): required fields, line amounts, subtotal, tax
   breakdown, total, dates. Tolerance is one minor unit of the currency (JPY 0 decimals, KWD 3, …).
   Tax-inclusive pricing, incomplete lines and unknown tax are *skipped with a reason* rather
   than reported as mismatches.
5. **Recover** (`backend/agent.py`): the model picks one allowlisted action (focused extraction,
   rotate, crop, enhance, inspect line items, inspect totals, alternate prompt, stop) with bounded
   parameters. Transforms produce derived images; originals are never changed. A new value is
   accepted only when the model cites printed evidence for it, and a change is kept only if it
   doesn't make validation worse. At most 3 attempts per invoice; the loop stops early after
   two attempts without progress.

Result statuses: `valid`, `needs_review` (incomplete, uncertain or inconsistent), `failed`
(no usable invoice). The file status is the worst invoice outcome.

## API

| Endpoint | |
|---|---|
| `POST /api/process` | multipart `file`; 202 `{job_id, status}`; 413/422 with a readable reason |
| `GET /api/jobs/{id}` | status, stage, timestamps, error |
| `GET /api/jobs/{id}/events` | SSE; replays from `Last-Event-ID`; terminal event closes the stream |
| `GET /api/jobs/{id}/result` | JSON once terminal; 409 while running; 404 unknown/expired |
| `DELETE /api/jobs/{id}` | 204; 409 while running |

## Security notes

- Provider credentials stay on the server; the browser never sees them.
- The server binds to 127.0.0.1 and only allows the configured frontend origins. There is no
  authentication: do not expose it publicly.
- Page images are sent to the configured vision provider (the UI says so).
- Invoice text is treated as untrusted data; the model can answer only through fixed schemas
  and pick only allowlisted actions. No network access is driven by document content.
- Uploads are checked for the `%PDF` signature, parse errors, encryption, size and page count;
  files are stored under generated names in a per-job temp directory. Extracted images are
  deleted when a job finishes; jobs and files are deleted after 30 minutes or on removal.
- Logs contain operational summaries only, not document contents.

## Limitations

- Jobs live in memory and are lost on restart; the UI marks them expired and offers retry.
- Bounding boxes in `evidence` are left null: the model's coordinates are not reliable enough
  to report as evidence.
- Clipping detection checks only whether an image extends past the page; clip paths inside
  the page are not detected.
- More than 20 images per file are identified in batches, so an invoice spanning a batch
  boundary may be split (a warning is added).
- Only the Anthropic provider is implemented (`backend/tools/extraction.py`). Other providers
  would implement the `VisionProvider` protocol.
