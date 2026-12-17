/**
 * MOCK API — dev/test only (enabled by VITE_ENABLE_MOCKS=true in `npm run dev`).
 * Same schema as docs/openapi.json; data mirrors the Figma screens. Never used in production builds
 * and never presented as real engine output: every page shows a MOCK badge while this is active.
 */
import { DataGuardApiError } from "../api/client";
import type { ApiLike } from "../app/api";
import type {
  DiscrepancyCaseSummary,
  ImportMetadataResponse,
  RowChange,
  RunDetailResponse,
  RunStatus,
  SessionLoginResponse,
  TraceEvent,
} from "../api/types";

const NOW = "2026-12-17T10:38:00Z";
const delay = <T,>(v: T, ms = 250) => new Promise<T>((r) => setTimeout(() => r(structuredClone(v)), ms));
const fail = (status: number, code: string, message: string) =>
  Promise.reject(new DataGuardApiError(status, { code, message, request_id: "mock-req" }));

const USERS: Record<string, SessionLoginResponse["user"]> = {
  accountant_a: { user_id: "u-acc-a", username: "accountant_a", tenant_id: "coffee-001", roles: ["requester"], branch_ids: ["A"], permission_version: 1 },
  manager_a: { user_id: "u-mgr-a", username: "manager_a", tenant_id: "coffee-001", roles: ["approver"], branch_ids: ["A"], permission_version: 1 },
  admin: { user_id: "u-admin", username: "admin", tenant_id: "coffee-001", roles: ["admin", "approver", "requester"], branch_ids: ["A", "B", "C"], permission_version: 1 },
};

const ev = (seq: number, stage: string, event_type: string, actor_id: string, time: string): TraceEvent => ({
  event_id: `evt_${seq}`,
  run_id: "run_7f3a2c",
  seq,
  stage,
  event_type,
  actor_id,
  timestamp: `2026-12-17T${time}:00Z`,
  payload: {},
  event_hash: `${seq}a1f0${seq}c94d${seq}`,
});

const CASES: DiscrepancyCaseSummary[] = [
  { case_id: "CASE-031", branch_id: "A", discrepancy_type: "Đơn không có thanh toán khớp", order_id: "A104", payment_id: null, amount_vnd: 640000, evidence_ids: [], status: "OPEN" },
  { case_id: "CASE-032", branch_id: "A", discrepancy_type: "Một thanh toán, hai đơn ứng viên", order_id: "A105", payment_id: "P101", amount_vnd: 1200000, evidence_ids: [], status: "NEEDS_MATCH" },
  { case_id: "CASE-033", branch_id: "A", discrepancy_type: "Lệch số tiền", order_id: "A107", payment_id: "P102", amount_vnd: 15000, evidence_ids: ["ev_8813"], status: "OPEN" },
  { case_id: "CASE-034", branch_id: "A", discrepancy_type: "Thiếu chứng từ đối chiếu", order_id: "A108", payment_id: "P103", amount_vnd: 2245000, evidence_ids: ["ev_8812"], status: "OPEN" },
];

const alloc = (order: string, amount: number, action: string): RowChange => ({
  table: "payment_allocations",
  pk: `P100→${order}`,
  op: "INSERT",
  before: null,
  after: { amount_vnd: amount },
  changed_fields: ["amount_vnd"],
  induced: false,
  action_id: action,
});
const status = (table: string, pk: string, before: string, after: string, induced = false): RowChange => ({
  table,
  pk,
  op: "UPDATE",
  before: { reconciliation_status: before },
  after: { reconciliation_status: after },
  changed_fields: ["reconciliation_status"],
  induced,
  action_id: null,
});

function baseRun(run_id: string, s: RunStatus): RunDetailResponse {
  return {
    run_id,
    parent_run_id: null,
    status: s,
    revision: 2,
    plan: { plan_id: `plan_${run_id}`, task_id: `task_${run_id}`, revision: 2, goal_refs: ["GOAL-RECON-A"], actions: [], atomic_groups: [], source: "epcr" },
    cases: CASES,
    violations: [
      { code: "ALLOCATION_EXCEEDS_PAYMENT", stage: "SIMULATION", severity: "HARD", action_id: "a3", rule_id: "R-ALLOC-01", resource_keys: ["P100"], magnitude: 150000, baseline_delta: "RESOLVED", repairable: true, allowed_repair_ops: ["ADJUST"], sanitized_detail: "Vượt 150.000 ₫ so với P100", evidence_ids: [] },
      { code: "EVIDENCE_MISSING", stage: "POLICY", severity: "SOFT", action_id: "a4", rule_id: "R-EVID-02", resource_keys: ["A108"], magnitude: null, baseline_delta: "UNCHANGED", repairable: true, allowed_repair_ops: ["DEFER"], sanitized_detail: "A108 chưa có chứng cứ", evidence_ids: [] },
    ],
    trace: [
      ev(1, "prepare", "Tạo run", "accountant_a", "10:37"),
      ev(2, "plan", "Lập kế hoạch 4 hành động", "agent", "10:37"),
      ev(3, "policy", "1 vi phạm, 1 thiếu chứng cứ", "policy", "10:37"),
      ev(4, "repair", "Sửa: ADJUST a3, DEFER a4", "agent", "10:38"),
      ev(5, "simulate", "Mô phỏng lại: đạt", "simulation", "10:38"),
    ],
    diff: [
      alloc("A101", 1500000, "a1"),
      alloc("A102", 820000, "a2"),
      alloc("A103", 430000, "a3"),
      status("orders", "A101", "Chờ thanh toán", "Đã thanh toán"),
      status("orders", "A102", "Chờ thanh toán", "Đã thanh toán"),
      status("orders", "A103", "Chờ thanh toán", "Đã thanh toán"),
      status("payments", "P100", "Chưa phân bổ", "Đã phân bổ hết", true),
    ],
    repairs: [
      {
        status: "OPTIMAL",
        original_revision: 1,
        repaired_revision: 2,
        edits: [
          { op: "ADJUST", target_action_id: "a3", replacement_actions: [], evidence_ids: [], reason: "Giảm phân bổ cho A103 từ 580.000 xuống 430.000 để tổng không vượt P100", cost: 1 },
          { op: "DEFER", target_action_id: "a4", replacement_actions: [], evidence_ids: [], reason: "A108 thiếu chứng cứ; chuyển vào báo cáo chưa giải quyết", cost: 1 },
        ],
        remaining_violations: [],
        attempts: 1,
        elapsed_ms: 41,
        reason: "repaired",
      },
    ],
    package_hash: "9a07c3d1e5b2f48a0d6e21b",
    receipt: null,
    unresolved_goals: [],
  };
}

const RUNS: Record<string, RunDetailResponse> = {
  run_7f3a2c: baseRun("run_7f3a2c", "AWAITING_APPROVAL"),
  run_5d02: { ...baseRun("run_5d02", "SAFE_STOP"), diff: [], repairs: [], package_hash: null },
  run_4c77: { ...baseRun("run_4c77", "DRIFTED") },
};

const IMPORTS: Record<string, ImportMetadataResponse> = {
  imp_5b61: {
    import_id: "imp_5b61",
    tenant_id: "coffee-001",
    source_type: "xlsx",
    filename: "settlements_nov.xlsx",
    file_sha256: "5b61a9e0f1c2d3e4b5a6978877665544332211009988c94d",
    schema_variant: "vnpay_settlement_v1",
    mapping_version: 0,
    mapping_status: "pending",
    row_count: 412,
    uploaded_by: "accountant_a",
    created_at: "2026-12-17T10:14:00Z",
  },
};

export function createMockApi(): ApiLike {
  return {
    getHealth: () => fail(501, "MOCK", "health not mocked"),
    login: ({ username, password }) => (USERS[username] && password ? delay({ access_token: `mock-${username}`, token_type: "bearer" as const, expires_at: "2099-01-01T00:00:00Z", user: USERS[username] }) : fail(401, "INVALID_CREDENTIALS", "Invalid credentials")),
    uploadImport: (file, source_type) => {
      const id = `imp_${Math.random().toString(16).slice(2, 6)}`;
      IMPORTS[id] = { ...IMPORTS.imp_5b61, import_id: id, filename: file.name, source_type, created_at: new Date().toISOString() };
      return delay({ import_id: id, filename: file.name, source_type, file_sha256: IMPORTS[id].file_sha256, row_count: 412, mapping_status: "pending" as const, warnings: [] }, 600);
    },
    getImport: (id) => (IMPORTS[id] ? delay(IMPORTS[id]) : fail(404, "NOT_FOUND", "Import not found")),
    getImportSchema: (id) =>
      delay({
        import_id: id,
        source_version: 1,
        detected_columns: ["txn_ref", "settle_amount", "settle_date", "branch", "note"],
        sample_rows: [],
        proposed_mapping: [
          { canonical_field: "payment_id", source_column: "txn_ref", confidence: 0.98, ambiguous: false },
          { canonical_field: "amount_vnd", source_column: "settle_amount", confidence: 0.95, ambiguous: false },
          { canonical_field: "settled_at", source_column: "settle_date", confidence: 0.91, ambiguous: false },
          { canonical_field: "branch_id", source_column: "branch", confidence: 0.99, ambiguous: false },
          { canonical_field: "memo", source_column: "note", confidence: 0.42, ambiguous: true },
        ],
        warnings: ["confirm manually: ['memo'] are ambiguous"],
      }),
    confirmMapping: (id) => {
      IMPORTS[id] = { ...IMPORTS[id], mapping_status: "confirmed", mapping_version: 1 };
      return delay({ import_id: id, mapping_version: 1, mapping_status: "confirmed" as const, confirmed_by: "admin", confirmed_at: NOW });
    },
    createRun: () => delay({ run_id: "run_7f3a2c", status: "AWAITING_APPROVAL" as const, revision: 2, parent_run_id: null }, 1500),
    getRun: (id) => (RUNS[id] ? delay(RUNS[id]) : fail(404, "NOT_FOUND", "Run not found")),
    decideRun: (id, { approved, package_hash }) => {
      RUNS[id] = { ...RUNS[id], status: approved ? "APPROVED" : "REJECTED" };
      return delay({ run_id: id, package_hash, status: RUNS[id].status, approved, approver_id: "manager_a", decided_at: NOW });
    },
    commitRun: (id, { package_hash }, key) => {
      const receipt = { receipt_id: "rcpt_31a9", run_id: id, package_hash, idempotency_key: key, committed_by: "manager_a", committed_at: NOW, data_version_before: 41, data_version_after: 42, committed_diff: RUNS[id].diff, status: "COMMITTED" as const, audit_head_hash: "c0de5e1a77f1" };
      RUNS[id] = { ...RUNS[id], status: "COMMITTED", receipt };
      return delay({ run_id: id, status: "COMMITTED" as const, receipt, drift_detected: false, rolled_back: false });
    },
    getPlanDiff: (id, revision) => delay({ run_id: id, revision, diff_type: "PREDICTED" as const, verified: true, changes: RUNS[id]?.diff ?? [] }),
    getReport: (id) => {
      const run = RUNS[id];
      if (!run) return fail(404, "NOT_FOUND", "Run not found");
      return delay({
        run_id: id,
        format: "json" as const,
        basis: run.status === "COMMITTED" ? ("COMMITTED" as const) : ("SIMULATED_ONLY" as const),
        status: run.status,
        total_orders_vnd: 6850000,
        total_allocated_vnd: 2750000,
        total_unresolved_vnd: 4100000,
        unresolved_cases: CASES,
        evidence_ids: ["ev_8812", "ev_8813", "ev_8814"],
        markdown: "# MOCK report\n",
      });
    },
    getAudit: (id) => (RUNS[id] ? delay({ run_id: id, chain_valid: true, events: RUNS[id].trace, receipt: RUNS[id].receipt }) : fail(404, "NOT_FOUND", "Run not found")),
    getRunTrace: (id) => delay({ run_id: id, status: RUNS[id]?.status ?? "FAILED", events: RUNS[id]?.trace ?? [] }),
    getRunCases: (id) => delay({ run_id: id, cases: CASES }),
    getEvidence: (runId, evidenceId) =>
      delay({
        run_id: runId,
        evidence: {
          evidence_id: evidenceId,
          tenant_id: "coffee-001",
          branch_scope: ["A"],
          relation: "EXACT_ORDER_REF" as const,
          claim: "Thanh toán P100 (1.500.000 ₫) trả cho đơn A101, theo dòng 18 sheet Settlements.",
          source_locator: { source_id: "imp_5b61", source_type: "xlsx", source_hash: IMPORTS.imp_5b61.file_sha256, sheet: "Settlements", row: 18, record_pk: "src_rec_5b61_18" },
          source_record_id: "src_rec_5b61_18",
          eligibility: "VERIFIED_FOR_ALLOCATION" as const,
          capability: { tenant_id: "coffee-001", branch_scope: ["A"], allowed_uses: ["allocate_payment"], amount_bound_vnd: 1500000, trusted: true, revoked: false },
          amount_bound_vnd: 1500000,
          canonical_entity_ids: ["P100", "A101"],
          created_at: NOW,
          evidence_version: 2,
          order_id: "A101",
          payment_id: "P100",
        },
      }),
    confirmMatch: () => fail(501, "NOT_IMPLEMENTED", "Not mocked"),
    retryRun: (id) => delay({ run_id: "run_7f3a2c", parent_run_id: id, status: "AWAITING_APPROVAL" as const }),
    validateRule: (req) => delay(req.rule_id ? { valid: true, activated: false, errors: [] } : { valid: false, errors: ["rule_id is required"] }),
  };
}
