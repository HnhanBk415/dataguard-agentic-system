"""Reconciliations larger than one plan's policy budget: consecutive runs, honest totals."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dataguard.api.app import create_app
from dataguard.api.routers import runs as runs_router
from dataguard.core.policy_model import CumulativeBudget
from dataguard.core.settings import load_settings
from dataguard.db.seed_figma import seed_figma_demo_database
from dataguard.planner.batching import select_batch

RUNS = "/api/v1/runs"


@pytest.fixture()
def api(tmp_path: Path):
    db = tmp_path / "large.sqlite"
    seed_figma_demo_database(db)
    with TestClient(create_app(load_settings(db_path=db, llm_provider="fixed"))) as client:

        def login(username: str) -> dict[str, str]:
            res = client.post(
                "/api/v1/session", json={"username": username, "password": "dataguard-demo-2026"}
            )
            return {"Authorization": f"Bearer {res.json()['access_token']}"}

        yield client, login


def _import(client, login, count: int) -> dict:
    """`count` orders of 1,000 VND, each paid by its own transaction, as a run request."""
    when = [f"2026-12-09T{8 + i // 60:02}:{i % 60:02}:00+07:00" for i in range(count)]
    orders = "order_id,branch_id,order_date,amount_vnd,currency,payment_status\n" + "".join(
        f"X{i:04},A,{at},1000,VND,Pending\n" for i, at in enumerate(when)
    )
    payments = (
        "provider_id,provider_txn_id,branch_scope,amount_vnd,currency,status,occurred_at,"
        "reference_note\n"
    ) + "".join(
        f"VCB,T{i:04},A,1000,VND,Confirmed,{at},Don X{i:04}\n" for i, at in enumerate(when)
    )
    user, admin = login("accountant_a"), login("admin")
    ids = []
    for entity, text in (("orders", orders), ("payments", payments)):
        uploaded = client.post(
            "/api/v1/imports",
            headers=user,
            data={"source_type": "csv"},
            files={"file": (f"{entity}.csv", text)},
        ).json()
        path = f"/api/v1/imports/{uploaded['import_id']}"
        schema = client.get(f"{path}/schema?entity={entity}", headers=admin).json()
        confirmed = client.put(
            f"{path}/mapping",
            headers=admin,
            json={
                "source_version": schema["source_version"],
                "schema_variant": "large",
                "entity": entity,
                "column_mapping": {
                    p["canonical_field"]: p["source_column"] for p in schema["proposed_mapping"]
                },
            },
        )
        assert confirmed.status_code == 200, confirmed.text
        ids.append(uploaded["import_id"])
    return {
        "query": "Đối soát chi nhánh A",
        "branch_ids": ["A"],
        "import_ids": ids,
        "date_start": "2026-12-09T00:00:00+07:00",
        "date_end_exclusive": "2026-12-10T00:00:00+07:00",
    }


def test_consecutive_runs_settle_every_order_within_the_policy_limit(api) -> None:
    client, login = api
    user, manager = login("accountant_a"), login("manager_a")
    created = client.post(RUNS, headers=user, json=_import(client, login, 120)).json()
    settled: set[str] = set()
    remaining = []
    while True:
        path = f"{RUNS}/{created['run_id']}"
        run = client.get(path, headers=user).json()
        assert run["status"] == "AWAITING_APPROVAL", run["violations"]
        assert len(run["plan"]["actions"]) <= 50
        assert len(run["cases"]) == 120 - len(settled)  # findings always cover everything
        orders = {c["pk"] for c in run["diff"] if c["table"] == "orders"}
        assert not orders & settled
        settled |= orders
        remaining.append(run["remaining_order_count"])
        assert run["unresolved_vnd"] == remaining[-1] * 1000

        pack = {"package_hash": run["package_hash"]}
        assert client.post(f"{path}/retry", headers=user).status_code == 409  # not committed yet
        decision = client.post(f"{path}/decision", headers=manager, json={**pack, "approved": True})
        assert decision.status_code == 200, decision.text
        commit = client.post(
            f"{path}/commit", headers={**manager, "Idempotency-Key": path}, json=pack
        ).json()
        if not remaining[-1]:
            assert commit["status"] == "COMMITTED"
            assert client.post(f"{path}/retry", headers=user).status_code == 409
            break
        assert commit["status"] == "PARTIAL_COMPLETED"
        assert client.post(f"{path}/retry", headers=manager).status_code == 403
        created = client.post(f"{path}/retry", headers=user).json()
        assert created["parent_run_id"] == run["run_id"]
        # A second click opens the same continuation.
        again = client.post(f"{path}/retry", headers=user).json()
        assert again["run_id"] == created["run_id"]
    assert remaining == [95, 70, 45, 20, 0]
    assert len(settled) == 120


def test_more_records_than_can_be_read_is_said_openly(api, monkeypatch) -> None:
    client, login = api
    body = _import(client, login, 120)
    monkeypatch.setattr(runs_router, "MAX_READ_CALLS", 7)  # one page of 100
    user = login("accountant_a")
    created = client.post(RUNS, headers=user, json=body).json()
    run = client.get(f"{RUNS}/{created['run_id']}", headers=user).json()
    assert (run["status"], run["package_hash"]) == ("NEEDS_REVIEW", None)
    assert run["clarifications"][0]["code"] == "TOO_MANY_RECORDS"


def _order(order_id: str, amount: int, status: str = "Pending") -> dict:
    return {"order_id": order_id, "amount_vnd": amount, "payment_status": status}


def _link(payment: str, order: str, left: int, had: int = 0) -> dict:
    return {
        "payment_id": payment,
        "order_id": order,
        "remaining_bound_vnd": left,
        "existing_allocated_vnd": had,
    }


def test_batch_respects_every_limit_and_never_divides_an_order() -> None:
    orders = [_order("O1", 100), _order("O2", 100), _order("O3", 100), _order("O4", 5)]
    links = [
        _link("P1", "O1", 100),
        _link("P2", "O2", 60),
        _link("P3", "O2", 40),
        _link("P4", "O3", 100),
    ]

    def pick(**limits: int) -> tuple[list[str], list[str]]:
        return select_batch(orders, links, CumulativeBudget(**limits))

    assert pick() == (["O1", "O2", "O3"], [])  # O4 has no evidence, so no run can settle it
    assert pick(max_operations=4) == (["O1", "O3"], ["O2"])  # O2 needs three operations
    assert pick(max_gross_allocation_vnd=199) == (["O1"], ["O2", "O3"])
    assert pick(max_affected_records=6) == (["O1", "O3"], ["O2"])
    assert pick(max_operations=1) == (["O1"], ["O2", "O3"])  # policy will explain the refusal


def test_batch_counts_status_only_work_and_skips_finished_orders() -> None:
    orders = [_order("O1", 100), _order("O2", 100, "Paid"), _order("O3", 100, "Partial")]
    links = [_link("P1", "O1", 0, 100), _link("P2", "O2", 0, 100), _link("P3", "O3", 0, 50)]
    assert select_batch(orders, links, CumulativeBudget()) == (["O1"], [])
