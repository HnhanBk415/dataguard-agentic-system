# DataGuard Backend

Python package `dataguard` (FastAPI + Pydantic v2 + SQLite + Z3). See `docs/IMPLEMENTATION_PLAN.md` and `docs/adr/0001-repo-layout.md`.

## Local Setup & Commands

```bash
cd backend
pip install -e ".[dev]"

# Run local domain migrations & deterministic demo seed (stored in var/dataguard.sqlite)
python -m dataguard.cli migrate
python -m dataguard.cli seed
python -m dataguard.cli reset --yes

# Export runtime OpenAPI snapshot to docs/openapi.json
python -m dataguard.cli export-openapi

# Start FastAPI server on localhost (health: http://127.0.0.1:8000/api/v1/health, docs: /docs)
uvicorn dataguard.api.app:app --host 127.0.0.1 --port 8000 --reload

# Lint & test
python -m ruff check .
python -m pytest -v
```
