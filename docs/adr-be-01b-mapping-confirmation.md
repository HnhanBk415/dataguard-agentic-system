# BE-01B mapping confirmation: contract review required

Status: proposed; review with BE1, BE2 and BE4 before integration.

The Sprint 1 API contract requires a `source_version` on schema preview and
mapping confirmation, and admin-confirmed mappings. The domain migration stores
`mapping_version` on `imports`, but has no import source version. An import also
has a tenant ID but no branch scope; individual `source_records` may have a
branch, or an unresolved NULL branch. Before the import service exists there is
no authoritative scoped schema or stable source version to validate.

The mapping proposal and validation functions therefore accept an already
scoped schema from a trusted caller and do not persist or confirm mappings.
They do not establish authorization. `mapping_version` is not treated as a
source version, and tenant membership alone is not treated as branch access.

For review: define an authoritative source-version lifecycle and how an admin
gets access to the complete import schema and any preview rows, including records
with unknown branch. The import service should obtain current identity and scope,
validate the confirmed mapping against the authoritative schema, check source
version and update `mapping_versions` and `imports` atomically. If a schema or
public contract change is needed, use a reviewed migration and contract update.
Until then, confirmation must fail closed and the API remains not implemented.
