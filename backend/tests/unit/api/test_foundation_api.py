"""Foundation API tests: health readiness, strict 501 placeholders, CORS, and OpenAPI sync."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from dataguard.api.app import create_app
from dataguard.core.settings import load_settings
from dataguard.db.seed import seed_demo_database


def test_health_endpoint_ready_with_seeded_db_and_no_secrets(tmp_path: Path) -> None:
    base_settings = load_settings()
    db_file = tmp_path / "health_demo.sqlite"
    seed_demo_database(
        db_file,
        base_settings.resolved_datasets_dir,
        reset=True,
        allowed_reset_root=tmp_path,
    )
    settings = load_settings(db_path=db_file)
    client = TestClient(create_app(settings))

    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.headers.get("X-Request-ID", "").startswith("req-")

    body = response.json()
    assert body["status"] == "ready"
    assert body["db_reachable"] is True
    assert body["schema_version"] == "domain-0001"
    assert "domain/0001_initial_domain.sql" in body["applied_migrations"]
    assert len(body["endpoints"]) == 19

    # Ensure zero secrets leak in health response
    raw_text = response.text.lower()
    assert "session_secret" not in raw_text
    assert "api_key" not in raw_text
    assert "password" not in raw_text


def test_health_endpoint_degraded_when_db_missing(tmp_path: Path) -> None:
    settings = load_settings(db_path=tmp_path / "missing.sqlite")
    client = TestClient(create_app(settings))

    response = client.get("/api/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "degraded"
    assert body["db_reachable"] is False


def test_unimplemented_routes_return_canonical_501_never_fake_200(tmp_path: Path) -> None:
    settings = load_settings(db_path=tmp_path / "missing.sqlite")
    client = TestClient(create_app(settings))

    cases = [
        ("POST", "/api/v1/session", {"json": {"username": "accountant_a", "password": "x"}}),
        ("GET", "/api/v1/imports/IMP-1", {}),
        ("GET", "/api/v1/imports/IMP-1/schema", {}),
        (
            "PUT",
            "/api/v1/imports/IMP-1/mapping",
            {
                "json": {
                    "source_version": 1,
                    "schema_variant": "coffee_001_v1",
                    "entity": "orders",
                    "column_mapping": {"order_id": "order_id"},
                }
            },
        ),
        (
            "POST",
            "/api/v1/rules/validate",
            {
                "json": {
                    "rule_id": "R01",
                    "timing": "AT_END",
                    "severity": "HARD",
                    "expression_ast": {"op": "eq"},
                    "description": "Test rule",
                }
            },
        ),
        (
            "POST",
            "/api/v1/runs",
            {
                "json": {
                    "query": "Đối soát chi nhánh A hôm qua",
                    "import_ids": ["IMP-POS-001"],
                    "branch_ids": ["A"],
                    "date_start": "2026-12-09T00:00:00+07:00",
                    "date_end_exclusive": "2026-12-10T00:00:00+07:00",
                },
                "headers": {"Idempotency-Key": "idem-run-1"},
            },
        ),
        ("GET", "/api/v1/runs/RUN-1", {}),
        ("GET", "/api/v1/runs/RUN-1/cases", {}),
        ("GET", "/api/v1/runs/RUN-1/evidence/EV-1", {}),
        (
            "POST",
            "/api/v1/runs/RUN-1/matches/confirm",
            {"json": {"candidate_id": "C1", "decision": "confirm", "expected_version": 1}},
        ),
        (
            "POST",
            "/api/v1/runs/RUN-1/decision",
            {"json": {"package_hash": "hash-1", "approved": True, "reason": "ok"}},
        ),
        (
            "POST",
            "/api/v1/runs/RUN-1/commit",
            {
                "json": {"package_hash": "hash-1"},
                "headers": {"Idempotency-Key": "idem-commit-1"},
            },
        ),
        ("POST", "/api/v1/runs/RUN-1/retry", {}),
        ("GET", "/api/v1/runs/RUN-1/trace", {}),
        ("GET", "/api/v1/runs/RUN-1/plans/1/diff", {}),
        ("GET", "/api/v1/runs/RUN-1/report?format=json", {}),
        ("GET", "/api/v1/runs/RUN-1/audit", {}),
    ]

    for method, url, kwargs in cases:
        res = client.request(method, url, **kwargs)
        assert res.status_code == 501, f"{method} {url} returned {res.status_code}: {res.text}"
        err = res.json()
        assert err["code"] == "NOT_IMPLEMENTED"
        assert isinstance(err["message"], str) and err["message"]
        assert isinstance(err["request_id"], str) and err["request_id"]
        assert "owner" in err["details"]


def test_validation_error_uses_canonical_error_envelope(tmp_path: Path) -> None:
    settings = load_settings(db_path=tmp_path / "missing.sqlite")
    client = TestClient(create_app(settings))

    # Extra undeclared field rejected with 422 canonical envelope
    res = client.post(
        "/api/v1/session",
        json={"username": "accountant_a", "password": "x", "roles": ["admin"]},
    )
    assert res.status_code == 422
    err = res.json()
    assert err["code"] == "VALIDATION_ERROR"
    assert err["request_id"]


def test_cors_allows_configured_origin_and_blocks_unknown_origin(tmp_path: Path) -> None:
    settings = load_settings(db_path=tmp_path / "missing.sqlite")
    client = TestClient(create_app(settings))

    ok = client.options(
        "/api/v1/health",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:5173"

    blocked = client.options(
        "/api/v1/health",
        headers={
            "Origin": "https://untrusted.example.com",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert blocked.headers.get("access-control-allow-origin") is None


def _normalize_uploadfile_schema(node: object) -> object:
    """Normalize FastAPI >=0.168 adding format='binary' alongside contentMediaType."""
    if isinstance(node, dict):
        normalized = {k: _normalize_uploadfile_schema(v) for k, v in node.items()}
        if (
            normalized.get("contentMediaType") == "application/octet-stream"
            and normalized.get("format") == "binary"
        ):
            normalized.pop("format")
        return normalized
    if isinstance(node, list):
        return [_normalize_uploadfile_schema(item) for item in node]
    return node


def test_committed_openapi_snapshot_matches_runtime_and_has_no_reset_route() -> None:
    settings = load_settings()
    snapshot_path = settings.repo_root / "docs" / "openapi.json"
    assert snapshot_path.exists(), "docs/openapi.json snapshot must exist"

    committed = json.loads(snapshot_path.read_text(encoding="utf-8"))
    runtime = create_app(settings).openapi()
    assert _normalize_uploadfile_schema(committed) == _normalize_uploadfile_schema(runtime)

    # Ensure no debug/reset mutation route is publicly exposed
    for path in runtime["paths"]:
        assert "reset" not in path.lower()
        assert "debug" not in path.lower()
