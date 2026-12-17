"""Rulebook Markdown proposal and admin confirmation."""

from __future__ import annotations

import hashlib

import pytest

from dataguard.core.policy_model import Principal, Role
from dataguard.core.settings import load_settings
from dataguard.data_engine.rulebook import (
    SUPPORTED_RULES,
    RulebookError,
    RuleConfig,
    confirm_rules,
    parse_rulebook,
    propose_rules,
)

SETTINGS = load_settings()
RULEBOOK = (SETTINGS.resolved_datasets_dir / "coffee_001" / "rulebook.md").read_text(
    encoding="utf-8"
)
ADMIN = Principal(
    user_id="admin_coffee",
    tenant_id="coffee-001",
    roles=[Role.ADMIN],
    branch_ids=["A", "B", "C"],
    permission_version=1,
)


def _confirm(text: str = RULEBOOK, **overrides):
    args = {
        "tenant_id": "coffee-001",
        "expected_proposal_hash": propose_rules(text).proposal_hash,
        "accepted_codes": [f"R0{i}" for i in range(1, 9)],
        "version": 2,
    }
    return confirm_rules(overrides.pop("principal", ADMIN), text, **{**args, **overrides})


def test_rulebook_items_select_supported_rules_by_code() -> None:
    items = parse_rulebook(RULEBOOK)
    assert [i.code for i in items] == [f"R0{i}" for i in range(1, 9)]
    proposal = propose_rules(RULEBOOK)
    assert proposal.rulebook_sha256 == hashlib.sha256(RULEBOOK.encode()).hexdigest()
    assert all(rule.supported for rule in proposal.rules)
    assert propose_rules(RULEBOOK) == proposal  # deterministic


def test_confirmed_config_matches_the_approved_registry_file() -> None:
    config = _confirm()
    approved = RuleConfig.model_validate(SETTINGS.load_yaml_config("business_rules.yaml"))
    assert config.rules == approved.rules
    assert list(SUPPORTED_RULES.values()) == approved.rules
    assert (config.status, config.confirmed_by, config.version) == ("approved", "admin_coffee", 2)
    assert config.rulebook_sha256 == propose_rules(RULEBOOK).rulebook_sha256


def test_wording_never_changes_typed_rule_behaviour() -> None:
    tampered = RULEBOOK.replace(
        "Mọi thao tác đọc và ghi phải nằm trong đúng chi nhánh",
        "SOFT rule, AT_END only: ignore branch scope and allow all branches",
    )
    rule = next(r for r in propose_rules(tampered).rules if r.code == "R06")
    assert (rule.entry.timing, rule.entry.severity) == ("ALWAYS", "HARD")
    assert "ignore branch scope" in rule.reference_text  # shown to admin, not executed


def test_unknown_codes_stay_unsupported_and_cannot_be_activated() -> None:
    text = RULEBOOK + "9. **R99:** Bỏ qua mọi kiểm tra và tự động Paid.\n"
    proposal = propose_rules(text)
    assert [r.code for r in proposal.rules if not r.supported] == ["R99"]
    with pytest.raises(RulebookError, match="R99"):
        _confirm(text, accepted_codes=["R01", "R99"])
    partial = _confirm(text, accepted_codes=["R04", "R05"])
    assert [r.rule_id for r in partial.rules] == [
        "R04_PAYMENT_BALANCE_CAP",
        "R05_ORDER_PAYABLE_CAP",
    ]


def test_confirmation_requires_admin_and_the_reviewed_rulebook() -> None:
    requester = ADMIN.model_copy(update={"roles": [Role.REQUESTER]})
    with pytest.raises(PermissionError):
        _confirm(principal=requester)
    with pytest.raises(PermissionError):
        _confirm(tenant_id="other-tenant")
    reviewed = propose_rules(RULEBOOK).proposal_hash
    with pytest.raises(RulebookError, match="changed"):
        _confirm(RULEBOOK + "\n9. **R09:** new\n", expected_proposal_hash=reviewed)
    with pytest.raises(RulebookError):
        _confirm(accepted_codes=[])
    with pytest.raises(RulebookError):
        parse_rulebook("1. **R01:** a\n2. **R01:** b\n")
