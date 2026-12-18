"""Imports API end to end on a seeded DB with real demo sessions."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path

import openpyxl
import pytest
from fastapi.testclient import TestClient

from dataguard.api.app import create_app
from dataguard.core.settings import load_settings
from dataguard.data_engine.intake import raw_store_dir
from dataguard.db.connection import get_connection
from dataguard.db.seed import seed_demo_database

PASSWORD = "dataguard-demo-2026"
MINIMART = load_settings().resolved_datasets_dir / "minimart_001" / "raw"
ORDERS = (MINIMART / "don_hang_pos.csv").read_bytes()
ORDER_MAPPING = {
    "order_id": "ma_don_hang",
    "branch_id": "ma_chi_nhanh",
    "order_date": "ngay_ban",
    "amount_vnd": "tong_tien_vnd",
    "currency": "don_vi_tien",
    "payment_status": "trang_thai_tt",
}


@pytest.fixture()
def api(tmp_path: Path):
    settings = load_settings()
    db = tmp_path / "api.sqlite"
    seed_demo_database(db, settings.resolved_datasets_dir, reset=True, allowed_reset_root=tmp_path)
    client = TestClient(create_app(load_settings(db_path=db)))

    def login(username: str) -> dict[str, str]:
        res = client.post("/api/v1/session", json={"username": username, "password": PASSWORD})
        assert res.status_code == 200, res.text
        return {"Authorization": f"Bearer {res.json()['access_token']}"}

    return client, login, db


def _upload(client, headers, name: str, data: bytes, source_type: str = "csv", **form):
    return client.post(
        "/api/v1/imports",
        headers=headers,
        files={"file": (name, data)},
        data={"source_type": source_type, **form},
    )


def test_upload_preview_confirm_materialize_flow(api) -> None:
    client, login, db = api
    admin = login("admin")
    res = _upload(client, admin, "don_hang_pos.csv", ORDERS)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["file_sha256"] == hashlib.sha256(ORDERS).hexdigest()
    assert (body["row_count"], body["mapping_status"], body["warnings"]) == (5, "pending", [])
    import_id = body["import_id"]
    assert _upload(client, admin, "don_hang_pos.csv", ORDERS).json()["import_id"] == import_id

    meta = client.get(f"/api/v1/imports/{import_id}", headers=admin).json()
    assert (meta["uploaded_by"], meta["schema_variant"]) == ("admin_coffee", "unmapped")

    preview = client.get(f"/api/v1/imports/{import_id}/schema", headers=admin).json()
    assert preview["source_version"] == 1
    assert preview["detected_columns"][0] == "ma_don_hang"
    assert preview["warnings"] == ["entity inferred as orders; pass ?entity= to choose"]
    assert len(preview["sample_rows"]) == 5
    proposed = {p["canonical_field"]: p["source_column"] for p in preview["proposed_mapping"]}
    assert proposed == ORDER_MAPPING

    payload = {
        "source_version": 1,
        "schema_variant": "minimart_001_v1",
        "entity": "orders",
        "column_mapping": ORDER_MAPPING,
    }
    accountant = login("accountant_a")
    url = f"/api/v1/imports/{import_id}/mapping"
    assert client.put(url, headers=accountant, json=payload).status_code == 403
    confirmed = client.put(url, headers=admin, json=payload)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["mapping_version"] == 1
    assert client.put(url, headers=admin, json=payload).json()["mapping_version"] == 1
    stale = client.put(url, headers=admin, json={**payload, "source_version": 2})
    assert stale.status_code == 409

    conn = get_connection(db, read_only=True)
    rows = conn.execute(
        "SELECT row_number, branch_id FROM source_records WHERE import_id=? ORDER BY row_number",
        (import_id,),
    ).fetchall()
    conn.close()
    assert [tuple(r) for r in rows] == [(2, "A"), (3, "A"), (4, "A"), (5, "A"), (6, "B")]
    blob = raw_store_dir(db) / body["file_sha256"]
    assert blob.read_bytes() == ORDERS


def test_scope_and_role_are_enforced_by_the_server(api) -> None:
    client, login, _ = api
    assert _upload(client, {}, "x.csv", ORDERS).status_code == 401
    branch_c = login("accountant_c")
    assert _upload(client, branch_c, "don_hang_pos.csv", ORDERS).status_code == 403
    import_id = _upload(client, login("accountant_a"), "don_hang_pos.csv", ORDERS).json()[
        "import_id"
    ]
    assert client.get(f"/api/v1/imports/{import_id}", headers=branch_c).status_code == 404
    assert client.get(f"/api/v1/imports/{import_id}/schema", headers=branch_c).status_code == 404
    approver = login("manager_a")  # approver role cannot upload
    assert _upload(client, approver, "y.csv", ORDERS).status_code == 403


def test_import_listing_scopes_before_filtering_and_paging(api) -> None:
    client, login, _ = api
    path = "/api/v1/imports"
    assert client.get(path).status_code == 401
    accountant = login("accountant_a")
    for name in ("one.csv", "two.csv"):
        uploaded = _upload(client, accountant, name, ORDERS)
        assert uploaded.status_code == 200
    query = {"status": "pending", "limit": 1}
    first = client.get(path, params=query, headers=accountant).json()
    assert first["next_cursor"] == first["items"][0]["import_id"]
    second = client.get(
        path, params={**query, "cursor": first["next_cursor"]}, headers=accountant
    ).json()
    assert {first["items"][0]["filename"], second["items"][0]["filename"]} == {
        "one.csv", "two.csv"
    }
    assert second["next_cursor"] is None
    manager = login("manager_a")
    filtered = client.get(path, params=query, headers=manager).json()
    assert filtered == {"items": [], "next_cursor": None}


@pytest.mark.parametrize(
    ("data", "fragment"),
    [
        (b"ma_don_hang,ma_chi_nhanh\nM1,A\nM2\n", "ROW_WIDTH_MISMATCH"),
        (b"ma_don_hang,ma_chi_nhanh\nM1,Z\n", "unknown branch"),
        (b"ma_don_hang,tong_tien_vnd\nM1,1\n", "exactly one branch column"),
        (b"ma_don_hang,ma_chi_nhanh\nM1,\n", "row 2 has no valid branch"),
    ],
)
def test_malformed_or_unscoped_sources_fail_clearly(api, data: bytes, fragment: str) -> None:
    client, login, _ = api
    res = _upload(client, login("admin"), "bad.csv", data)
    assert res.status_code == 422
    assert fragment in res.json()["message"]


def test_xlsx_upload_reports_loader_warnings_and_needs_table_choice(api) -> None:
    client, login, _ = api
    book = openpyxl.Workbook()
    book.active.title = "Orders"
    for line in ORDERS.decode().splitlines():
        book.active.append([None, *line.split(",")])
    book.create_sheet("Notes").append(["memo"])
    buffer = io.BytesIO()
    book.save(buffer)
    admin = login("admin")
    res = _upload(client, admin, "orders.xlsx", buffer.getvalue(), "xlsx")
    assert res.status_code == 422 and "table_name" in res.json()["message"]
    res = _upload(client, admin, "orders.xlsx", buffer.getvalue(), "xlsx", table_name="Orders")
    assert res.status_code == 200, res.text
    assert res.json()["warnings"] == ["table 'Orders': 1 empty column(s) ignored"]


def test_seeded_import_preview_has_no_samples_but_keeps_mapping(api) -> None:
    client, login, _ = api
    admin = login("admin")
    preview = client.get("/api/v1/imports/IMP-BANK-001/schema?entity=payments", headers=admin)
    assert preview.status_code == 200
    body = preview.json()
    assert body["sample_rows"] == []
    assert "no sample rows" in body["warnings"][-1]
    assert client.get("/api/v1/imports/IMP-NOPE", headers=admin).status_code == 404
