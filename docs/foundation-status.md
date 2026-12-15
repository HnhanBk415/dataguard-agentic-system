# BE-01A — Foundation Checkpoint Status & Sign-off

Prepared for 4-owner contract review and freeze before parallel Sprint 1 implementation (`BE-01B/C`, `BE-02`, `BE-03`, `BE-04`).
No core engine logic (Policy/SMT, Stateful Simulation, EPCR/Planner) is implemented or faked in this checkpoint.

---

## 1. Repository Audit Summary

- **Base commit audited:** `589e038` (`main` — PR #2 `feat/project-skeleton`).
- **Cleanup performed:**
  - Removed duplicate outer `AGENTS.md` and `docs/` outside `dataguard-agentic-system/`.
  - Replaced obsolete 2-person split table in `README.md` §5 with Plan v6.0 4-owner matrix.
  - Fixed invalid model name (`claude-opus-5-5` → `claude-sonnet-4-20250514`, env-configurable) in `backend/configs/settings.yaml`.
  - Upgraded `backend/configs/enterprise_policy.yaml` and `business_rules.yaml` to v6.0 tool/rule catalogue; added `demo_accounts.yaml` (demo-only local accounts).
  - Updated `.gitignore` for `*.sqlite`, `*.sqlite-wal`, `*.sqlite-shm`, `frontend/node_modules/`, `frontend/dist/`.
  - Removed redundant `.gitkeep` files in directories populated with real files (`db/migrations/domain/`, `tests/unit/api/`, `tests/unit/data_engine/`).

---

## 2. Delivered Foundation Boundaries

| Area | Files | Notes |
| --- | --- | --- |
| Shared strict contracts (`core/`) | `base.py`, `settings.py`, `violation.py`, `policy_model.py`, `evidence.py`, `plan.py`, `contracts.py`, `simulation.py`, `execution.py`, `interfaces.py` | All models use `extra="forbid"`, integer VND (`StrictInt`), UTC timestamps, deterministic canonical JSON/hash, strict DAG validation, no approvable diff on failed simulation, pre-approval `ApprovalPackage` separated from `ApprovalDecision`. |
| Tool catalogue | `core/contracts.py` (`TOOL_CATALOGUE`) | Frozen metadata for 7 MCP read tools + 4 write proposals (`allocate_payment`, `update_payment_status`, `link_source_record`, `create_review_case`); no SQL/destructive write tools. |
| Cross-engine protocols | `core/interfaces.py` | `DomainReadService` (BE1), `PolicyService` (BE2), `SimulationService` (BE3 — `execute_plan` does not own DB transactions), `RepairService` (BE4), `ExecutionService` (BE2), `HarnessService` (BE4). |
| Domain storage & seed | `db/connection.py`, `db/migrations/__init__.py`, `db/migrations/domain/0001_initial_domain.sql`, `db/seed.py`, `cli.py` | FK ON, WAL mode, SQLite Backup API readonly snapshot helper, `source_records` immutability triggers (`UPDATE`/`DELETE` aborted), local-only `migrate`/`seed`/`reset --yes` CLI restricted to `var/`. Workflow migration folder `db/migrations/workflow/` left clean for BE2. |
| 3 Schema variant fixtures | `datasets/coffee_001/`, `datasets/minimart_001/`, `datasets/schema_variant_003/` | Synthetic CSVs + confirmed `mapping.yaml` + human-only `rulebook.md` for same domain with 3 distinct column naming schemes; demo baseline seeds A/B/C, A101–A104 (800k), B201 (150k), C301 (180k), P100 (600k, 2 raw rows deduplicated), P101 (200k), 0 initial allocations. |
| FastAPI & OpenAPI | `api/app.py`, `api/errors.py`, `api/deps.py`, `api/schemas.py`, `api/routers/*.py`, `docs/openapi.json` | 19 endpoints on `/api/v1`; `GET /api/v1/health` is real (no secrets); 18 unimplemented routes return canonical `501 NOT_IMPLEMENTED` (never fake 200); canonical `{code, message, request_id}` error envelope; CORS restricted to configured FE origins; no public reset/debug route. |
| Frontend shell & typed client | `frontend/package.json`, `src/api/types.ts`, `src/api/client.ts`, `src/mocks/syntheticExamples.ts`, `src/App.tsx` | React + TypeScript + Vite shell connecting to live `GET /api/v1/health`; typed client matching `docs/openapi.json` 1:1 with `Idempotency-Key` support; dev-only synthetic examples clearly labeled and unused in runtime paths. |
| CI | `.github/workflows/ci.yml` | Runs `ruff check .`, `pytest -v`, and frontend `npm ci`, `npm run typecheck`, `npm run build`. |

---

## 3. API Endpoint Readiness Matrix (`/api/v1`)

| Method & Path | Owner | Planned Sprint | BE-01A Status |
| --- | --- | --- | --- |
| `GET /api/v1/health` | BE1 / BE4 | S1 BE-01A | **ready** (HTTP 200) |
| `POST /api/v1/session` | BE2 | S1 BE-02 | `not_implemented` (HTTP 501) |
| `POST /api/v1/imports` | BE1 | S1 BE-01B | `not_implemented` (HTTP 501) |
| `GET /api/v1/imports/{import_id}` | BE1 | S1 BE-01B | `not_implemented` (HTTP 501) |
| `GET /api/v1/imports/{import_id}/schema` | BE1 | S1 BE-01B | `not_implemented` (HTTP 501) |
| `PUT /api/v1/imports/{import_id}/mapping` | BE1 | S1 BE-01B | `not_implemented` (HTTP 501) |
| `POST /api/v1/rules/validate` | BE2 | S3 BE-10 | `not_implemented` (HTTP 501) |
| `POST /api/v1/runs` | BE4 | S2 BE-08 | `not_implemented` (HTTP 501) |
| `GET /api/v1/runs/{run_id}` | BE4 | S2 BE-08 | `not_implemented` (HTTP 501) |
| `POST /api/v1/runs/{run_id}/matches/confirm` | BE1 | S3 BE-09 | `not_implemented` (HTTP 501) |
| `GET /api/v1/runs/{run_id}/cases` | BE1 | S2 BE-05 | `not_implemented` (HTTP 501) |
| `GET /api/v1/runs/{run_id}/evidence/{evidence_id}` | BE1 | S2 BE-05 | `not_implemented` (HTTP 501) |
| `POST /api/v1/runs/{run_id}/decision` | BE2 | S2 BE-06 | `not_implemented` (HTTP 501) |
| `POST /api/v1/runs/{run_id}/commit` | BE2 | S2 BE-06 | `not_implemented` (HTTP 501) |
| `POST /api/v1/runs/{run_id}/retry` | BE4 | S3 BE-12 | `not_implemented` (HTTP 501) |
| `GET /api/v1/runs/{run_id}/trace` | BE4 | S3 BE-12 | `not_implemented` (HTTP 501) |
| `GET /api/v1/runs/{run_id}/plans/{rev}/diff` | BE3 | S2 BE-07 | `not_implemented` (HTTP 501) |
| `GET /api/v1/runs/{run_id}/report` | BE1 | S2 BE-05 | `not_implemented` (HTTP 501) |
| `GET /api/v1/runs/{run_id}/audit` | BE2 | S2 BE-06 | `not_implemented` (HTTP 501) |

---

## 4. Verification Commands & Actual Results

All commands below were executed locally against the current working tree:

| Command | Working Dir | Exit Code | Result |
| --- | --- | --- | --- |
| `PYTHONPATH=src python -m dataguard.cli export-openapi` | `backend/` | `0` | Exported 19 paths to `docs/openapi.json` |
| `PYTHONPATH=src python -m dataguard.cli reset --yes` | `backend/` | `0` | Applied `domain/0001_initial_domain.sql`, seeded `var/dataguard.sqlite` |
| `python -m ruff check .` | `backend/` | `0` | `All checks passed!` |
| `python -m pytest -v` | `backend/` | `0` | `31 passed` (core contracts, DAG, migrations, immutability, seed, snapshot, API 501/422/CORS/OpenAPI sync) |
| `npm install` | `frontend/` | `0` | 69 packages installed, 0 vulnerabilities |
| `npm run typecheck` | `frontend/` | `0` | `tsc --noEmit` passed |
| `npm run build` | `frontend/` | `0` | Vite production bundle built (`dist/`) |

---

## 5. Known Limitations & Team Decisions Needed Before Merge

1. **Optional runtime dependencies not installed yet in local Python env:** `z3-solver`, `openpyxl`, `anthropic`, `mcp`, `langgraph` are declared in `backend/pyproject.toml` and will be installed via `pip install -e ".[dev]"` when each owner begins `BE-01B`/`BE-02`/`BE-03`/`BE-04`.
2. **LLM provider choice:** `settings.yaml` and `.env.example` default to `anthropic` (`claude-sonnet-4-20250514`). Team should confirm which live provider API key will be used in S2 before starting `BE-04`.
3. **CODEOWNERS:** `.github/CODEOWNERS` still has `<be1>`..`<be4>` placeholders; fill in actual GitHub usernames before merge.
4. **Docker Compose:** Deferred to S4 (`BE-16`) per plan; local uvicorn + Vite commands are verified and documented.

---

## 6. Exit Gate Sign-off Checklist (`FOUNDATION_CHECKPOINT.md §5`)

- [x] Repo audit and verified command results recorded in `docs/foundation-status.md`.
- [x] Backend `/api/v1/health`, frontend build, `.env.example`, domain migrations/seed, and baseline CI config verified.
- [x] Shared models validate strict payloads (extra fields, cyclic DAG, invalid integer VND amounts, unknown status, tampered scope, failed simulation diff rejected).
- [x] `docs/openapi.json`, frontend TS types/client, and labeled synthetic dev examples aligned.
- [ ] **BE1 sign-off** (domain schema, fixtures, FE shell/types).
- [ ] **BE2 sign-off** (`Principal`, `TaskScope`, `EffectivePolicy`, `ApprovalPackage`/`Decision`, `workflow/` migration boundary, `session`/`rules`/`decision`/`commit`/`audit` schemas).
- [ ] **BE3 sign-off** (`ToolContract`, `TOOL_CATALOGUE`, `ResourceFootprint`, `SimulationResult`, `RowChange`, `ReadDependency`, `execute_plan` transaction boundary, `diff` schema).
- [ ] **BE4 sign-off** (`Plan`/`Action`/`PlanEdit`, `Violation`, `RepairResult`, `RunOutcome`, `TraceEvent`, OpenAPI integration & freeze gate).
- [ ] Merge foundation PR to `main` (record commit SHA; all 4 owners branch from checkpoint).
