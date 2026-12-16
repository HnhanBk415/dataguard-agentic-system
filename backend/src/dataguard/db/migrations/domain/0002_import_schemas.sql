-- Trusted intake metadata for the selected source table. Each revision is append-only.
CREATE TABLE import_schemas (
    import_id TEXT NOT NULL REFERENCES imports(import_id) ON DELETE RESTRICT,
    source_version INTEGER NOT NULL CHECK (source_version >= 1),
    file_sha256 TEXT NOT NULL,
    table_name TEXT,
    columns_json TEXT NOT NULL,
    branch_ids_json TEXT NOT NULL,
    PRIMARY KEY (import_id, source_version)
);
CREATE TRIGGER import_schemas_no_update BEFORE UPDATE ON import_schemas
BEGIN SELECT RAISE(ABORT, 'immutable import schema'); END;
CREATE TRIGGER import_schemas_no_delete BEFORE DELETE ON import_schemas
BEGIN SELECT RAISE(ABORT, 'immutable import schema'); END;
