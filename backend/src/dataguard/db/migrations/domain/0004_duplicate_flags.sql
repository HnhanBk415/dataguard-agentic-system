-- Domain schema migration 0004: duplicate payment flags table (non-destructive)
-- Allows mark_duplicate to flag suspected duplicates without mutating protected `payments` rows.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS payment_duplicate_flags (
    flag_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    payment_id TEXT NOT NULL REFERENCES payments(payment_id) ON DELETE RESTRICT,
    duplicate_of_payment_id TEXT NOT NULL REFERENCES payments(payment_id) ON DELETE RESTRICT,
    evidence_id TEXT NOT NULL REFERENCES evidence(evidence_id) ON DELETE RESTRICT,
    status TEXT NOT NULL DEFAULT 'SuspectedDuplicate'
        CHECK (status IN ('SuspectedDuplicate', 'ConfirmedDuplicate', 'Cleared')),
    idempotency_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    CHECK (payment_id <> duplicate_of_payment_id)
);

CREATE INDEX IF NOT EXISTS idx_dup_flags_payment
    ON payment_duplicate_flags(tenant_id, payment_id);
