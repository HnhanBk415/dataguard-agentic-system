-- Domain schema migration 0001 (BE1 — BE-01A Foundation Checkpoint)
-- All financial amounts are integer VND (never floating-point).
-- Raw source_records are strictly immutable via BEFORE UPDATE / BEFORE DELETE triggers.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS system_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    db_id TEXT NOT NULL,
    data_version INTEGER NOT NULL DEFAULT 1 CHECK (data_version >= 0),
    schema_version TEXT NOT NULL DEFAULT 'domain-0001',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS branches (
    branch_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_branches_tenant ON branches(tenant_id);

CREATE TABLE IF NOT EXISTS imports (
    import_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    source_type TEXT NOT NULL CHECK (source_type IN ('csv', 'xlsx', 'sqlite')),
    filename TEXT NOT NULL,
    file_sha256 TEXT NOT NULL,
    schema_variant TEXT NOT NULL,
    mapping_version INTEGER NOT NULL DEFAULT 1 CHECK (mapping_version >= 1),
    mapping_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (mapping_status IN ('pending', 'confirmed', 'rejected')),
    row_count INTEGER NOT NULL DEFAULT 0 CHECK (row_count >= 0),
    uploaded_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (tenant_id, file_sha256, filename)
);

CREATE INDEX IF NOT EXISTS idx_imports_tenant ON imports(tenant_id);

CREATE TABLE IF NOT EXISTS mapping_versions (
    mapping_id TEXT PRIMARY KEY,
    import_id TEXT NOT NULL REFERENCES imports(import_id) ON DELETE RESTRICT,
    version INTEGER NOT NULL CHECK (version >= 1),
    mapping_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('proposed', 'confirmed', 'superseded')),
    confirmed_by TEXT,
    confirmed_at TEXT,
    UNIQUE (import_id, version)
);

CREATE TABLE IF NOT EXISTS source_records (
    source_record_id TEXT PRIMARY KEY,
    import_id TEXT NOT NULL REFERENCES imports(import_id) ON DELETE RESTRICT,
    tenant_id TEXT NOT NULL,
    branch_id TEXT REFERENCES branches(branch_id) ON DELETE RESTRICT,
    source_hash TEXT NOT NULL,
    sheet_name TEXT,
    row_number INTEGER CHECK (row_number IS NULL OR row_number >= 1),
    record_pk TEXT,
    raw_payload_json TEXT NOT NULL,
    normalized_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_source_records_import ON source_records(import_id);
CREATE INDEX IF NOT EXISTS idx_source_records_tenant_branch ON source_records(tenant_id, branch_id);

CREATE TRIGGER IF NOT EXISTS trg_source_records_no_update
BEFORE UPDATE ON source_records
BEGIN
    SELECT RAISE(ABORT, 'source_records are strictly immutable (UPDATE forbidden)');
END;

CREATE TRIGGER IF NOT EXISTS trg_source_records_no_delete
BEFORE DELETE ON source_records
BEGIN
    SELECT RAISE(ABORT, 'source_records are strictly immutable (DELETE forbidden)');
END;

CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    branch_id TEXT NOT NULL REFERENCES branches(branch_id) ON DELETE RESTRICT,
    order_date TEXT NOT NULL,
    amount_vnd INTEGER NOT NULL CHECK (amount_vnd >= 0),
    currency TEXT NOT NULL DEFAULT 'VND' CHECK (currency = 'VND'),
    payment_status TEXT NOT NULL DEFAULT 'Pending'
        CHECK (payment_status IN ('Pending', 'Partial', 'Paid', 'Review', 'Reversed')),
    row_version INTEGER NOT NULL DEFAULT 1 CHECK (row_version >= 1),
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_orders_scope ON orders(tenant_id, branch_id, order_date);

CREATE TABLE IF NOT EXISTS payments (
    payment_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    provider_id TEXT NOT NULL,
    provider_txn_id TEXT NOT NULL,
    branch_scope TEXT NOT NULL REFERENCES branches(branch_id) ON DELETE RESTRICT,
    amount_vnd INTEGER NOT NULL CHECK (amount_vnd >= 0),
    currency TEXT NOT NULL DEFAULT 'VND' CHECK (currency = 'VND'),
    effective_status TEXT NOT NULL
        CHECK (effective_status IN ('Confirmed', 'Pending', 'Reversed')),
    occurred_at TEXT NOT NULL,
    source_version INTEGER NOT NULL DEFAULT 1 CHECK (source_version >= 1),
    UNIQUE (tenant_id, provider_id, provider_txn_id)
);

CREATE INDEX IF NOT EXISTS idx_payments_scope ON payments(tenant_id, branch_scope, occurred_at);

CREATE TABLE IF NOT EXISTS payment_source_links (
    link_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    payment_id TEXT NOT NULL REFERENCES payments(payment_id) ON DELETE RESTRICT,
    source_record_id TEXT NOT NULL REFERENCES source_records(source_record_id) ON DELETE RESTRICT,
    verified_by_rule TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (payment_id, source_record_id)
);

CREATE INDEX IF NOT EXISTS idx_psl_payment ON payment_source_links(payment_id);

CREATE TABLE IF NOT EXISTS evidence (
    evidence_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    branch_scope_json TEXT NOT NULL,
    relation TEXT NOT NULL CHECK (
        relation IN (
            'EXACT_ORDER_REF',
            'SETTLEMENT_1_TO_N',
            'SOURCE_DUPLICATE',
            'AMOUNT_DATE_HEURISTIC',
            'REVERSAL',
            'MANUAL_CONFIRMATION'
        )
    ),
    claim TEXT NOT NULL,
    source_id TEXT NOT NULL REFERENCES imports(import_id) ON DELETE RESTRICT,
    source_record_id TEXT NOT NULL REFERENCES source_records(source_record_id) ON DELETE RESTRICT,
    source_hash TEXT NOT NULL,
    locator_json TEXT NOT NULL,
    payment_id TEXT REFERENCES payments(payment_id) ON DELETE RESTRICT,
    order_id TEXT REFERENCES orders(order_id) ON DELETE RESTRICT,
    amount_bound_vnd INTEGER CHECK (amount_bound_vnd IS NULL OR amount_bound_vnd >= 0),
    classification TEXT NOT NULL DEFAULT 'financial_data',
    allowed_uses_json TEXT NOT NULL,
    eligibility TEXT NOT NULL CHECK (
        eligibility IN (
            'VERIFIED_FOR_ALLOCATION',
            'CONFIRMED_MANUAL',
            'REVIEW_ONLY',
            'INELIGIBLE',
            'REVOKED'
        )
    ),
    evidence_version INTEGER NOT NULL DEFAULT 1 CHECK (evidence_version >= 1),
    revoked INTEGER NOT NULL DEFAULT 0 CHECK (revoked IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_evidence_pair ON evidence(tenant_id, payment_id, order_id);
CREATE INDEX IF NOT EXISTS idx_evidence_eligibility ON evidence(tenant_id, eligibility, revoked);

CREATE TABLE IF NOT EXISTS evidence_edges (
    edge_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    edge_type TEXT NOT NULL CHECK (
        edge_type IN (
            'EXTRACTED_FROM',
            'REPRESENTS',
            'MATCHED_BY',
            'SUPPORTED_BY',
            'GOVERNED_BY',
            'PROPOSES',
            'RESULTS_IN'
        )
    ),
    from_node_type TEXT NOT NULL,
    from_node_id TEXT NOT NULL,
    to_node_type TEXT NOT NULL,
    to_node_id TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_evidence_edges_from ON evidence_edges(from_node_type, from_node_id);
CREATE INDEX IF NOT EXISTS idx_evidence_edges_to ON evidence_edges(to_node_type, to_node_id);

CREATE TABLE IF NOT EXISTS settlement_records (
    settlement_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    payment_id TEXT NOT NULL REFERENCES payments(payment_id) ON DELETE RESTRICT,
    order_id TEXT NOT NULL REFERENCES orders(order_id) ON DELETE RESTRICT,
    amount_vnd INTEGER NOT NULL CHECK (amount_vnd > 0),
    source_record_id TEXT NOT NULL REFERENCES source_records(source_record_id) ON DELETE RESTRICT,
    evidence_id TEXT NOT NULL REFERENCES evidence(evidence_id) ON DELETE RESTRICT,
    eligibility TEXT NOT NULL CHECK (
        eligibility IN ('VERIFIED_FOR_ALLOCATION', 'REVIEW_ONLY', 'INELIGIBLE', 'REVOKED')
    ),
    created_at TEXT NOT NULL,
    UNIQUE (tenant_id, payment_id, order_id, source_record_id)
);

CREATE INDEX IF NOT EXISTS idx_settlement_pair ON settlement_records(tenant_id, payment_id, order_id);

CREATE TABLE IF NOT EXISTS payment_allocations (
    allocation_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    payment_id TEXT NOT NULL REFERENCES payments(payment_id) ON DELETE RESTRICT,
    order_id TEXT NOT NULL REFERENCES orders(order_id) ON DELETE RESTRICT,
    amount_vnd INTEGER NOT NULL CHECK (amount_vnd > 0),
    evidence_id TEXT NOT NULL REFERENCES evidence(evidence_id) ON DELETE RESTRICT,
    idempotency_key TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'Active'
        CHECK (status IN ('Active', 'Released', 'UnderReview')),
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_alloc_payment ON payment_allocations(payment_id, status);
CREATE INDEX IF NOT EXISTS idx_alloc_order ON payment_allocations(order_id, status);

CREATE TABLE IF NOT EXISTS review_cases (
    case_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    branch_id TEXT NOT NULL REFERENCES branches(branch_id) ON DELETE RESTRICT,
    order_id TEXT REFERENCES orders(order_id) ON DELETE RESTRICT,
    payment_id TEXT REFERENCES payments(payment_id) ON DELETE RESTRICT,
    discrepancy_type TEXT NOT NULL,
    reason_code TEXT NOT NULL,
    evidence_ids_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Open'
        CHECK (status IN ('Open', 'Resolved', 'Deferred')),
    idempotency_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_review_cases_scope ON review_cases(tenant_id, branch_id, status);
