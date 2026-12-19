"""Offline HTTP workflow with only the model replaced by a deterministic test double."""

import sqlite3
from contextlib import closing

import pytest
import yaml
from fastapi.testclient import TestClient
from tests.fixtures.fake_llm import FakeLLMClient
from tests.integration.test_imports_api import MINIMART, PASSWORD, _upload

from dataguard.api.app import create_app
from dataguard.core.settings import load_settings
from dataguard.db.seed import seed_demo_database
from dataguard.planner import LLMPlanProposal, ProposedAction


@pytest.fixture
def workspace(tmp_path):
    db = tmp_path / "flow.sqlite"
    settings = load_settings(db_path=db)
    seed_demo_database(db, settings.resolved_datasets_dir)
    with TestClient(create_app(settings)) as client:

        def login(name):
            r = client.post("/api/v1/session", json=dict(username=name, password=PASSWORD))
            assert r.status_code == 200
            return {"Authorization": "Bearer " + r.json()["access_token"]}

        yield client, db, login("accountant_a"), login("admin"), login("manager_a")


def test_invalid_rows_do_not_confirm_mapping(workspace):
    c, db, req, admin, _ = workspace
    from tests.integration.test_imports_api import ORDER_MAPPING, ORDERS

    upload = _upload(c, admin, "bad.csv", ORDERS.replace(b"250000", b"BAD", 1))
    iid = upload.json()["import_id"]
    uri = "/api/v1/imports/" + iid
    result = c.put(
        uri + "/mapping",
        headers=admin,
        json=dict(
            entity="orders", source_version=1, schema_variant="test", column_mapping=ORDER_MAPPING
        ),
    )
    assert result.status_code == 422
    assert c.get(uri, headers=admin).json()["mapping_status"] == "pending"
    with closing(sqlite3.connect(db)) as conn:
        assert not conn.execute(
            "SELECT 1 FROM import_receipts WHERE import_id=?", (iid,)
        ).fetchone()


@pytest.mark.parametrize("fault",["none","wrong_payment","excess"])
def test_three_sources_to_report(workspace, monkeypatch,fault):
    c, db, req, admin, mgr = workspace
    config = yaml.safe_load((MINIMART.parent / "mapping.yaml").read_text(encoding="utf-8"))
    ids = []
    for filename, entry in config["sources"].items():
        lines = (MINIMART / filename).read_bytes().splitlines()
        data = b"\n".join(
            [lines[0]] + [x for x in lines[1:] if b",B," not in x and not x.endswith(b",B")]
        )
        upload = _upload(c, req, filename, data)
        assert upload.status_code == 200, upload.text
        iid = upload.json()["import_id"]
        ids.append(iid)
        confirm = c.put(
            "/api/v1/imports/" + iid + "/mapping",
            headers=admin,
            json=dict(
                entity=entry["entity"],
                source_version=1,
                schema_variant=config["schema_variant"],
                column_mapping=entry["columns"],
            ),
        )
        assert confirm.status_code == 200, confirm.text
    with closing(sqlite3.connect(db)) as conn:
        payments = dict(conn.execute("SELECT provider_txn_id,payment_id FROM payments"))
    actions = []
    for i, amt in enumerate([250000, 200000, 150000, 200000]):
        oid = f"M10{i + 1}"
        pid = payments["MM-TXN-100" if i < 3 else "MM-TXN-101"]
        evidence = [f"EV-{pid}-{oid}"]
        actions.extend(
            [
                ProposedAction(
                    action_id=f"a{i}",
                    tool="allocate_payment",
                    args=dict(payment_id=pid, order_id=oid, amount_vnd=amt),
                    evidence_ids=evidence,
                ),
                ProposedAction(
                    action_id=f"s{i}",
                    tool="update_payment_status",
                    args=dict(order_id=oid, status="Paid"),
                    depends_on=[f"a{i}"],
                    evidence_ids=evidence,
                ),
            ]
        )
    # Controlled faults are injected only in the offline provider response.
    if fault=="wrong_payment":
        actions[-2].args["payment_id"]=payments["MM-TXN-100"]
    if fault=="excess":
        actions[-2].args["amount_vnd"]+=10000
    llm = FakeLLMClient([LLMPlanProposal(actions=actions)])
    monkeypatch.setattr("dataguard.api.routers.runs.create_llm_client", lambda _: llm)
    payload = dict(
        query="Doi soat chi nhanh A",
        branch_ids=["A"],
        import_ids=ids,
        date_start="2026-12-09T00:00:00+07:00",
        date_end_exclusive="2026-12-10T00:00:00+07:00",
    )
    root = "/api/v1/runs"
    headers = {**req, "Idempotency-Key": "demo-1"}
    result = c.post(root, headers=headers, json=payload)
    assert result.status_code == 200, result.text
    run = root + "/" + result.json()["run_id"]
    detail = c.get(run, headers=mgr).json()
    assert detail["status"] == "AWAITING_APPROVAL", detail.get("violations")
    rev=1 if fault=="none" else 2
    assert detail["revision"] == rev
    if rev>1:
        assert detail["repairs"][0]["status"]=="OPTIMAL"
        assert detail["repairs"][0]["edits"][0]["op"]==(
            "REPLACE" if fault=="wrong_payment" else "ADJUST")
        assert not c.get(run + "/plans/1/diff", headers=req).json()["verified"]
    assert c.post(root, headers=headers, json=payload).json() == result.json()
    assert len(llm.calls) == 1
    assert "A101" not in llm.calls[0].user_prompt
    assert c.get(run + f"/plans/{rev}", headers=req).json()["valid"]
    assert c.get(run + f"/plans/{rev}/diff", headers=req).json()["verified"]
    assert c.get(run + "/cases", headers=req).status_code == 200
    rec = c.get(run + "/reconciliation", headers=req).json()
    assert rec["totals"]["matched"] == 4
    assert len(rec["sources"]) == 3
    assert c.get(run + "/evidence/" + rec["rows"][0]["evidence_id"], headers=req).status_code == 200
    assert c.get(run + "/evidence/EV-P100-A101", headers=req).status_code == 404
    assert c.get("/api/v1/approvals/inbox", headers=mgr).json()["awaiting_count"] == 1
    assert c.get("/api/v1/approvals/inbox", headers=req).status_code == 403
    assert c.get(run + "/report", headers=req).json()["basis"] == "SIMULATED_ONLY"
    pack = {"package_hash": detail["package_hash"]}
    decision = c.post(run + "/decision", headers=mgr, json={**pack, "approved": True})
    assert decision.json()["status"] == "APPROVED"
    preview = c.get(run + "/commit-preview", headers=mgr).json()
    assert preview["allocated_vnd"] == 800000
    commit_headers = {**mgr, "Idempotency-Key": preview["idempotency_key"]}
    first = c.post(run + "/commit", headers=commit_headers, json=pack)
    assert first.json()["status"] == "COMMITTED", first.text
    assert c.post(run + "/commit", headers=commit_headers, json=pack).json() == first.json()
    assert c.get(run + "/audit", headers=mgr).json()["chain_valid"]
    report = c.get(run + "/report", headers=req).json()
    assert report["basis"] == "COMMITTED"
    assert report["total_orders_vnd"] == report["total_allocated_vnd"] == 800000
    assert report["total_unresolved_vnd"] == 0
    assert "800000" in c.get(run + "/report?format=markdown", headers=req).json()["markdown"]
    assert c.get(run + "/report/files/execution_plan.json", headers=req).status_code == 200
    assert c.get("/api/v1/dashboard/summary", headers=req).json()["runs_awaiting_approval"] == 0
    assert c.get("/api/v1/activity", headers=req).json()["items"]


def test_empty_plan_with_open_cases_needs_review(workspace, monkeypatch):
    c, _, req, _, _ = workspace
    llm = FakeLLMClient([LLMPlanProposal(actions=[])])
    monkeypatch.setattr("dataguard.api.routers.runs.create_llm_client", lambda _: llm)
    payload = dict(
        query="Doi soat chi nhanh A",
        branch_ids=["A"],
        date_start="2026-12-09T00:00:00+07:00",
        date_end_exclusive="2026-12-10T00:00:00+07:00",
    )
    run = c.post("/api/v1/runs", headers=req, json=payload).json()
    detail = c.get("/api/v1/runs/" + run["run_id"], headers=req).json()
    assert detail["status"] == "NEEDS_REVIEW"
    assert detail["cases"] and detail["unresolved_goals"]
    assert detail["package_hash"] is None
    assert detail["trace"][-1]["event_type"] == "NO_CHANGES_WITH_OPEN_CASES"
