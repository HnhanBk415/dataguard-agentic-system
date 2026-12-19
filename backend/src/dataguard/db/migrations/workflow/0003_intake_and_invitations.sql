-- Workflow schema migration 0003: UC-03 intake chat sessions & account invitations

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS intake_sessions (
    session_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    session_json TEXT NOT NULL CHECK(json_valid(session_json)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_intake_sessions_tenant
    ON intake_sessions(tenant_id, user_id);

CREATE TABLE IF NOT EXISTS user_invitations (
    code TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    username TEXT NOT NULL,
    roles_json TEXT NOT NULL,
    branch_ids_json TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT,
    created_at TEXT NOT NULL
);
