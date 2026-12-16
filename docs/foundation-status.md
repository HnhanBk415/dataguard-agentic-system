# BE-01A — Foundation Checkpoint Status & Sign-off

Prepared for 4-owner contract review and freeze before parallel Sprint 1 implementation (`BE-01B/C`, `BE-02`, `BE-03`, `BE-04`).
No core engine logic (Policy/SMT, Stateful Simulation, EPCR/Planner) is implemented or faked in this checkpoint.

> **Status update (2026-12-16, re-verified on `main` @ `f71da38`):** the BE-01A foundation was merged to `main` via PR #7 (merge commit `276d592`). Owners have since branched from it and merged BE-04 (PR #10, #11, #13) and BE-02 (PR #14, #15) work on top. Sections 3–6 below are updated to the current state; sections 1–2 record the original BE-01A delivery.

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
| Domain storage & seed | `db/connection.py`, `db/migrations/__init__.py`, `db/migrations/domain/0001_initial_domain.sql`, `db/seed.py`, `cli.py` | FK ON, WAL mode, SQLite Backup API readonly snapshot helper, `source_records` immutability triggers (`UPDATE`/`DELETE` aborted), local-only `migrate`/`seed`/`reset --yes` CLI restricted to `var/`. Workflow migration folder `db/migrations/workflow/` left clean for BE2 (BE2 has since added `workflow/0001_initial_workflow.sql` in PR #14). |
| 3 Schema variant fixtures | `datasets/coffee_001/`, `datasets/minimart_001/`, `datasets/schema_variant_003/` | Synthetic CSVs + confirmed `mapping.yaml` + human-only `rulebook.md` for same domain with 3 distinct column naming schemes; demo baseline seeds A/B/C, A101–A104 (800k), B201 (150k), C301 (180k), P100 (600k, 2 raw rows deduplicated), P101 (200k), 0 initial allocations. |
| FastAPI & OpenAPI | `api/app.py`, `api/errors.py`, `api/deps.py`, `api/schemas.py`, `api/routers/*.py`, `docs/openapi.json` | 19 endpoints on `/api/v1`; `GET /api/v1/health` is real (no secrets); 18 unimplemented routes return canonical `501 NOT_IMPLEMENTED` (never fake 200); canonical `{code, message, request_id}` error envelope; CORS restricted to configured FE origins; no public reset/debug route. |
| Frontend shell & typed client | `frontend/package.json`, `src/api/types.ts`, `src/api/client.ts`, `src/mocks/syntheticExamples.ts`, `src/App.tsx` | React + TypeScript + Vite shell connecting to live `GET /api/v1/health`; typed client matching `docs/openapi.json` 1:1 with `Idempotency-Key` support; dev-only synthetic examples clearly labeled and unused in runtime paths. |
| CI | `.github/workflows/ci.yml` | Runs `ruff check .`, `pytest -v`, and frontend `npm ci`, `npm run typecheck`, `npm run build`. |

---

## 3. API Endpoint Readiness Matrix (`/api/v1`)

Status as of `main` @ `f71da38` (verified against a running server, see §4).

| Method & Path | Owner | Planned Sprint | Current Status |
| --- | --- | --- | --- |
| `GET /api/v1/health` | BE1 / BE4 | S1 BE-01A | **ready** (HTTP 200) |
| `POST /api/v1/session` | BE2 | S1 BE-02 | **ready** (implemented in PR #14; invalid credentials → HTTP 401) |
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

### 4.1. Re-verification on `main` @ `f71da38` (2026-12-16)

Executed locally on Windows 11, Python 3.12.10 (fresh venv `backend/.venv`, `pip install -e ".[dev]"`), Node v24.19.0 / npm 11.17.0. CI itself pins Python 3.11 and Node 20.

| Command | Working Dir | Exit Code | Result |
| --- | --- | --- | --- |
| `python -m pip install -e ".[dev]"` | `backend/` | `0` | Installed incl. fastapi 0.168.1, pydantic 2.14.4, z3-solver 5.5.0.0, langgraph 1.3.3, mcp 2.3.0, google-genai 3.10.0, pytest 9.2.0, ruff 0.17.7 |
| `python -m ruff check .` | `backend/` | `0` | `All checks passed!` |
| `python -m pytest -q -rs` | `backend/` | `0` | `95 passed, 1 skipped`; skipped = opt-in live Gemini smoke (`tests/live/test_gemini_live_smoke.py`, needs `DATAGUARD_RUN_LIVE_SMOKE=1` + `GEMINI_API_KEY`) |
| `python -m dataguard.cli reset --yes` | `backend/` | `0` | Applied `domain/0001_initial_domain.sql` + `workflow/0001_initial_workflow.sql`; seeded `var/dataguard.sqlite`; raw hashes reported for `pos_orders.csv`, `bank_statement.csv`, `settlement.csv` |
| `python -m dataguard.cli export-openapi` | `backend/` | `0` | Exported 19 paths; `docs/openapi.json` unchanged in git (snapshot in sync with runtime) |
| `uvicorn dataguard.api.app:app --port 8765` + `curl` | `backend/` | — | `GET /health` → 200 `status: ready`, `db_reachable: true`; `POST /session` bad credentials → 401 `UNAUTHORIZED`; `GET /imports/{id}` → 501 `NOT_IMPLEMENTED` with owner/sprint; `POST /runs` with `{}` → 422 |
| `npm ci` | `frontend/` | `0` | Dependencies installed from lockfile |
| `npm run typecheck` | `frontend/` | `0` | `tsc --noEmit` passed |
| `npm run build` | `frontend/` | `0` | Vite bundle built (`dist/index.html`, `assets/index-*.js` 229.86 kB / gzip 71.77 kB) |

FE `SessionLoginRequest` / `SessionLoginResponse` / `SessionUserInfo` in `frontend/src/api/types.ts` match the `docs/openapi.json` component schemas field-for-field.

### 4.2. Original BE-01A results (recorded at PR #7)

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

## 5. Known Limitations & Open Items

1. **Runtime dependencies:** resolved — all `pyproject.toml` dependencies install cleanly with `pip install -e ".[dev]"` (see §4.1). Use a venv (`backend/.venv` is gitignored).
2. **LLM provider:** resolved by BE4 (PR #10) — `settings.yaml` and `.env.example` now use `gemini` (`gemini-3.5-flash-lite`, key via `GEMINI_API_KEY`). The live smoke test is opt-in and has not been run as part of this checkpoint.
3. **CODEOWNERS:** still open — `.github/CODEOWNERS` has `<be1>`..`<be4>` placeholders and is commented out; fill in actual GitHub usernames and uncomment.
4. **Docker Compose:** deferred to S4 (`BE-16`) per plan; local uvicorn + Vite commands are verified (§4.1).
5. **Frontend lint:** `frontend/package.json` has no `lint` script; CI runs typecheck + build only. To be added with BE-01C.
6. **Seed path:** `db/seed.py` inserts demo `evidence` / `settlement_records` directly; BE-01B will route seeding through the real ingestion/reconciliation pipeline so evidence is derived from data, not demo IDs.
7. **Unmerged BE2 stack:** `feat/be-02c-capability-budgets-events` and `feat/be-02-s2a-approval-package-decision` are stacked on the pre-squash commit `042cc99`; a direct merge into `main` conflicts in 3 policy files. Rebasing with `git rebase --onto origin/main 042cc99` applies cleanly (BE2 to action).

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
- [x] Merge foundation PR to `main` — PR #7, merge commit `276d592` (2026-12-16). BE2 and BE4 have branched from and merged on top of this checkpoint.

Each owner ticks their own sign-off box (or records it in the PR review); sign-offs are not marked on anyone's behalf. BE2 and BE4 have already built and merged against these contracts, but that is not recorded here as a formal sign-off.
