import sqlite3
from contextlib import closing

import pytest

from dataguard.api.schemas import ConfirmMappingRequest
from dataguard.core.policy_model import Principal, Role
from dataguard.core.settings import load_settings
from dataguard.data_engine.mapping import MappingError
from dataguard.data_engine.mapping_store import confirm_mapping, read_mapping, record_import_schema
from dataguard.db.connection import get_connection
from dataguard.db.seed import seed_demo_database

IMPORT = "IMP-POS-001"
ADMIN = Principal(
    user_id="reviewer",
    tenant_id="coffee-001",
    roles=[Role.ADMIN],
    branch_ids=["A", "B", "C"],
    permission_version=1,
)


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "mappings.sqlite"
    seed_demo_database(path, load_settings().resolved_datasets_dir)
    with closing(get_connection(path)) as conn:
        yield conn


def test_seed_and_reconfirm(db):
    for key in ("IMP-POS-001", "IMP-BANK-001", "IMP-STL-001"):
        assert read_mapping(db, key, ADMIN).confirmed_by == "admin_coffee"
    first = read_mapping(db, IMPORT, ADMIN)
    changed = first.mapping.model_copy(update={"schema_variant": "revised"})
    second = confirm_mapping(db, IMPORT, ADMIN, changed)
    assert second.mapping_version == 2
    assert second.confirmed_by == ADMIN.user_id
    assert second.mapping == changed
    assert confirm_mapping(db, IMPORT, ADMIN, changed) == second
    assert read_mapping(db, IMPORT, ADMIN) == second
    assert [
        r[0]
        for r in db.execute(
            "SELECT status FROM mapping_versions WHERE import_id=? ORDER BY version", (IMPORT,)
        )
    ] == ["superseded", "confirmed"]
    assert db.execute("SELECT data_version FROM system_state").fetchone()[0] == 2


@pytest.mark.parametrize("change", [{"tenant_id": "other"}, {"branch_ids": ["A"]}])
def test_scope_applies_to_read_and_confirm(db, change):
    request = read_mapping(db, IMPORT, ADMIN).mapping
    principal = ADMIN.model_copy(update=change)
    with pytest.raises(PermissionError):
        confirm_mapping(db, IMPORT, principal, request)
    with pytest.raises(MappingError):
        read_mapping(db, IMPORT, principal)


def test_admin_role_and_schema_validation(db):
    original = read_mapping(db, IMPORT, ADMIN)
    with pytest.raises(PermissionError):
        confirm_mapping(
            db, IMPORT, ADMIN.model_copy(update={"roles": [Role.REQUESTER]}), original.mapping
        )
    invalid = original.mapping.model_copy(update={"column_mapping": {"order_id": "absent"}})
    with pytest.raises(MappingError):
        confirm_mapping(db, IMPORT, ADMIN, invalid)
    assert read_mapping(db, IMPORT, ADMIN) == original


def test_new_source_version_invalidates_old_confirmation(db):
    old = read_mapping(db, IMPORT, ADMIN).mapping
    digest = db.execute("SELECT file_sha256 FROM imports WHERE import_id=?", (IMPORT,)).fetchone()[
        0
    ]
    columns = [*old.column_mapping.values(), "other"]
    db.execute("BEGIN IMMEDIATE")
    with db:
        assert (
            record_import_schema(
                db, IMPORT, file_sha256=digest, columns=columns, branch_ids=ADMIN.branch_ids
            )
            == 2
        )
    with pytest.raises(MappingError):
        read_mapping(db, IMPORT, ADMIN)
    with pytest.raises(MappingError, match="stale"):
        confirm_mapping(db, IMPORT, ADMIN, old)
    new = ConfirmMappingRequest(**(old.model_dump() | {"source_version": 2}))
    assert confirm_mapping(db, IMPORT, ADMIN, new).mapping.source_version == 2
    db.execute("BEGIN IMMEDIATE")
    with db:
        record_import_schema(db, IMPORT, file_sha256=digest, columns=columns, branch_ids=[])
    with pytest.raises(PermissionError):
        confirm_mapping(db, IMPORT, ADMIN, new)


def test_reseed_restores_legacy_history_only_once(db):
    # Reproduce the old seed state: confirmed import metadata with no schema/history.
    path = db.execute("PRAGMA database_list").fetchone()["file"]
    with db:
        db.execute("DROP TABLE import_schemas")
        db.execute("DELETE FROM schema_migrations WHERE filename IN "
            "('0002_import_schemas.sql','0005_import_header_row.sql')")
        db.execute("DELETE FROM mapping_versions")
    for _ in range(2):
        seed_demo_database(path, load_settings().resolved_datasets_dir)
    assert db.execute("SELECT count(*) FROM mapping_versions").fetchone()[0] == 3
    assert read_mapping(db, IMPORT, ADMIN).mapping_version == 1
    assert db.execute("SELECT data_version FROM system_state").fetchone()[0] == 2


def test_failed_update_preserves_last_confirmed_mapping(db):
    first = read_mapping(db, IMPORT, ADMIN)
    db.execute("""CREATE TEMP TRIGGER abort_import_update BEFORE UPDATE ON imports
                  BEGIN SELECT RAISE(ABORT, 'controlled test failure'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="controlled test failure"):
        confirm_mapping(
            db, IMPORT, ADMIN, first.mapping.model_copy(update={"schema_variant": "revised"})
        )
    assert read_mapping(db, IMPORT, ADMIN) == first
    assert (
        db.execute("SELECT COUNT(*) FROM mapping_versions WHERE import_id=?", (IMPORT,)).fetchone()[
            0
        ]
        == 1
    )
