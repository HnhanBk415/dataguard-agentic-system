"""Runs, retry, and trace endpoints (Owner: BE4, planned Sprint 2 BE-08 & Sprint 3 BE-12)."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request

from dataguard.api.deps import (
    get_execution_service,
    get_policy_service,
    get_settings,
    get_simulation_service,
    require_principal,
    require_roles,
)
from dataguard.api.errors import STANDARD_ERROR_RESPONSES, ApiErrorResponse
from dataguard.api.inspection import RunView, allocated, run_view
from dataguard.api.schemas import (
    CreateRunRequest,
    CreateRunResponse,
    RetryRunResponse,
    RunDetailResponse,
    RunListItem,
    RunListResponse,
    RunTraceResponse,
)
from dataguard.core.execution import RunOutcome, RunStatus
from dataguard.core.interfaces import ExecutionService, PolicyService, SimulationService
from dataguard.core.policy_model import Principal, Role
from dataguard.core.settings import AppSettings
from dataguard.data_engine.read_service import SqliteReadBackend
from dataguard.data_engine.selection import resolve_selection
from dataguard.db.connection import get_connection
from dataguard.harness.prepare import ExecutionHarness
from dataguard.harness.sqlite_store import SqliteRunStore
from dataguard.harness.store import RunStoreError
from dataguard.planner.agent import PlannerAgent
from dataguard.planner.llm import (
    FixedDemoLLMClient,
    LLMErrorCode,
    LLMProviderError,
    create_llm_client,
)
from dataguard.simulation.adapters import (
    RunNotFoundOrOutOfScopeError,
    load_scoped_run_outcome,
)

router = APIRouter(prefix="/runs", tags=["runs"])
MAX_READ_CALLS = 45  # fewer than 2,000 orders and 2,000 payments, in pages of 100
RUN_RESPONSES = {
    code: response for code, response in STANDARD_ERROR_RESPONSES.items() if code != 501
}
RUN_DATABASE_UNAVAILABLE = {
    "model": ApiErrorResponse,
    "description": "Run database unavailable",
}


def _require_run_outcome(
    run_id: str,
    principal: Principal = Depends(require_principal),
    settings: AppSettings = Depends(get_settings),
) -> RunOutcome:
    db_path = settings.resolved_db_path
    try:
        with closing(get_connection(db_path, read_only=True)) as conn:
            return load_scoped_run_outcome(conn, principal, run_id)
    except (FileNotFoundError, RunNotFoundOrOutOfScopeError) as exc:
        raise HTTPException(status_code=404, detail="Run not found.") from exc


@router.post(
    "",
    response_model=CreateRunResponse,
    responses={
        **RUN_RESPONSES,
        503: {"model": ApiErrorResponse, "description": "Planner or run database unavailable"},
    },
    summary="Create and synchronously prepare a reconciliation run (supports Idempotency-Key)",
    description="Use confirmed imports or the scoped canonical ledger when none are selected.",
)
def create_run(
    payload: CreateRunRequest,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    principal: Principal = Depends(require_roles(Role.REQUESTER)),
    settings: AppSettings = Depends(get_settings),
    policy_service: PolicyService = Depends(get_policy_service),
    simulation_service: SimulationService = Depends(get_simulation_service),
    execution_service: ExecutionService = Depends(get_execution_service),
) -> CreateRunResponse:
    return _prepare(
        payload,
        request,
        idempotency_key,
        principal,
        settings,
        policy_service,
        simulation_service,
        execution_service,
    )


def _prepare(
    payload,
    request,
    idempotency_key,
    principal,
    settings,
    policy_service,
    simulation_service,
    execution_service,
    parent_run_id=None,
):
    branches = set(payload.branch_ids)
    if not branches.issubset(principal.branch_ids):
        raise HTTPException(status_code=403, detail="Run branches are outside your scope.")
    if (
        not payload.query.strip()
        or len(branches) != len(payload.branch_ids)
        or payload.date_start.utcoffset() is None
        or payload.date_end_exclusive.utcoffset() is None
        or payload.date_start >= payload.date_end_exclusive
        or (idempotency_key is not None and not idempotency_key.strip())
    ):
        raise HTTPException(status_code=422, detail="Invalid query, scope, dates, or retry key.")
    if not settings.resolved_db_path.is_file():
        raise HTTPException(status_code=503, detail="Run database is not initialized.")

    selection = None
    if payload.import_ids:
        try:
            with closing(get_connection(settings.resolved_db_path)) as conn:
                selection = resolve_selection(
                    conn,
                    principal,
                    payload.import_ids,
                    payload.branch_ids,
                    payload.date_start,
                    payload.date_end_exclusive,
                )
        except (ValueError, PermissionError) as exc:
            raise HTTPException(422, "Select confirmed orders and payments in scope.") from exc
    try:
        planner = getattr(request.app.state, "planner_agent", None)
        if planner is None:
            try:
                llm_client = create_llm_client(settings)
            except LLMProviderError as exc:
                if exc.code == LLMErrorCode.MISSING_API_KEY:
                    llm_client = FixedDemoLLMClient(model=settings.llm_model)
                else:
                    raise
            planner = PlannerAgent(
                llm_client=llm_client,
                read_backend=SqliteReadBackend(
                    settings.resolved_db_path,
                    selection=selection,
                    rules_path=settings.resolved_config_dir / "business_rules.yaml",
                ),
                policy_service=policy_service,
                max_read_calls=MAX_READ_CALLS,
            )
    except LLMProviderError as exc:
        raise HTTPException(status_code=503, detail="Run planner is unavailable.") from exc

    harness = ExecutionHarness(
        settings=settings,
        db_path=settings.resolved_db_path,
        planner=planner,
        policy_service=policy_service,
        simulation_service=simulation_service,
        run_store=SqliteRunStore(settings.resolved_db_path),
        execution_service=execution_service,
    )
    try:
        outcome = harness.prepare(
            principal,
            query=payload.query,
            parent_run_id=parent_run_id,
            import_ids=payload.import_ids,
            selection=selection,
            explicit_branch_ids=payload.branch_ids,
            explicit_date_start=payload.date_start,
            explicit_date_end_exclusive=payload.date_end_exclusive,
            allow_partial_completion=payload.allow_partial_completion,
            idempotency_key=idempotency_key,
            timezone_name=settings.timezone,
        )
    except RunStoreError as exc:
        if exc.code == "IDEMPOTENCY_CONFLICT":
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if exc.code == "RUN_NOT_FOUND":
            raise HTTPException(status_code=404, detail="Run not found.") from exc
        raise
    return CreateRunResponse(
        run_id=outcome.run_id,
        status=outcome.status,
        revision=outcome.revision,
        parent_run_id=parent_run_id or outcome.parent_run_id,
    )


@router.get(
    "",
    response_model=RunListResponse,
    responses={**RUN_RESPONSES, 503: RUN_DATABASE_UNAVAILABLE},
    summary="List persisted runs within the caller's tenant and branch scope",
)
def list_runs(
    mine: bool = False,
    status: RunStatus | None = None,
    cursor: str | None = Query(default=None, min_length=1, max_length=128),
    limit: int = Query(default=50, ge=1, le=100),
    principal: Principal = Depends(require_principal),
    settings: AppSettings = Depends(get_settings),
) -> RunListResponse:
    try:
        store = SqliteRunStore(settings.resolved_db_path)
        rows = store.list_scoped(
            principal, mine=mine, status=status, cursor=cursor, limit=limit + 1
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=503, detail="Run database is not initialized.") from exc
    return RunListResponse(
        items=[
            RunListItem(
                run_id=row["run_id"],
                title=row["run_id"],
                status=RunStatus(row["status"]),
                created_by=row["requester_id"],
                created_at=datetime.fromisoformat(row["created_at"]),
                change_count=row["change_count"],
                allocated_vnd=allocated(RunOutcome.model_validate_json(row["outcome_json"])),
            )
            for row in rows[:limit]
        ],
        next_cursor=rows[limit - 1]["run_id"] if len(rows) > limit else None,
    )


@router.get(
    "/{run_id}",
    response_model=RunDetailResponse,
    responses=RUN_RESPONSES,
    summary="Fetch full run outcome (status, plan, violations, trace, diff, edits, receipt)",
)
def get_run(view: RunView = Depends(run_view)) -> RunDetailResponse:
    return view.detail()


@router.post(
    "/{run_id}/retry",
    response_model=RetryRunResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Create a linked run on fresh data after drift, review, or a partly finished batch",
)
def retry_run(
    request: Request,
    view: RunView = Depends(run_view),
    principal: Principal = Depends(require_principal),
    settings: AppSettings = Depends(get_settings),
    policy_service: PolicyService = Depends(get_policy_service),
    simulation_service: SimulationService = Depends(get_simulation_service),
    execution_service: ExecutionService = Depends(get_execution_service),
) -> RetryRunResponse:
    is_requester = (
        Role.REQUESTER in principal.roles and view.record.requester_id == principal.user_id
    )
    is_drift_approver = (
        view.run.status == RunStatus.DRIFTED
        and any(r in (Role.APPROVER, Role.ADMIN) for r in principal.roles)
    )
    if not (is_requester or is_drift_approver):
        raise HTTPException(403, "Caller is not authorized to retry this run.")
    continues = (
        view.run.status == RunStatus.PARTIAL_COMPLETED and view.run.remaining_order_count > 0
    )
    if not view.payload or not (
        continues
        or view.run.status
        in (
            RunStatus.DRIFTED,
            RunStatus.NEEDS_REVIEW,
            RunStatus.ROLLED_BACK,
            RunStatus.FAILED,
        )
    ):
        raise HTTPException(409, "Run cannot be retried.")
    child = _prepare(
        CreateRunRequest.model_validate(view.payload),
        request,
        f"retry:{view.run.run_id}",
        principal,
        settings,
        policy_service,
        simulation_service,
        execution_service,
        view.run.run_id,
    )
    return RetryRunResponse(run_id=child.run_id, parent_run_id=view.run.run_id, status=child.status)


@router.get(
    "/{run_id}/trace",
    response_model=RunTraceResponse,
    responses=RUN_RESPONSES,
    summary="Fetch scoped persisted run events, violations, and repairs",
)
def get_run_trace(outcome: RunOutcome = Depends(_require_run_outcome)) -> RunTraceResponse:
    return RunTraceResponse(
        run_id=outcome.run_id,
        status=outcome.status,
        events=outcome.trace,
        violations=outcome.violations,
        repairs=outcome.repairs,
    )
