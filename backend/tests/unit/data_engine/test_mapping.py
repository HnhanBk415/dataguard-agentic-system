"""Mapping proposals and confirmation validation with the three fixture schemas."""

import csv
from pathlib import Path

import pytest
import yaml

from dataguard.data_engine.mapping import MappingError, propose_mapping, validate_mapping

DATASETS = Path(__file__).resolve().parents[4] / "datasets"


@pytest.mark.parametrize("variant", ["coffee_001", "minimart_001", "schema_variant_003"])
def test_propose_and_validate_fixture_mappings(variant: str) -> None:
    directory = DATASETS / variant
    config = yaml.safe_load((directory / "mapping.yaml").read_text(encoding="utf-8"))
    for filename, source in config["sources"].items():
        with (directory / "raw" / filename).open(encoding="utf-8", newline="") as stream:
            columns = next(csv.reader(stream))
        result = propose_mapping(columns, source["entity"])
        actual = {
            proposal.canonical_field: proposal.source_column for proposal in result.proposed_mapping
        }
        assert actual == source["columns"]
        assert result.detected_columns == tuple(columns)
        assert result.missing_fields == ()
        assert result.ambiguous_fields == ()
        assert validate_mapping(columns, source["entity"], actual) == source["columns"]


def test_ambiguous_synonyms_do_not_select_one() -> None:
    result = propose_mapping(["order_id", "ma_don_hang", "ord_code"], "orders")
    assert result.ambiguous_fields == ("order_id",)
    assert [item.source_column for item in result.proposed_mapping] == [
        "order_id",
        "ma_don_hang",
        "ord_code",
    ]
    assert all(item.ambiguous for item in result.proposed_mapping)
    assert "branch_id" in result.missing_fields


def test_normalized_header_collision_is_ambiguous() -> None:
    result = propose_mapping(["order_id", " ORDER-ID "], "orders")
    assert result.ambiguous_fields == ("order_id",)
    assert len(result.proposed_mapping) == 2


def test_mapping_can_confirm_custom_headers_and_optional_field() -> None:
    mapping = {
        "provider_id": "custom bank",
        "provider_txn_id": "transaction",
        "branch_scope": "branch",
        "amount_vnd": "amount",
        "currency": "unit",
        "effective_status": "status",
        "occurred_at": "time",
    }
    assert validate_mapping(list(mapping.values()), "payments", mapping) == mapping
    assert "reference_note" not in propose_mapping([], "payments").missing_fields


@pytest.mark.parametrize(
    "columns,entity,mapping",
    [
        (["order_id", "order_id"], "orders", {}),
        (["order_id"], "unknown", {}),
        (["order_id"], "orders", {"order_id": "order_id"}),
        (
            ["a", "b", "c", "d", "e", "f"],
            "orders",
            {
                "order_id": "a",
                "branch_id": "a",
                "order_date": "c",
                "amount_vnd": "d",
                "currency": "e",
                "payment_status": "f",
            },
        ),
        (
            ["a", "b", "c", "d", "e", "f"],
            "orders",
            {
                "order_id": "missing",
                "branch_id": "b",
                "order_date": "c",
                "amount_vnd": "d",
                "currency": "e",
                "payment_status": "f",
            },
        ),
        (
            ["a", "b", "c", "d", "e", "f"],
            "orders",
            {
                "order_id": "a",
                "branch_id": "b",
                "order_date": "c",
                "amount_vnd": "d",
                "currency": "e",
                "payment_status": "f",
                "unknown": "a",
            },
        ),
    ],
)
def test_invalid_confirmation_rejected(columns: list[str], entity: str, mapping: dict) -> None:
    with pytest.raises(MappingError):
        validate_mapping(columns, entity, mapping)


def test_reject_invalid_headers_without_echoing_them() -> None:
    with pytest.raises(MappingError) as exc:
        propose_mapping(["secret", "secret"], "orders")
    assert "secret" not in str(exc.value)
