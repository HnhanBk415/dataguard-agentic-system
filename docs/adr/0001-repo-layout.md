# ADR 0001 — Repository layout (BE-01A)

Status: Proposed — needs sign-off from BE1, BE2, BE3 and BE4 before parallel work starts.

## Context

FOUNDATION_CHECKPOINT §1 suggests `backend/src/dataguard/{...}`, `frontend/`, `docs`, `data/scenarios`. The spec (ADVANCED_MVP §16.2) nests the engines under `harness/`. The previous repo was a two-person, single-package layout with a benchmark folder (`eval/`) and a Streamlit UI (`ui/`), both now out of scope (FR-20 excluded, FE is React).

## Decision

- Monorepo: `backend/` (Python package `dataguard`, src layout kept), `frontend/` (React, BE1), `datasets/` (synthetic fixtures, committed), `var/` (runtime DB/uploads, gitignored), `docs/`.
- Flat top-level packages, each with a single owner, instead of nesting engines under `harness/`. `harness/` only orchestrates.
- New `tools/` package (BE3) holds the typed handler registry so `simulation/` and `execution/` share one kernel without importing each other's internals.
- `verification/` separate from `simulation/` (actual-state verifier independent of solver prediction).
- Two migration folders: `db/migrations/domain` (BE1), `db/migrations/workflow` (BE2).
- One router module per owner in `api/routers/`, matching IMPLEMENTATION_PLAN §4.
- `AGENTS.md` at repo root so AI assistants pick it up.

| Package | Owner |
|---|---|
| core (draft/freeze), db/migrations/domain, data_engine, reconciliation, evidence, reporting, frontend | BE1 |
| identity, policy, execution, audit, db/migrations/workflow | BE2 |
| tools, simulation, verification | BE3 |
| planner, mcp, repair, harness, api integration | BE4 |

## Mapping from previous layout

| Before | After |
|---|---|
| `src/dataguard/*` | `backend/src/dataguard/*` |
| `ingestion/` | `data_engine/` |
| `reconciliation/evidence_registry.py` | `evidence/registry.py` |
| `audit/report.py` | `reporting/report.py` |
| `policy/provenance.py` | `policy/capability.py` (checks BE1's graph in `evidence/`) |
| `simulation/handlers/` | `tools/handlers/` |
| `simulation/verifier.py` | `verification/verifier.py` |
| `mcp/tools/__init__.py` | `mcp/read_tools.py` |
| `harness.py` | `harness/__init__.py` |
| `configs/`, `tests/`, `pyproject.toml` | `backend/configs/`, `backend/tests/`, `backend/pyproject.toml` |
| `data/scenarios/` | `datasets/scenarios/` |
| `eval/`, `ui/`, `[ui]` streamlit extra | removed |

## Consequences

- Install and test from `backend/`: `pip install -e ".[dev]"`, `python -m pytest`.
- Completed in BE-01A: FastAPI/uvicorn/langgraph dependencies in `backend/pyproject.toml`, typed shared contracts in `core/`, domain migration `0001_initial_domain.sql` + demo seed CLI + 3 schema variant fixtures in `datasets/`, `/api/v1` FastAPI bootstrap + `GET /api/v1/health` + typed `501` placeholders, `docs/openapi.json`, React/TypeScript/Vite foundation shell in `frontend/`, `.github/workflows/ci.yml`, and `docs/foundation-status.md`.
- Still scheduled after BE-01A sign-off: `docker-compose.yml` (S4 BE-16), workflow migrations (BE2 BE-02/06), core engine implementations (BE-01B, BE-02, BE-03, BE-04), full FE screens (BE-01C).
- `.github/CODEOWNERS` has placeholders; fill in GitHub usernames and uncomment during sign-off.
