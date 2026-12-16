-- Workflow schema migration 0001 (BE2 — Sprint 1 BE-02)
-- Stored in the same SQLite database as domain tables so approval, authority checks,
-- domain mutations, receipt persistence, and hash-chain audit share one BEGIN IMMEDIATE boundary.
-- approval_decisions, commit_receipts, and audit_events are strictly immutable via triggers.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS workflow_runs (
    run_id TEXT PRIMARY KEY,
    parent_run_id TEXT REFERENCES workflow_runs(run_id) ON DELETE RESTRICT,
    tenant_id TEXT NOT NULL,
    branch_ids_json TEXT NOT NULL,
    requester_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN (
            'PREPARING',
            'AWAITING_APPROVAL',
            'APPROVED',
            'NEEDS_REVIEW',
            'SAFE_STOP',
            'NOTHING_TO_DO',
            'REJECTED',
            'DRIFTED',
            'ROLLED_BACK',
            'COMMITTED',
            'PARTIAL_COMPLETED',
            'FAILED'
        )
    ),
    revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0),
    plan_json TEXT,
    scope_json TEXT,
    policy_json TEXT,
    simulation_json TEXT,
    outcome_json TEXT NOT NULL,
    package_hash TEXT,
    idempotency_key TEXT,
    input_hash TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (tenant_id, requester_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_workflow_runs_tenant_status
    ON workflow_runs(tenant_id, status);
CREATE INDEX IF NOT EXISTS idx_workflow_runs_parent
    ON workflow_runs(parent_run_id);

CREATE TABLE IF NOT EXISTS approval_packages (
    package_id TEXT PRIMARY KEY,
    package_hash TEXT NOT NULL UNIQUE,
    run_id TEXT NOT NULL REFERENCES workflow_runs(run_id) ON DELETE RESTRICT,
    plan_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision >= 0),
    plan_hash TEXT NOT NULL,
    diff_hash TEXT NOT NULL,
    read_deps_hash TEXT NOT NULL,
    goal_refs_json TEXT NOT NULL,
    requester_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    branch_ids_json TEXT NOT NULL,
    versions_json TEXT NOT NULL,
    db_identity TEXT NOT NULL,
    simulated_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    invalidated INTEGER NOT NULL DEFAULT 0 CHECK (invalidated IN (0, 1)),
    invalidation_reason TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_approval_packages_run_rev
    ON approval_packages(run_id, revision);

CREATE TABLE IF NOT EXISTS approval_decisions (
    decision_id TEXT PRIMARY KEY,
    package_hash TEXT NOT NULL UNIQUE
        REFERENCES approval_packages(package_hash) ON DELETE RESTRICT,
    run_id TEXT NOT NULL REFERENCES workflow_runs(run_id) ON DELETE RESTRICT,
    approver_id TEXT NOT NULL,
    approved INTEGER NOT NULL CHECK (approved IN (0, 1)),
    reason TEXT NOT NULL DEFAULT '',
    approver_permission_version INTEGER NOT NULL CHECK (approver_permission_version >= 1),
    decided_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_approval_decisions_run
    ON approval_decisions(run_id);

CREATE TRIGGER IF NOT EXISTS trg_approval_decisions_no_update
BEFORE UPDATE ON approval_decisions
BEGIN
    SELECT RAISE(ABORT, 'approval_decisions are strictly immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_approval_decisions_no_delete
BEFORE DELETE ON approval_decisions
BEGIN
    SELECT RAISE(ABORT, 'approval_decisions are strictly immutable');
END;

CREATE TABLE IF NOT EXISTS commit_receipts (
    receipt_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES workflow_runs(run_id) ON DELETE RESTRICT,
    package_hash TEXT NOT NULL UNIQUE
        REFERENCES approval_packages(package_hash) ON DELETE RESTRICT,
    tenant_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    committed_by TEXT NOT NULL,
    committed_at TEXT NOT NULL,
    data_version_before INTEGER NOT NULL CHECK (data_version_before >= 0),
    data_version_after INTEGER NOT NULL CHECK (data_version_after >= 0),
    committed_diff_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('COMMITTED', 'PARTIAL_COMPLETED')),
    audit_head_hash TEXT NOT NULL,
    UNIQUE (tenant_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_commit_receipts_run
    ON commit_receipts(run_id);

CREATE TRIGGER IF NOT EXISTS trg_commit_receipts_no_update
BEFORE UPDATE ON commit_receipts
BEGIN
    SELECT RAISE(ABORT, 'commit_receipts are strictly immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_commit_receipts_no_delete
BEFORE DELETE ON commit_receipts
BEGIN
    SELECT RAISE(ABORT, 'commit_receipts are strictly immutable');
END;

CREATE TABLE IF NOT EXISTS audit_events (
    event_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES workflow_runs(run_id) ON DELETE RESTRICT,
    tenant_id TEXT NOT NULL,
    branch_ids_json TEXT NOT NULL,
    seq INTEGER NOT NULL CHECK (seq >= 1),
    stage TEXT NOT NULL,
    event_type TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    prev_hash TEXT,
    event_hash TEXT NOT NULL,
    UNIQUE (run_id, seq)
);

CREATE INDEX IF NOT EXISTS idx_audit_events_run_seq
    ON audit_events(run_id, seq);

CREATE TRIGGER IF NOT EXISTS trg_audit_events_no_update
BEFORE UPDATE ON audit_events
BEGIN
    SELECT RAISE(ABORT, 'audit_events are strictly append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_audit_events_no_delete
BEFORE DELETE ON audit_events
BEGIN
    SELECT RAISE(ABORT, 'audit_events are strictly append-only');
END;

CREATE TABLE IF NOT EXISTS revoked_tokens (
    jti TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    revoked_at TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_revoked_tokens_user
    ON revoked_tokens(user_id);
