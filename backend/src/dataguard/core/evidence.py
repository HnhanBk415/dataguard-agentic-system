"""Evidence, source locators, provenance graph edges, and eligible allocation links."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import Field, StrictInt, model_validator

from .base import StrictModel, utc_now
from .policy_model import Capability


class ProvenanceNodeType(StrEnum):
    SOURCE = "Source"
    SOURCE_RECORD = "SourceRecord"
    CANONICAL_ENTITY = "CanonicalEntity"
    EVIDENCE = "Evidence"
    APPROVED_RULE = "ApprovedRule"
    ACTION = "Action"
    PLAN_REVISION = "PlanRevision"
    MUTATION = "Mutation"


class ProvenanceEdgeType(StrEnum):
    """Frozen directed provenance edge vocabulary."""

    EXTRACTED_FROM = "EXTRACTED_FROM"
    REPRESENTS = "REPRESENTS"
    MATCHED_BY = "MATCHED_BY"
    SUPPORTED_BY = "SUPPORTED_BY"
    GOVERNED_BY = "GOVERNED_BY"
    PROPOSES = "PROPOSES"
    RESULTS_IN = "RESULTS_IN"


class EvidenceEligibility(StrEnum):
    VERIFIED_FOR_ALLOCATION = "VERIFIED_FOR_ALLOCATION"
    CONFIRMED_MANUAL = "CONFIRMED_MANUAL"
    REVIEW_ONLY = "REVIEW_ONLY"
    INELIGIBLE = "INELIGIBLE"
    REVOKED = "REVOKED"


class EvidenceRelation(StrEnum):
    EXACT_ORDER_REF = "EXACT_ORDER_REF"
    SETTLEMENT_1_TO_N = "SETTLEMENT_1_TO_N"
    SOURCE_DUPLICATE = "SOURCE_DUPLICATE"
    AMOUNT_DATE_HEURISTIC = "AMOUNT_DATE_HEURISTIC"
    REVERSAL = "REVERSAL"
    MANUAL_CONFIRMATION = "MANUAL_CONFIRMATION"


class SourceLocator(StrictModel):
    """Exact immutable pointer into a raw imported source."""

    source_id: str = Field(min_length=1)
    source_type: str = Field(min_length=1)  # csv | xlsx | sqlite
    source_hash: str = Field(min_length=1)
    sheet: str | None = None
    row: StrictInt | None = Field(default=None, ge=1)
    record_pk: str | None = None


class ProvenanceEdge(StrictModel):
    """Directed edge in the SQLite provenance adjacency graph."""

    edge_id: str = Field(min_length=1)
    edge_type: ProvenanceEdgeType
    from_node_type: ProvenanceNodeType
    from_node_id: str = Field(min_length=1)
    to_node_type: ProvenanceNodeType
    to_node_id: str = Field(min_length=1)
    version: StrictInt = Field(default=1, ge=1)


class Evidence(StrictModel):
    """Opaque server-issued evidence record with provenance and capability bounds."""

    evidence_id: str = Field(min_length=1)
    tenant_id: str = Field(min_length=1)
    branch_scope: list[str] = Field(min_length=1)
    relation: EvidenceRelation
    claim: str = Field(min_length=1)
    source_locator: SourceLocator
    source_record_id: str = Field(min_length=1)
    canonical_entity_ids: list[str] = Field(default_factory=list)
    payment_id: str | None = None
    order_id: str | None = None
    amount_bound_vnd: StrictInt | None = Field(default=None, ge=0)
    eligibility: EvidenceEligibility
    capability: Capability
    evidence_version: StrictInt = Field(default=1, ge=1)
    created_at: datetime = Field(default_factory=utc_now)
    import_id: str | None = None
    filename: str | None = None
    purpose: str = "reconciliation"
    used_in_steps: list[StrictInt] = Field(default_factory=list)


class EligibleLink(StrictModel):
    """Verified payment-to-order candidate edge exported by BE1 for verification & EPCR."""

    payment_id: str = Field(min_length=1)
    order_id: str = Field(min_length=1)
    branch_id: str = Field(min_length=1)
    currency: str = Field(default="VND", pattern="^[A-Z]{3}$")
    evidence_ids: list[str] = Field(min_length=1)
    max_amount_vnd: StrictInt = Field(ge=0)
    existing_allocated_vnd: StrictInt = Field(default=0, ge=0)
    remaining_bound_vnd: StrictInt = Field(ge=0)
    evidence_version: StrictInt = Field(default=1, ge=1)

    @model_validator(mode="after")
    def _check_remaining_bound(self) -> EligibleLink:
        expected = self.max_amount_vnd - self.existing_allocated_vnd
        if expected < 0 or self.remaining_bound_vnd != expected:
            raise ValueError(
                "remaining_bound_vnd must equal max_amount_vnd - existing_allocated_vnd (>= 0)"
            )
        return self
