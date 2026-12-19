"""POST /api/v1/rules/validate (Owner: BE2, Sprint 3 BE-10)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from dataguard.api.deps import require_principal
from dataguard.api.errors import STANDARD_ERROR_RESPONSES
from dataguard.api.schemas import RuleValidationRequest, RuleValidationResponse
from dataguard.core.policy_model import Principal, Role
from dataguard.policy.dsl import parse_rule_expression_text, validate_rule_expression_ast

router = APIRouter(prefix="/rules", tags=["rules"])

_RULE_VALIDATOR_ROLES: frozenset[Role] = frozenset({Role.ADMIN, Role.APPROVER})


@router.post(
    "/validate",
    response_model=RuleValidationResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Validate a typed rule proposal (AST or text expression) without activating it",
)
def validate_rule(
    payload: RuleValidationRequest,
    principal: Principal = Depends(require_principal),
) -> RuleValidationResponse:
    """Validate a proposed typed rule AST or text expression; never activates rules at runtime."""
    if not any(role in _RULE_VALIDATOR_ROLES for role in principal.roles):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Principal lacks permission to validate rule proposals.",
        )

    ast_dict = payload.expression_ast
    if ast_dict is None:
        expr_text = payload.expression_text or payload.expression
        if not expr_text:
            return RuleValidationResponse(
                valid=False,
                activated=False,
                errors=["Either expression_ast, expression_text, or expression must be provided."],
            )
        try:
            ast_dict = parse_rule_expression_text(expr_text)
        except ValueError as exc:
            return RuleValidationResponse(
                valid=False,
                activated=False,
                errors=[str(exc)],
            )

    errors = validate_rule_expression_ast(
        rule_id=payload.rule_id,
        timing=payload.timing,
        severity=payload.severity,
        expression_ast=ast_dict,
        description=payload.description,
    )
    return RuleValidationResponse(
        valid=(len(errors) == 0),
        activated=False,
        errors=errors,
    )
