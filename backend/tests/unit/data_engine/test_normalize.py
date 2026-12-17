"""Normalization and duplicate detection against real synthetic fixture mappings."""

import csv
from pathlib import Path

import pytest
import yaml

from dataguard.data_engine.fingerprint import import_fingerprint, payment_identity
from dataguard.data_engine.normalize import (
    NormalizationError,
    deduplicate_payments,
    normalize_amount,
    normalize_row,
    normalize_timestamp,
)

DATASETS = Path(__file__).resolve().parents[4] / "datasets"


@pytest.mark.parametrize("variant", ["coffee_001", "minimart_001", "schema_variant_003"])
def test_all_fixture_rows_normalize_with_confirmed_mapping(variant: str) -> None:
    directory = DATASETS / variant
    config = yaml.safe_load((directory / "mapping.yaml").read_text(encoding="utf-8"))
    for filename, source in config["sources"].items():
        with (directory / "raw" / filename).open(encoding="utf-8", newline="") as raw:
            for row in csv.DictReader(raw):
                before = dict(row)
                normalized = normalize_row(
                    row, source["entity"], source["columns"], known_branches={"A", "B", "C"}
                )
                assert isinstance(normalized["amount_vnd"], int)
                assert row == before


def test_payment_deduplication_preserves_rows_and_quarantines_conflicts() -> None:
    directory = DATASETS / "coffee_001"
    config = yaml.safe_load((directory / "mapping.yaml").read_text(encoding="utf-8"))
    source = config["sources"]["bank_statement.csv"]
    with (directory / "raw" / "bank_statement.csv").open(encoding="utf-8", newline="") as raw:
        rows = [
            (
                number,
                normalize_row(row, "payments", source["columns"], known_branches={"A", "B", "C"}),
            )
            for number, row in enumerate(csv.DictReader(raw), start=2)
        ]
    candidates, conflicts = deduplicate_payments("tenant", rows)
    assert not conflicts
    assert len(candidates) == 4
    assert candidates[0].row_refs == (2, 3)
    assert candidates[0].values["amount_vnd"] == 600000
    assert candidates[0].values["occurred_at"] == "2026-12-09T05:00:00+00:00"
    conflict_row = dict(rows[1][1], amount_vnd=1)
    candidates, conflicts = deduplicate_payments("tenant", [rows[0], (3, conflict_row)])
    assert candidates == []
    assert conflicts[0].row_refs == (2, 3)


@pytest.mark.parametrize("value", ["1.2", "1,000", "-1", "", "NaN", str(2**63)])
def test_invalid_amounts_are_rejected(value: str) -> None:
    with pytest.raises(ValueError):
        normalize_amount(value)


def test_timezone_required_and_converted() -> None:
    assert normalize_timestamp("2026-12-09T00:30:00+07:00") == "2026-12-08T17:30:00+00:00"
    with pytest.raises(ValueError):
        normalize_timestamp("2026-12-09T00:30:00")


def test_unknown_branch_is_not_assigned() -> None:
    row = {
        "order_id": "A1",
        "branch_id": "X",
        "order_date": "2026-01-01T00:00:00+07:00",
        "amount_vnd": "1",
        "currency": "VND",
        "payment_status": "Pending",
    }
    with pytest.raises(NormalizationError) as exc:
        normalize_row(row, "orders", {key: key for key in row}, known_branches={"A"})
    assert exc.value.field == "branch_id"
    assert "X" not in str(exc.value)


def test_fingerprints_follow_database_keys() -> None:
    digest = "a" * 64
    assert import_fingerprint("t", digest, "a.csv") == import_fingerprint("t", digest, "a.csv")
    assert import_fingerprint("t", digest, "a.csv") != import_fingerprint("t", digest, "b.csv")
    assert import_fingerprint("t", digest, "a.csv") != import_fingerprint("u", digest, "a.csv")
    with pytest.raises(ValueError):
        import_fingerprint("t", "bad", "a.csv")
    assert payment_identity("t", "bank", "tx") != payment_identity("u", "bank", "tx")
    assert payment_identity("t", "bank", "tx") != payment_identity("t", "other", "tx")
