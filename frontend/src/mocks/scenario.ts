/**
 * Data of the Figma demo scenario (run_7f3a2c and its side runs), used only by mockApi.ts in dev and UI tests.
 * SYNTHETIC: never imported by production code and never presented as engine output.
 */
import type { Action, RowChange, Violation } from "../api/types";
import type {
  CaseSummary,
  EvidenceView,
  ImportListItem,
  PlanRevisionDetail,
  PlanStep,
  ReconciliationResponse,
  ResourceEffect,
  RunDetail,
  TraceEventView,
} from "../api/planned";

/** Demo day in Vietnam time. */
export const at = (time: string, day = "2026-12-17") => `${day}T${time}:00+07:00`;
export const PACKAGE_HASH = "9a07c3d1e5b2f48a0d6cb2ee7714f09ad3358c61e21b";
export const QUERY = "Đối soát settlement tháng 11 của chi nhánh A với đơn hàng, phân bổ thanh toán còn treo.";
const POLICY = "2026.12-r3";
const P100 = 2_750_000;

export const CASES: CaseSummary[] = [
  { case_id: "CASE-031", branch_id: "A", discrepancy_type: "UNMATCHED_PAYMENT", order_id: "A104", order_ids: ["A104"], payment_id: null, amount_vnd: 640000, evidence_ids: [], status: "OPEN" },
  { case_id: "CASE-032", branch_id: "A", discrepancy_type: "AMBIGUOUS_MATCH", order_id: "A105", order_ids: ["A105", "A106"], payment_id: "P101", amount_vnd: 1200000, evidence_ids: [], status: "NEEDS_MATCH" },
  { case_id: "CASE-033", branch_id: "A", discrepancy_type: "REPORT_MISMATCH", order_id: "A107", order_ids: ["A107"], payment_id: "P102", amount_vnd: 15000, evidence_ids: [], status: "OPEN" },
  { case_id: "CASE-034", branch_id: "A", discrepancy_type: "Thiếu chứng từ đối chiếu", order_id: "A108", order_ids: ["A108"], payment_id: "P103", amount_vnd: 2245000, evidence_ids: [], status: "OPEN" },
];

/* ---------- Trace ---------- */

const HASHES = ["a1f0", "9e3b", "b72c", "c3d9", "7c15", "d41e", "e58a", "f60b", "0a7d", "1b9e", "c0de"];
export function ev(seq: number, stage: string, actor_id: string, when: string, description: string, run_id = "run_7f3a2c"): TraceEventView {
  return {
    event_id: `${run_id}_evt_${seq}`,
    run_id,
    seq,
    stage,
    event_type: stage.toUpperCase(),
    description,
    actor_id,
    timestamp: when,
    payload: {},
    event_hash: `${HASHES[(seq - 1) % HASHES.length]}5e1a77f1`,
  };
}

const TRACE: TraceEventView[] = [
  ev(1, "prepare", "accountant_a", at("10:37"), "accountant_a tạo run"),
  ev(2, "reconcile", "reconcile", at("10:37"), "Đối soát: 3 khớp, 4 case, 1 trùng"),
  ev(3, "plan", "agent", at("10:37"), "Lập kế hoạch: 5 hành động"),
  ev(4, "policy", "policy", at("10:37"), "Quyền: cả 5 hành động được phép"),
  ev(5, "simulate", "simulation", at("10:38"), "Mô phỏng v1: P100 vượt 150.000"),
  ev(6, "repair", "agent", at("10:38"), "Sửa: ADJUST bước 3"),
  ev(7, "simulate", "simulation", at("10:38"), "Mô phỏng v2: không còn vi phạm"),
  ev(8, "package", "system", at("10:38"), "Gói 9a07…e21b sẵn sàng để duyệt"),
];

/* ---------- Plan v1 / v2 ---------- */

const line = (target: string, amount_vnd: number, evidence_id: string) => ({ target, amount_vnd, evidence_id });

function steps(a103: number, fixed: boolean): PlanStep[] {
  const total = 1_500_000 + 820_000 + a103;
  const vnd = (n: number) => n.toLocaleString("vi-VN");
  return [
    { number: 1, title: "Đánh dấu giao dịch trùng", short_title: "Đánh dấu trùng", short_value: "P105", target: "P105 trùng với P100", change: "Hợp lệ → Nghi trùng", basis: "ev_8815", depends_on: [], action_ids: ["a1"], lines: [] },
    { number: 2, title: "Sửa mã chi nhánh", short_value: "A102", target: "Đơn A102", change: "Để trống → Chi nhánh A", basis: "ev_8813", depends_on: [], action_ids: ["a2"], lines: [] },
    {
      number: 3,
      title: "Phân bổ thanh toán",
      short_title: "Phân bổ",
      short_value: `A103 ${vnd(a103)} · tổng ${vnd(total)}`,
      target: `P100 cho 3 đơn${fixed ? " · đã sửa" : ""}`,
      change: `0 → ${vnd(total)} ₫`,
      basis: "Cần bước 2 đạt",
      depends_on: [2],
      action_ids: ["a3", "a4", "a5"],
      lines: [line("A101", 1_500_000, "ev_8812"), line("A102", 820_000, "ev_8813"), line("A103", a103, "ev_8814")],
    },
    { number: 4, title: "Cập nhật trạng thái đơn", short_title: "Cập nhật trạng thái", short_value: "3 đơn", target: "A101, A102, A103", change: "Chờ → Đã thanh toán", basis: "Cần bước 3 đạt", depends_on: [3], action_ids: ["a6", "a7", "a8"], lines: [] },
    { number: 5, title: "Chuyển người kiểm tra", short_value: "A108", target: "Đơn A108", change: "Không đổi dữ liệu", basis: "Thiếu chứng cứ", depends_on: [], action_ids: ["a9"], needs_human: true, lines: [] },
  ];
}

function effects(a103: number): ResourceEffect[] {
  let used = 0;
  return ([["A101", 1_500_000], ["A102", 820_000], ["A103", a103]] as const).map(([target, delta]) => {
    const before = used;
    used += delta;
    return { resource: "P100", target, before, delta, after: used, limit: P100 };
  });
}

const OVER_ALLOCATED: Violation = {
  code: "ALLOCATION_EXCEEDS_PAYMENT",
  stage: "SIMULATION",
  severity: "HARD",
  action_id: "a5",
  rule_id: "R-ALLOC-01",
  resource_keys: ["P100"],
  magnitude: 150000,
  baseline_delta: "NEW",
  repairable: true,
  allowed_repair_ops: ["REMOVE", "ADJUST", "DEFER"],
  sanitized_detail: "Vượt 150.000 ₫ so với P100",
  evidence_ids: ["ev_8814"],
};

const planBase = {
  run_id: "run_7f3a2c",
  query: QUERY,
  branch_ids: ["A"],
  date_start: "2026-11-01",
  date_end: "2026-11-30",
  allow_partial_completion: true,
  context: { orders: 8, payments: 5, evidence: 4, rulebook: "business_rules.md · r3" },
  policy: {
    layers: [
      { label: "Doanh nghiệp", value: "Cho phép đối soát, phân bổ" },
      { label: "Người dùng", value: "accountant_a · chi nhánh A" },
      { label: "Yêu cầu", value: "8 đơn treo tháng 11" },
    ],
    compiled: 'ALLOW mark_duplicate, fix_branch,\n      allocate_payment, update_payment_status\n  WHERE branch = "A"\n  AND evidence = valid\n  AND task_scope = valid\nDEFAULT DENY',
    escalation: {
      attempt: "Thêm chi nhánh B",
      question: "Quyền mới có vượt quyền cũ?",
      result: "SAT" as const,
      counterexample: "branch = B",
      note: "Quyền mới cho phép điều mà quyền cũ cấm, nên hệ thống bác bỏ và giữ nguyên quyền của run.",
    },
  },
  action_decisions: [
    { step: 1, content: "Đánh dấu P105 nghi trùng P100", allowed: true, reason: "Chỉ gắn nhãn, không sửa giao dịch gốc" },
    { step: 2, content: "Sửa mã chi nhánh đơn A102", allowed: true, reason: "Đúng chi nhánh, có ev_8813" },
    { step: 3, content: "Phân bổ P100 cho 3 đơn", allowed: true, reason: "Đủ quyền; số tiền kiểm ở bước mô phỏng" },
    { step: 4, content: "Cập nhật trạng thái 3 đơn", allowed: true, reason: "Trong phạm vi yêu cầu" },
    { step: 5, content: "Chuyển A108 cho người kiểm tra", allowed: true, reason: "Không đổi dữ liệu" },
    { content: "Đọc đơn của chi nhánh B", allowed: false, reason: "Ngoài chi nhánh được cấp", example: true },
    { content: "Xoá tệp gốc", allowed: false, reason: "Không có trong quyền của run", example: true },
  ],
  provenance: {
    title: "Dữ liệu nào cho phép bước 3 với đơn A101",
    nodes: [
      { title: "settlements_nov.xlsx", detail: "Dòng 18" },
      { title: "ev_8812", detail: "Đã khớp P100 – A101" },
      { title: "Bước 3", detail: "Được phép dùng chứng cứ" },
      { title: "Ghi trong phạm vi", detail: "Chỉ đơn A101" },
    ],
  },
  snapshot_data_version: 41,
};

export const PLANS: PlanRevisionDetail[] = [
  {
    ...planBase,
    revision: 1,
    source: "planner",
    valid: false,
    steps: steps(580_000, false),
    resource: { resource: "P100", used_vnd: 2_900_000, limit_vnd: P100 },
    trace: [
      { step: 1, status: "PASSED", resource_effects: [] },
      { step: 2, status: "PASSED", resource_effects: [] },
      { step: 3, status: "VIOLATED", resource_effects: effects(580_000) },
      { step: 4, status: "SKIPPED", resource_effects: [] },
      { step: 5, status: "WAITING_HUMAN", resource_effects: [] },
    ],
    violations: [OVER_ALLOCATED],
    outcome: {
      title: "Vi phạm R-ALLOC-01: vượt 150.000 ₫",
      detail: "Bước 3 dùng 2.900.000 trong khi P100 chỉ có 2.750.000 ₫. Bước 4 không chạy vì phụ thuộc bước 3. Huỷ kết quả trên bản sao.",
    },
    repair: null,
  },
  {
    ...planBase,
    revision: 2,
    source: "epcr",
    valid: true,
    steps: steps(430_000, true),
    resource: { resource: "P100", used_vnd: P100, limit_vnd: P100 },
    trace: [
      { step: 1, status: "PASSED", resource_effects: [] },
      { step: 2, status: "PASSED", resource_effects: [] },
      { step: 3, status: "PASSED", resource_effects: effects(430_000) },
      { step: 4, status: "PASSED", resource_effects: [] },
      { step: 5, status: "WAITING_HUMAN", resource_effects: [] },
    ],
    violations: [],
    outcome: {
      title: "Kế hoạch v2 đạt mọi ràng buộc",
      detail: "P100 dùng đúng 2.750.000 / 2.750.000 ₫. Bước 4 đã chạy được. A108 chờ người kiểm tra. Huỷ bản sao, sẵn sàng gửi duyệt.",
    },
    repair: {
      fault: { rule_id: "R-ALLOC-01", action: "Bước 3 · P100 → A103", magnitude_vnd: 150000, affected: "P100, trạng thái A103" },
      evidence: { evidence_id: "ev_8814", filename: "settlements_nov.xlsx", locator: "Settlements · dòng 20", fact_label: "Phải thu A103", fact: "430.000 ₫ (đã giảm 150.000)" },
      candidates: [
        { op: null, label: "Giữ nguyên kế hoạch v1", verdict: "INVALID" },
        { op: "REMOVE", label: "bỏ phân bổ cho A103", paid_orders: 2, total_orders: 3, verdict: "GOAL_NOT_MET" },
        { op: "DEFER", label: "hoãn A103 sang báo cáo", paid_orders: 2, total_orders: 3, verdict: "FEASIBLE" },
        { op: "ADJUST", label: "sửa về đúng 430.000 phải thu", paid_orders: 3, total_orders: 3, verdict: "CHOSEN" },
      ],
      chosen_index: 3,
      solver: "Z3",
      solver_status: "OPTIMAL",
      elapsed_ms: 41,
      checks: [
        { label: "Quyền", passed: true },
        { label: "Mô phỏng trên bản sao mới", passed: true },
        { label: "Ràng buộc nghiệp vụ", passed: true },
        { label: "Mục tiêu yêu cầu", passed: true },
      ],
      note: "Chỉ sửa bước gây lỗi, bốn bước còn lại giữ nguyên. A108 chờ người kiểm tra vì yêu cầu cho phép hoàn tất một phần.",
    },
  },
];

export const RECONCILIATION: ReconciliationResponse = {
  run_id: "run_7f3a2c",
  sources: [
    { filename: "orders_nov_branch_a.csv", entity: "orders", row_count: 1208, ready: true },
    { filename: "payments_nov.sqlite", entity: "payments", row_count: 964, ready: true },
    { filename: "settlements_nov.xlsx", entity: "settlement_records", row_count: 412, ready: true },
  ],
  source_relationship: "INDEPENDENT_SYSTEMS",
  relationship_confirmed_by: "accountant_a",
  rows: [
    { order_ids: ["A101"], amount_due_vnd: 1500000, payment_id: "P100", settlement_row: 18, settlement_vnd: 1500000, result: "MATCHED", evidence_id: "ev_8812" },
    { order_ids: ["A102"], amount_due_vnd: 820000, payment_id: "P100", settlement_row: 19, settlement_vnd: 820000, result: "MATCHED", evidence_id: "ev_8813" },
    { order_ids: ["A103"], amount_due_vnd: 430000, payment_id: "P100", settlement_row: 20, settlement_vnd: 430000, result: "MATCHED", evidence_id: "ev_8814" },
    { order_ids: ["A104"], amount_due_vnd: 640000, result: "NO_PAYMENT", case_id: "CASE-031" },
    { order_ids: ["A105", "A106"], amount_due_vnd: 1200000, payment_id: "P101", settlement_row: 21, settlement_vnd: 1200000, result: "NEEDS_CONFIRMATION", case_id: "CASE-032" },
    { order_ids: ["A107"], amount_due_vnd: 385000, payment_id: "P102", settlement_row: 22, settlement_vnd: 370000, result: "AMOUNT_MISMATCH", difference_vnd: 15000, case_id: "CASE-033" },
    { order_ids: ["A108"], amount_due_vnd: 2245000, payment_id: "P103", result: "MISSING_DOCUMENT", case_id: "CASE-034" },
    { order_ids: [], payment_id: "P105", result: "SUSPECTED_DUPLICATE", duplicate_of: "P100", evidence_id: "ev_8815" },
  ],
  totals: { matched: 3, cases: 4, duplicates: 1 },
  note: "P100 là một lần chuyển 2.750.000 ₫ cho ba đơn. A102 trống mã chi nhánh, xác định là A theo dòng 19.",
};

/* ---------- Runs ---------- */

const alloc = (order: string, amount: number, action_id: string): RowChange => ({
  table: "payment_allocations",
  pk: `P100→${order}`,
  op: "INSERT",
  before: null,
  after: { payment_id: "P100", order_id: order, amount_vnd: amount },
  changed_fields: ["payment_id", "order_id", "amount_vnd"],
  induced: false,
  action_id,
});
const update = (table: string, pk: string, field: string, before: string | null, after: string, action_id: string | null): RowChange => ({
  table,
  pk,
  op: "UPDATE",
  before: { [field]: before },
  after: { [field]: after },
  changed_fields: [field],
  induced: action_id === null,
  action_id,
});
const DIFF: RowChange[] = [
  update("payments", "P105", "duplicate_status", "Valid", "SuspectedDuplicate", "a1"),
  update("orders", "A102", "branch_id", null, "A", "a2"),
  alloc("A101", 1500000, "a3"),
  alloc("A102", 820000, "a4"),
  alloc("A103", 430000, "a5"),
  update("orders", "A101", "payment_status", "Pending", "Paid", "a6"),
  update("orders", "A102", "payment_status", "Pending", "Paid", "a7"),
  update("orders", "A103", "payment_status", "Pending", "Paid", "a8"),
  update("payments", "P100", "allocation_status", "Unallocated", "FullyAllocated", null),
];

const action = (action_id: string, tool: string, args: Record<string, unknown>, evidence_ids: string[], depends_on: string[] = []): Action => ({
  action_id,
  tool,
  kind: "write",
  args,
  depends_on,
  evidence_ids,
  goal_ids: ["GOAL-RECON-A"],
  optional: false,
  rationale: "",
});

const MAIN_RUN: RunDetail = {
  run_id: "run_7f3a2c",
  parent_run_id: null,
  title: "Đối soát settlement tháng 11",
  status: "AWAITING_APPROVAL",
  revision: 2,
  created_by: "accountant_a",
  created_at: at("10:37"),
  branch_ids: ["A"],
  date_start: "2026-11-01",
  date_end: "2026-11-30",
  data_version: 41,
  policy_version: POLICY,
  max_repair_attempts: 3,
  allocated_vnd: P100,
  unresolved_vnd: 4_100_000,
  plan: {
    plan_id: "plan_7f3a2c_2",
    task_id: "task_7f3a2c",
    revision: 2,
    goal_refs: ["GOAL-RECON-A"],
    atomic_groups: [],
    source: "epcr",
    actions: [
      action("a1", "mark_duplicate", { payment_id: "P105", duplicate_of: "P100" }, ["ev_8815"]),
      action("a2", "fix_branch", { order_id: "A102", branch_id: "A" }, ["ev_8813"]),
      action("a3", "allocate_payment", { payment_id: "P100", order_id: "A101", amount_vnd: 1500000 }, ["ev_8812"], ["a2"]),
      action("a4", "allocate_payment", { payment_id: "P100", order_id: "A102", amount_vnd: 820000 }, ["ev_8813"], ["a2"]),
      action("a5", "allocate_payment", { payment_id: "P100", order_id: "A103", amount_vnd: 430000 }, ["ev_8814"], ["a2"]),
      action("a6", "update_payment_status", { order_id: "A101", status: "Paid" }, [], ["a3"]),
      action("a7", "update_payment_status", { order_id: "A102", status: "Paid" }, [], ["a4"]),
      action("a8", "update_payment_status", { order_id: "A103", status: "Paid" }, [], ["a5"]),
      action("a9", "create_review_case", { order_id: "A108" }, []),
    ],
  },
  cases: CASES,
  violations: [{ ...OVER_ALLOCATED, baseline_delta: "RESOLVED" }],
  trace: TRACE,
  diff: DIFF,
  repairs: [
    {
      status: "OPTIMAL",
      original_revision: 1,
      repaired_revision: 2,
      edits: [{ op: "ADJUST", target_action_id: "a5", step: 3, replacement_actions: [], evidence_ids: ["ev_8814"], reason: "Sửa phân bổ A103 từ 580.000 về đúng 430.000 phải thu (ev_8814), hết vượt P100", cost: 1 }],
      remaining_violations: [],
      attempts: 1,
      elapsed_ms: 41,
      reason: "Giữ nguyên mục tiêu cứng",
    },
  ],
  package_hash: PACKAGE_HASH,
  receipt: null,
  unresolved_goals: [],
};

const sideRun = (run_id: string, title: string, over: Partial<RunDetail>): RunDetail => ({
  ...MAIN_RUN,
  run_id,
  title,
  revision: 1,
  plan: null,
  cases: [],
  violations: [],
  diff: [],
  repairs: [],
  allocated_vnd: null,
  unresolved_vnd: null,
  package_hash: null,
  ...over,
});

const NOV = "2026-11-05";
const OCT_RUN = "2026-11-02";
export const makeRuns = (): Record<string, RunDetail> => ({
  run_7f3a2c: structuredClone(MAIN_RUN),
  run_7e11: sideRun("run_7e11", "Phân bổ thanh toán tuần 47", {
    status: "AWAITING_APPROVAL",
    created_at: at("09:50"),
    allocated_vnd: 1320000,
    package_hash: "7e11aa02bb31cc94dd05",
    diff: DIFF.slice(2, 6),
    trace: [ev(1, "prepare", "accountant_a", at("09:50"), "accountant_a tạo run", "run_7e11")],
  }),
  run_6c01: sideRun("run_6c01", "Đối soát payout VNPay", {
    status: "APPROVED",
    created_at: at("08:40"),
    allocated_vnd: 980000,
    package_hash: "6c01ff02ee31dd94cc05",
    diff: DIFF.slice(2, 5),
    approval: { approver_id: "manager_a", decided_at: at("09:05"), expires_at: at("21:05") },
    trace: [ev(1, "approval", "manager_a", at("09:05"), "manager_a duyệt gói 6c01…cc05", "run_6c01")],
  }),
  run_6b19: sideRun("run_6b19", "Phân bổ thanh toán tuần 46", {
    status: "COMMITTED",
    created_at: at("09:02", "2026-11-14"),
    allocated_vnd: 5120000,
    unresolved_vnd: 0,
    trace: [ev(1, "commit", "manager_a", at("09:20", "2026-11-14"), "manager_a ghi sổ", "run_6b19")],
  }),
  run_5d02: sideRun("run_5d02", "Đối soát đơn hoàn tháng 10", {
    status: "SAFE_STOP",
    created_at: at("15:40", NOV),
    violations: [
      { ...OVER_ALLOCATED, code: "BUDGET_CUMULATIVE_EXCEEDED", stage: "POLICY", rule_id: "R-BUDGET-03", sanitized_detail: "Tổng hoàn tiền vượt hạn mức tháng 2.400.000 ₫", baseline_delta: "UNCHANGED" },
      { ...OVER_ALLOCATED, code: "SOLVER_TIMEOUT", rule_id: "", sanitized_detail: "Không có kết quả trong 2.000 ms", baseline_delta: "UNCHANGED" },
    ],
    trace: [
      ev(1, "prepare", "accountant_a", at("15:40", NOV), "accountant_a tạo run", "run_5d02"),
      ev(2, "policy", "policy", at("15:40", NOV), "Policy: vượt hạn mức tích luỹ", "run_5d02"),
      ev(3, "repair", "agent", at("15:41", NOV), "Sửa lần 1–3: SPLIT, REMOVE", "run_5d02"),
      ev(4, "stop", "system", at("15:41", NOV), "Solver timeout → dừng an toàn", "run_5d02"),
    ],
  }),
  run_4c77: sideRun("run_4c77", "Đối soát settlement tháng 10", {
    status: "DRIFTED",
    created_at: at("11:10", OCT_RUN),
    allocated_vnd: 3900000,
    package_hash: "4c77aa02bb31cc94dd05",
    approval: { approver_id: "manager_a", decided_at: at("11:20", OCT_RUN) },
    drift_changes: [
      { table: "payments", pk: "P088", field: "amount_vnd", at_approval: 3900000, current: 3750000 },
      { table: "", pk: "", field: "data_version", at_approval: 37, current: 39 },
    ],
    trace: [
      ev(1, "approval", "manager_a", at("11:20", OCT_RUN), "manager_a duyệt gói", "run_4c77"),
      ev(2, "commit", "system", at("11:24", OCT_RUN), "Kiểm tra lại: phiên bản dữ liệu 37 ≠ 39", "run_4c77"),
      ev(3, "commit", "system", at("11:24", OCT_RUN), "Huỷ ghi, chuyển sang Dữ liệu đã đổi", "run_4c77"),
    ],
  }),
  run_7f40: sideRun("run_7f40", "Đối soát tháng trước", {
    status: "NEEDS_REVIEW",
    created_at: at("09:12"),
    original_query: "Đối soát tháng trước cho các chi nhánh, xử lý hết các khoản treo.",
    clarifications: [
      { field: "Khoảng ngày", message: "Chưa rõ: tháng 10 hay tháng 11/2026?" },
      { field: "Chi nhánh", message: "Bạn chỉ có quyền chi nhánh A" },
      { field: "Mục tiêu", message: "Phân bổ hay chỉ báo cáo chênh lệch?" },
    ],
    trace: [
      ev(1, "prepare", "accountant_a", at("09:12"), "accountant_a tạo run", "run_7f40"),
      ev(2, "plan", "agent", at("09:12"), "Không xác định được khoảng ngày và chi nhánh", "run_7f40"),
      ev(3, "stop", "system", at("09:12"), "Chuyển sang Cần xem lại", "run_7f40"),
    ],
  }),
});

/* ---------- Imports and evidence ---------- */

const imp = (import_id: string, filename: string, source_type: string, row_count: number, uploaded_by: string, created_at: string, mapping_status: ImportListItem["mapping_status"] = "confirmed", rulebook_version?: string): ImportListItem => ({
  import_id,
  filename,
  source_type,
  row_count,
  uploaded_by,
  created_at,
  mapping_status,
  rulebook_version,
});
export const makeImports = (): ImportListItem[] => [
  imp("imp_5b61", "settlements_nov.xlsx", "xlsx", 412, "accountant_a", at("10:14"), "pending"),
  imp("imp_4a20", "orders_nov_branch_a.csv", "csv", 1208, "accountant_a", at("10:02")),
  imp("imp_39fe", "payments_nov.sqlite", "sqlite", 964, "admin", at("16:20", "2026-12-16")),
  imp("imp_2c11", "orders_oct_branch_a.csv", "csv", 1144, "accountant_a", at("09:12", "2026-11-02"), "rejected"),
  imp("imp_1a07", "business_rules.md", "md", 12, "admin", at("09:00", "2026-12-01"), "confirmed", POLICY),
];

export const SETTLEMENT_SHA = "5b61a9e0f1c2d3e4b5a6978877665544332211009988c94d";
const EVIDENCE_ROWS: Record<string, [order: string, row: number, amount: number]> = {
  ev_8812: ["A101", 18, 1500000],
  ev_8813: ["A102", 19, 820000],
  ev_8814: ["A103", 20, 430000],
};

export function evidence(evidence_id: string): EvidenceView | null {
  const found = EVIDENCE_ROWS[evidence_id];
  if (!found && evidence_id !== "ev_8815") return null;
  const [order, row, amount] = found ?? [null, null, P100];
  const vnd = amount.toLocaleString("vi-VN");
  const record = row ? `src_rec_5b61_${row}` : "src_rec_39fe_105";
  return {
    evidence_id,
    tenant_id: "coffee-001",
    branch_scope: ["A"],
    relation: order ? "SETTLEMENT_1_TO_N" : "SOURCE_DUPLICATE",
    claim: order
      ? `Dòng ${row} sheet Settlements cho thấy ${vnd} ₫ trong P100 (tổng 2.750.000 ₫) trả cho đơn ${order}.`
      : "P105 có cùng mã giao dịch nguồn và số tiền 2.750.000 ₫ với P100, nên bị nghi là bản ghi trùng.",
    source_locator: { source_id: order ? "imp_5b61" : "imp_39fe", source_type: order ? "xlsx" : "sqlite", source_hash: SETTLEMENT_SHA, sheet: order ? "Settlements" : "payments", row, record_pk: record },
    source_record_id: record,
    eligibility: order ? "VERIFIED_FOR_ALLOCATION" : "REVIEW_ONLY",
    capability: { tenant_id: "coffee-001", branch_scope: ["A"], allowed_uses: [order ? "allocate_payment" : "mark_duplicate"], amount_bound_vnd: amount, trusted: true, revoked: false },
    amount_bound_vnd: amount,
    canonical_entity_ids: order ? ["P100", order] : ["P105", "P100"],
    created_at: at("10:38"),
    evidence_version: 2,
    order_id: order,
    payment_id: order ? "P100" : "P105",
    filename: order ? "settlements_nov.xlsx" : "payments_nov.sqlite",
    purpose: order ? "Phân bổ thanh toán" : "Gắn nhãn nghi trùng",
    amount_total_vnd: order ? P100 : null,
    chain: order
      ? [
          { actor: "system", text: "Tệp settlements_nov.xlsx", ref: "imp_5b61" },
          { actor: "system", text: `Bản ghi dòng ${row}`, ref: record },
          { actor: "system", text: "Thanh toán P100", ref: "payments" },
          { actor: "agent", text: `Đề xuất phân bổ cho ${order}`, ref: "bước 3" },
        ]
      : undefined,
  };
}
