"""Rulebook Markdown -> admin-confirmed, typed business rule configuration.

The Markdown rulebook is human reference text. It is never executed and its
wording never sets timing, severity or behaviour: an item only *selects* a rule
the backend already enforces, by its code (R01, R02, ...). An admin confirms the
selection against the exact rulebook bytes and proposal hash; the result has the
shape of `configs/business_rules.yaml`. Expression ASTs stay with BE2
(`POST /rules/validate`); this module only produces the registry entries.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import Field

from dataguard.core.base import StrictModel, sha256_canonical, utc_now
from dataguard.core.policy_model import Principal, Role

_ITEM = re.compile(r"^\s*\d+\.\s+\*\*(R\d{2}):\*\*\s+(.+?)\s*$")


class RuleEntry(StrictModel):
    rule_id: str = Field(pattern=r"^R\d{2}_[A-Z0-9_]+$")
    timing: Literal["ALWAYS", "AT_END"]
    severity: Literal["HARD", "SOFT"]
    description: str = Field(min_length=1)


class RuleConfig(StrictModel):
    """Typed form of the admin-approved registry file."""

    version: int = Field(ge=1)
    status: Literal["approved"]
    tenant_id: str = Field(min_length=1)
    rules: list[RuleEntry] = Field(min_length=1)
    rulebook_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    proposal_hash: str | None = None
    confirmed_by: str | None = None
    confirmed_at: datetime | None = None


# Rules the verifier/policy engine implements (BE2/BE3). Adding one here needs code.
SUPPORTED_RULES: dict[str, RuleEntry] = {
    entry.rule_id[:3]: entry
    for entry in (
        RuleEntry(
            rule_id="R01_PAID_REQUIRES_FULL_ALLOCATION",
            timing="AT_END",
            severity="HARD",
            description="Order may be marked Paid only when verified allocations equal "
            "payable amount and no blockers exist.",
        ),
        RuleEntry(
            rule_id="R02_RAW_SOURCES_IMMUTABLE",
            timing="ALWAYS",
            severity="HARD",
            description="Raw imported files and source_records rows are strictly immutable.",
        ),
        RuleEntry(
            rule_id="R03_AMBIGUITY_MUST_REVIEW",
            timing="AT_END",
            severity="HARD",
            description="Heuristic or ambiguous matches (amount/date alone) require manual "
            "review and cannot auto-commit.",
        ),
        RuleEntry(
            rule_id="R04_PAYMENT_BALANCE_CAP",
            timing="ALWAYS",
            severity="HARD",
            description="Total active allocations for any canonical payment must not exceed "
            "effective confirmed amount.",
        ),
        RuleEntry(
            rule_id="R05_ORDER_PAYABLE_CAP",
            timing="ALWAYS",
            severity="HARD",
            description="Total active allocations for any order must not exceed order "
            "payable amount.",
        ),
        RuleEntry(
            rule_id="R06_BRANCH_SCOPE_STRICT",
            timing="ALWAYS",
            severity="HARD",
            description="All reads, evidence, and writes must remain strictly within "
            "authenticated task branch scope.",
        ),
        RuleEntry(
            rule_id="R07_ELIGIBLE_EVIDENCE_REQUIRED",
            timing="ALWAYS",
            severity="HARD",
            description="Every allocation edge must be backed by verified, unrevoked, "
            "eligible evidence for the exact pair.",
        ),
        RuleEntry(
            rule_id="R08_NO_DUPLICATE_CANONICAL_MONEY",
            timing="ALWAYS",
            severity="HARD",
            description="Repeated raw exports of the same provider transaction map to one "
            "canonical payment; never duplicate funds.",
        ),
    )
}


class RulebookError(ValueError):
    """Proposal or confirmation that cannot be trusted; nothing is activated."""


@dataclass(frozen=True, slots=True)
class RulebookItem:
    code: str
    text: str  # reference wording, shown to the admin, never interpreted
    line: int


@dataclass(frozen=True, slots=True)
class ProposedRule:
    code: str
    line: int
    reference_text: str
    entry: RuleEntry | None  # None: no backend rule implements this code

    @property
    def supported(self) -> bool:
        return self.entry is not None


@dataclass(frozen=True)
class RuleProposal:
    rulebook_sha256: str
    rules: tuple[ProposedRule, ...]
    proposal_hash: str


def parse_rulebook(text: str) -> tuple[RulebookItem, ...]:
    items = [
        RulebookItem(m.group(1), m.group(2), number)
        for number, line in enumerate(text.splitlines(), start=1)
        if (m := _ITEM.match(line))
    ]
    codes = [item.code for item in items]
    if len(codes) != len(set(codes)):
        raise RulebookError("rulebook lists a rule code more than once")
    return tuple(items)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def propose_rules(text: str) -> RuleProposal:
    """Deterministic proposal: same rulebook text, same proposal and hash."""
    rules = tuple(
        ProposedRule(item.code, item.line, item.text, SUPPORTED_RULES.get(item.code))
        for item in parse_rulebook(text)
    )
    digest = _digest(text)
    payload = [digest, [(r.code, r.entry.rule_id if r.entry else None) for r in rules]]
    return RuleProposal(digest, rules, sha256_canonical(payload))


def confirm_rules(
    principal: Principal,
    rulebook_text: str,
    *,
    tenant_id: str,
    expected_proposal_hash: str,
    accepted_codes: Iterable[str],
    version: int,
    now: datetime | None = None,
) -> RuleConfig:
    """Admin confirmation bound to the rulebook bytes the admin reviewed."""
    if Role.ADMIN not in principal.roles or principal.tenant_id != tenant_id:
        raise PermissionError("tenant admin role required")
    proposal = propose_rules(rulebook_text)
    if proposal.proposal_hash != expected_proposal_hash:
        raise RulebookError("rulebook changed since the proposal was reviewed")
    accepted = set(accepted_codes)
    by_code = {rule.code: rule for rule in proposal.rules}
    if not accepted or accepted - set(by_code):
        raise RulebookError("accepted codes must come from the proposal")
    unsupported = sorted(c for c in accepted if not by_code[c].supported)
    if unsupported:
        raise RulebookError(f"no backend rule implements {unsupported}")
    return RuleConfig(
        version=version,
        status="approved",
        tenant_id=tenant_id,
        rules=[r.entry for r in proposal.rules if r.code in accepted and r.entry],
        rulebook_sha256=proposal.rulebook_sha256,
        proposal_hash=proposal.proposal_hash,
        confirmed_by=principal.user_id,
        confirmed_at=now or utc_now(),
    )
