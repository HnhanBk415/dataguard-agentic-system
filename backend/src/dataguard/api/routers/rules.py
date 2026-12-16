"""POST /api/v1/rules/validate (Owner: BE2, Sprint 3 BE-10)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from dataguard.api.deps import require_principal
from dataguard.api.errors import STANDARD_ERROR_RESPONSES
from dataguard.api.schemas import RuleValidationRequest, RuleValidationResponse
from dataguard.core.policy_model import Principal, Role
from dataguard.policy.dsl import validate_rule_expression_ast

router = APIRouter(prefix="/rules", tags=["rules"])

_RULE_VALIDATOR_ROLES: frozenset[Role] = frozenset({Role.ADMIN, Role.APPROVER})


@router.post(
    "/validate",
    response_model=RuleValidationResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Validate a typed rule proposal without activating it",
)
def validate_rule(
    payload: RuleValidationRequest,
    principal: Principal = Depends(require_principal),
) -> RuleValidationResponse:
    """Validate a proposed typed rule AST; never activates rules at runtime."""
    if not any(role in _RULE_VALIDATOR_ROLES for role in principal.roles):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Principal lacks permission to validate rule proposals.",
        )

    errors = validate_rule_expression_ast(
        rule_id=payload.rule_id,
        timing=payload.timing,
        severity=payload.severity,
        expression_ast=payload.expression_ast,
        description=payload.description,
    )
    return RuleValidationResponse(
        valid=(len(errors) == 0),
        activated=False,
        errors=errors,
    )
