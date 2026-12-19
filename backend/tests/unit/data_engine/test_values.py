"""Finding the header row and reading Vietnamese money, dates, statuses and total lines."""

from __future__ import annotations

import io

import openpyxl
import pytest

from dataguard.core.values import ValueRules
from dataguard.data_engine.loaders import LoadErrorCode, SourceLoadError, load_source
from dataguard.data_engine.mapping import MappingError, propose_mapping, validate_mapping
from dataguard.data_engine.normalize import NormalizationError, normalize_row
from dataguard.data_engine.values import propose_values, read_amount, read_date, total_rows


def _xlsx(**sheets: list[list[object]]) -> bytes:
    book = openpyxl.Workbook()
    book.remove(book.active)
    for title, rows in sheets.items():
        sheet = book.create_sheet(title)
        for row in rows:
            sheet.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def _table(text: str):
    return load_source(text.encode(), "csv").tables[0]


# --- header row ---------------------------------------------------------------------------


def test_report_lines_above_the_table_are_skipped_and_row_numbers_stay_original() -> None:
    rows = [
        [],
        ["BÁO CÁO BÁN HÀNG"],
        ["Số đơn", 2],
        [],
        ["Mã đơn", "Chi nhánh", "Ngày đặt", "Tổng tiền", "Trạng thái"],
        ["M1", "A", "09/12/2026", "250.000đ", "Đã thanh toán"],
    ]
    table = load_source(_xlsx(Data=rows), "xlsx").tables[0]
    assert (table.header_row, table.columns[0]) == (5, "Mã đơn")
    assert [r.row_number for r in table.rows] == [6]


@pytest.mark.parametrize("sep", [",", ";", "\t", "|"])
def test_csv_title_line_does_not_decide_the_delimiter(sep: str) -> None:
    text = f"Sao kê tháng 12\n\nma{sep}so_tien{sep}ngay\nM1{sep}600000{sep}x\n"
    source = load_source(text.encode(), "csv")
    assert (source.delimiter, source.tables[0].header_row) == (sep, 3)


def test_data_is_never_taken_for_a_header() -> None:
    # Row 1 misses one name. Rows below are complete, but they are data.
    for body in ("a,b,\nM1,A,5\nM2,B,6\n", "a,b,\nx,y,z\nu,v,w\n"):
        with pytest.raises(SourceLoadError) as info:
            load_source(body.encode(), "csv")
        assert info.value.code == LoadErrorCode.MISSING_HEADER


def test_a_sheet_without_a_table_does_not_block_the_data_sheet() -> None:
    notes = [["x", None], [1, 2]]
    data = _xlsx(Notes=notes, Orders=[["ma_don", "chi_nhanh"], ["M1", "A"]])
    source = load_source(data, "xlsx")
    assert [t.name for t in source.tables] == ["Orders"]
    assert source.warnings == ("sheet 'Notes' skipped: no usable row of column names",)
    only = load_source(data, "xlsx", table_name="Orders")
    assert [t.name for t in only.tables] == ["Orders"] and only.warnings == ()


def test_accented_headers_match_the_known_names() -> None:
    columns = ["Mã đơn hàng", "Chi nhánh", "Ngày đặt", "Số tiền (VND)", "Trạng thái"]
    proposal = propose_mapping(columns, "orders")
    assert proposal.missing_fields == ("currency",)
    assert {p.source_column for p in proposal.proposed_mapping} == set(columns)


# --- values -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "style", "expected"),
    [
        ("250.000đ", "dot", "250000"),
        ("1.500.000 VNĐ", "dot", "1500000"),
        ("250000", "dot", "250000"),
        ("1.500,00", "dot", "1500"),
        ("1,500,000.00 vnd", "comma", "1500000"),
    ],
)
def test_money_formats(text: str, style, expected: str) -> None:
    assert read_amount(text, style) == expected


@pytest.mark.parametrize(
    ("text", "style"),
    [("1.5", "dot"), ("1.50.000", "dot"), ("1,500", "dot"), ("-1.000", "dot"), ("1,5", "comma")],
)
def test_incomplete_or_foreign_grouping_is_refused(text: str, style) -> None:
    with pytest.raises(ValueError):
        read_amount(text, style)


def test_excel_fraction_is_not_read_as_thousands() -> None:
    table = load_source(_xlsx(S=[["a", "b"], ["x", 1.234]]), "xlsx").tables[0]
    with pytest.raises(ValueError):
        read_amount(table.rows[0].values["b"], "dot")


def test_dates_are_vietnam_time_and_follow_the_confirmed_order() -> None:
    assert read_date("09/12/2026", "dmy") == "2026-12-09T00:00:00+07:00"
    assert read_date("09/12/2026 08:30", "mdy") == "2026-09-12T08:30:00+07:00"
    assert read_date("2026-12-09T09:15:00", "dmy") == "2026-12-09T09:15:00+07:00"
    assert read_date("2026-12-09T00:00:00+00:00", "ymd") == "2026-12-09T00:00:00+00:00"
    for text in ("31/02/2026", "13/13/2026", "9 tháng 12"):
        with pytest.raises(ValueError):
            read_date(text, "dmy")


@pytest.mark.parametrize(
    ("dates", "expected"),
    [
        (["05/06/2026"], None),  # 5 June or 6 May: a person decides
        (["05/06/2026", "25/06/2026"], "dmy"),
        (["05/06/2026", "06/25/2026"], "mdy"),
        (["25/06/2026", "06/25/2026"], None),
        (["2026-06-05"], "ymd"),
        (["2026-06-05T00:00:00+07:00"], "iso"),
    ],
)
def test_date_order_is_proposed_only_when_the_file_settles_it(dates, expected) -> None:
    table = _table("ngay,chi_nhanh\n" + "".join(f"{d},A\n" for d in dates))
    found = propose_values(table, {"order_date": "ngay"}, has_currency_field=True)
    assert found.date_format == expected


def test_proposal_covers_money_status_currency_and_totals() -> None:
    table = _table(
        "ma_don;chi_nhanh;tien;tt\n"
        "M1;A;250.000đ;Đã thanh toán\nM2;A;1.200.000;Ghi nợ\nM3;A;1.000;Paid\n"
        "Tổng cộng (3 đơn);;1.451.000;\n"
    )
    found = propose_values(
        table, {"amount_vnd": "tien", "payment_status": "tt"}, has_currency_field=True
    )
    assert found.amount_format == "dot"
    assert found.status_values == {"Đã thanh toán": "Paid", "Ghi nợ": None}
    assert found.needs_default_currency
    assert found.total_rows == [5]


def test_only_a_label_without_a_branch_is_a_total_line() -> None:
    table = _table("ma_don,chi_nhanh,tien\nTOTAL-1,A,1\nTotal,A,2\nTotal,,3\nTổng kho,,4\n")
    assert total_rows(table) == (4,)


def test_confirmed_rules_normalize_a_row_and_defaults_stay_strict() -> None:
    row = {"m": "M1", "b": "A", "d": "09/12/2026", "t": "250.000đ", "s": "Đã thanh toán"}
    mapping = {
        "order_id": "m",
        "branch_id": "b",
        "order_date": "d",
        "amount_vnd": "t",
        "payment_status": "s",
    }
    rules = ValueRules(
        amount_format="dot",
        date_format="dmy",
        status_map={"Đã thanh toán": "Paid"},
        default_currency="VND",
    )
    result = normalize_row(row, "orders", mapping, known_branches={"A"}, rules=rules)
    assert result == {
        "order_id": "M1",
        "branch_id": "A",
        "order_date": "2026-12-08T17:00:00+00:00",
        "amount_vnd": 250000,
        "currency": "VND",
        "payment_status": "Paid",
    }
    strict = ValueRules(default_currency="VND")
    with pytest.raises(NormalizationError):
        normalize_row(row, "orders", mapping, known_branches={"A"}, rules=strict)
    with pytest.raises(ValueError):
        normalize_row(row, "orders", mapping, known_branches={"A"})


def test_default_currency_never_replaces_a_currency_column() -> None:
    columns = ["a", "b", "c", "d", "e", "f"]
    fields = ("order_id", "branch_id", "order_date", "amount_vnd", "payment_status")
    mapping = dict(zip(fields, columns, strict=False))
    assert validate_mapping(columns, "orders", mapping, default_currency=True) == mapping
    with pytest.raises(MappingError):
        validate_mapping(columns, "orders", mapping)
    with pytest.raises(MappingError):
        validate_mapping(columns, "orders", {**mapping, "currency": "f"}, default_currency=True)
