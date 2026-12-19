"""Turn the ways Vietnamese files write money, dates and statuses into canonical text.

Nothing here decides: `propose_values` suggests and `read_*` apply rules an admin confirmed.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone

from dataguard.core.values import AmountFormat, DateFormat, ValueProposal

from .loaders import LoadedTable
from .mapping import branch_columns, plain_key

VIETNAM = timezone(timedelta(hours=7))  # no daylight saving
STATUSES = {
    "payment_status": frozenset({"Pending", "Partial", "Paid", "Review", "Reversed"}),
    "effective_status": frozenset({"Confirmed", "Pending", "Reversed"}),
}
_STATUS_WORDS = {
    "payment_status": {
        "Pending": ("pending", "unpaid", "chua_thanh_toan", "cho_thanh_toan", "chua_tra"),
        "Partial": ("partial", "thanh_toan_mot_phan", "tra_mot_phan", "da_coc"),
        "Paid": ("paid", "da_thanh_toan", "da_tra"),
        "Review": ("review", "can_xem_lai", "cho_kiem_tra"),
        "Reversed": ("reversed", "refunded", "da_hoan_tien", "hoan_tien"),
    },
    "effective_status": {
        "Confirmed": ("confirmed", "success", "successful", "thanh_cong", "da_xac_nhan"),
        "Pending": ("pending", "processing", "dang_xu_ly", "cho_xu_ly"),
        "Reversed": ("reversed", "refunded", "da_hoan_tien", "hoan_tien"),
    },
}
_CURRENCY_SUFFIX = re.compile(r"\s*(?:đồng|vnđ|vnd|đ|₫)\.?$", re.IGNORECASE)
_PLAIN_AMOUNT = re.compile(r"\d+")
_GROUPED_AMOUNT = {
    "dot": re.compile(r"(\d{1,3}(?:\.\d{3})+|\d+)(?:,0+)?"),
    "comma": re.compile(r"(\d{1,3}(?:,\d{3})+|\d+)(?:\.0+)?"),
}
_SLASH_DATE = re.compile(
    r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})(?:[ T,]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?"
)
_TOTAL = re.compile(r"tong(_so)?|cong|total|sub_?total|(tong_cong|grand_total)(_.*)?")


def read_amount(text: str, style: AmountFormat) -> str:
    """Whole VND digits, or ValueError. Thousands groups must be complete."""
    value = unicodedata.normalize("NFC", text).strip()
    if style == "plain":
        return value
    found = _GROUPED_AMOUNT[style].fullmatch(_CURRENCY_SUFFIX.sub("", value))
    if found is None:
        raise ValueError("amount does not follow the confirmed format")
    return re.sub(r"[.,]", "", found[1])


def read_date(text: str, style: DateFormat) -> str:
    """ISO text with an offset, or ValueError."""
    value = text.strip()
    if style == "iso":
        return value
    found = _SLASH_DATE.fullmatch(value)
    if found and style in ("dmy", "mdy"):
        first, second, year, hour, minute, seconds = (int(g or 0) for g in found.groups())
        day, month = (first, second) if style == "dmy" else (second, first)
        return datetime(year, month, day, hour, minute, seconds, tzinfo=VIETNAM).isoformat()
    if not re.match(r"\d{4}-", value):
        raise ValueError("date does not follow the confirmed format")
    parsed = datetime.fromisoformat(value)  # Excel date cells arrive like this, without offset
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=VIETNAM)).isoformat()


def read_status(text: str, status_map: Mapping[str, str]) -> str:
    value = unicodedata.normalize("NFC", text).strip()
    known = {unicodedata.normalize("NFC", k).strip(): v for k, v in status_map.items()}
    return known.get(value, value)


def total_rows(table: LoadedTable) -> tuple[int, ...]:
    """Lines such as "Tổng cộng": the first filled cell says so and no branch is given."""
    branch = branch_columns(table.columns)
    if len(branch) != 1:
        return ()
    found = []
    for row in table.rows:
        column = next((c for c in table.columns if row.values[c].strip()), None)
        if (
            column is not None
            and (column == branch[0] or not row.values[branch[0]].strip())
            and _TOTAL.fullmatch(plain_key(row.values[column]))
        ):
            found.append(row.row_number)
    return tuple(found)


def _fits(read: Callable[[str], str], values: list[str]) -> bool:
    try:
        for value in values:
            read(value)
    except ValueError:
        return False
    return True


def _amount_format(values: list[str]) -> AmountFormat | None:
    if not values:
        return None
    if all(_PLAIN_AMOUNT.fullmatch(v) for v in values):
        return "plain"
    if _fits(lambda v: read_amount(v, "dot"), values):
        return "dot"
    return "comma" if _fits(lambda v: read_amount(v, "comma"), values) else None


def _date_format(values: list[str]) -> DateFormat | None:
    if not values:
        return None
    if _fits(lambda v: read_date(v, "ymd"), values):
        aware = all(datetime.fromisoformat(v).tzinfo for v in values)
        return "iso" if aware else "ymd"
    dmy = _fits(lambda v: read_date(v, "dmy"), values)
    mdy = _fits(lambda v: read_date(v, "mdy"), values)
    if dmy == mdy:  # unreadable, or like 05/06/2026 readable both ways
        return None
    return "dmy" if dmy else "mdy"


def propose_values(
    table: LoadedTable, mapping: Mapping[str, str], *, has_currency_field: bool
) -> ValueProposal:
    """Look at every row; `mapping` holds only unambiguous canonical-field proposals."""
    totals = set(total_rows(table))
    rows = [r.values for r in table.rows if r.row_number not in totals]

    def column(*fields: str) -> list[str]:
        source = next((mapping[f] for f in fields if f in mapping), None)
        return [r[source].strip() for r in rows if r[source].strip()] if source else []

    statuses: dict[str, str | None] = {}
    for field, allowed in STATUSES.items():
        words = {w: status for status, ws in _STATUS_WORDS[field].items() for w in ws}
        for value in dict.fromkeys(column(field)):
            if value not in allowed and len(statuses) < 50:
                statuses[value] = words.get(plain_key(value))
    return ValueProposal(
        amount_format=_amount_format(column("amount_vnd")),
        date_format=_date_format(column("order_date", "occurred_at")),
        status_values=statuses,
        needs_default_currency=has_currency_field and "currency" not in mapping,
        total_rows=sorted(totals),
    )
