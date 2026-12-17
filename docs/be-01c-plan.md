# BE-01C — Frontend Sprint 1: branch plan (BE1)

Working plan for BE1's Sprint 1 frontend task. Source of requirements: `docs/sprints/sprint-1.md` (BE-01C), `docs/FRONTEND_GUIDELINES.md` (§1–5, S1 row), `docs/IMPLEMENTATION_PLAN.md` §4 (API contract, run statuses). Companion plan: `docs/be-01b-plan.md`. Last updated 2026-12-16.

BE-01 has three parts only: A (foundation, merged in #7), B (data, see `be-01b-plan.md`), C (this file). There is no BE-01D; later BE1 frontend work is BE-05F (S2), BE-09F (S3), BE-13F (S4).

## Ground rules

- About **400 changed lines per branch** (source + tests). `package-lock.json` and generated types are not counted; say so in the PR.
- PR straight into `main`; reviewer is another member (BE4 for contracts/FE). BE1 commits and pushes manually. Commit style: `feat(be-01): ...`.
- FE never decides policy, simulation, solver, approval or commit outcomes; it renders what the API returns.
- Mocks only in dev/test, clearly labelled **MOCK**, never in the production build or in a recording. No fake timers to simulate "agent thinking". No SSE/WebSocket without an ADR.
- Never let the UI choose role or branch; authority comes from the session. Clear state/cache on logout or user change. Never log tokens. Never render HTML from uploaded files or LLM output.
- HTTP handling: 401 → login, 403 → access denied, 404 → not found / out of scope (no guessing), 409 → refetch (stale/conflict), 422 → field errors. Business violations are run outcomes, not generic errors.
- Commands (from `frontend/`): `npm ci`, `npm run dev`, `npm run typecheck`, `npm run build`; add `npm run lint` in C1.

## Current state (main @ `d1b6730`)

- Stack: React 19 + TypeScript + Vite 6 only. No router, no data-fetching library, no lint, no test runner.
- `src/App.tsx` (156 lines): single page showing live `GET /api/v1/health`.
- `src/api/client.ts`: typed client for health, login, imports, runs, decision/commit, diff, report, audit, with `Idempotency-Key` support.
- `src/api/types.ts`: types mirroring `docs/openapi.json` (session, imports, runs, plan, violations, diff, repair, trace, receipt, SMT result). Session types verified field-for-field against OpenAPI.
- `src/mocks/syntheticExamples.ts`: labelled synthetic run payloads (`SYNTHETIC_DEV_MOCK_NOT_LIVE_BACKEND`), dev/test only.
- `.env.example`: `VITE_API_BASE_URL=http://127.0.0.1:8000`. CORS allows `localhost:5173` / `127.0.0.1:5173`.
- Backend readiness: `POST /session` **ready** (BE2); `/imports/*` return 501 until BE-01B branch 5; all run endpoints 501 until Sprint 2.

Suggested libraries (FRONTEND_GUIDELINES; confirm before adding): React Router, TanStack Query, Tailwind + shadcn/ui, MSW for dev mocks, ESLint. React Flow only from Sprint 2 (DAG). Pin versions; keep `npm ci` working in CI (Node 20).

## Branches

| # | Branch | Scope | Est. lines | Depends on | Status |
|---|---|---|---|---|---|
| C1 | `feat/be-01c-1-layout-lint` | Router; app shell with sidebar for the 4 screens (Data Sources, Agent Workspace, Simulation & Approval, Report & Audit) + right inspector/tabs area; ESLint + `lint` script (add to CI); base styles | ~350 | main | todo — can start now |
| C2 | `feat/be-01c-2-session` | Login screen on real `POST /session`; token storage + expiry; auth context; route guard; logout clears state/cache; 401/403/404/409/422 handling in the client layer | ~350 | C1 (or main) | todo — backend ready |
| C3 | `feat/be-01c-3-mock-shells` | MSW (dev only, excluded from prod build); shells for Agent Workspace, Simulation & Approval, Report & Audit showing run states from master §4 (PREPARING, AWAITING_APPROVAL, APPROVED, COMMITTED, DRIFTED, SAFE_STOP, NEEDS_REVIEW, NOTHING_TO_DO, REJECTED, ROLLED_BACK, PARTIAL_COMPLETED, FAILED) with visible MOCK labels; loading/empty/error states | ~400 | C1 | todo |
| C4 | `feat/be-01c-4-data-sources` | Data Sources screen: upload CSV/XLSX/SQLite (`POST /imports`), import metadata, schema preview + proposed mapping (`GET /imports/{id}/schema`), confirm mapping with `source_version` (`PUT /imports/{id}/mapping`); show warnings, invalid file, version conflict (409), ambiguous mapping, access denied | ~400 | C2; BE-01B branch 5 (`/imports` API) | todo — blocked on backend; can build against MSW first, switch to real API before gate |

Order: C1 → C2 and C3 in parallel → C4 when `/imports` is live.

## Per-screen scope in Sprint 1

| Screen | Sprint 1 | Later |
|---|---|---|
| Data Sources | Real upload, schema preview, mapping confirm (C4) | Approved rules view, rule proposal validation (S3) |
| Agent Workspace | Shell: task input, branch/date scope display, run status (mock) | Live runs, cases/evidence, DAG, trace (BE-05F) |
| Simulation & Approval | Shell: revision selector, diff table, package hash, decision/commit buttons disabled (mock) | Real diff, decision, commit (BE-05F); EPCR/SMT inspectors (BE-09F) |
| Report & Audit | Shell: report totals, audit timeline (mock) | Real report/audit, hash-chain status (BE-05F) |

## BE-01C acceptance (sprint-1.md, FRONTEND_GUIDELINES S1)

- [ ] FE `build`, `lint`, `typecheck` pass (and run in CI).
- [ ] Login calls the real `POST /session`; two demo users (requester / approver) get separate sessions.
- [ ] Upload / schema preview / mapping confirm call the real `/imports` API by the end of Sprint 1.
- [ ] Everything not yet backed by an API is visibly labelled MOCK / in development; no mock in the production bundle.
- [ ] API type generation and CORS agreed with BE4.

## Open questions

- Type generation: keep hand-written `types.ts` checked against `docs/openapi.json`, or generate (e.g. `openapi-typescript`) — agree with BE4.
- UI library choice (Tailwind + shadcn/ui vs plain CSS) — decide in C1; affects line counts.
- Token storage: memory + `sessionStorage` vs memory only (reload = re-login). Never `localStorage` for tokens without a team decision.
- Language: Vietnamese UI labels with English technical terms (per guidelines).
