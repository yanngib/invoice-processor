-- InvoiceGuard schema (SQLite). The API process is the single writer.

-- ---------------- semantic memory (written ONLY by onboarding / review desk) ----------------
CREATE TABLE IF NOT EXISTS vendors (
  vendor_id TEXT PRIMARY KEY,
  profile_json TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  updated_by TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bank_vault (
  vendor_id TEXT NOT NULL,
  account_hmac TEXT NOT NULL,
  last4 TEXT NOT NULL,
  holder_name TEXT NOT NULL,
  country TEXT,
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL,
  created_by TEXT NOT NULL,
  verified_via TEXT NOT NULL,            -- 'onboarding' | invoice_id of dual-approved bank change
  PRIMARY KEY (vendor_id, account_hmac)
);
CREATE INDEX IF NOT EXISTS idx_vault_hmac ON bank_vault(account_hmac);

-- purchase orders (fed by ERP/onboarding; read-only for agents)
CREATE TABLE IF NOT EXISTS purchase_orders (
  po_number TEXT PRIMARY KEY,
  vendor_id TEXT NOT NULL,
  currency TEXT NOT NULL,
  amount_total REAL NOT NULL,
  amount_billed REAL NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'open'    -- open | closed
);

-- ---------------- threat memory (written only by review desk on confirmed fraud) ----------------
CREATE TABLE IF NOT EXISTS threat_entries (
  kind TEXT NOT NULL,                    -- 'account' | 'domain' | 'phone'
  value_key TEXT NOT NULL,               -- account hmac / lowercase domain / phone hmac
  display TEXT NOT NULL,                 -- masked representation
  invoice_id TEXT,
  added_by TEXT NOT NULL,
  added_at TEXT NOT NULL,
  reason TEXT,
  PRIMARY KEY (kind, value_key)
);

-- ---------------- episodic memory ----------------
CREATE TABLE IF NOT EXISTS invoices (
  invoice_id TEXT PRIMARY KEY,           -- internal id
  submission_id TEXT NOT NULL,
  idempotency_key TEXT NOT NULL UNIQUE,
  payload_hash TEXT NOT NULL,
  vendor_id TEXT,                        -- RESOLVED vendor (may differ from claim)
  claimed_vendor_id TEXT,
  channel TEXT NOT NULL,
  number TEXT NOT NULL,
  invoice_date TEXT NOT NULL,
  period_start TEXT,
  period_end TEXT,
  currency TEXT NOT NULL,
  amount REAL NOT NULL,
  po_number TEXT,
  received_at TEXT NOT NULL,
  account_hmac TEXT,
  account_last4 TEXT,
  sender_domain TEXT,
  sender_phone_hmac TEXT,
  text_signals_json TEXT,
  normalized_json TEXT NOT NULL,         -- masked-safe normalized record (no raw_text)
  -- trust: unverified (held/blocked, no human outcome) | policy_cleared (auto-approved)
  --        human_verified (reviewed legit) | rejected | fraud
  trust TEXT NOT NULL DEFAULT 'unverified',
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_inv_vendor ON invoices(vendor_id, received_at);
CREATE INDEX IF NOT EXISTS idx_inv_vendor_number ON invoices(vendor_id, number);

CREATE TABLE IF NOT EXISTS decisions (
  invoice_id TEXT PRIMARY KEY,
  outcome TEXT NOT NULL,
  rule TEXT NOT NULL,
  soft_score REAL NOT NULL,
  policy_version TEXT NOT NULL,
  policy_hash TEXT NOT NULL,
  decision_json TEXT NOT NULL,
  brief_json TEXT,
  decided_at TEXT NOT NULL
);

-- ---------------- review desk ----------------
CREATE TABLE IF NOT EXISTS reviews (
  invoice_id TEXT PRIMARY KEY,
  state TEXT NOT NULL,                   -- OPEN | CALLBACK_VERIFIED | APPROVED | REJECTED | FRAUD_CONFIRMED
  required_approvals INTEGER NOT NULL,
  bank_changed INTEGER NOT NULL DEFAULT 0,
  opened_at TEXT NOT NULL,
  closed_at TEXT
);

CREATE TABLE IF NOT EXISTS callbacks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  invoice_id TEXT NOT NULL,
  user TEXT NOT NULL,
  dialed_e164 TEXT NOT NULL,
  outcome TEXT NOT NULL,                 -- verified | failed | no_answer
  notes TEXT,
  at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approvals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  invoice_id TEXT NOT NULL,
  approver TEXT NOT NULL,
  note TEXT,
  at TEXT NOT NULL,
  UNIQUE (invoice_id, approver)
);

-- ---------------- payment outbox (stub payment rail) ----------------
CREATE TABLE IF NOT EXISTS payment_outbox (
  idempotency_key TEXT PRIMARY KEY,
  invoice_id TEXT NOT NULL UNIQUE,
  vendor_id TEXT NOT NULL,
  amount REAL NOT NULL,
  currency TEXT NOT NULL,
  account_hmac TEXT NOT NULL,
  authorised_by TEXT NOT NULL,           -- 'policy-gate' | 'review:<approvers>'
  created_at TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'PENDING'
);

-- Backend enforcement (not just the UI): nothing enters the outbox without an authorising record.
CREATE TRIGGER IF NOT EXISTS outbox_guard BEFORE INSERT ON payment_outbox
WHEN NOT EXISTS (SELECT 1 FROM decisions d WHERE d.invoice_id = NEW.invoice_id AND d.outcome = 'AUTO_APPROVE')
 AND NOT EXISTS (SELECT 1 FROM reviews r WHERE r.invoice_id = NEW.invoice_id AND r.state = 'APPROVED')
BEGIN
  SELECT RAISE(ABORT, 'outbox: no authorising decision');
END;

-- ---------------- audit (hash chained) ----------------
CREATE TABLE IF NOT EXISTS audit_log (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  invoice_id TEXT,
  payload_json TEXT NOT NULL,
  policy_hash TEXT,
  prev_hash TEXT NOT NULL,
  hash TEXT NOT NULL
);

CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;

-- ---------------- observability ----------------
CREATE TABLE IF NOT EXISTS spans (
  span_id TEXT PRIMARY KEY,
  trace_id TEXT NOT NULL,
  parent_id TEXT,
  name TEXT NOT NULL,
  start_ns INTEGER NOT NULL,
  end_ns INTEGER NOT NULL,
  status TEXT,
  invoice_id TEXT,
  attrs_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_spans_inv ON spans(invoice_id);

-- ---------------- auth ----------------
CREATE TABLE IF NOT EXISTS users (
  username TEXT PRIMARY KEY,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL                     -- viewer | reviewer | approver | admin
);
