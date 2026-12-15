# DataGuard frontend

Owner: BE1. Scaffolded in BE-01C (React + TypeScript + Vite) per `docs/FRONTEND_GUIDELINES.md`.

Planned layout:

```text
src/
├── api/            # types generated from docs/openapi.json + typed client
├── features/       # data-sources, agent-workspace, simulation-approval, report-audit
├── components/     # plan DAG (React Flow), diff table, inspectors
├── session/
└── mocks/          # MSW, dev/test only, excluded from production build
```
