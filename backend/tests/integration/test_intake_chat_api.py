"""Intake chat over HTTP: scope, privacy, raw retention and the way into a run."""

from __future__ import annotations

import io
import json
from contextlib import closing
from datetime import datetime
from pathlib import Path

import openpyxl
import pytest
from fastapi.testclient import TestClient

from dataguard.api.app import create_app
from dataguard.core.policy_model import Principal
from dataguard.core.settings import load_settings
from dataguard.data_engine.selection import resolve_selection
from dataguard.db.connection import get_connection
from dataguard.db.seed import seed_demo_database
from dataguard.db.seed_figma import seed_figma_demo_database

CHAT = "/api/v1/intake/sessions"
MINIMART = load_settings().resolved_datasets_dir / "minimart_001" / "raw"
SOURCES = {
    "orders": "don_hang_pos.csv",
    "payments": "sao_ke_ngan_hang.csv",
    "settlement_records": "bang_ke_quyet_toan.csv",
}
HEADER = "order_id,branch_id,order_date,amount_vnd,currency,payment_status\n"
BRANCH_C = (HEADER + "Z1,C,2026-12-09T09:15:00+07:00,1000,VND,Pending\n").encode()


@pytest.fixture()
def api(tmp_path: Path):
    db = tmp_path / "chat.sqlite"
    seed_demo_database(
        db, load_settings().resolved_datasets_dir, reset=True, allowed_reset_root=tmp_path
    )
    client = TestClient(create_app(load_settings(db_path=db)))

    def login(username: str) -> dict[str, str]:
        res = client.post(
            "/api/v1/session", json={"username": username, "password": "dataguard-demo-2026"}
        )
        return {"Authorization": f"Bearer {res.json()['access_token']}"}

    return client, login, db


def _start(client, headers) -> str:
    return client.post(CHAT, headers=headers).json()["session_id"]


def _send(client, headers, sid: str, files: dict[str, bytes], **form):
    return client.post(
        f"{CHAT}/{sid}/messages",
        headers=headers,
        data={"content": "Đối soát giúp tôi", **form},
        files=[("files", item) for item in files.items()],
    )


def _confirmed_imports(client, user, admin) -> list[str]:
    sid = _start(client, user)
    files = {name: (MINIMART / name).read_bytes() for name in SOURCES.values()}
    sent = _send(client, user, sid, files)
    assert sent.status_code == 200, sent.text
    session = sent.json()["session"]
    assert session["messages"][0]["content"] == "Đối soát giúp tôi"
    assert [f["branch_ids"] for f in session["files"]] == [["A", "B"], ["A", "B"], ["A"]]
    assert session["files"][0]["branch_column"] == "ma_chi_nhanh"
    assert session["files"][0]["size_bytes"] == len(files["don_hang_pos.csv"])

    submitted = client.post(f"{CHAT}/{sid}/submit", headers=user)
    assert submitted.status_code == 200, submitted.text
    ids = submitted.json()["import_ids"]
    assert client.post(f"{CHAT}/{sid}/submit", headers=user).json()["import_ids"] == ids
    for import_id, entity in zip(ids, SOURCES, strict=True):
        path = f"/api/v1/imports/{import_id}"
        schema = client.get(f"{path}/schema?entity={entity}", headers=admin).json()
        assert schema["sample_rows"]
        confirmed = client.put(
            f"{path}/mapping",
            headers=admin,
            json={
                "source_version": schema["source_version"],
                "schema_variant": "minimart",
                "entity": entity,
                "column_mapping": {
                    p["canonical_field"]: p["source_column"] for p in schema["proposed_mapping"]
                },
            },
        )
        assert confirmed.status_code == 200, confirmed.text

    return ids


def test_chat_files_can_be_confirmed_and_selected_for_one_branch(api) -> None:
    client, login, db = api
    ids = _confirmed_imports(client, login("accountant_a"), login("admin"))
    start = datetime.fromisoformat("2026-12-09T00:00:00+07:00")
    end = datetime.fromisoformat("2026-12-10T00:00:00+07:00")

    def select(principal_branches: list[str], run_branches: list[str]) -> dict:
        principal = Principal(
            user_id="acc_branch_ab",
            tenant_id="coffee-001",
            roles=["requester"],
            branch_ids=principal_branches,
            permission_version=1,
        )
        with closing(get_connection(db)) as conn:
            return resolve_selection(conn, principal, ids, run_branches, start, end)

    # The files hold branches A and B; a run for A must not see B's rows.
    assert select(["A", "B"], ["A"])["orders"] == ["M101", "M102", "M103", "M104"]
    assert "M201" in select(["A", "B"], ["A", "B"])["orders"]
    with pytest.raises(ValueError, match="Unavailable import"):
        select(["A"], ["A"])


def test_file_outside_scope_is_refused_and_nothing_is_stored(api) -> None:
    client, login, db = api
    user = login("accountant_a")
    sid = _start(client, user)
    good = (MINIMART / "don_hang_pos.csv").read_bytes()
    res = _send(client, user, sid, {"ok.csv": good, "c.csv": BRANCH_C})
    assert res.status_code == 403
    session = client.get(f"{CHAT}/{sid}", headers=user).json()
    assert (session["files"], session["messages"]) == ([], [])
    assert not [p for p in db.parent.rglob("*.csv")]
    no_branch = _send(client, user, sid, {"x.csv": b"ma_don,tong_tien\nM1,2\n"})
    assert no_branch.status_code == 422
    assert "exactly one branch column" in no_branch.json()["message"]
    other = _send(client, user, sid, {"jobs.csv": b"cong_ty,vi_tri\nX,Y\n"})
    assert other.status_code == 422
    assert "no order, payment or settlement columns" in other.json()["message"]


def test_submit_rechecks_scope_of_staged_files(api) -> None:
    client, login, db = api
    owner = login("accountant_c")
    sid = _start(client, owner)
    assert _send(client, owner, sid, {"c.csv": BRANCH_C}).status_code == 200
    with closing(get_connection(db)) as conn, conn:  # a session staged before the scope changed
        raw = conn.execute(
            "SELECT session_json FROM intake_sessions WHERE session_id=?", (sid,)
        ).fetchone()[0]
        data = {**json.loads(raw), "user_id": "acc_branch_ab"}
        conn.execute(
            "UPDATE intake_sessions SET user_id='acc_branch_ab', session_json=? WHERE session_id=?",
            (json.dumps(data), sid),
        )
    assert client.post(f"{CHAT}/{sid}/submit", headers=login("accountant_a")).status_code == 403


def test_chat_is_private_to_its_owner(api) -> None:
    client, login, _ = api
    sid = _start(client, login("accountant_a"))
    for username in ("accountant_c", "admin"):
        other = login(username)
        assert client.get(f"{CHAT}/{sid}", headers=other).status_code == 404
        assert _send(client, other, sid, {}).status_code == 404
        assert client.post(f"{CHAT}/{sid}/submit", headers=other).status_code == 404


def test_resent_message_is_stored_once(api) -> None:
    client, login, _ = api
    user = login("accountant_a")
    sid = _start(client, user)
    files = {"o.csv": (MINIMART / "don_hang_pos.csv").read_bytes()}
    first = _send(client, user, sid, files, client_message_id="msg-1").json()
    again = _send(client, user, sid, files, client_message_id="msg-1").json()
    assert again["message"] == first["message"]
    assert len(again["session"]["messages"]) == 2 and len(again["session"]["files"]) == 1


def test_workbook_with_several_sheets_imports_the_one_shown(api) -> None:
    client, login, _ = api
    user = login("accountant_a")
    book = openpyxl.Workbook()
    book.active.title = "Orders"
    rows = [HEADER.strip().split(","), ["Z1", "A", "2026-12-09T09:15:00+07:00", 1, "VND", "Paid"]]
    for row in rows:
        book.active.append(row)
    book.create_sheet("Notes").append(["memo"])
    data = io.BytesIO()
    book.save(data)
    sid = _start(client, user)
    sent = _send(client, user, sid, {"o.xlsx": data.getvalue()}).json()
    assert sent["session"]["files"][0]["sheet"] == "Orders"
    assert "bỏ qua Notes" in sent["message"]["content"]
    assert client.post(f"{CHAT}/{sid}/submit", headers=user).status_code == 200


def test_offline_planner_takes_chat_files_to_a_committed_run(tmp_path: Path) -> None:
    """DATAGUARD_LLM_PROVIDER=fixed over HTTP: chat, mapping, run, approval, commit, report."""
    db = tmp_path / "offline.sqlite"
    seed_figma_demo_database(db)
    with TestClient(create_app(load_settings(db_path=db, llm_provider="fixed"))) as client:

        def login(username: str) -> dict[str, str]:
            res = client.post(
                "/api/v1/session", json={"username": username, "password": "dataguard-demo-2026"}
            )
            return {"Authorization": f"Bearer {res.json()['access_token']}"}

        user, manager = login("accountant_a"), login("manager_a")
        body = {
            "query": "Đối soát chi nhánh A",
            "branch_ids": ["A"],
            "import_ids": _confirmed_imports(client, user, login("admin")),
            "date_start": "2026-12-09T00:00:00+07:00",
            "date_end_exclusive": "2026-12-10T00:00:00+07:00",
        }

        def run() -> dict:
            res = client.post("/api/v1/runs", headers=user, json=body)
            assert res.status_code == 200, res.text
            return client.get(f"/api/v1/runs/{res.json()['run_id']}", headers=user).json()

        first = run()
        assert first["status"] == "AWAITING_APPROVAL", first["violations"]
        path = f"/api/v1/runs/{first['run_id']}"
        plan = client.get(f"{path}/plans/1", headers=user).json()
        assert plan["smt"] is None  # no solver comparison ran, so no verdict is claimed
        pack = {"package_hash": first["package_hash"]}
        decision = client.post(f"{path}/decision", headers=manager, json={**pack, "approved": True})
        assert decision.status_code == 200, decision.text
        commit = client.post(
            f"{path}/commit", headers={**manager, "Idempotency-Key": "offline-1"}, json=pack
        ).json()
        assert commit["status"] == "COMMITTED", commit
        report = client.get(f"{path}/report", headers=user).json()
        assert (report["basis"], report["total_allocated_vnd"]) == ("COMMITTED", 800_000)
        assert report["total_unresolved_vnd"] == 0

        assert run()["status"] == "NOTHING_TO_DO"


def _vietnamese_workbook() -> bytes:
    book = openpyxl.Workbook()
    book.active.title = "Ghi chú"
    book.active.append(["memo", "x"])
    sheet = book.create_sheet("Đơn hàng")
    for row in [
        ["BÁO CÁO BÁN HÀNG"],
        ["Số đơn", 2],
        [],
        ["Mã đơn", "Chi nhánh", "Ngày đặt", "Tổng tiền", "Trạng thái"],
        ["V1", "A", "05/12/2026", "250.000đ", "Đã thanh toán"],
        ["V2", "A", datetime(2026, 12, 9, 9, 15), 1200000, "Ghi nợ"],
        ["Tổng cộng", None, None, "1.450.000", None],
    ]:
        sheet.append(row)
    data = io.BytesIO()
    book.save(data)
    return data.getvalue()


def test_vietnamese_report_is_read_only_the_way_the_admin_confirms(api) -> None:
    client, login, db = api
    user, admin = login("accountant_a"), login("admin")
    sid = _start(client, user)
    sent = _send(client, user, sid, {"bao_cao.xlsx": _vietnamese_workbook()})
    assert sent.status_code == 200, sent.text
    file = sent.json()["session"]["files"][0]
    assert (file["sheet"], file["header_row"], file["row_count"]) == ("Đơn hàng", 4, 2)
    assert (file["sheets"], file["period_start"]) == (["Ghi chú", "Đơn hàng"], None)

    # The choice can be corrected, and a choice that does not work changes nothing.
    url = f"{CHAT}/{sid}/files/{file['file_id']}"
    assert client.patch(url, headers=user, json={"sheet": "Ghi chú"}).status_code == 422
    assert client.patch(url, headers=user, json={"header_row": 2}).status_code == 422
    assert client.patch(url, headers=login("accountant_c"), json={}).status_code == 404
    kept = client.patch(url, headers=user, json={"header_row": 4}).json()["files"]
    assert kept == [file]

    import_id = client.post(f"{CHAT}/{sid}/submit", headers=user).json()["import_ids"][0]
    assert client.patch(url, headers=user, json={"header_row": 4}).status_code == 409
    schema = client.get(f"/api/v1/imports/{import_id}/schema", headers=admin).json()
    assert (schema["table_name"], schema["header_row"]) == ("Đơn hàng", 4)
    assert schema["value_proposal"] == {
        "amount_format": "dot",
        "date_format": None,
        "status_values": {"Đã thanh toán": "Paid", "Ghi nợ": None},
        "needs_default_currency": True,
        "total_rows": [7],
    }
    rules = {
        "amount_format": "dot",
        "date_format": "dmy",
        "status_map": {"Đã thanh toán": "Paid", "Ghi nợ": "Pending"},
        "default_currency": "VND",
        "skipped_rows": [7],
    }
    body = {
        "source_version": schema["source_version"],
        "schema_variant": "vn_report",
        "entity": "orders",
        "column_mapping": {
            p["canonical_field"]: p["source_column"] for p in schema["proposed_mapping"]
        },
    }

    def confirm(**change):
        payload = {**body, "value_rules": {**rules, **change}}
        return client.put(f"/api/v1/imports/{import_id}/mapping", headers=admin, json=payload)

    assert confirm(skipped_rows=[6, 7]).status_code == 422  # a real order cannot be dropped
    total = confirm(skipped_rows=[])
    assert total.json()["message"].startswith("row 7, branch_id")
    assert confirm(status_map={}).json()["message"].startswith("row 5, payment_status")
    assert confirm().status_code == 200
    assert confirm().json()["mapping_version"] == 1
    with closing(get_connection(db, read_only=True)) as conn:
        orders = conn.execute(
            "SELECT order_id, order_date, amount_vnd, currency, payment_status FROM orders "
            "WHERE order_id LIKE 'V%' ORDER BY order_id"
        ).fetchall()
    assert [tuple(o) for o in orders] == [
        ("V1", "2026-12-04T17:00:00+00:00", 250000, "VND", "Paid"),
        ("V2", "2026-12-09T02:15:00+00:00", 1200000, "VND", "Pending"),
    ]


def test_uploader_can_correct_the_sheet_until_it_is_confirmed(api) -> None:
    client, login, _ = api
    user = login("accountant_a")
    rows = [HEADER.strip().split(","), ["Z1", "A", "2026-12-09", 1, "VND", "Paid"]]
    book = openpyxl.Workbook()
    book.active.title = "T11"
    other = book.create_sheet("T12")
    for row in rows:
        book.active.append(row)
        other.append(row)
    other.append(["Z2", "B", "2026-12-09", 1, "VND", "Paid"])
    data = io.BytesIO()
    book.save(data)

    def upload(who, table: str):
        return client.post(
            "/api/v1/imports",
            headers=who,
            data={"source_type": "xlsx", "table_name": table},
            files={"file": ("o.xlsx", data.getvalue())},
        )

    first = upload(user, "T11").json()
    second = upload(user, "T12").json()
    assert second["import_id"] == first["import_id"]
    assert (first["row_count"], second["row_count"]) == (1, 2)
    schema = client.get(f"/api/v1/imports/{first['import_id']}/schema", headers=user).json()
    assert (schema["source_version"], schema["table_name"]) == (2, "T12")
    assert upload(login("admin"), "T11").status_code == 409  # someone else's upload stays as is


def test_history_lists_only_own_conversations_with_messages(api) -> None:
    client, login, _ = api
    user = login("accountant_a")
    assert client.get(CHAT).status_code == 401
    _start(client, user)  # opened but never used
    first, second = _start(client, user), _start(client, user)
    _send(client, user, first, {})
    orders = (MINIMART / "don_hang_pos.csv").read_bytes()
    _send(client, user, second, {"o.csv": orders}, content="")
    items = client.get(CHAT, headers=user).json()["items"]
    assert [(i["session_id"], i["title"]) for i in items] == [
        (second, "o.csv"),
        (first, "Đối soát giúp tôi"),
    ]
    assert len(client.get(f"{CHAT}?limit=1", headers=user).json()["items"]) == 1
    for other in ("accountant_c", "admin"):
        assert client.get(CHAT, headers=login(other)).json()["items"] == []
