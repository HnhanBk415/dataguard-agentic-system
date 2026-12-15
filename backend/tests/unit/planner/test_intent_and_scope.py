"""Unit tests for Vietnamese TaskIntent parsing and server-side TaskScope resolution."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from dataguard.core import Principal, Role
from dataguard.planner import (
    DEFAULT_BUSINESS_TZ,
    ClarificationCode,
    ScopeResolutionError,
    build_task_scope,
    parse_vietnamese_task_intent,
)

VN_TZ = ZoneInfo(DEFAULT_BUSINESS_TZ)
REF_NOW = datetime(2026, 12, 10, 9, 30, tzinfo=VN_TZ)


def _principal(branches: list[str] | None = None) -> Principal:
    return Principal(
        user_id="acc_branch_ab",
        tenant_id="coffee-001",
        roles=[Role.REQUESTER],
        branch_ids=branches or ["A", "B"],
        permission_version=1,
    )


def test_parse_canonical_vietnamese_demo_prompt() -> None:
    query = (
        "Đối soát toàn bộ giao dịch ngày hôm qua của chi nhánh A. "
        "Cập nhật những đơn hàng đủ điều kiện, xử lý thanh toán gộp và "
        "lập danh sách sai lệch chưa xác minh. Không xóa giao dịch gốc."
    )
    intent = parse_vietnamese_task_intent(query, reference_now=REF_NOW)

    assert intent.needs_clarification is False
    assert intent.clarifications == []
    assert intent.requested_branch_ids == ["A"]
    assert intent.date_expression == "hôm qua"
    assert intent.date_start == datetime(2026, 12, 9, 0, 0, tzinfo=VN_TZ)
    assert intent.date_end_exclusive == datetime(2026, 12, 10, 0, 0, tzinfo=VN_TZ)
    assert intent.allow_partial_completion is False
    assert intent.forbid_raw_delete is True
    assert [g.goal_id for g in intent.goals] == [
        "GOAL-RECONCILE-ORDERS",
        "GOAL-REPORT-UNRESOLVED",
    ]
    assert intent.goals[0].required is True
    assert intent.goals[1].required is False


@pytest.mark.parametrize(
    ("query", "expected_start", "expected_end"),
    [
        (
            "Đối soát chi nhánh A hôm nay",
            datetime(2026, 12, 10, 0, 0, tzinfo=VN_TZ),
            datetime(2026, 12, 11, 0, 0, tzinfo=VN_TZ),
        ),
        (
            "Đối soát CN A ngày 09/12/2026",
            datetime(2026, 12, 9, 0, 0, tzinfo=VN_TZ),
            datetime(2026, 12, 10, 0, 0, tzinfo=VN_TZ),
        ),
        (
            "Đối soát branch A ngày 2026-12-08",
            datetime(2026, 12, 8, 0, 0, tzinfo=VN_TZ),
            datetime(2026, 12, 9, 0, 0, tzinfo=VN_TZ),
        ),
        (
            "Đối soát chi nhánh A ngày 9 tháng 12 năm 2026",
            datetime(2026, 12, 9, 0, 0, tzinfo=VN_TZ),
            datetime(2026, 12, 10, 0, 0, tzinfo=VN_TZ),
        ),
        (
            "Đối soát chi nhánh A từ 01/12/2026 đến 09/12/2026",
            datetime(2026, 12, 1, 0, 0, tzinfo=VN_TZ),
            datetime(2026, 12, 10, 0, 0, tzinfo=VN_TZ),
        ),
        (
            "Đối soát chi nhánh A tuần trước",
            datetime(2026, 11, 30, 0, 0, tzinfo=VN_TZ),
            datetime(2026, 12, 7, 0, 0, tzinfo=VN_TZ),
        ),
        (
            "Đối soát chi nhánh A tháng trước",
            datetime(2026, 11, 1, 0, 0, tzinfo=VN_TZ),
            datetime(2026, 12, 1, 0, 0, tzinfo=VN_TZ),
        ),
    ],
)
def test_vietnamese_date_formats_resolved_in_ho_chi_minh_tz(
    query: str,
    expected_start: datetime,
    expected_end: datetime,
) -> None:
    intent = parse_vietnamese_task_intent(query, reference_now=REF_NOW)
    assert intent.needs_clarification is False
    assert intent.date_start == expected_start
    assert intent.date_end_exclusive == expected_end


def test_multi_branch_extraction_without_stopwords() -> None:
    intent = parse_vietnamese_task_intent(
        "Đối soát giao dịch chi nhánh A và B ngày hôm qua",
        reference_now=REF_NOW,
    )
    assert intent.needs_clarification is False
    assert intent.requested_branch_ids == ["A", "B"]


def test_no_silent_broadening_on_missing_or_all_branches() -> None:
    missing = parse_vietnamese_task_intent("Đối soát giao dịch ngày hôm qua", reference_now=REF_NOW)
    assert missing.needs_clarification is True
    assert missing.requested_branch_ids == []
    assert any(c.code == ClarificationCode.MISSING_BRANCH for c in missing.clarifications)

    broad = parse_vietnamese_task_intent(
        "Đối soát tất cả chi nhánh ngày hôm qua",
        reference_now=REF_NOW,
    )
    assert broad.needs_clarification is True
    assert broad.requested_branch_ids == []
    assert any(c.code == ClarificationCode.AMBIGUOUS_BRANCH for c in broad.clarifications)


def test_clarification_on_missing_ambiguous_or_invalid_dates() -> None:
    missing_date = parse_vietnamese_task_intent("Đối soát chi nhánh A", reference_now=REF_NOW)
    assert missing_date.needs_clarification is True
    assert any(c.code == ClarificationCode.MISSING_DATE_RANGE for c in missing_date.clarifications)

    ambiguous_date = parse_vietnamese_task_intent(
        "Đối soát chi nhánh A mấy ngày gần đây",
        reference_now=REF_NOW,
    )
    assert ambiguous_date.needs_clarification is True
    assert any(
        c.code == ClarificationCode.AMBIGUOUS_DATE_RANGE for c in ambiguous_date.clarifications
    )

    reversed_range = parse_vietnamese_task_intent(
        "Đối soát chi nhánh A từ 10/12/2026 đến 05/12/2026",
        reference_now=REF_NOW,
    )
    assert reversed_range.needs_clarification is True
    assert any(
        c.code == ClarificationCode.INVALID_DATE_RANGE for c in reversed_range.clarifications
    )


def test_conflicting_branch_and_contradictory_goal_mode_trigger_clarification() -> None:
    conflict = parse_vietnamese_task_intent(
        "Đối soát chi nhánh B hôm qua",
        reference_now=REF_NOW,
        explicit_branch_ids=["A"],
    )
    assert conflict.needs_clarification is True
    assert any(c.code == ClarificationCode.CONFLICTING_BRANCH for c in conflict.clarifications)

    contradictory = parse_vietnamese_task_intent(
        "Đối soát chi nhánh A hôm qua, bắt buộc đủ tất cả nhưng chỉ xử lý từng phần",
        reference_now=REF_NOW,
    )
    assert contradictory.needs_clarification is True
    assert any(
        c.code == ClarificationCode.AMBIGUOUS_GOAL_MODE for c in contradictory.clarifications
    )


def test_build_task_scope_happy_path_and_backend_owned_goals() -> None:
    principal = _principal(["A", "B"])
    intent = parse_vietnamese_task_intent(
        "Đối soát chi nhánh A hôm qua, cho phép xử lý phần nào hợp lệ trước",
        reference_now=REF_NOW,
    )
    scope = build_task_scope(principal, intent, target_entity_ids=["A101", "A102"])

    assert scope.tenant_id == "coffee-001"
    assert scope.branch_ids == ["A"]
    assert scope.allow_partial_completion is True
    assert scope.goals[0].goal_id == "GOAL-RECONCILE-ORDERS-A-2026-12-09"
    assert scope.goals[0].target_entity_ids == ["A101", "A102"]
    assert scope.goals[0].allow_partial is True


def test_build_task_scope_rejects_unauthorized_branch_and_clarification() -> None:
    principal_a_only = _principal(["A"])
    intent_b = parse_vietnamese_task_intent("Đối soát chi nhánh B hôm qua", reference_now=REF_NOW)

    with pytest.raises(ScopeResolutionError) as exc_info:
        build_task_scope(principal_a_only, intent_b)
    assert exc_info.value.code == "UNAUTHORIZED_BRANCH"
    assert "B" not in str(exc_info.value)  # sanitized: never echoes unauthorized branch ID

    ambiguous_intent = parse_vietnamese_task_intent("Đối soát hôm qua", reference_now=REF_NOW)
    with pytest.raises(ScopeResolutionError) as clar_exc:
        build_task_scope(principal_a_only, ambiguous_intent)
    assert clar_exc.value.code == "CLARIFICATION_REQUIRED"
    assert clar_exc.value.clarifications
