# DataGuard Frontend

Owner: BE1 (Full-stack). Built with React + TypeScript + Vite per `docs/FRONTEND_GUIDELINES.md`.

## Commands

```bash
cd frontend
npm install
npm run typecheck
npm run build
npm run dev
```

Copy `.env.example` to `.env.local` if pointing to a non-default API URL (`VITE_API_BASE_URL=http://127.0.0.1:8000`). Never place LLM API keys or backend secrets in frontend env vars.

## Browser regression tests

Activate the Python environment with the backend dependencies installed. From `frontend/`, run `npm ci` and `npm run test:e2e` with Google Chrome installed. Playwright starts the local API on port 8000 and the production preview on port 4173. Both ports must be available. The tests use demo sign-in and check the run request before submission.

## Figma screen tests (no backend)

`npm run test:mock` drives the main screens on the labelled MOCK API (`VITE_ENABLE_MOCKS=true`, port 5174). To browse the same data by hand, set `VITE_ENABLE_MOCKS=true` in `.env.local` and run `npm run dev`. Mock code is never part of `npm run build`.

## Endpoints the backend does not have yet

Types for them live in `src/api/planned.ts`, apart from the live contract in `src/api/types.ts`. A missing route is reported as 501, and the screen shows "Cần bổ sung API" or falls back (for example, importing still works through `POST /imports`). When an endpoint ships, move its type to `types.ts`.

## Layout

```text
src/
├── api/
│   ├── types.ts                # 1:1 typed contracts mirrored from docs/openapi.json
│   ├── planned.ts              # Types for endpoints the backend still has to add
│   └── client.ts               # Typed HTTP client (/api/v1, bearer token, Idempotency-Key)
├── mocks/
│   ├── scenario.ts             # Figma demo data (dev/test only, never live runtime)
│   └── mockApi.ts              # MOCK client built on it
├── components/                 # ui.tsx (shared), plan.tsx (pipeline, plan steps)
├── pages/                      # one file per group of Figma screens
├── App.tsx                     # Routes and role guards
└── main.tsx
```

Full business screens (`Data Sources`, `Agent Workspace`, `Simulation & Approval`, `Report & Audit`) are implemented in `BE-01C` → `BE-13F` after `BE-01A` sign-off.
