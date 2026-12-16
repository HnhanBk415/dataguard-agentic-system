"""Tests for workflow SQLite migration, immutability triggers, SessionManager, and POST /session."""

from __future__ import annotations

import base64
import json
import shutil
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from fastapi import Depends
from fastapi.testclient import TestClient

from dataguard.api.app import create_app
from dataguard.api.deps import require_principal, require_roles
from dataguard.core.policy_model import Principal, Role
from dataguard.core.settings import load_settings
from dataguard.db.connection import get_connection
from dataguard.db.migrations import apply_migrations
from dataguard.db.seed import seed_demo_database
from dataguard.identity import AuthenticationError, SessionManager

DEMO_PASSWORD = "dataguard-demo-2026"


def _make_seeded_db(tmp_path: Path, name: str = "be02_test.sqlite") -> Path:
    base = load_settings()
    db_file = tmp_path / name
    seed_demo_database(
        db_file,
        base.resolved_datasets_dir,
        reset=True,
        allowed_reset_root=tmp_path,
    )
    return db_file


def _attach_test_auth_routes(app) -> None:
    """Attach test-only probe routes to verify require_principal and require_roles over HTTP."""

    @app.get("/api/v1/_test/me")
    def _me(principal: Principal = Depends(require_principal)) -> dict[str, object]:
        return principal.model_dump(mode="json")

    @app.get("/api/v1/_test/approver-only")
    def _approver_only(
        principal: Principal = Depends(require_roles(Role.APPROVER)),
    ) -> dict[str, object]:
        return {"user_id": principal.user_id}


def test_workflow_migration_idempotent_and_health_reports_session_ready(tmp_path: Path) -> None:
    db_file = _make_seeded_db(tmp_path)

    # Re-applying migrations must be strictly idempotent
    conn = get_connection(db_file)
    try:
        second_run = apply_migrations(conn, groups=("domain", "workflow"))
        assert second_run == []

        rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        tables = {row["name"] for row in rows}
        expected_workflow_tables = {
            "workflow_runs",
            "approval_packages",
            "approval_decisions",
            "commit_receipts",
            "audit_events",
            "revoked_tokens",
        }
        assert expected_workflow_tables.issubset(tables)
    finally:
        conn.close()

    settings = load_settings(db_path=db_file)
    client = TestClient(create_app(settings))
    res = client.get("/api/v1/health")
    assert res.status_code == 200
    body = res.json()
    assert "domain/0001_initial_domain.sql" in body["applied_migrations"]
    assert "workflow/0001_initial_workflow.sql" in body["applied_migrations"]

    by_path = {ep["path"]: ep for ep in body["endpoints"]}
    assert by_path["POST /api/v1/session"]["status"] == "ready"
    assert by_path["POST /api/v1/runs/{run_id}/decision"]["status"] == "ready"
    assert by_path["POST /api/v1/runs/{run_id}/commit"]["status"] == "ready"
    assert by_path["GET /api/v1/runs/{run_id}/audit"]["status"] == "ready"
    assert by_path["POST /api/v1/rules/validate"]["status"] == "ready"
    assert by_path["POST /api/v1/runs"]["status"] == "not_implemented"


def test_workflow_immutability_triggers_block_update_and_delete(tmp_path: Path) -> None:
    db_file = _make_seeded_db(tmp_path)
    conn = get_connection(db_file)
    try:
        now = "2026-12-16T03:00:00+00:00"
        with conn:
            conn.execute(
                """
                INSERT INTO workflow_runs (
                    run_id, parent_run_id, tenant_id, branch_ids_json, requester_id,
                    status, revision, outcome_json, created_at, updated_at
                ) VALUES ('RUN-1', NULL, 'coffee-001', '["A"]', 'acc_branch_ab',
                    'AWAITING_APPROVAL', 0, '{}', ?, ?)
                """,
                (now, now),
            )
            conn.execute(
                """
                INSERT INTO approval_packages (
                    package_id, package_hash, run_id, plan_id, revision,
                    plan_hash, diff_hash, read_deps_hash, goal_refs_json,
                    requester_id, tenant_id, branch_ids_json, versions_json,
                    db_identity, simulated_at, expires_at, created_at
                ) VALUES (
                    'PKG-1', 'hash-pkg-1', 'RUN-1', 'PLAN-1', 0,
                    'plan-h', 'diff-h', 'deps-h', '["G1"]',
                    'acc_branch_ab', 'coffee-001', '["A"]', '{}',
                    'dataguard-demo-coffee-001', ?, ?, ?
                )
                """,
                (now, now, now),
            )
            conn.execute(
                """
                INSERT INTO approval_decisions (
                    decision_id, package_hash, run_id, approver_id, approved,
                    reason, approver_permission_version, decided_at
                ) VALUES ('DEC-1', 'hash-pkg-1', 'RUN-1', 'mgr_branch_a', 1, 'ok', 1, ?)
                """,
                (now,),
            )
            conn.execute(
                """
                INSERT INTO commit_receipts (
                    receipt_id, run_id, package_hash, tenant_id, idempotency_key,
                    request_hash, committed_by, committed_at, data_version_before,
                    data_version_after, committed_diff_json, status, audit_head_hash
                ) VALUES (
                    'RCP-1', 'RUN-1', 'hash-pkg-1', 'coffee-001', 'idem-1',
                    'req-h-1', 'mgr_branch_a', ?, 1, 2, '[]', 'COMMITTED', 'head-h-1'
                )
                """,
                (now,),
            )
            conn.execute(
                """
                INSERT INTO audit_events (
                    event_id, run_id, tenant_id, branch_ids_json, seq,
                    stage, event_type, actor_id, timestamp, payload_json,
                    prev_hash, event_hash
                ) VALUES (
                    'EVT-RUN-1-0001', 'RUN-1', 'coffee-001', '["A"]', 1,
                    'APPROVAL', 'PACKAGE_CREATED', 'acc_branch_ab', ?, '{}',
                    NULL, 'evt-h-1'
                )
                """,
                (now,),
            )

        with pytest.raises(
            sqlite3.IntegrityError,
            match="approval_decisions are strictly immutable",
        ):
            conn.execute("UPDATE approval_decisions SET approved = 0 WHERE decision_id = 'DEC-1'")
        with pytest.raises(
            sqlite3.IntegrityError,
            match="approval_decisions are strictly immutable",
        ):
            conn.execute("DELETE FROM approval_decisions WHERE decision_id = 'DEC-1'")

        with pytest.raises(sqlite3.IntegrityError, match="commit_receipts are strictly immutable"):
            conn.execute("UPDATE commit_receipts SET status = 'PARTIAL_COMPLETED'")
        with pytest.raises(sqlite3.IntegrityError, match="commit_receipts are strictly immutable"):
            conn.execute("DELETE FROM commit_receipts WHERE receipt_id = 'RCP-1'")

        with pytest.raises(sqlite3.IntegrityError, match="audit_events are strictly append-only"):
            conn.execute("UPDATE audit_events SET payload_json = '{\"tampered\":true}'")
        with pytest.raises(sqlite3.IntegrityError, match="audit_events are strictly append-only"):
            conn.execute("DELETE FROM audit_events WHERE event_id = 'EVT-RUN-1-0001'")
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("username", "expected_user_id", "expected_roles", "expected_branches"),
    [
        ("accountant_a", "acc_branch_ab", ["requester"], ["A", "B"]),
        ("manager_a", "mgr_branch_a", ["approver"], ["A"]),
        ("accountant_c", "acc_branch_c", ["requester"], ["C"]),
        ("admin", "admin_coffee", ["admin", "approver", "requester"], ["A", "B", "C"]),
    ],
)
def test_post_session_authenticates_all_four_demo_accounts_without_secret_leak(
    tmp_path: Path,
    username: str,
    expected_user_id: str,
    expected_roles: list[str],
    expected_branches: list[str],
) -> None:
    db_file = _make_seeded_db(tmp_path)
    settings = load_settings(db_path=db_file, session_secret="unit-test-super-secret-key")
    client = TestClient(create_app(settings))

    res = client.post("/api/v1/session", json={"username": username, "password": DEMO_PASSWORD})
    assert res.status_code == 200
    body = res.json()

    assert body["token_type"] == "bearer"
    assert isinstance(body["access_token"], str) and "." in body["access_token"]
    assert datetime.fromisoformat(body["expires_at"]) > datetime.now(UTC)

    user = body["user"]
    assert user["user_id"] == expected_user_id
    assert user["username"] == username
    assert user["tenant_id"] == "coffee-001"
    assert user["roles"] == expected_roles
    assert user["branch_ids"] == expected_branches
    assert user["permission_version"] == 1

    # Ensure zero secret or password material leaks in HTTP response
    raw_lower = res.text.lower()
    assert "unit-test-super-secret-key" not in raw_lower
    assert DEMO_PASSWORD not in raw_lower
    assert "779669d93bdbb8da8f415e2c084bb697bd8644c84e2d02709acd7d14734aa9c6" not in raw_lower


def test_post_session_rejects_invalid_credentials_and_client_forged_authority(
    tmp_path: Path,
) -> None:
    db_file = _make_seeded_db(tmp_path)
    settings = load_settings(db_path=db_file)
    client = TestClient(create_app(settings))

    wrong_pw = client.post(
        "/api/v1/session",
        json={"username": "accountant_a", "password": "wrong-password"},
    )
    assert wrong_pw.status_code == 401
    err = wrong_pw.json()
    assert err["code"] == "UNAUTHORIZED"
    assert err["request_id"]
    assert "wrong-password" not in wrong_pw.text

    unknown_user = client.post(
        "/api/v1/session",
        json={"username": "nonexistent_user", "password": DEMO_PASSWORD},
    )
    assert unknown_user.status_code == 401
    assert unknown_user.json()["code"] == "UNAUTHORIZED"

    # Client attempting to self-declare approver role or extra branches -> 422 VALIDATION_ERROR
    forged_roles = client.post(
        "/api/v1/session",
        json={"username": "accountant_a", "password": DEMO_PASSWORD, "roles": ["approver"]},
    )
    assert forged_roles.status_code == 422
    assert forged_roles.json()["code"] == "VALIDATION_ERROR"

    forged_branches = client.post(
        "/api/v1/session",
        json={"username": "accountant_c", "password": DEMO_PASSWORD, "branch_ids": ["A", "B"]},
    )
    assert forged_branches.status_code == 422
    assert forged_branches.json()["code"] == "VALIDATION_ERROR"


def test_require_principal_validates_bearer_tampering_expiry_revocation_and_roles(
    tmp_path: Path,
) -> None:
    db_file = _make_seeded_db(tmp_path)
    settings = load_settings(db_path=db_file, session_secret="signing-secret-v1")
    app = create_app(settings)
    _attach_test_auth_routes(app)
    client = TestClient(app)

    # 1. Missing or malformed Authorization headers -> 401
    assert client.get("/api/v1/_test/me").status_code == 401
    assert (
        client.get("/api/v1/_test/me", headers={"Authorization": "Basic abc123"}).status_code == 401
    )
    assert (
        client.get("/api/v1/_test/me", headers={"Authorization": "Bearer not-a-token"}).status_code
        == 401
    )

    # 2. Valid token returns exact server Principal and enforces roles
    login_c = client.post(
        "/api/v1/session",
        json={"username": "accountant_c", "password": DEMO_PASSWORD},
    )
    assert login_c.status_code == 200
    token_c = login_c.json()["access_token"]

    me_res = client.get("/api/v1/_test/me", headers={"Authorization": f"Bearer {token_c}"})
    assert me_res.status_code == 200
    assert me_res.json()["user_id"] == "acc_branch_c"
    assert me_res.json()["branch_ids"] == ["C"]
    assert me_res.json()["roles"] == ["requester"]

    # Requester blocked by require_roles(Role.APPROVER) -> 403
    forb_res = client.get(
        "/api/v1/_test/approver-only",
        headers={"Authorization": f"Bearer {token_c}"},
    )
    assert forb_res.status_code == 403
    assert forb_res.json()["code"] == "FORBIDDEN"

    # Approver passes require_roles(Role.APPROVER) -> 200
    login_mgr = client.post(
        "/api/v1/session",
        json={"username": "manager_a", "password": DEMO_PASSWORD},
    )
    token_mgr = login_mgr.json()["access_token"]
    ok_mgr = client.get(
        "/api/v1/_test/approver-only",
        headers={"Authorization": f"Bearer {token_mgr}"},
    )
    assert ok_mgr.status_code == 200
    assert ok_mgr.json()["user_id"] == "mgr_branch_a"

    # 3. Tampered payload (attempting to escalate branch_ids from ["C"] to ["A"]) -> 401
    payload_b64, sig_b64 = token_c.split(".")
    padding = "=" * ((4 - len(payload_b64) % 4) % 4)
    decoded = json.loads(base64.urlsafe_b64decode(payload_b64 + padding).decode("utf-8"))
    decoded["branch_ids"] = ["A"]
    tampered_payload = (
        base64.urlsafe_b64encode(json.dumps(decoded, sort_keys=True).encode("utf-8"))
        .rstrip(b"=")
        .decode("ascii")
    )
    tampered_token = f"{tampered_payload}.{sig_b64}"
    assert (
        client.get("/api/v1/_test/me", headers={"Authorization": f"Bearer {tampered_token}"})
        .status_code
        == 401
    )

    # 4. In-memory token revocation immediately blocks subsequent requests -> 401
    app.state.session_manager.revoke_token(token_c, reason="logout")
    revoked_mem = client.get("/api/v1/_test/me", headers={"Authorization": f"Bearer {token_c}"})
    assert revoked_mem.status_code == 401
    assert revoked_mem.json()["code"] == "UNAUTHORIZED"

    # 5. Persistent SQLite revoked_tokens blocks token even on a brand-new app instance (restart)
    conn = get_connection(db_file)
    try:
        SessionManager(settings).revoke_token(token_mgr, reason="compromised", conn=conn)
    finally:
        conn.close()

    restarted_app = create_app(settings)
    _attach_test_auth_routes(restarted_app)
    restarted_client = TestClient(restarted_app)
    revoked_db = restarted_client.get(
        "/api/v1/_test/me",
        headers={"Authorization": f"Bearer {token_mgr}"},
    )
    assert revoked_db.status_code == 401


def test_token_expiration_and_permission_version_invalidation(tmp_path: Path) -> None:
    # Copy config_dir into tmp_path so we can mutate permission_version cleanly in isolation
    base_settings = load_settings()
    tmp_cfg_dir = tmp_path / "configs"
    shutil.copytree(base_settings.resolved_config_dir, tmp_cfg_dir)

    db_file = _make_seeded_db(tmp_path, name="pver_test.sqlite")
    settings = load_settings(
        db_path=db_file,
        config_dir=tmp_cfg_dir,
        session_secret="pver-secret",
    )
    manager = SessionManager(settings)

    issued_at = datetime(2026, 12, 16, 10, 0, 0, tzinfo=UTC)
    session = manager.authenticate("accountant_a", DEMO_PASSWORD, now=issued_at)

    # Valid before expiration
    principal = manager.verify_token(
        session.access_token,
        now=issued_at + timedelta(minutes=119),
    )
    assert principal.user_id == "acc_branch_ab"
    assert principal.permission_version == 1

    # Expired exactly at expires_at and after expires_at -> AuthenticationError
    with pytest.raises(AuthenticationError, match="expired"):
        manager.verify_token(session.access_token, now=session.expires_at)
    with pytest.raises(AuthenticationError, match="expired"):
        manager.verify_token(session.access_token, now=session.expires_at + timedelta(seconds=1))

    # Bump permission_version from 1 -> 2 in server demo_accounts.yaml -> old token rejected (401)
    app = create_app(settings)
    _attach_test_auth_routes(app)
    client = TestClient(app)

    live_login = client.post(
        "/api/v1/session",
        json={"username": "accountant_a", "password": DEMO_PASSWORD},
    )
    live_token = live_login.json()["access_token"]
    assert (
        client.get("/api/v1/_test/me", headers={"Authorization": f"Bearer {live_token}"})
        .status_code
        == 200
    )

    accounts_path = tmp_cfg_dir / "demo_accounts.yaml"
    cfg_data = yaml.safe_load(accounts_path.read_text(encoding="utf-8"))
    for acc in cfg_data["accounts"]:
        if acc["user_id"] == "acc_branch_ab":
            acc["permission_version"] = 2
    accounts_path.write_text(yaml.safe_dump(cfg_data, sort_keys=False), encoding="utf-8")

    stale_res = client.get("/api/v1/_test/me", headers={"Authorization": f"Bearer {live_token}"})
    assert stale_res.status_code == 401
    assert stale_res.json()["code"] == "UNAUTHORIZED"

    # Server authoritative resolver reflects new permission_version = 2
    refreshed = manager.resolve_current_principal("acc_branch_ab")
    assert refreshed.permission_version == 2
