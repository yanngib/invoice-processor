# InvoiceGuard — agentic fraud prevention for contractor invoices

Threat model: a consultant's WhatsApp/email account is hijacked. The attacker holds real invoices and vendor
details and submits plausible invoices (often with a new bank account) to divert payment.
**Every channel the vendor controls is untrusted**, so verification is out-of-band (callback to the number recorded at onboarding).

Input: JSON from your (separate) extraction step → `InvoiceIn` (`src/invoiceguard/schemas/models.py`).
`invoice` also accepts the extraction workbench's detail fields: `invoice_number` / `invoice_date` / `total`
(alternatives to `number` / `date` / `amount`; if both names are sent they must agree), `due_date`, `supplier` and
`customer` (`name`, `address`, `tax_id`), `line_items`, `subtotal`, `discount`, `shipping`, `fees`, `tax`,
`tax_breakdown` (amounts as decimal strings). All are optional; when present the identity and billing agents check
them (see below) and reviewers see them on Invoice Detail. They are never passed to the LLM investigator.
Output: `AUTO_APPROVE` (to a stub payment outbox), `HOLD` (investigator brief + review desk) or `BLOCK`.

## Quick start

```bash
python scripts/make_secrets.py          # random pepper/keys into ./secrets (git-ignored); empty Anthropic key
docker compose up --build               # console http://localhost:8501   api http://localhost:8000/docs
docker compose --profile test run --rm tests      # 143 tests
docker compose --profile test run --rm evals      # labelled scenarios -> confusion matrix (35 scenarios)
```
Demo users (password `changeme`, set `IG_SEED_PASSWORD`): `viewer1`, `reviewer1/2`, `approver1/2`, `admin1`.
Submit JSON files: `python scripts/send_invoice.py data/scenarios/` (HMAC-signed; secret from `secrets/ig_ingest_secret`).
The console's **Inbound simulator** has a *From extraction workbench* tab: upload a workbench result JSON, pick an
invoice, fill in how it arrived (vendor, channel, sender, email auth, bank, period, PO) and submit. The workbench does
not extract the billing period, so add it there, or monthly vendors are held with `BILL_PERIOD_MISSING`.
To enable the LLM investigator put a key in `secrets/anthropic_api_key` (empty = deterministic templated briefs).

Without Docker (dev): `python -m venv .venv && .venv/Scripts/pip install -r requirements-dev.txt && python scripts/generate_data.py && pytest`

## Architecture

```
JSON ─► ingest (HMAC-signed, idempotent) ─► quarantine ─► LangGraph ─┬─ identity ─┐
        raw_text -> 3 booleans, IBAN/phone/domain canonicalised      ├─ bank     ─┼─► policy ─┬ AUTO_APPROVE ─► payment outbox
                                                                     └─ billing  ─┘  (rules)  ├ HOLD ─► investigator ─► review desk
                                                                                               └ BLOCK ─► review desk (2 approvers)
```

| Part | What it does |
|---|---|
| **Identity agent** | channel vs onboarded channels · sender domain incl. lookalikes (homoglyph, punycode, `rn`→`m`, TLD swap, embedding) · Reply-To · SPF/DKIM/DMARC · sender number (non-email) · threat list · supplier name / tax id on the document vs the onboarded vendor |
| **Bank agent** | HMAC of account vs vault · IBAN mod-97 · IBAN/BIC country · holder-name similarity · *same account used by another vendor* (critical) · threat list |
| **Billing agent** | invoicing window & period · duplicates/near-duplicates · numbering gaps/regressions · robust (median/MAD) amount baseline from **trusted** invoices only · currency · PO validity/balance · urgency / "bank changed" / injection wording · velocity · recent flag history · extraction confidence · arithmetic of lines, subtotal, tax breakdown and total · invoice addressed to us (`billing.customer_names`) |
| **Policy engine** | pure rules in `config/policy.yaml` (hash recorded with every decision). Critical, ≥2 hard, or soft score ≥0.60 → BLOCK. 1 hard, soft ≥0.25, amount >25,000, bank changed, or any *unknown* evidence (incl. cold-start vendor) → HOLD. Checker error/timeout/missing → HOLD (fail-closed; never overrides a BLOCK). Soft score = noisy-OR |
| **Investigator** | HOLD only. Claude Sonnet with 3 read-only tools, step/token/time budgets, structured findings only; callback number overwritten from the onboarding profile; contact details in output stripped; templated fallback without a key or on any violation |
| **Review desk** | backend state machine: verified callback to the onboarding number → N distinct approvers (2 for bank change/BLOCK), callback-maker ≠ approver, threat-listed invoices can never be approved |

### Improvements over the original suggestion
- Account hashing is **HMAC with a deployment pepper**, not per-record salt (a per-record salt would break the "account used by another vendor" lookup).
- **Unknown ≠ clear**: missing evidence becomes `UNKNOWN` and holds the invoice.
- Policy lives in one versioned YAML; the decision records which rule fired and the policy hash.
- No automatic reply to the invoice channel. Notifications/callbacks go only to onboarded contacts.
- The console talks only to the API (single DB writer, server-side roles).
- Payment outbox guarded **by a database trigger**: nothing can be inserted without an AUTO_APPROVE decision or an APPROVED review, even by buggy code.
- Checkers and the investigator hold a **read-only SQLite connection** (`mode=ro`): they physically cannot poison memory.
- Confirming fraud blacklists only indicators that do *not* belong to the genuine vendor (a hijacked-but-real number is not blacklisted).
- Evaluation suite with labelled scenarios; a fraud scenario that is auto-approved fails the run.

### Memory
Working: LangGraph state + SQLite checkpointer (reducer merges parallel findings; crash-resume on startup) ·
Semantic: vendors, bank vault, POs — written only by onboarding/admin/review desk ·
Episodic: invoices + decisions, with a **trust level** (`unverified` holds are excluded from baselines/cold-start counts) ·
Threat: confirmed-bad accounts/domains/phones · Similar cases: Jaccard over finding codes (no raw text).

### Security
HMAC-signed ingest with replay window and idempotency (key reuse with different content → 409) · quarantined raw text (never stored in
normalized record, spans, audit, or LLM prompts) · evidence strings sanitised · masked logs/audit/spans · HMAC-keyed, hash-chained,
append-only (triggers) audit log with `/security/audit/verify` · scrypt passwords, signed expiring tokens, rate limiting ·
Docker: non-root, read-only rootfs, `cap_drop: ALL`, `no-new-privileges`, secrets as files, internal-only backend network.

### Observability
OpenTelemetry spans per node/agent/tool → local `spans` table (shown in the console) and optionally OTLP → collector → Langfuse
(`--profile observability`; set `OTEL_EXPORTER_OTLP_ENDPOINT`, `LANGFUSE_HOST`, `LANGFUSE_AUTH`; Langfuse itself is not bundled).
JSON logs with masking filter. `/security/metrics`: decisions, flag frequency, hold age, brief source (LLM vs fallback), span latencies.

## Known limits (be aware before production)
- **Payment is a stub outbox**; there is no ERP/bank integration.
- **Not implemented from the original suggestion**: pgvector retrieval (similar-case search uses SQLite + Jaccard instead), the optional Haiku
  text classifier, Sonnet extraction cross-check (extraction is out of scope), Postgres backend.
- SPF/DKIM/DMARC results and the WhatsApp sender number must be supplied by the extractor; if absent the invoice is held.
- The input schema is my proposal — expect a small adapter for your real extractor output.
- Checkpoints contain the sender phone (working memory); an invoice resumed *without* a checkpoint loses it and fails closed.
- The amount baseline can be shifted slowly by an attacker whose invoices keep passing; the MAD floor and the 25k rule bound this, human review of trends is still advised.
- Docker images were written and the compose file validated, but they were **not built or run** in the authoring environment (no Docker daemon available); the Python code, tests, API and console were run directly.
