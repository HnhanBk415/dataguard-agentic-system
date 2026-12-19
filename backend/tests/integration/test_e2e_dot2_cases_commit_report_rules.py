"""Integration tests for E2E Dot 2: confirm match, 12h approval, commit/drift, report, rules."""

from __future__ import annotations

import json
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from dataguard.api.app import create_app
from dataguard.core.execution import RunOutcome, RunStatus, TraceEvent
from dataguard.core.settings import load_settings
from dataguard.db.connection import get_connection
from dataguard.db.seed import DEMO_TENANT_ID
from dataguard.db.seed_figma import figma_demo_cases, seed_figma_demo_database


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

    now = datetime(2026, 11, 30, 10, 38, tzinfo=UTC)
    outcome = RunOutcome(
        run_id="run_7f3a2c",
        status=RunStatus.AWAITING_APPROVAL,
        revision=2,
        cases=figma_demo_cases(),
        trace=[
            TraceEvent(
                event_id="evt-7f3a2c-1",
                run_id="run_7f3a2c",
                seq=1,
                stage="RECONCILIATION",
                event_type="RECONCILIATION_COMPLETED",
                actor_id="accountant_a",
                timestamp=now,
                payload={"message": "Đối soát: 3 khớp, 4 case, 1 trùng"},
            )
        ],
    )
    snap = {
        "sources": [{"filename": "orders_nov_branch_a.csv", "rows": 1208}],
        "orders": {
            "A101": 1_500_000,
            "A102": 820_000,
            "A103": 430_000,
            "A104": 640_000,
            "A105": 1_200_000,
            "A106": 1_200_000,
            "A107": 385_000,
            "A108": 2_245_000,
        },
        "payments": {"P100": 2_750_000, "P101": 1_200_000},
        "links": [],
        "evidence": ["ev_8812", "ev_8813", "ev_8814", "ev_8815"],
        "baseline_allocated": 0,
    }
    req_payload = {
        "query": "Đối soát settlement tháng 11 chi nhánh A",
        "branch_ids": ["A"],
        "date_start": "2026-11-01T00:00:00+07:00",
        "date_end_exclusive": "2026-12-01T00:00:00+07:00",
        "allow_partial_completion": True,
    }
    with closing(get_connection(db_path)) as conn:
        with conn:
            conn.execute(
                """
                INSERT INTO workflow_runs (
                    run_id, tenant_id, branch_ids_json, requester_id, status, revision,
                    outcome_json, created_at, updated_at
                ) VALUES (?, ?, '["A"]', 'accountant_a', ?, 2, ?, ?, ?)
                """,
                (
                    outcome.run_id,
                    DEMO_TENANT_ID,
                    outcome.status.value,
                    outcome.model_dump_json(),
                    now.isoformat(),
                    now.isoformat(),
                ),
            )
            conn.execute(
                "INSERT INTO run_inputs (run_id, request_json, snapshot_json) VALUES (?, ?, ?)",
                (outcome.run_id, json.dumps(req_payload), json.dumps(snap)),
            )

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
        assert len(rep_body["timeline"]) == 1
        assert "audit_log.json" in rep_body["files"]

        audit_file = client.get(
            "/api/v1/runs/run_7f3a2c/report/files/audit_log.json",
            headers=req_headers,
        )
        assert audit_file.status_code == 200
        assert len(audit_file.json()) == 1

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
