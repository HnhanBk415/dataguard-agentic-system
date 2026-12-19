"""GET /api/v1/health (BE1 BE-01A, BE4 integration S4)."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from dataguard.api.deps import get_settings
from dataguard.api.schemas import EndpointReadiness, HealthResponse
from dataguard.core.base import utc_now
from dataguard.core.settings import AppSettings
from dataguard.db.connection import get_connection, get_db_identity
from dataguard.db.migrations import list_applied_migrations

router = APIRouter(tags=["health"])


def _ep(path: str, owner: str, sprint: str, status: str = "not_implemented") -> EndpointReadiness:
    return EndpointReadiness(
        path=path,
        owner=owner,
        planned_sprint=sprint,
        status=status,  # type: ignore[arg-type]
    )


ENDPOINT_READINESS_MATRIX: list[EndpointReadiness] = [
    _ep("GET /api/v1/health", "BE1/BE4", "S1 BE-01A", "ready"),
    _ep("POST /api/v1/session", "BE2", "S1 BE-02", "ready"),
    _ep("POST /api/v1/auth/invitations/{code}/accept", "BE2", "E2E", "ready"),
    _ep("GET /api/v1/intake/sessions", "BE1", "E2E", "ready"),
    _ep("POST /api/v1/intake/sessions", "BE1", "E2E", "ready"),
    _ep("GET /api/v1/intake/sessions/{session_id}", "BE1", "E2E", "ready"),
    _ep("POST /api/v1/intake/sessions/{session_id}/messages", "BE1", "E2E", "ready"),
    _ep("PATCH /api/v1/intake/sessions/{session_id}/files/{file_id}", "BE1", "E2E", "ready"),
    _ep("POST /api/v1/intake/sessions/{session_id}/submit", "BE1", "E2E", "ready"),
    _ep("GET /api/v1/imports", "BE1", "S2 BE-05", "ready"),
    _ep("POST /api/v1/imports/{import_id}/mapping/reject", "BE1", "E2E", "ready"),
    _ep("GET /api/v1/runs", "BE4", "S2 BE-08", "ready"),
    _ep("GET /api/v1/approvals/inbox", "BE2", "S2 BE-06", "ready"),
    _ep("GET /api/v1/activity", "BE2", "S2 BE-06", "ready"),
    _ep("GET /api/v1/dashboard/summary", "BE1", "S2 BE-05", "ready"),
    _ep("GET /api/v1/runs/{run_id}/commit-preview", "BE2", "S2 BE-06", "ready"),
    _ep("GET /api/v1/runs/{run_id}/reconciliation", "BE1", "S2 BE-05", "ready"),
    _ep("GET /api/v1/runs/{run_id}/plans", "BE4", "S2 BE-08", "ready"),
    _ep("GET /api/v1/runs/{run_id}/plans/{revision}", "BE4", "S2 BE-08", "ready"),
    _ep("GET /api/v1/runs/{run_id}/report/files/{name}", "BE1", "S2 BE-05", "ready"),
    _ep("POST /api/v1/imports", "BE1", "S1 BE-01B", "ready"),
    _ep("GET /api/v1/imports/{import_id}", "BE1", "S1 BE-01B", "ready"),
    _ep("GET /api/v1/imports/{import_id}/schema", "BE1", "S1 BE-01B", "ready"),
    _ep("PUT /api/v1/imports/{import_id}/mapping", "BE1", "S1 BE-01B", "ready"),
    _ep("POST /api/v1/rules/validate", "BE2", "S3 BE-10", "ready"),
    _ep("POST /api/v1/runs", "BE4", "S2 BE-08", "ready"),
    _ep("GET /api/v1/runs/{run_id}", "BE4", "S2 BE-08", "ready"),
    _ep("POST /api/v1/runs/{run_id}/matches/confirm", "BE1", "S3 BE-09", "ready"),
    _ep("GET /api/v1/runs/{run_id}/cases", "BE1", "S2 BE-05", "ready"),
    _ep("GET /api/v1/runs/{run_id}/cases/{case_id}/candidates", "BE1", "S3 BE-09", "ready"),
    _ep("GET /api/v1/runs/{run_id}/evidence/{evidence_id}", "BE1", "S2 BE-05", "ready"),
    _ep("POST /api/v1/runs/{run_id}/decision", "BE2", "S2 BE-06", "ready"),
    _ep("POST /api/v1/runs/{run_id}/commit", "BE2", "S2 BE-06", "ready"),
    _ep("POST /api/v1/runs/{run_id}/retry", "BE4", "S3 BE-12", "ready"),
    _ep("GET /api/v1/runs/{run_id}/trace", "BE4", "S3 BE-12", "ready"),
    _ep("GET /api/v1/runs/{run_id}/plans/{rev}/diff", "BE3", "S2 BE-07", "ready"),
    _ep("GET /api/v1/runs/{run_id}/report", "BE1", "S2 BE-05", "ready"),
    _ep("GET /api/v1/runs/{run_id}/audit", "BE2", "S2 BE-06", "ready"),
]


@router.get("/health", response_model=HealthResponse, summary="Service and schema readiness check")
def health_check(settings: AppSettings = Depends(get_settings)) -> HealthResponse:
    db_path = settings.resolved_db_path
    db_reachable = False
    schema_version = "uninitialized"
    applied: list[str] = []

    if db_path.exists():
        try:
            conn = get_connection(db_path, read_only=True)
            try:
                db_reachable = True
                applied = [
                    f"{row['group_name']}/{row['filename']}"
                    for row in list_applied_migrations(conn)
                ]
                has_state = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'system_state'"
                ).fetchone()
                if has_state is not None:
                    identity = get_db_identity(conn)
                    schema_version = str(identity.get("schema_version", "uninitialized"))
            finally:
                conn.close()
        except Exception:
            db_reachable = False

    overall = "ready" if (db_reachable and bool(applied)) else "degraded"
    return HealthResponse(
        status=overall,
        service="dataguard-backend",
        api_prefix=settings.api_prefix,
        db_reachable=db_reachable,
        schema_version=schema_version,
        applied_migrations=applied,
        timestamp=utc_now(),
        endpoints=ENDPOINT_READINESS_MATRIX,
    )
