# BE-01B mapping confirmation and retrieval

Status: proposed; review with BE1, BE2 and BE4 before integration.

The Sprint 1 API contract requires a `source_version` on schema preview and
mapping confirmation, and admin-confirmed mappings. The domain migration stores
`mapping_version` on `imports`, but has no import source version. An import also
has a tenant ID but no branch scope; individual `source_records` may have a
branch, or an unresolved NULL branch. Before the import service exists there is
no authoritative scoped schema or stable source version to validate.

Migration 0002 adds an append-only schema history for each import. During intake,
the backend calls `record_import_schema` inside its write transaction with the
observed hash, selected table, ordered headers and complete verified branch set.
If any branch is unresolved, intake supplies an empty set and access is denied.
These arguments come from trusted intake, never the confirmation request.
A changed schema descriptor creates a new source version and invalidates the
previous mapping. An identical descriptor reuses its existing version.

`confirm_mapping` accepts the server-authenticated principal and frozen request.
It checks admin role, tenant, full branch coverage, hash, current source version
and column selection. It writes the revision, supersedes earlier versions and
updates the import and global data version in one SQLite transaction. A retry
of the current confirmed selection returns the same version.
`read_mapping` returns that selection and its confirmation metadata to a
principal covering the whole import. It exposes no sample rows.

The demo seed stores version 1 from the confirmed fixture configuration. Running
the seed on an older demo DB restores missing history for matching demo files.
Other legacy imports need trusted intake and explicit confirmation.

Review points for BE1/BE2/BE4 include the intake scope contract and one selected
table per import. The import service provides trusted metadata in branch 4 and
the imports router supplies live session principals in branch 5.
