"""Integration tests for E2E Dot 2: confirm match, 12h approval, commit/drift, report, rules."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from dataguard.api.app import create_app
from dataguard.core.settings import load_settings
from dataguard.db.seed_figma import seed_figma_demo_database


def _login(client: TestClient, username: str) -> dict[str, str]:
    resp = client.post(
        "/api/v1/session",
        json={"username": username, "password": "dataguard-demo-2026"},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_dot2_candidates_confirm_report_and_text_rule_validation(tmp_path: Path) -> None:
    db_path = tmp_path / "dot2.sqlite"
    seed_figma_demo_database(db_path)
    settings = load_settings(db_path=db_path)

    with TestClient(create_app(settings)) as client:
        req_headers = _login(client, "accountant_a")
        admin_headers = _login(client, "admin")

        # 1. Candidates for ambiguous CASE-032 (A105 & A106)
        cand_resp = client.get(
            "/api/v1/runs/run_7f3a2c/cases/CASE-032/candidates",
            headers=req_headers,
        )
        assert cand_resp.status_code == 200
        cands = cand_resp.json()["candidates"]
        assert {c["order_id"] for c in cands} == {"A105", "A106"}
        assert all(c["version"] == 1 for c in cands)

        # 2. Confirm match requires reason (422) and checks expected_version (409)
        no_reason = client.post(
            "/api/v1/runs/run_7f3a2c/matches/confirm",
            headers=req_headers,
            json={
                "candidate_id": "CASE-032:A105",
                "decision": "confirm",
                "expected_version": 1,
                "reason": "   ",
            },
        )
        assert no_reason.status_code == 422

        stale_ver = client.post(
            "/api/v1/runs/run_7f3a2c/matches/confirm",
            headers=req_headers,
            json={
                "candidate_id": "CASE-032:A105",
                "decision": "confirm",
                "expected_version": 99,
                "reason": "Xác nhận theo biên lai",
            },
        )
        assert stale_ver.status_code == 409

        # 3. Valid confirmation creates manual evidence & is idempotent on replay
        confirm_headers = {**req_headers, "Idempotency-Key": "confirm-a105-01"}
        ok_confirm = client.post(
            "/api/v1/runs/run_7f3a2c/matches/confirm",
            headers=confirm_headers,
            json={
                "candidate_id": "CASE-032:A105",
                "decision": "confirm",
                "expected_version": 1,
                "reason": "Khớp đúng khách hàng đơn A105",
            },
        )
        assert ok_confirm.status_code == 200
        ev_id = ok_confirm.json()["evidence_id"]
        assert ev_id is not None and ev_id.startswith("EV-MAN-")

        replay_confirm = client.post(
            "/api/v1/runs/run_7f3a2c/matches/confirm",
            headers=confirm_headers,
            json={
                "candidate_id": "CASE-032:A105",
                "decision": "confirm",
                "expected_version": 1,
                "reason": "Khớp đúng khách hàng đơn A105",
            },
        )
        assert replay_confirm.status_code == 200
        assert replay_confirm.json()["evidence_id"] == ev_id

        # 4. Report includes timeline and audit_log.json attachment
        rep = client.get("/api/v1/runs/run_7f3a2c/report?format=markdown", headers=req_headers)
        assert rep.status_code == 200
        rep_body = rep.json()
        assert rep_body["basis"] == "SIMULATED_ONLY"
        assert "Chỉ mô phỏng" in rep_body["markdown"]
        assert len(rep_body["timeline"]) == 3
        assert "audit_log.json" in rep_body["files"]

        audit_file = client.get(
            "/api/v1/runs/run_7f3a2c/report/files/audit_log.json",
            headers=req_headers,
        )
        assert audit_file.status_code == 200
        assert len(audit_file.json()) == 3

        # 5. Text expression rule validation (Figma 6.4)
        valid_rule = client.post(
            "/api/v1/rules/validate",
            headers=admin_headers,
            json={
                "rule_id": "R-ALLOC-04",
                "timing": "ALWAYS",
                "severity": "HARD",
                "expression_text": (
                    "sum(allocations[payment_id].amount_vnd) <= payments[payment_id].amount_vnd"
                ),
                "description": "Tổng phân bổ cho một thanh toán không vượt số tiền thanh toán",
            },
        )
        assert valid_rule.status_code == 200
        assert valid_rule.json()["valid"] is True
        assert valid_rule.json()["activated"] is False

        bad_rule = client.post(
            "/api/v1/rules/validate",
            headers=admin_headers,
            json={
                "rule_id": "R-BAD-SQL",
                "timing": "ALWAYS",
                "severity": "HARD",
                "expression_text": "SELECT * FROM payments; DROP TABLE orders",
                "description": "Invalid SQL injection attempt",
            },
        )
        assert bad_rule.status_code == 200
        assert bad_rule.json()["valid"] is False
        assert len(bad_rule.json()["errors"]) >= 1


def test_dot2_default_approval_ttl_is_12_hours() -> None:
    from dataguard.execution.approval import DEFAULT_APPROVAL_TTL_MINUTES

    assert DEFAULT_APPROVAL_TTL_MINUTES == 720
    assert timedelta(minutes=DEFAULT_APPROVAL_TTL_MINUTES) == timedelta(hours=12)
