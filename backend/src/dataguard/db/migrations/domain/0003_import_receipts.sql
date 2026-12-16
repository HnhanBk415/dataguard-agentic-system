-- Written in the transaction that materializes this immutable source.
CREATE TABLE import_receipts (
    import_id TEXT PRIMARY KEY REFERENCES imports(import_id) ON DELETE RESTRICT,
    mapping_version INTEGER NOT NULL,
    source_version INTEGER NOT NULL,
    source_records INTEGER NOT NULL CHECK (source_records >= 0),
    payment_links INTEGER NOT NULL CHECK (payment_links >= 0)
);
