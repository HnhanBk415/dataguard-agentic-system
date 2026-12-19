"""Pick the orders one plan can settle within the policy budget.

A package is approved against one data version, so a large reconciliation has to go through in
consecutive runs. The limits themselves are never raised here: this only decides how much work
is put in front of the planner, and the policy engine still checks every plan.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from typing import Any

from dataguard.core.policy_model import CumulativeBudget


def select_batch(
    orders: Sequence[dict[str, Any]],
    links: Sequence[dict[str, Any]],
    budgets: CumulativeBudget,
) -> tuple[list[str], list[str]]:
    """Return (order IDs for this run, order IDs left for later), keeping the given order.

    Only orders that verified evidence can change count. An order is never divided; one that
    does not fit next to the others waits. If not even one fits, the first is returned alone so
    that the policy engine reports the limit instead of the run silently doing nothing.
    """
    by_order: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for link in links:
        by_order[link["order_id"]].append(link)

    batch: list[str] = []
    later: list[str] = []
    records: set[str] = set()
    operations = gross = allocations = 0
    for order in orders:
        order_id = order["order_id"]
        open_links = [x for x in by_order[order_id] if x["remaining_bound_vnd"] > 0]
        existing = sum(x["existing_allocated_vnd"] for x in by_order[order_id])
        covered = min(
            order["amount_vnd"], existing + sum(x["remaining_bound_vnd"] for x in open_links)
        )
        status = "Paid" if covered == order["amount_vnd"] else "Partial"
        status_change = int(covered > 0 and status != order["payment_status"])
        if not open_links and not status_change:
            continue
        touched = {f"orders:{order_id}", *(f"payments:{x['payment_id']}" for x in open_links)}
        needed = (
            operations + len(open_links) + status_change,
            gross + max(0, covered - existing),
            len(records | touched) + allocations + len(open_links),
        )
        if (
            needed[0] > budgets.max_operations
            or needed[1] > budgets.max_gross_allocation_vnd
            or needed[2] > budgets.max_affected_records
        ):
            later.append(order_id)
            continue
        batch.append(order_id)
        records |= touched
        operations, gross = needed[0], needed[1]
        allocations += len(open_links)
    if not batch and later:
        batch.append(later.pop(0))
    return batch, later
