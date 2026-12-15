/**
 * SYNTHETIC_DEV_EXAMPLE payloads ONLY for local dev/test Storybook or MSW mocking (BE-01C).
 * NEVER import into production API execution paths and NEVER present as real engine output.
 */

import type { RunDetailResponse } from "../api/types";

export const SYNTHETIC_DEV_LABEL = "SYNTHETIC_DEV_MOCK_NOT_LIVE_BACKEND" as const;

export const SYNTHETIC_AWAITING_APPROVAL_RUN: RunDetailResponse = {
  run_id: "RUN-SYNTHETIC-001",
  parent_run_id: null,
  status: "AWAITING_APPROVAL",
  revision: 1,
  plan: {
    plan_id: "PLAN-SYNTHETIC-001",
    task_id: "TASK-SYNTHETIC-001",
    revision: 1,
    goal_refs: ["GOAL-RECON-BRANCH-A"],
    source: "controlled_fault_fixture",
    atomic_groups: [{ group_id: "GRP-A104", action_ids: ["a4", "a8"] }],
    actions: [
      {
        action_id: "a4",
        tool: "allocate_payment",
        kind: "write",
        args: { payment_id: "P101", order_id: "A104", amount_vnd: 200000 },
        depends_on: [],
        evidence_ids: ["EV-P101-A104"],
        goal_ids: ["GOAL-RECON-BRANCH-A"],
        optional: false,
        rationale: "Synthetic example allocation for FE contract alignment only.",
      },
      {
        action_id: "a8",
        tool: "update_payment_status",
        kind: "write",
        args: { order_id: "A104", status: "Paid" },
        depends_on: ["a4"],
        evidence_ids: ["EV-P101-A104"],
        goal_ids: ["GOAL-RECON-BRANCH-A"],
        optional: false,
        rationale: "Synthetic example status update after verified allocation.",
      },
    ],
  },
  cases: [
    {
      case_id: "CASE-SYNTHETIC-A104",
      branch_id: "A",
      discrepancy_type: "STATUS_MISMATCH",
      order_id: "A104",
      payment_id: "P101",
      amount_vnd: 200000,
      evidence_ids: ["EV-P101-A104"],
      status: "Open",
    },
  ],
  violations: [],
  trace: [],
  diff: [
    {
      table: "orders",
      pk: "A104",
      op: "UPDATE",
      before: { payment_status: "Pending" },
      after: { payment_status: "Paid" },
      changed_fields: ["payment_status"],
      induced: false,
      action_id: "a8",
    },
  ],
  repairs: [],
  package_hash: "synthetic-example-package-hash-not-real",
  receipt: null,
  unresolved_goals: [],
};
