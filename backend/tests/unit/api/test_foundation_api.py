"""Foundation API tests: health readiness, strict 501 placeholders, CORS, and OpenAPI sync."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dataguard.api.app import create_app
from dataguard.core.execution import RunOutcome, RunStatus, TraceEvent
from dataguard.core.settings import load_settings
from dataguard.db.connection import get_connection
from dataguard.db.seed import DEMO_TENANT_ID, seed_demo_database
from dataguard.planner.graph import PlannerResult, PlannerStatus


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
    assert len(body["endpoints"]) == 29
    assert {e["path"] for e in body["endpoints"]} == {
        f"{method.upper()} {path}"
        for path, methods in client.app.openapi()["paths"].items()
        for method in methods
    }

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
        ("GET", "/api/v1/runs/RUN-1/cases", {}),
        ("GET", "/api/v1/runs/RUN-1/evidence/EV-1", {}),
        (
            "POST",
            "/api/v1/runs/RUN-1/matches/confirm",
            {"json": {"candidate_id": "C1", "decision": "confirm", "expected_version": 1}},
        ),
        ("POST", "/api/v1/runs/RUN-1/retry", {}),
        ("GET", "/api/v1/runs/RUN-1/report?format=json", {}),
    ]

    for method, url, kwargs in cases:
        res = client.request(method, url, **kwargs)
        if "/matches/confirm" not in url:
            assert res.status_code == 401
            assert res.json()["code"] == "UNAUTHORIZED"
            assert res.json()["request_id"] and res.json()["message"]
            continue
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


def test_create_run_persists_replays_and_requires_requester(tmp_path: Path) -> None:
    db_path = tmp_path / "created-run.sqlite"
    settings = load_settings(db_path=db_path)
    seed_demo_database(db_path, settings.resolved_datasets_dir)

    class ClarificationPlanner:
        calls = 0
        fail = False

        def plan_task(self, **_kwargs: object) -> PlannerResult:
            self.calls += 1
            if self.fail:
                raise RuntimeError("Fixture failure after reservation")
            return PlannerResult(status=PlannerStatus.CLARIFICATION_REQUIRED)

    planner = ClarificationPlanner()
    app = create_app(settings)
    app.state.planner_agent = planner
    path = "/api/v1/runs"
    payload = {
        "query": "Doi soat",
        "branch_ids": ["A"],
        "date_start": "2026-12-09T00:00:00+07:00",
        "date_end_exclusive": "2026-12-10T00:00:00+07:00",
    }
    with TestClient(app) as client:
        assert client.post(path, json=payload).status_code == 401
        for username, status in [("manager_a", 403), ("accountant_a", 200)]:
            session = client.post(
                "/api/v1/session", json={"username": username, "password": "dataguard-demo-2026"}
            )
            headers = {
                "Authorization": f"Bearer {session.json()['access_token']}",
                "Idempotency-Key": "create-key",
            }
            response = client.post(path, json=payload, headers=headers)
            assert response.status_code == status
        result = response.json()
        assert result["status"] == "NEEDS_REVIEW"
        run = client.get(f"{path}/{result['run_id']}", headers=headers)
        assert run.status_code == 200
        assert run.json()["trace"][-1]["event_type"] == "PLANNER_CLARIFICATION_REQUIRED"

    restarted = create_app(settings)
    restarted.state.planner_agent = planner
    with TestClient(restarted) as client:
        assert client.post(path, json=payload, headers=headers).json() == result
        changed = client.post(path, json={**payload, "query": "Khac"}, headers=headers)
        assert changed.status_code == 409
        selection = client.post(path, json={**payload, "import_ids": ["IMPORT-1"]}, headers=headers)
        assert selection.status_code == 422
    assert planner.calls == 1
    planner.fail = True
    failed_headers = {**headers, "Idempotency-Key": "creation-failed"}
    with TestClient(restarted, raise_server_exceptions=False) as client:
        assert client.post(path, json=payload, headers=failed_headers).status_code == 500
        replay = client.post(path, json=payload, headers=failed_headers)
        assert replay.status_code == 200
        assert replay.json()["status"] == "FAILED"
        first_page = client.get(f"{path}?mine=true&limit=1", headers=headers)
        assert first_page.status_code == 200
        list_body = first_page.json()
        assert list_body["items"][0]["run_id"] == replay.json()["run_id"]
        assert list_body["next_cursor"] == replay.json()["run_id"]
        older = client.get(
            path, params={"cursor": list_body["next_cursor"], "limit": 1}, headers=headers
        )
        assert older.json()["items"][0]["run_id"] == result["run_id"]
        assert older.json()["next_cursor"] is None
    assert planner.calls == 2


def test_run_outcome_and_trace_require_full_branch_scope(tmp_path: Path) -> None:
    db_path = tmp_path / "run-reads.sqlite"
    settings = load_settings(db_path=db_path)
    seed_demo_database(db_path, settings.resolved_datasets_dir)
    outcome = RunOutcome(
        run_id="RUN-READ",
        status=RunStatus.NEEDS_REVIEW,
        trace=[
            TraceEvent(
                event_id="EVT-RUN-READ",
                run_id="RUN-READ",
                seq=1,
                stage="PLANNER",
                event_type="PLANNER_CLARIFICATION_REQUIRED",
                actor_id="acc_branch_ab",
            )
        ],
    )
    conn = get_connection(db_path)
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO workflow_runs (
                    run_id, tenant_id, branch_ids_json, requester_id,
                    status, outcome_json, created_at, updated_at
                ) VALUES (?, ?, '["A","B"]', 'acc_branch_ab', ?, ?, CURRENT_TIMESTAMP,
                          CURRENT_TIMESTAMP)
                """,
                (outcome.run_id, DEMO_TENANT_ID, outcome.status.value, outcome.model_dump_json()),
            )
    finally:
        conn.close()

    with TestClient(create_app(settings)) as client:

        def session(username: str) -> dict[str, str]:
            response = client.post(
                "/api/v1/session", json={"username": username, "password": "dataguard-demo-2026"}
            )
            assert response.status_code == 200
            return {"Authorization": f"Bearer {response.json()['access_token']}"}

        path = "/api/v1/runs/RUN-READ"
        assert client.get(path).status_code == 401
        assert client.get(f"{path}/trace").status_code == 401
        requester = session("accountant_a")
        detail = client.get(path, headers=requester)
        assert detail.status_code == 200
        assert len(detail.json()["stages"]) == 4
        assert detail.json() == {
            **outcome.model_dump(mode="json"),
            "stages": detail.json()["stages"],
            "created_by": "acc_branch_ab",
            "created_at": detail.json()["created_at"],
            "branch_ids": ["A", "B"],
            "approval": None,
            "allocated_vnd": 0,
            "unresolved_vnd": None,
            "date_start": None,
            "date_end": None,
            "original_query": None,
            "data_version": None,
            "policy_version": None,
            "clarifications": [],
        }
        assert detail.json()["created_at"]
        trace = client.get(f"{path}/trace", headers=requester)
        assert trace.status_code == 200
        assert trace.json()["events"] == detail.json()["trace"]
        assert trace.json()["status"] == outcome.status.value

        manager = session("manager_a")
        assert client.get("/api/v1/runs", headers=manager).json()["items"] == []
        assert (
            client.get("/api/v1/runs?mine=true", headers=requester).json()["items"][0]["run_id"]
            == outcome.run_id
        )
        for suffix in ("", "/trace"):
            inaccessible = client.get(f"{path}{suffix}", headers=manager)
            missing = client.get(f"/api/v1/runs/MISSING{suffix}", headers=manager)
            assert inaccessible.status_code == missing.status_code == 404
            assert inaccessible.json()["message"] == missing.json()["message"]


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


def test_env_cors_origins_override_preview_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    origin = "https://workspace.example.com"
    monkeypatch.setenv("DATAGUARD_CORS_ORIGINS", json.dumps([origin]))
    assert load_settings().cors_origins == [origin]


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
