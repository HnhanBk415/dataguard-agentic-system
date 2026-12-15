"""POST /api/v1/rules/validate (Owner: BE2, planned Sprint 3 BE-10)."""

from __future__ import annotations

from fastapi import APIRouter

from dataguard.api.errors import STANDARD_ERROR_RESPONSES
from dataguard.api.schemas import RuleValidationRequest, RuleValidationResponse
from dataguard.core.base import ServiceNotReadyError

router = APIRouter(prefix="/rules", tags=["rules"])


@router.post(
    "/validate",
    response_model=RuleValidationResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Validate a typed rule proposal without activating it",
)
def validate_rule(_payload: RuleValidationRequest) -> RuleValidationResponse:
    raise ServiceNotReadyError(
        "POST /api/v1/rules/validate",
        owner="BE2",
        planned_sprint="S3 BE-10",
    )
