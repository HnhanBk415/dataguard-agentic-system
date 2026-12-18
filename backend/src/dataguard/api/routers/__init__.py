"""All domain API routers registered on /api/v1 (one file per owner boundary)."""

from . import (
    approvals,
    audit,
    cases,
    diff,
    health,
    imports,
    intake,
    reports,
    rules,
    runs,
    session,
    workspace,
)

ALL_ROUTERS = [
    health.router,
    workspace.router,
    session.router,
    intake.router,
    imports.router,
    rules.router,
    runs.router,
    cases.router,
    approvals.router,
    diff.router,
    reports.router,
    audit.router,
]

__all__ = ["ALL_ROUTERS"]
