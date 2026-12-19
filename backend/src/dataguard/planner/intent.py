"""Vietnamese task intent parsing, Asia/Ho_Chi_Minh date resolution, and clarification rules."""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, time, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

from pydantic import Field

from dataguard.core.base import StrictModel, utc_now

DEFAULT_BUSINESS_TZ = "Asia/Ho_Chi_Minh"

_BRANCH_STOPWORDS = frozenset(
    {
        "ngay",
        "hom",
        "qua",
        "nay",
        "tuan",
        "thang",
        "nam",
        "cua",
        "trong",
        "tu",
        "den",
        "toi",
        "va",
        "and",
        "voi",
        "cho",
        "khong",
        "xoa",
        "don",
        "hang",
        "giao",
        "dich",
        "tat",
        "ca",
        "toan",
        "bo",
        "moi",
        "all",
        "de",
        "du",
        "dieu",
        "kien",
        "cap",
        "nhat",
        "xu",
        "ly",
        "doi",
        "soat",
    }
)


class ClarificationCode(StrEnum):
    TOO_MANY_RECORDS = "TOO_MANY_RECORDS"
    MISSING_BRANCH = "MISSING_BRANCH"
    AMBIGUOUS_BRANCH = "AMBIGUOUS_BRANCH"
    CONFLICTING_BRANCH = "CONFLICTING_BRANCH"
    MISSING_DATE_RANGE = "MISSING_DATE_RANGE"
    AMBIGUOUS_DATE_RANGE = "AMBIGUOUS_DATE_RANGE"
    INVALID_DATE_RANGE = "INVALID_DATE_RANGE"
    AMBIGUOUS_GOAL_MODE = "AMBIGUOUS_GOAL_MODE"


class ClarificationItem(StrictModel):
    """Structured clarification request returned when task scope is missing or ambiguous."""

    field: str = Field(min_length=1)
    code: ClarificationCode
    message: str = Field(min_length=1)
    suggestions: list[str] = Field(default_factory=list)


class IntentGoalSpec(StrictModel):
    """Structured business goal extracted from a user task before server scope locking."""

    goal_id: str = Field(min_length=1)
    description: str = Field(min_length=1)
    required: bool = True
    allow_partial: bool = False


class TaskIntent(StrictModel):
    """Parsed Vietnamese reconciliation task intent (never grants authority by itself)."""

    raw_query: str = Field(min_length=1)
    normalized_query: str = Field(min_length=1)
    requested_branch_ids: list[str] = Field(default_factory=list)
    date_start: datetime | None = None
    date_end_exclusive: datetime | None = None
    date_expression: str | None = None
    timezone: str = Field(default=DEFAULT_BUSINESS_TZ, min_length=1)
    purpose: str = Field(default="reconciliation", min_length=1)
    allow_partial_completion: bool = False
    forbid_raw_delete: bool = True
    goals: list[IntentGoalSpec] = Field(default_factory=list)
    needs_clarification: bool = False
    clarifications: list[ClarificationItem] = Field(default_factory=list)


def strip_vietnamese_accents(text: str) -> str:
    """Fold Vietnamese diacritics to ASCII lowercase for deterministic keyword matching."""
    replaced = text.replace("đ", "d").replace("Đ", "D")
    decomposed = unicodedata.normalize("NFKD", replaced)
    without_marks = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", without_marks.lower()).strip()


def _day_bounds(
    start_day: date,
    end_day_inclusive: date,
    tz: ZoneInfo,
) -> tuple[datetime, datetime]:
    start_dt = datetime.combine(start_day, time.min, tzinfo=tz)
    end_dt = datetime.combine(end_day_inclusive + timedelta(days=1), time.min, tzinfo=tz)
    return start_dt, end_dt


def _parse_date_token(token: str, default_year: int) -> date | None:
    cleaned = token.strip()
    iso_match = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", cleaned)
    if iso_match:
        year, month, day = map(int, iso_match.groups())
        try:
            return date(year, month, day)
        except ValueError:
            return None

    dmy_match = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})(?:[/-](\d{4}))?", cleaned)
    if dmy_match:
        day = int(dmy_match.group(1))
        month = int(dmy_match.group(2))
        year = int(dmy_match.group(3)) if dmy_match.group(3) else default_year
        try:
            return date(year, month, day)
        except ValueError:
            return None
    return None


def _extract_branches(norm: str) -> tuple[list[str], ClarificationItem | None]:
    broad_patterns = (
        r"\btat ca (?:cac )?chi nhanh\b",
        r"\btoan bo (?:cac )?chi nhanh\b",
        r"\bmoi chi nhanh\b",
        r"\ball branches\b",
    )
    if any(re.search(pat, norm) for pat in broad_patterns):
        return (
            [],
            ClarificationItem(
                field="branch_ids",
                code=ClarificationCode.AMBIGUOUS_BRANCH,
                message=(
                    "Yêu cầu nhắc tới tất cả chi nhánh; hệ thống không tự mở rộng phạm vi. "
                    "Vui lòng chỉ định rõ danh sách mã chi nhánh cụ thể (ví dụ: A, B)."
                ),
                suggestions=["chi nhánh A", "chi nhánh A và B"],
            ),
        )

    found: list[str] = []
    pattern = re.compile(
        r"\b(?:chi\s*nhanh|cn|branch(?:es)?)\s+"
        r"([a-z0-9_-]+(?:\s*(?:,|va|and|&|\+)\s*[a-z0-9_-]+)*)"
    )
    for match in pattern.finditer(norm):
        raw_group = match.group(1)
        tokens = re.split(r"\s*(?:,|\bva\b|\band\b|&|\+)\s*", raw_group)
        for tok in tokens:
            cleaned = tok.strip(" .;:()[]")
            if not cleaned or cleaned in _BRANCH_STOPWORDS:
                continue
            if len(cleaned) > 12:
                continue
            upper = cleaned.upper()
            if upper not in found:
                found.append(upper)

    return found, None


def _extract_date_range(
    norm: str,
    ref_local: datetime,
    tz: ZoneInfo,
) -> tuple[datetime | None, datetime | None, str | None, ClarificationItem | None]:
    today = ref_local.date()

    # 1. Explicit date range: "tu <d1> den <d2>" or "<d1> - <d2>"
    range_pat = re.compile(
        r"\btu\s+(?:ngay\s+)?(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/-]\d{1,2}(?:[/-]\d{4})?)"
        r"\s+(?:den|toi)\s+(?:ngay\s+)?(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/-]\d{1,2}(?:[/-]\d{4})?)"
    )
    range_match = range_pat.search(norm)
    if range_match:
        d1 = _parse_date_token(range_match.group(1), today.year)
        d2 = _parse_date_token(range_match.group(2), today.year)
        if d1 is None or d2 is None or d1 > d2:
            return (
                None,
                None,
                range_match.group(0),
                ClarificationItem(
                    field="date_range",
                    code=ClarificationCode.INVALID_DATE_RANGE,
                    message="Khoảng ngày không hợp lệ (ngày bắt đầu phải <= ngày kết thúc).",
                    suggestions=["từ 01/12/2026 đến 09/12/2026"],
                ),
            )
        start_dt, end_dt = _day_bounds(d1, d2, tz)
        return start_dt, end_dt, f"{d1.isoformat()}..{d2.isoformat()}", None

    # 2. Vietnamese prose date: "ngay D thang M nam YYYY"
    vn_date_match = re.search(r"\bngay\s+(\d{1,2})\s+thang\s+(\d{1,2})\s+nam\s+(\d{4})\b", norm)
    if vn_date_match:
        day, month, year = map(int, vn_date_match.groups())
        try:
            target = date(year, month, day)
        except ValueError:
            return (
                None,
                None,
                vn_date_match.group(0),
                ClarificationItem(
                    field="date_range",
                    code=ClarificationCode.INVALID_DATE_RANGE,
                    message="Ngày trong yêu cầu không hợp lệ.",
                ),
            )
        start_dt, end_dt = _day_bounds(target, target, tz)
        return start_dt, end_dt, target.isoformat(), None

    # 3. Single explicit date: YYYY-MM-DD or DD/MM/YYYY
    single_pat = re.compile(r"\b(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/-]\d{1,2}[/-]\d{4})\b")
    single_match = single_pat.search(norm)
    if single_match:
        target = _parse_date_token(single_match.group(1), today.year)
        if target is None:
            return (
                None,
                None,
                single_match.group(1),
                ClarificationItem(
                    field="date_range",
                    code=ClarificationCode.INVALID_DATE_RANGE,
                    message="Định dạng ngày không hợp lệ.",
                ),
            )
        start_dt, end_dt = _day_bounds(target, target, tz)
        return start_dt, end_dt, target.isoformat(), None

    # 4. Concrete Vietnamese relative dates
    if re.search(r"\bhom qua\b|\byesterday\b", norm):
        target = today - timedelta(days=1)
        start_dt, end_dt = _day_bounds(target, target, tz)
        return start_dt, end_dt, "hôm qua", None

    if re.search(r"\bhom nay\b|\btoday\b", norm):
        start_dt, end_dt = _day_bounds(today, today, tz)
        return start_dt, end_dt, "hôm nay", None

    if re.search(r"\btuan nay\b|\bthis week\b", norm):
        monday = today - timedelta(days=today.weekday())
        start_dt, end_dt = _day_bounds(monday, monday + timedelta(days=6), tz)
        return start_dt, end_dt, "tuần này", None

    if re.search(r"\btuan truoc\b|\blast week\b", norm):
        this_monday = today - timedelta(days=today.weekday())
        last_monday = this_monday - timedelta(days=7)
        start_dt, end_dt = _day_bounds(last_monday, last_monday + timedelta(days=6), tz)
        return start_dt, end_dt, "tuần trước", None

    if re.search(r"\bthang nay\b|\bthis month\b", norm):
        first_day = today.replace(day=1)
        next_month = (first_day + timedelta(days=32)).replace(day=1)
        start_dt, end_dt = _day_bounds(first_day, next_month - timedelta(days=1), tz)
        return start_dt, end_dt, "tháng này", None

    if re.search(r"\bthang truoc\b|\blast month\b", norm):
        this_first = today.replace(day=1)
        last_month_end = this_first - timedelta(days=1)
        last_month_start = last_month_end.replace(day=1)
        start_dt, end_dt = _day_bounds(last_month_start, last_month_end, tz)
        return start_dt, end_dt, "tháng trước", None

    # 5. Ambiguous relative phrasing
    ambiguous_date_pats = (
        r"\bgan day\b",
        r"\bmay ngay\b",
        r"\bvai ngay\b",
        r"\bdau thang\b",
        r"\brecently\b",
    )
    if any(re.search(pat, norm) for pat in ambiguous_date_pats):
        return (
            None,
            None,
            None,
            ClarificationItem(
                field="date_range",
                code=ClarificationCode.AMBIGUOUS_DATE_RANGE,
                message=(
                    "Mốc thời gian mơ hồ. Vui lòng chỉ định ngày cụ thể "
                    "(ví dụ: hôm qua, 09/12/2026, hoặc từ 01/12/2026 đến 09/12/2026)."
                ),
                suggestions=["hôm qua", "09/12/2026"],
            ),
        )

    return None, None, None, None


def _extract_goal_mode(norm: str) -> tuple[bool, list[IntentGoalSpec], ClarificationItem | None]:
    partial_cues = (
        r"\btung phan\b",
        r"\bmot phan\b",
        r"\bphan nao hop le\b",
        r"\bphan hop le\b",
        r"\bpartial\b",
    )
    strict_all_cues = (
        r"\bbat buoc du tat ca\b",
        r"\bkhong duoc thieu\b",
        r"\ball or nothing\b",
        r"\bphai xong het tat ca\b",
    )
    wants_partial = any(re.search(pat, norm) for pat in partial_cues)
    wants_strict_all = any(re.search(pat, norm) for pat in strict_all_cues)

    if wants_partial and wants_strict_all:
        return (
            False,
            [],
            ClarificationItem(
                field="goals",
                code=ClarificationCode.AMBIGUOUS_GOAL_MODE,
                message=(
                    "Yêu cầu vừa đòi hỏi hoàn thành toàn bộ không thiếu, vừa cho phép xử lý "
                    "từng phần. Vui lòng xác nhận có cho phép hoàn thành từng phần hay không."
                ),
                suggestions=["Cho phép hoàn thành từng phần", "Bắt buộc đủ toàn bộ đơn hàng"],
            ),
        )

    goals = [
        IntentGoalSpec(
            goal_id="GOAL-RECONCILE-ORDERS",
            description="Đối soát và cập nhật các đơn hàng đủ điều kiện dựa trên bằng chứng hợp lệ",
            required=True,
            allow_partial=wants_partial,
        )
    ]
    if any(
        re.search(pat, norm)
        for pat in (r"\bsai lech\b", r"\bchua xac minh\b", r"\breview\b", r"\bngoai le\b")
    ):
        goals.append(
            IntentGoalSpec(
                goal_id="GOAL-REPORT-UNRESOLVED",
                description="Lập danh sách và review case cho các sai lệch chưa đủ bằng chứng",
                required=False,
                allow_partial=True,
            )
        )
    return wants_partial, goals, None


def parse_vietnamese_task_intent(
    query: str,
    *,
    reference_now: datetime | None = None,
    timezone_name: str = DEFAULT_BUSINESS_TZ,
    explicit_branch_ids: list[str] | None = None,
    explicit_date_start: datetime | None = None,
    explicit_date_end_exclusive: datetime | None = None,
) -> TaskIntent:
    """Parse a Vietnamese reconciliation query into structured TaskIntent with clarifications.

    Never silently broadens branch or date scope when missing or ambiguous.
    """
    cleaned_query = query.strip()
    if not cleaned_query:
        raise ValueError("Task query must not be empty")

    tz = ZoneInfo(timezone_name)
    ref_dt = (reference_now or utc_now()).astimezone(tz)
    norm = strip_vietnamese_accents(cleaned_query)

    clarifications: list[ClarificationItem] = []

    # 1. Branches
    parsed_branches, branch_clar = _extract_branches(norm)
    explicit_norm_branches = (
        [b.strip().upper() for b in explicit_branch_ids if b.strip()]
        if explicit_branch_ids
        else []
    )
    final_branches: list[str] = []
    if branch_clar is not None and not explicit_norm_branches:
        clarifications.append(branch_clar)
    elif parsed_branches and explicit_norm_branches:
        if set(parsed_branches) != set(explicit_norm_branches):
            clarifications.append(
                ClarificationItem(
                    field="branch_ids",
                    code=ClarificationCode.CONFLICTING_BRANCH,
                    message=(
                        f"Chi nhánh trong câu lệnh ({parsed_branches}) khác với chi nhánh "
                        f"được chọn ({explicit_norm_branches}). Vui lòng xác nhận phạm vi."
                    ),
                    suggestions=[", ".join(explicit_norm_branches), ", ".join(parsed_branches)],
                )
            )
        final_branches = explicit_norm_branches
    else:
        final_branches = explicit_norm_branches or parsed_branches
        if not final_branches:
            clarifications.append(
                ClarificationItem(
                    field="branch_ids",
                    code=ClarificationCode.MISSING_BRANCH,
                    message=(
                        "Chưa xác định được chi nhánh cần đối soát. "
                        "Vui lòng chỉ định rõ chi nhánh (ví dụ: chi nhánh A)."
                    ),
                    suggestions=["chi nhánh A"],
                )
            )

    # 2. Date range
    d_start, d_end, date_expr, date_clar = _extract_date_range(norm, ref_dt, tz)
    if explicit_date_start is not None and explicit_date_end_exclusive is not None:
        if explicit_date_start.tzinfo is None or explicit_date_end_exclusive.tzinfo is None:
            clarifications.append(
                ClarificationItem(
                    field="date_range",
                    code=ClarificationCode.INVALID_DATE_RANGE,
                    message="Khoảng ngày gửi lên phải có múi giờ (ISO 8601 timezone-aware).",
                )
            )
        elif explicit_date_start >= explicit_date_end_exclusive:
            clarifications.append(
                ClarificationItem(
                    field="date_range",
                    code=ClarificationCode.INVALID_DATE_RANGE,
                    message="date_start phải nhỏ hơn date_end_exclusive.",
                )
            )
        else:
            d_start = explicit_date_start.astimezone(tz)
            d_end = explicit_date_end_exclusive.astimezone(tz)
            date_expr = date_expr or "explicit_range"
    else:
        if date_clar is not None:
            clarifications.append(date_clar)
        elif d_start is None or d_end is None:
            clarifications.append(
                ClarificationItem(
                    field="date_range",
                    code=ClarificationCode.MISSING_DATE_RANGE,
                    message=(
                        "Chưa xác định được khoảng ngày đối soát. "
                        "Vui lòng bổ sung ngày cụ thể (ví dụ: hôm qua hoặc 09/12/2026)."
                    ),
                    suggestions=["hôm qua", "hôm nay"],
                )
            )

    # 3. Goal mode (mandatory vs partial)
    allow_partial, goals, goal_clar = _extract_goal_mode(norm)
    if goal_clar is not None:
        clarifications.append(goal_clar)

    return TaskIntent(
        raw_query=cleaned_query,
        normalized_query=norm,
        requested_branch_ids=final_branches,
        date_start=d_start,
        date_end_exclusive=d_end,
        date_expression=date_expr,
        timezone=timezone_name,
        purpose="reconciliation",
        allow_partial_completion=allow_partial,
        forbid_raw_delete=True,
        goals=goals,
        needs_clarification=bool(clarifications),
        clarifications=clarifications,
    )
