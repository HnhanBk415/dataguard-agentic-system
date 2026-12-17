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

## Layout

```text
src/
├── api/
│   ├── types.ts                # 1:1 typed contracts mirrored from docs/openapi.json
│   └── client.ts               # Typed HTTP client (/api/v1, bearer token, Idempotency-Key)
├── mocks/
│   └── syntheticExamples.ts    # SYNTHETIC_DEV_MOCK examples (dev/test only, never live runtime)
├── App.tsx                     # BE-01A minimal workspace shell + live GET /api/v1/health check
└── main.tsx
```

Full business screens (`Data Sources`, `Agent Workspace`, `Simulation & Approval`, `Report & Audit`) are implemented in `BE-01C` → `BE-13F` after `BE-01A` sign-off.
