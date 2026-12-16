# BE-01B — Data Intelligence: branch plan (BE1)

Working plan for BE1's Sprint 1 data task. Source of requirements: `docs/sprints/sprint-1.md` (BE-01B), `docs/IMPLEMENTATION_PLAN.md` §3, §7–8, `docs/ADVANCED_MVP.md` §6. Last updated 2026-12-16.

## Ground rules

- About **400 changed lines per branch** (source + tests). Generated files (`docs/openapi.json`) and data fixtures are not counted; say so in the PR.
- Each branch: PR straight into `main` (CI only runs on PRs to `main`). Reviewer must be someone other than the author.
- Dependent branches may be stacked; after the parent merges, `git rebase --onto origin/main <parent-branch>`.
- BE1 commits and pushes manually. Commit style: `feat(be-01): ...`, `docs(be-01): ...`, `test(be-01): ...`.
- Do not edit other owners' modules (policy, execution, audit, tools, simulation, verification, planner, mcp, repair, harness) or shared `core/` contracts without review.
- Local env: `cd backend && python -m venv .venv && .venv/Scripts/python -m pip install -e ".[dev]"`, then `.venv/Scripts/python -m ruff check .` and `.venv/Scripts/python -m pytest -q`.

## Branches

| # | Branch | Scope | Est. lines | Depends on | Status |
|---|---|---|---|---|---|
| 1 | `feat/be-01b-1-loaders` | `data_engine/loaders.py`: CSV/XLSX/SQLite bytes → text rows with positions + raw sha256, limits, typed errors | ~500 | main | **Complete** — `a132336` pushed to `origin/feat/be-01b-1-loaders` (PR to `main` / review per team process) |
| 1b | `feat/be-01b-1b-loader-hardening` | Follow-ups from branch 1: XLSX zip-bomb guard, `warnings` on `LoadedSource` (feeds `ImportUploadResponse.warnings`), SQLite `WITHOUT ROWID` fix | ~120 | 1 | todo — needed before branch 5 exposes uploads |
| 2 | `feat/be-01b-2-normalize` | `normalize.py` + `fingerprint.py`: integer VND, +07:00 → UTC, ID/branch normalization (unknown branch not auto-assigned), duplicate import fingerprint, provider-identity dedupe (P100 has 2 raw rows) | ~320 | 1 | todo |
| 3 | `feat/be-01b-3-mapping` | `mapping.py`: schema preview, mapping proposal by synonyms (LLM optional, untrusted), admin-confirmed `mapping_versions`; works for all 3 variants | ~350 | 1 | todo |
| 4 | `feat/be-01b-4-import-service` | Persist `imports`, `source_records` (immutable; `RawRow` → `core.evidence.SourceLocator`), `payment_source_links` | ~310 | 2, 3 | todo |
| 5 | `feat/be-01b-5-imports-api` | Replace 501s: `POST /imports`, `GET /imports/{id}`, `GET /imports/{id}/schema`, `PUT /imports/{id}/mapping`; update `docs/openapi.json` + `frontend/src/api/types.ts` | ~280 | 4 | todo |
| 6 | `feat/be-01b-6-matcher` | `reconciliation/matcher.py`: exact order code match, settlement 1–n (P100 → A101/A102/A103) | ~330 | 2 | todo |
| 7 | `feat/be-01b-7-cases` | `discrepancy.py`, `cases.py`: partial, duplicate, reversal, ambiguous (ambiguous → review only); add missing fixtures (XLSX, SQLite, reversal, partial, ambiguous) | ~380 | 6 | todo |
| 8 | `feat/be-01b-8-evidence` | `evidence/registry.py`, `eligibility.py`: `Evidence`, `EligibleLink` with `remaining_bound_vnd` | ~350 | 7 | todo |
| 9 | `feat/be-01b-9-provenance-seed` | `evidence/graph.py`: provenance edges Source → SourceRecord → Entity → Evidence, matching what BE2's `policy/capability.py` reads; make `db/seed.py` go through the pipeline instead of inserting evidence directly | ~300 | 8 | todo |
| 10 | `feat/be-01b-10-read-adapter` | Implement `ReadBackend` (`mcp/read_tools.py`) + `DomainReadService` (`core/interfaces.py`), 8 scoped methods; integration test replacing `FakeReadBackend` in the harness. Split in two if > 450 lines | ~420 | main (seed data); better after 8 | todo — **unblocks BE4**, start early |
| 11 | `feat/be-01b-11-rulebook` | Rulebook Markdown → admin-confirmed typed rule config (coordinate with BE2) | ~200 | main | todo — independent |

Parallel lanes: ingestion 1 (done) → 1b → 2 → 3/4 → 5; reconciliation 6 → 7 → 8 → 9; branches 10 and 11 can start any time.

## Branch 1 status (`feat/be-01b-1-loaders`) — complete

Committed as `a132336` (`feat(be-01): add CSV/XLSX/SQLite source loaders with raw hash and positions`) and pushed to `origin/feat/be-01b-1-loaders`. Shipped as one branch (~500 lines incl. tests); SQLite was not split out.

Files:
- `backend/src/dataguard/data_engine/loaders.py` (+308)
- `backend/tests/unit/data_engine/test_loaders.py` (+190, 21 tests)

Public API: `load_source(data, source_type, *, header_row=1, delimiter=None, limits=LoaderLimits())`, `load_source_file(path, source_type, *, root=...)`, `resolve_within(root, relative)`. Returns `LoadedSource(sha256, size_bytes, encoding, delimiter, tables)` → `LoadedTable(name, columns, rows, skipped_blank_rows)` → `RawRow(row_number, values, record_pk)`. Errors: `SourceLoadError(code: LoadErrorCode, table, row)`; messages never echo cell values.

Behaviour: every cell returned as text (no floats); CSV BOM-aware UTF-8/UTF-16, strict quoting, delimiter detected from header line, equal row width; XLSX all sheets, cached formula values, margins/empty sheets dropped, real sheet row numbers; SQLite read from bytes via `deserialize` (`query_only`, `trusted_schema=OFF`), tables only, `rowid` as `record_pk`, BLOB rejected; magic-byte check vs declared type; byte/row/column limits.

Verified: `ruff check .` exit 0; `pytest -q` → 124 passed, 1 skipped (live Gemini smoke, opt-in).

Follow-ups moved to branch 1b (`feat/be-01b-1b-loader-hardening`):
- **Add**: XLSX zip-bomb guard (sum zip entry `file_size` before opening) and a `warnings` list on `LoadedSource` (formula without cached value, hidden sheets, merged cells, dropped columns) — feeds `ImportUploadResponse.warnings`.
- **Fix**: SQLite `WITHOUT ROWID` tables currently fail as `MALFORMED` (query uses `rowid`).
- Later / optional: auto-detect header row (may live in mapping preview), per-cell length limit.
- Deliberately out of scope: `.xls`, legacy encodings (rejected clearly), trimming/type conversion (normalize.py), CSV formula-injection on export (BE-05 report).

## Open questions for the team

- **A104 evidence**: P101 → A104 has no settlement row; the only link is the bank memo ("Payment for order A104"), which is untrusted text. Decide with BE2/BE4: add a verified settlement row, or leave A104 as a review case. Affects the EPCR repair demo (P100 → P101).
- **Fixtures**: datasets have only CSV and only the P100 duplicate anomaly. XLSX/SQLite sources and reversal/partial/ambiguous cases must be added (branch 7) to meet acceptance.
- **Provenance edges**: read BE2's `policy/capability.py` on `feat/be-02-s3b-provenance-graph-rules-api` before branch 9; it reads `evidence`, `evidence_edges`, `source_records` (`eligibility`, `revoked`, `relation`, `amount_bound_vnd`, `allowed_uses_json`, `branch_scope_json`).
- **Old code to port**: local-only branch `feat/ingestion-reconciliation-planner` (deleted on remote) has `normalize.py`, `schema_mapper.py`, `profiler.py`, `matcher.py`, `discrepancy.py`, `evidence_registry.py` + tests in the old layout. Keep it until ported.

## BE-01B acceptance (sprint-1.md)

- [ ] Seed three schema variants and three branches; import → mapping confirmation works via API.
- [ ] P100 matches A101, A102, A103 exactly; P100's two raw rows become one payment.
- [ ] Ambiguous, reversal and duplicate cases produce cases (ambiguous stays review).
- [ ] Raw source hashes unchanged; malformed sources fail clearly.
- [ ] `ruff`, `pytest`, FE `typecheck` + `build` pass.

## Other BE1 open items

- BE-01A: `docs/foundation-status.md` updated (commit on `be-01-a-foundation`, PR to `main` still to open). CODEOWNERS needs real GitHub usernames; BE1–BE4 sign-off boxes are ticked by each owner.
- BE-01C (FE Sprint 1): routing + 4-screen layout, login via real `POST /session`, import/schema/mapping screens on the real API after branch 5, labelled mocks for the rest, add a `lint` script.
- Architecture overview page (private artifact): https://claude.ai/artifact/UPiUtFxVd1wDiwtBgAPWx1
