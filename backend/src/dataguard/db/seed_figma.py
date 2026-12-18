"""Canonical Figma demo seed (PDF §5: run_7f3a2c + 4 status runs)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dataguard.core.base import canonical_json, sha256_canonical
from dataguard.core.evidence import (
    EvidenceEligibility,
    EvidenceRelation,
    ProvenanceEdgeType,
    ProvenanceNodeType,
    SourceLocator,
)
from dataguard.core.execution import (
    CommitReceipt,
    DiscrepancyCaseSummary,
    RunOutcome,
    RunStageInfo,
    RunStatus,
    TraceEvent,
)
from dataguard.core.violation import Violation, ViolationCode, ViolationSeverity, ViolationStage
from dataguard.db.connection import get_connection
from dataguard.db.migrations import apply_migrations
from dataguard.db.seed import DEMO_TENANT_ID, _ensure_safe_reset_path

FIGMA_DB_ID = "dataguard-figma-demo"
FIGMA_SEED_TS = "2026-11-30T10:30:00+00:00"
FIGMA_DATA_VERSION = 41


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _seed_auxiliary_runs(conn: sqlite3.Connection) -> None:
    """Seed the 4 auxiliary status runs from PDF §5 (run_5d02, run_7f40, run_4c77, run_6b19)."""
    ts_oct = datetime(2026, 11, 2, 11, 10, tzinfo=UTC)
    ts_nov = datetime(2026, 11, 28, 9, 15, tzinfo=UTC)

    aux_runs: list[tuple[str, str, RunOutcome, dict[str, Any], dict[str, Any]]] = [
        (
            "run_5d02",
            "accountant_a",
            RunOutcome(
                run_id="run_5d02",
                status=RunStatus.SAFE_STOP,
                revision=1,
                violations=[
                    Violation(
                        code=ViolationCode.BUDGET_EXCEEDED,
                        stage=ViolationStage.POLICY,
                        severity=ViolationSeverity.HARD,
                        rule_id="R-BUDGET-03",
                        repairable=False,
                        sanitized_detail=(
                            "Hoàn tiền tháng 10 vượt hạn mức 2.400.000 ₫ (R-BUDGET-03); "
                            "solver hết giờ."
                        ),
                    )
                ],
                trace=[
                    TraceEvent(
                        event_id="evt-5d02-1",
                        run_id="run_5d02",
                        seq=1,
                        stage="REPAIR",
                        event_type="EPCR_TIMEOUT",
                        actor_id="accountant_a",
                        timestamp=ts_nov,
                        payload={"message": "Vượt hạn mức R-BUDGET-03 (2.400.000 ₫), dừng an toàn"},
                    )
                ],
                stages=[
                    RunStageInfo(
                        name="prepare",
                        label="Chuẩn bị",
                        status="DONE",
                        actor="accountant_a",
                        at=ts_nov,
                    ),
                    RunStageInfo(
                        name="safe_stop",
                        label="Dừng an toàn",
                        status="FAILED",
                        actor="system",
                        at=ts_nov,
                    ),
                ],
            ),
            {
                "query": "Đối soát hoàn tiền tháng 10 chi nhánh A",
                "branch_ids": ["A"],
                "date_start": "2026-10-01T00:00:00+07:00",
                "date_end_exclusive": "2026-11-01T00:00:00+07:00",
                "allow_partial_completion": False,
            },
            {
                "sources": [],
                "orders": {"A090": 2_400_000},
                "payments": {"P090": 2_400_000},
                "links": [],
                "evidence": [],
                "baseline_allocated": 0,
            },
        ),
        (
            "run_7f40",
            "accountant_a",
            RunOutcome(
                run_id="run_7f40",
                status=RunStatus.NEEDS_REVIEW,
                revision=0,
                clarifications=[
                    {
                        "field": "branch_ids",
                        "message": "Yêu cầu ghi 'các chi nhánh' chưa chỉ rõ mã chi nhánh cụ thể.",
                    },
                    {
                        "field": "date_range",
                        "message": "Cần xác nhận khoảng ngày chính xác thay cho 'tháng trước'.",
                    },
                ],
                trace=[
                    TraceEvent(
                        event_id="evt-7f40-1",
                        run_id="run_7f40",
                        seq=1,
                        stage="PLANNER",
                        event_type="CLARIFICATION_REQUIRED",
                        actor_id="accountant_a",
                        timestamp=ts_nov,
                        payload={
                            "clarifications": [
                                {
                                    "field": "branch_ids",
                                    "message": "Chưa chỉ rõ chi nhánh cụ thể.",
                                },
                                {
                                    "field": "date_range",
                                    "message": "Cần xác nhận khoảng ngày cụ thể.",
                                },
                            ]
                        },
                    )
                ],
                stages=[
                    RunStageInfo(
                        name="prepare",
                        label="Chuẩn bị",
                        status="NEEDS_REVIEW",
                        actor="accountant_a",
                        at=ts_nov,
                    )
                ],
            ),
            {
                "query": "Đối soát tháng trước cho các chi nhánh...",
                "branch_ids": ["A"],
                "date_start": "2026-10-01T00:00:00+07:00",
                "date_end_exclusive": "2026-11-01T00:00:00+07:00",
                "allow_partial_completion": False,
            },
            {
                "sources": [],
                "orders": {},
                "payments": {},
                "links": [],
                "evidence": [],
                "baseline_allocated": 0,
            },
        ),
        (
            "run_4c77",
            "accountant_a",
            RunOutcome(
                run_id="run_4c77",
                status=RunStatus.DRIFTED,
                revision=1,
                violations=[
                    Violation(
                        code=ViolationCode.STATE_DRIFT_DETECTED,
                        stage=ViolationStage.COMMIT,
                        severity=ViolationSeverity.HARD,
                        rule_id="PRE_COMMIT_DRIFT_REVALIDATION",
                        resource_keys=["payment:P088"],
                        repairable=False,
                        sanitized_detail=(
                            "P088 đổi 3.900.000 → 3.750.000 sau khi duyệt; "
                            "phiên bản dữ liệu 37 → 39."
                        ),
                    )
                ],
                trace=[
                    TraceEvent(
                        event_id="evt-4c77-1",
                        run_id="run_4c77",
                        seq=1,
                        stage="COMMIT",
                        event_type="DRIFT_DETECTED",
                        actor_id="manager_a",
                        timestamp=ts_oct,
                        payload={
                            "data_version_expected": 37,
                            "data_version_actual": 39,
                            "drift_changes": [
                                {
                                    "table": "payments",
                                    "pk": "P088",
                                    "field": "amount_vnd",
                                    "at_approval": 3_900_000,
                                    "current": 3_750_000,
                                }
                            ],
                        },
                    )
                ],
                stages=[
                    RunStageInfo(
                        name="prepare",
                        label="Chuẩn bị",
                        status="DONE",
                        actor="accountant_a",
                        at=ts_oct,
                    ),
                    RunStageInfo(
                        name="approval",
                        label="Chờ duyệt",
                        status="DONE",
                        actor="manager_a",
                        at=ts_oct,
                    ),
                    RunStageInfo(
                        name="drifted",
                        label="Dữ liệu đã đổi",
                        status="FAILED",
                        actor="system",
                        at=ts_oct,
                    ),
                ],
            ),
            {
                "query": "Đối soát settlement tháng 10 chi nhánh A",
                "branch_ids": ["A"],
                "date_start": "2026-10-01T00:00:00+07:00",
                "date_end_exclusive": "2026-11-01T00:00:00+07:00",
                "allow_partial_completion": True,
            },
            {
                "sources": [],
                "orders": {},
                "payments": {"P088": 3_750_000},
                "links": [],
                "evidence": [],
                "baseline_allocated": 0,
            },
        ),
        (
            "run_6b19",
            "accountant_a",
            RunOutcome(
                run_id="run_6b19",
                status=RunStatus.COMMITTED,
                revision=1,
                package_hash="pkg_6b19_committed",
                receipt=CommitReceipt(
                    receipt_id="rcpt_6b19",
                    run_id="run_6b19",
                    package_hash="pkg_6b19_committed",
                    idempotency_key="idem_6b19_01",
                    committed_by="manager_a",
                    committed_at=ts_nov,
                    data_version_before=40,
                    data_version_after=41,
                    committed_diff=[],
                    status=RunStatus.COMMITTED,
                    audit_head_hash="hash_6b19_head",
                ),
                trace=[
                    TraceEvent(
                        event_id="evt-6b19-1",
                        run_id="run_6b19",
                        seq=1,
                        stage="COMMIT",
                        event_type="COMMIT_SUCCEEDED",
                        actor_id="manager_a",
                        timestamp=ts_nov,
                        payload={"allocated_vnd": 5_120_000, "title": "Phân bổ tuần 46"},
                    )
                ],
                stages=[
                    RunStageInfo(
                        name="prepare",
                        label="Chuẩn bị",
                        status="DONE",
                        actor="accountant_a",
                        at=ts_nov,
                    ),
                    RunStageInfo(
                        name="committed",
                        label="Đã ghi sổ",
                        status="DONE",
                        actor="manager_a",
                        at=ts_nov,
                    ),
                ],
            ),
            {
                "query": "Phân bổ tuần 46 chi nhánh A (5.120.000 ₫)",
                "branch_ids": ["A"],
                "date_start": "2026-11-09T00:00:00+07:00",
                "date_end_exclusive": "2026-11-16T00:00:00+07:00",
                "allow_partial_completion": True,
            },
            {
                "sources": [],
                "orders": {},
                "payments": {},
                "links": [],
                "evidence": [],
                "baseline_allocated": 5_120_000,
            },
        ),
    ]

    for run_id, requester_id, outcome, req_payload, snap_payload in aux_runs:
        req_hash = sha256_canonical(req_payload)
        conn.execute(
            """
            INSERT OR IGNORE INTO workflow_runs (
                run_id, parent_run_id, tenant_id, requester_id, branch_ids_json,
                status, revision, idempotency_key, input_hash, package_hash,
                outcome_json, created_at, updated_at
            ) VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                DEMO_TENANT_ID,
                requester_id,
                json.dumps(["A"]),
                outcome.status.value,
                outcome.revision,
                f"seed-{run_id}",
                req_hash,
                outcome.package_hash,
                outcome.model_dump_json(),
                FIGMA_SEED_TS,
                FIGMA_SEED_TS,
            ),
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO run_inputs (run_id, request_json, snapshot_json)
            VALUES (?, ?, ?)
            """,
            (run_id, json.dumps(req_payload), json.dumps(snap_payload)),
        )


def seed_figma_demo_database(
    db_path: Path | str,
    *,
    reset: bool = False,
    allowed_reset_root: Path | None = None,
) -> dict[str, Any]:
    """Seed the canonical Figma demo scenario (PDF §5: run_7f3a2c + 4 auxiliary runs).

    Orders: A101 (1.5M), A102 (820k, empty branch_id), A103 (430k), A104 (640k),
    A105/A106 (1.2M ambiguous), A107 (385k), A108 (2.245M) + B201/C301 for scope tests.
    Payments: P100 (2.75M), P101 (1.2M), P102 (370k), P103 (2.245M), P105 (2.75M dup),
    P088 (3.75M drift).
    """
    target_db = Path(db_path)
    if reset:
        _ensure_safe_reset_path(target_db, allowed_reset_root)
        for suffix in ("", "-wal", "-shm", "-journal"):
            candidate = Path(f"{target_db}{suffix}")
            if candidate.exists():
                candidate.unlink()

    conn = get_connection(target_db)
    try:
        applied = apply_migrations(conn, groups=("domain", "workflow"))
        existing = conn.execute("SELECT db_id FROM system_state WHERE id = 1").fetchone()
        if existing is not None:
            return {
                "seeded": False,
                "already_initialized": True,
                "profile": "figma",
                "db_path": str(target_db.resolve()),
                "applied_migrations": applied,
            }

        ord_hash = _sha("orders_nov_branch_a.csv:1208")
        pay_hash = _sha("payments_nov.sqlite:964")
        stl_hash = _sha("settlements_nov.xlsx:412")

        with conn:
            conn.execute(
                """
                INSERT INTO system_state (id, db_id, data_version, schema_version, updated_at)
                VALUES (1, ?, ?, 'domain-0002', ?)
                """,
                (FIGMA_DB_ID, FIGMA_DATA_VERSION, FIGMA_SEED_TS),
            )
            # Include '' placeholder branch so A102 can start empty while keeping FK ON
            conn.executemany(
                "INSERT INTO branches (branch_id, tenant_id, name, created_at) VALUES (?, ?, ?, ?)",
                [
                    ("", DEMO_TENANT_ID, "Chưa gán chi nhánh", FIGMA_SEED_TS),
                    ("A", DEMO_TENANT_ID, "Chi nhánh A - Quận 1", FIGMA_SEED_TS),
                    ("B", DEMO_TENANT_ID, "Chi nhánh B - Quận 3", FIGMA_SEED_TS),
                    ("C", DEMO_TENANT_ID, "Chi nhánh C - Thủ Đức", FIGMA_SEED_TS),
                ],
            )
            conn.executemany(
                """
                INSERT INTO imports (
                    import_id, tenant_id, source_type, filename, file_sha256,
                    schema_variant, mapping_version, mapping_status, row_count,
                    uploaded_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 1, 'confirmed', ?, 'accountant_a', ?)
                """,
                [
                    (
                        "IMP-NOV-ORD",
                        DEMO_TENANT_ID,
                        "csv",
                        "orders_nov_branch_a.csv",
                        ord_hash,
                        "figma_nov_v1",
                        1208,
                        FIGMA_SEED_TS,
                    ),
                    (
                        "IMP-NOV-PAY",
                        DEMO_TENANT_ID,
                        "sqlite",
                        "payments_nov.sqlite",
                        pay_hash,
                        "figma_nov_v1",
                        964,
                        FIGMA_SEED_TS,
                    ),
                    (
                        "IMP-NOV-STL",
                        DEMO_TENANT_ID,
                        "xlsx",
                        "settlements_nov.xlsx",
                        stl_hash,
                        "figma_nov_v1",
                        412,
                        FIGMA_SEED_TS,
                    ),
                ],
            )

            # 8 pending November orders + B201/C301 for scope-isolation checks
            orders_data = [
                ("A101", "A", "2026-11-15", 1_500_000),
                ("A102", "", "2026-11-15", 820_000),
                ("A103", "A", "2026-11-15", 430_000),
                ("A104", "A", "2026-11-15", 640_000),
                ("A105", "A", "2026-11-15", 1_200_000),
                ("A106", "A", "2026-11-15", 1_200_000),
                ("A107", "A", "2026-11-15", 385_000),
                ("A108", "A", "2026-11-15", 2_245_000),
                ("B201", "B", "2026-11-15", 150_000),
                ("C301", "C", "2026-11-15", 180_000),
            ]
            conn.executemany(
                """
                INSERT INTO orders (
                    order_id, tenant_id, branch_id, order_date, amount_vnd,
                    currency, payment_status, row_version, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'VND', 'Pending', 1, ?)
                """,
                [
                    (oid, DEMO_TENANT_ID, br, dt, amt, FIGMA_SEED_TS)
                    for oid, br, dt, amt in orders_data
                ],
            )

            payments_data = [
                (
                    "P100",
                    "vnpay",
                    "TXN-VNPAY-P100",
                    "A",
                    2_750_000,
                    "Confirmed",
                    "2026-11-15T10:00:00+07:00",
                ),
                (
                    "P101",
                    "vnpay",
                    "TXN-VNPAY-P101",
                    "A",
                    1_200_000,
                    "Confirmed",
                    "2026-11-15T11:00:00+07:00",
                ),
                (
                    "P102",
                    "vnpay",
                    "TXN-VNPAY-P102",
                    "A",
                    370_000,
                    "Confirmed",
                    "2026-11-15T12:00:00+07:00",
                ),
                (
                    "P103",
                    "vnpay",
                    "TXN-VNPAY-P103",
                    "A",
                    2_245_000,
                    "Confirmed",
                    "2026-11-15T13:00:00+07:00",
                ),
                (
                    "P105",
                    "vnpay",
                    "TXN-VNPAY-P105",
                    "A",
                    2_750_000,
                    "Confirmed",
                    "2026-11-15T10:01:00+07:00",
                ),
                (
                    "P088",
                    "vnpay",
                    "TXN-VNPAY-P088",
                    "A",
                    3_750_000,
                    "Confirmed",
                    "2026-10-20T09:00:00+07:00",
                ),
                (
                    "P201",
                    "vnpay",
                    "TXN-VNPAY-P201",
                    "B",
                    150_000,
                    "Confirmed",
                    "2026-11-15T10:00:00+07:00",
                ),
                (
                    "P301",
                    "vnpay",
                    "TXN-VNPAY-P301",
                    "C",
                    180_000,
                    "Confirmed",
                    "2026-11-15T10:00:00+07:00",
                ),
            ]
            conn.executemany(
                """
                INSERT INTO payments (
                    payment_id, tenant_id, provider_id, provider_txn_id, branch_scope,
                    amount_vnd, currency, effective_status, occurred_at, source_version
                ) VALUES (?, ?, ?, ?, ?, ?, 'VND', ?, ?, 1)
                """,
                [
                    (pid, DEMO_TENANT_ID, prov, txn, br, amt, st, occ)
                    for pid, prov, txn, br, amt, st, occ in payments_data
                ],
            )

            # Source records for settlements rows 18..22 and duplicate payment P105
            source_rows = [
                (
                    "SR-STL-018",
                    "IMP-NOV-STL",
                    "A",
                    stl_hash,
                    "Settlements",
                    18,
                    "STL-18",
                    {"payment_id": "P100", "order_id": "A101", "amount_vnd": 1_500_000},
                ),
                (
                    "SR-STL-019",
                    "IMP-NOV-STL",
                    "A",
                    stl_hash,
                    "Settlements",
                    19,
                    "STL-19",
                    {
                        "payment_id": "P100",
                        "order_id": "A102",
                        "amount_vnd": 820_000,
                        "branch_id": "A",
                    },
                ),
                (
                    "SR-STL-020",
                    "IMP-NOV-STL",
                    "A",
                    stl_hash,
                    "Settlements",
                    20,
                    "STL-20",
                    {
                        "payment_id": "P100",
                        "order_id": "A103",
                        "amount_vnd": 430_000,
                        "gross_before_discount_vnd": 580_000,
                    },
                ),
                (
                    "SR-STL-021",
                    "IMP-NOV-STL",
                    "A",
                    stl_hash,
                    "Settlements",
                    21,
                    "STL-21",
                    {"payment_id": "P101", "order_id": None, "amount_vnd": 1_200_000},
                ),
                (
                    "SR-STL-022",
                    "IMP-NOV-STL",
                    "A",
                    stl_hash,
                    "Settlements",
                    22,
                    "STL-22",
                    {"payment_id": "P102", "order_id": "A107", "amount_vnd": 370_000},
                ),
                (
                    "SR-PAY-105",
                    "IMP-NOV-PAY",
                    "A",
                    pay_hash,
                    None,
                    105,
                    "P105",
                    {"payment_id": "P105", "duplicate_of": "P100", "amount_vnd": 2_750_000},
                ),
            ]
            for srid, imp_id, br, shash, sheet, rnum, rpk, payload in source_rows:
                conn.execute(
                    """
                    INSERT INTO source_records (
                        source_record_id, import_id, tenant_id, branch_id, source_hash,
                        sheet_name, row_number, record_pk, raw_payload_json,
                        normalized_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        srid,
                        imp_id,
                        DEMO_TENANT_ID,
                        br,
                        shash,
                        sheet,
                        rnum,
                        rpk,
                        json.dumps(payload, sort_keys=True),
                        canonical_json(payload),
                        FIGMA_SEED_TS,
                    ),
                )

            ev_specs = [
                (
                    "ev_8812",
                    EvidenceRelation.SETTLEMENT_1_TO_N.value,
                    "Settlement dòng 18 xác nhận P100 phân bổ 1.500.000 ₫ cho đơn A101.",
                    "IMP-NOV-STL",
                    "SR-STL-018",
                    stl_hash,
                    SourceLocator(
                        source_id="IMP-NOV-STL",
                        source_type="xlsx",
                        source_hash=stl_hash,
                        sheet="Settlements",
                        row=18,
                        record_pk="STL-18",
                    ),
                    "P100",
                    "A101",
                    1_500_000,
                    EvidenceEligibility.VERIFIED_FOR_ALLOCATION.value,
                ),
                (
                    "ev_8813",
                    EvidenceRelation.SETTLEMENT_1_TO_N.value,
                    (
                        "Settlement dòng 19 xác nhận P100 phân bổ 820.000 ₫ "
                        "cho đơn A102 (chi nhánh A)."
                    ),
                    "IMP-NOV-STL",
                    "SR-STL-019",
                    stl_hash,
                    SourceLocator(
                        source_id="IMP-NOV-STL",
                        source_type="xlsx",
                        source_hash=stl_hash,
                        sheet="Settlements",
                        row=19,
                        record_pk="STL-19",
                    ),
                    "P100",
                    "A102",
                    820_000,
                    EvidenceEligibility.VERIFIED_FOR_ALLOCATION.value,
                ),
                (
                    "ev_8814",
                    EvidenceRelation.SETTLEMENT_1_TO_N.value,
                    (
                        "Settlement dòng 20 xác nhận P100 phân bổ 430.000 ₫ "
                        "cho đơn A103 (đã giảm 150.000 ₫ từ 580.000 ₫)."
                    ),
                    "IMP-NOV-STL",
                    "SR-STL-020",
                    stl_hash,
                    SourceLocator(
                        source_id="IMP-NOV-STL",
                        source_type="xlsx",
                        source_hash=stl_hash,
                        sheet="Settlements",
                        row=20,
                        record_pk="STL-20",
                    ),
                    "P100",
                    "A103",
                    430_000,
                    EvidenceEligibility.VERIFIED_FOR_ALLOCATION.value,
                ),
                (
                    "ev_8815",
                    EvidenceRelation.SOURCE_DUPLICATE.value,
                    "Thanh toán P105 (2.750.000 ₫) nghi trùng giao dịch với P100.",
                    "IMP-NOV-PAY",
                    "SR-PAY-105",
                    pay_hash,
                    SourceLocator(
                        source_id="IMP-NOV-PAY",
                        source_type="sqlite",
                        source_hash=pay_hash,
                        row=105,
                        record_pk="P105",
                    ),
                    "P105",
                    None,
                    2_750_000,
                    EvidenceEligibility.VERIFIED_FOR_ALLOCATION.value,
                ),
            ]
            for ev_id, rel, claim, imp_id, srid, shash, loc, pid, oid, bound, elig in ev_specs:
                conn.execute(
                    """
                    INSERT INTO evidence (
                        evidence_id, tenant_id, branch_scope_json, relation, claim,
                        source_id, source_record_id, source_hash, locator_json,
                        payment_id, order_id, amount_bound_vnd, classification,
                        allowed_uses_json, eligibility, evidence_version, revoked, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'financial_data', ?, ?, 1, 0, ?)
                    """,
                    (
                        ev_id,
                        DEMO_TENANT_ID,
                        json.dumps(["A"]),
                        rel,
                        claim,
                        imp_id,
                        srid,
                        shash,
                        loc.model_dump_json(),
                        pid,
                        oid,
                        bound,
                        json.dumps(["allocation", "reconciliation", "status_update", "review"]),
                        elig,
                        FIGMA_SEED_TS,
                    ),
                )
                edge_rows = [
                    (
                        f"ED-EXT-{srid}-{imp_id}",
                        DEMO_TENANT_ID,
                        ProvenanceEdgeType.EXTRACTED_FROM.value,
                        ProvenanceNodeType.SOURCE_RECORD.value,
                        srid,
                        ProvenanceNodeType.SOURCE.value,
                        imp_id,
                        FIGMA_SEED_TS,
                    ),
                ]
                for ent in dict.fromkeys(x for x in (oid, pid) if x):
                    edge_rows.append(
                        (
                            f"ED-REP-{srid}-{ent}",
                            DEMO_TENANT_ID,
                            ProvenanceEdgeType.REPRESENTS.value,
                            ProvenanceNodeType.SOURCE_RECORD.value,
                            srid,
                            ProvenanceNodeType.CANONICAL_ENTITY.value,
                            ent,
                            FIGMA_SEED_TS,
                        )
                    )
                    edge_rows.append(
                        (
                            f"ED-MAT-{ent}-{ev_id}",
                            DEMO_TENANT_ID,
                            ProvenanceEdgeType.MATCHED_BY.value,
                            ProvenanceNodeType.CANONICAL_ENTITY.value,
                            ent,
                            ProvenanceNodeType.EVIDENCE.value,
                            ev_id,
                            FIGMA_SEED_TS,
                        )
                    )
                conn.executemany(
                    """
                    INSERT OR IGNORE INTO evidence_edges (
                        edge_id, tenant_id, edge_type, from_node_type, from_node_id,
                        to_node_type, to_node_id, version, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    edge_rows,
                )

            conn.executemany(
                """
                INSERT INTO settlement_records (
                    settlement_id, tenant_id, payment_id, order_id, amount_vnd,
                    source_record_id, evidence_id, eligibility, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'VERIFIED_FOR_ALLOCATION', ?)
                """,
                [
                    (
                        "STL-18",
                        DEMO_TENANT_ID,
                        "P100",
                        "A101",
                        1_500_000,
                        "SR-STL-018",
                        "ev_8812",
                        FIGMA_SEED_TS,
                    ),
                    (
                        "STL-19",
                        DEMO_TENANT_ID,
                        "P100",
                        "A102",
                        820_000,
                        "SR-STL-019",
                        "ev_8813",
                        FIGMA_SEED_TS,
                    ),
                    (
                        "STL-20",
                        DEMO_TENANT_ID,
                        "P100",
                        "A103",
                        430_000,
                        "SR-STL-020",
                        "ev_8814",
                        FIGMA_SEED_TS,
                    ),
                ],
            )

            # 4 review cases for Figma demo (CASE-031..CASE-034)
            conn.executemany(
                """
                INSERT INTO review_cases (
                    case_id, tenant_id, branch_id, order_id, payment_id,
                    discrepancy_type, reason_code, evidence_ids_json, status,
                    idempotency_key, created_at
                ) VALUES (?, ?, 'A', ?, ?, ?, ?, '[]', 'Open', ?, ?)
                """,
                [
                    (
                        "CASE-031",
                        DEMO_TENANT_ID,
                        "A104",
                        None,
                        "MISSING_PAYMENT",
                        "NO_PAYMENT_FOUND",
                        "seed-case-031",
                        FIGMA_SEED_TS,
                    ),
                    (
                        "CASE-032",
                        DEMO_TENANT_ID,
                        "A105",
                        "P101",
                        "AMBIGUOUS_MATCH",
                        "MULTIPLE_ORDERS_1200K",
                        "seed-case-032",
                        FIGMA_SEED_TS,
                    ),
                    (
                        "CASE-033",
                        DEMO_TENANT_ID,
                        "A107",
                        "P102",
                        "AMOUNT_MISMATCH",
                        "DIFF_15000_VND",
                        "seed-case-033",
                        FIGMA_SEED_TS,
                    ),
                    (
                        "CASE-034",
                        DEMO_TENANT_ID,
                        "A108",
                        "P103",
                        "MISSING_EVIDENCE",
                        "NO_SETTLEMENT_EVIDENCE",
                        "seed-case-034",
                        FIGMA_SEED_TS,
                    ),
                ],
            )

            _seed_auxiliary_runs(conn)

        return {
            "seeded": True,
            "already_initialized": False,
            "profile": "figma",
            "data_version": FIGMA_DATA_VERSION,
            "db_path": str(target_db.resolve()),
            "applied_migrations": applied,
        }
    finally:
        conn.close()


def figma_demo_cases() -> list[DiscrepancyCaseSummary]:
    """Canonical 4 unresolved cases of the Figma demo scenario (4.100.000 ₫)."""
    return [
        DiscrepancyCaseSummary(
            case_id="CASE-031",
            branch_id="A",
            discrepancy_type="MISSING_PAYMENT",
            order_id="A104",
            order_ids=["A104"],
            payment_id=None,
            amount_vnd=640_000,
            evidence_ids=[],
            status="Open",
        ),
        DiscrepancyCaseSummary(
            case_id="CASE-032",
            branch_id="A",
            discrepancy_type="AMBIGUOUS_MATCH",
            order_id="A105",
            order_ids=["A105", "A106"],
            payment_id="P101",
            amount_vnd=1_200_000,
            evidence_ids=[],
            status="Open",
        ),
        DiscrepancyCaseSummary(
            case_id="CASE-033",
            branch_id="A",
            discrepancy_type="AMOUNT_MISMATCH",
            order_id="A107",
            order_ids=["A107"],
            payment_id="P102",
            amount_vnd=15_000,
            evidence_ids=[],
            status="Open",
        ),
        DiscrepancyCaseSummary(
            case_id="CASE-034",
            branch_id="A",
            discrepancy_type="MISSING_EVIDENCE",
            order_id="A108",
            order_ids=["A108"],
            payment_id="P103",
            amount_vnd=2_245_000,
            evidence_ids=[],
            status="Open",
        ),
    ]
