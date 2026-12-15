"""All domain API routers registered on /api/v1 (one file per owner boundary)."""

from . import approvals, audit, cases, diff, health, imports, reports, rules, runs, session

ALL_ROUTERS = [
    health.router,
    session.router,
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
