-- Domain schema migration 0005: remember which row holds the column names of a source table.
-- Files imported before this always used row 1.
ALTER TABLE import_schemas ADD COLUMN header_row INTEGER NOT NULL DEFAULT 1 CHECK (header_row >= 1);
