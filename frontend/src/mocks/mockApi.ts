/**
 * MOCK API — dev/test only (enabled by VITE_ENABLE_MOCKS=true in `npm run dev`).
 * Same shapes as types.ts / planned.ts; data mirrors the Figma scenario in scenario.ts. Never used in production
 * builds and never presented as real engine output: every page shows a MOCK badge while this is active.
 */
import { DataGuardApiError } from "../api/client";
import type { ApiLike } from "../app/api";
import type { SessionLoginResponse } from "../api/types";
import type { ImportListItem, ImportMetadata, RunDetail, RunListItem } from "../api/planned";
import { createIntakeAgent } from "./intakeAgent";
import { at, CASES, ev, evidence, makeImports, makeRuns, PLANS, RECONCILIATION, SETTLEMENT_SHA } from "./scenario";

const delay = <T,>(v: T, ms = 150) => new Promise<T>((r) => setTimeout(() => r(structuredClone(v)), ms));
const fail = (status: number, code: string, message: string) => Promise.reject(new DataGuardApiError(status, { code, message, request_id: "mock-req" }));
const notFound = () => fail(404, "NOT_FOUND", "Not found");

type User = SessionLoginResponse["user"];
const USERS: Record<string, User> = {
  accountant_a: { user_id: "u-acc-a", username: "accountant_a", tenant_id: "coffee-001", roles: ["requester"], branch_ids: ["A"], permission_version: 1 },
  manager_a: { user_id: "u-mgr-a", username: "manager_a", tenant_id: "coffee-001", roles: ["approver"], branch_ids: ["A"], permission_version: 1 },
  admin: { user_id: "u-admin", username: "admin", tenant_id: "coffee-001", roles: ["admin", "approver", "requester"], branch_ids: ["A", "B", "C"], permission_version: 1 },
};

const COMMIT_STEPS = [
  "Kiểm tra gói đã duyệt",
  "Kiểm tra lại quyền hiện tại",
  "Kiểm tra dữ liệu và chứng cứ",
  "Mở một giao dịch duy nhất",
  "Ghi đúng kế hoạch đã duyệt",
  "So khớp thay đổi thực tế với diff",
  "Hoàn tất giao dịch",
];

const listItem = (r: RunDetail): RunListItem => ({
  run_id: r.run_id,
  title: r.title ?? r.run_id,
  status: r.status,
  created_by: r.created_by ?? "—",
  created_at: r.created_at ?? at("10:37"),
  allocated_vnd: r.allocated_vnd,
  change_count: r.diff.length,
});

export function createMockApi(): ApiLike {
  const runs = makeRuns();
  const imports = makeImports();
  const meta: Record<string, Partial<ImportMetadata>> = {};
  const chats = createIntakeAgent();
  let user: User | null = null;

  const importMeta = (i: ImportListItem): ImportMetadata => ({
    import_id: i.import_id,
    tenant_id: "coffee-001",
    source_type: i.source_type as ImportMetadata["source_type"],
    filename: i.filename,
    file_sha256: SETTLEMENT_SHA,
    schema_variant: "vnpay_settlement_v1",
    mapping_version: i.mapping_status === "confirmed" ? 1 : 0,
    mapping_status: i.mapping_status,
    row_count: i.row_count,
    uploaded_by: i.uploaded_by,
    created_at: i.created_at,
    sheet: i.source_type === "xlsx" ? "Settlements" : null,
    entity: i.filename.startsWith("orders") ? "orders" : i.filename.startsWith("payments") ? "payments" : "settlement_records",
    ...(i.mapping_status === "confirmed" ? { confirmed_by: "admin", confirmed_at: at("10:31"), ignored_columns: ["note"] } : {}),
    ...meta[i.import_id],
  });
  const findImport = (id: string) => imports.find((i) => i.import_id === id);
  function addImport(filename: string, source_type: string): ImportListItem {
    const existing = imports.find((i) => i.filename === filename);
    if (existing) return existing;
    const item: ImportListItem = { import_id: `imp_${Math.random().toString(16).slice(2, 6)}`, filename, source_type, row_count: 412, uploaded_by: user?.username ?? "accountant_a", created_at: new Date().toISOString(), mapping_status: "pending" };
    imports.unshift(item);
    return item;
  }

  return {
    getHealth: () => fail(501, "MOCK", "health not mocked"),
    login: ({ username, password }) => {
      if (!USERS[username] || !password) return fail(401, "INVALID_CREDENTIALS", "Invalid credentials");
      user = USERS[username];
      return delay({ access_token: `mock-${username}`, token_type: "bearer" as const, expires_at: "2099-01-01T00:00:00Z", user });
    },
    acceptInvitation: (code, { username }) =>
      /^INV-/.test(code) && code !== "INV-7Q2K-91" ? delay({ username, roles: ["requester" as const], branch_ids: ["C"] }) : fail(410, "INVITATION_EXPIRED", "Invitation expired or used"),

    listIntakeSessions: () => delay({ items: chats.list() }),
    createIntakeSession: () => delay(chats.create()),
    getIntakeSession: (id) => {
      const s = chats.get(id);
      return s ? delay(s) : notFound();
    },
    sendIntakeMessage: (id, message) => {
      const s = chats.get(id);
      if (!s) return notFound();
      chats.receive(s, message);
      return delay({}, 400);
    },
    updateIntakeFile: (id) => {
      const s = chats.get(id);
      return s ? delay(s) : notFound();
    },
    submitIntake: (id) => {
      const s = chats.get(id);
      if (!s) return notFound();
      const known = s.files.find((f) => imports.some((i) => i.filename === f.filename && i.mapping_status !== "rejected"));
      if (known) return fail(409, "DUPLICATE_IMPORT", `${known.filename} trùng SHA-256 với một lần nạp trước`);
      s.data_status = "imported";
      s.import_ids = s.files.map((f) => addImport(f.filename, f.filename.split(".").pop() ?? "csv").import_id);
      return delay({ import_ids: s.import_ids });
    },

    listImports: (status) => delay({ items: imports.filter((i) => !status || i.mapping_status === status) }),
    uploadImport: (file, source_type) => {
      const i = addImport(file.name, source_type);
      return delay({ import_id: i.import_id, filename: file.name, source_type, file_sha256: SETTLEMENT_SHA, row_count: i.row_count, mapping_status: "pending" as const, warnings: [] });
    },
    getImport: (id) => {
      const i = findImport(id);
      return i ? delay(importMeta(i)) : notFound();
    },
    getImportSchema: (id) =>
      delay({
        import_id: id,
        source_version: 1,
        detected_columns: ["txn_ref", "settle_amount", "settle_date", "branch", "note"],
        sample_rows: [{ txn_ref: "VNP-88120", settle_amount: 1500000, settle_date: "2026-11-03", branch: "A", note: "đơn A101, A102" }],
        proposed_mapping: [
          { canonical_field: "payment_id", source_column: "txn_ref", confidence: 0.98, ambiguous: false },
          { canonical_field: "amount_vnd", source_column: "settle_amount", confidence: 0.95, ambiguous: false },
          { canonical_field: "settled_at", source_column: "settle_date", confidence: 0.91, ambiguous: false },
          { canonical_field: "branch_id", source_column: "branch", confidence: 0.99, ambiguous: false },
          { canonical_field: "memo", source_column: "note", confidence: 0.42, ambiguous: true },
        ],
        warnings: ["confirm manually: ['memo'] are ambiguous"],
        warnings_by_column: { note: "Cột note là văn bản tự do" },
      }),
    confirmMapping: (id, { entity }) => {
      const i = findImport(id);
      if (!i) return notFound();
      i.mapping_status = "confirmed";
      meta[id] = { entity };
      return delay({ import_id: id, mapping_version: 1, mapping_status: "confirmed" as const, confirmed_by: "admin", confirmed_at: at("10:31") });
    },
    rejectMapping: (id, reason) => {
      const i = findImport(id);
      if (!i) return notFound();
      i.mapping_status = "rejected";
      meta[id] = { rejected_reason: reason };
      return delay({});
    },

    getDashboardSummary: () => {
      const pending = imports.filter((i) => i.mapping_status === "pending");
      const awaiting = runs.run_7f3a2c.status === "AWAITING_APPROVAL" ? ["run_7f3a2c"] : [];
      return delay({ runs_awaiting_approval: awaiting.length, awaiting_run_ids: awaiting, open_cases: 4, open_cases_vnd: 4100000, imports_pending_mapping: pending.length, pending_import_filenames: pending.map((i) => i.filename) });
    },
    listRuns: () => delay({ items: ["run_7f3a2c", "run_6b19", "run_5d02", "run_4c77"].map((id) => listItem(runs[id])) }),
    getApprovalsInbox: () => {
      const items = ["run_7f3a2c", "run_7e11", "run_6c01"].map((id) => runs[id]).filter((r) => r.created_by !== user?.username && (r.status === "AWAITING_APPROVAL" || r.status === "APPROVED"));
      const approved = items.filter((r) => r.status === "APPROVED");
      return delay({
        items: items.map(listItem),
        awaiting_count: items.length - approved.length,
        oldest_awaiting_at: at("09:50"),
        approved_pending_commit_count: approved.length,
        approved_run_ids: approved.map((r) => r.run_id),
        committed_this_week_count: 5,
        committed_this_week_vnd: 12400000,
      });
    },
    getActivity: () =>
      delay({
        items: [
          { event_id: "ac1", actor_id: "agent", text: "Agent sửa kế hoạch run_7f3a2c (1 lần)", timestamp: at("10:38") },
          { event_id: "ac2", actor_id: "accountant_a", text: "accountant_a tạo run_7f3a2c", timestamp: at("10:37") },
          { event_id: "ac3", actor_id: "accountant_a", text: "accountant_a nạp settlements_nov.xlsx", timestamp: at("10:14") },
          { event_id: "ac4", actor_id: "system", text: "Hệ thống đọc 412 dòng settlements_nov.xlsx, 1 cảnh báo ở cột note", timestamp: at("10:14") },
          { event_id: "ac5", actor_id: "accountant_a", text: "accountant_a nạp orders_nov_branch_a.csv", timestamp: at("10:02") },
          { event_id: "ac6", actor_id: "admin", text: "admin xác nhận mapping payments_nov.sqlite", timestamp: at("16:20", "2026-12-16") },
          { event_id: "ac7", actor_id: "admin", text: "admin kiểm tra R-ALLOC-04: hợp lệ", timestamp: at("11:02", "2026-12-16") },
        ],
      }),

    createRun: ({ query }) => delay({ run_id: /tháng trước/i.test(query) ? "run_7f40" : "run_7f3a2c", status: "AWAITING_APPROVAL" as const, revision: 2, parent_run_id: null }, 1200),
    getRun: (id) => (runs[id] ? delay(runs[id]) : notFound()),
    getReconciliation: (id) => (id === "run_7f3a2c" ? delay(RECONCILIATION) : notFound()),
    listPlans: (id) => (id === "run_7f3a2c" ? delay({ run_id: id, revisions: PLANS.map(({ revision, source, valid }) => ({ revision, source, valid })) }) : notFound()),
    getPlan: (id, rev) => (id === "run_7f3a2c" && PLANS[rev - 1] ? delay(PLANS[rev - 1]) : notFound()),
    getPlanDiff: (id, revision) => delay({ run_id: id, revision, diff_type: "PREDICTED" as const, verified: true, changes: runs[id]?.diff ?? [] }),
    getRunTrace: (id) => delay({ run_id: id, status: runs[id]?.status ?? "FAILED", events: runs[id]?.trace ?? [] }),
    retryRun: (id) => delay({ run_id: "run_7f3a2c", parent_run_id: id, status: "AWAITING_APPROVAL" as const }),

    getRunCases: (id) => (runs[id] ? delay({ run_id: id, title: `${runs[id].title}, chi nhánh A`, unresolved_vnd: runs[id].unresolved_vnd, cases: runs[id].cases }) : notFound()),
    getMatchCandidates: (id, case_id) =>
      case_id === "CASE-032"
        ? delay({
            run_id: id,
            case_id,
            payment_id: "P101",
            amount_vnd: 1200000,
            expected_version: 3,
            candidates: [
              { candidate_id: "cand_a105", order_id: "A105", reason: "Cùng ngày 03/11 · khách Nguyễn Văn B · ghi chú chuyển khoản khớp mã đơn" },
              { candidate_id: "cand_a106", order_id: "A106", reason: "Cùng số tiền · ngày 05/11 · không có tham chiếu mã đơn" },
            ],
          })
        : notFound(),
    confirmMatch: (id, { candidate_id, decision }) => {
      runs[id].cases = runs[id].cases.map((c) => (c.case_id === "CASE-032" ? { ...c, status: "RESOLVED", discrepancy_type: "Đã xử lý ghép P101" } : c));
      return delay({ run_id: id, candidate_id, decision, evidence_id: decision === "confirm" ? "ev_8816" : null });
    },
    getEvidence: (run_id, id) => {
      const e = evidence(id);
      return e ? delay({ run_id, evidence: e }) : notFound();
    },

    decideRun: (id, { approved, package_hash }) => {
      const r = runs[id];
      const actor = user?.username ?? "manager_a";
      if (r.created_by === actor) return fail(403, "SELF_APPROVAL", "Requester cannot approve their own run");
      r.status = approved ? "APPROVED" : "REJECTED";
      r.approval = { approver_id: actor, decided_at: at("10:52"), expires_at: at("22:52") };
      r.trace.push(ev(r.trace.length + 1, "approval", actor, at("10:52"), `${actor} ${approved ? "duyệt" : "từ chối"} gói 9a07…e21b`, id));
      return delay({ run_id: id, package_hash, status: r.status, approved, approver_id: actor, decided_at: at("10:52") });
    },
    getCommitPreview: (id) => {
      const r = runs[id];
      return delay({ change_count: r.diff.length, allocated_vnd: r.allocated_vnd ?? 0, package_hash: r.package_hash ?? "", data_version_before: 41, data_version_after: 42, idempotency_key: `idem_${id.slice(4)}_01` });
    },
    commitRun: (id, { package_hash }, key) => {
      const r = runs[id];
      const actor = user?.username ?? "manager_a";
      const receipt = { receipt_id: "rcpt_31a9", run_id: id, package_hash, idempotency_key: key, committed_by: actor, committed_at: at("10:55"), data_version_before: 41, data_version_after: 42, committed_diff: r.diff, status: "COMMITTED" as const, audit_head_hash: "c0de5e1a0b3477f1" };
      Object.assign(r, { status: "COMMITTED", receipt, commit_steps: COMMIT_STEPS });
      r.trace.push(ev(r.trace.length + 1, "commit", actor, at("10:55"), "Kiểm tra lại và ghi 9 thay đổi", id), ev(r.trace.length + 2, "report", "system", at("10:56"), "Tạo báo cáo", id));
      return delay({ run_id: id, status: "COMMITTED" as const, receipt, drift_detected: false, rolled_back: false, commit_steps: COMMIT_STEPS });
    },

    getReport: (id, format = "json") => {
      const r = runs[id];
      if (!r) return notFound();
      const base = { run_id: id, format, status: r.status, branch_ids: ["A"], evidence_ids: [], unresolved_cases: [], markdown: format === "markdown" ? `# MOCK report ${id}\n` : null };
      if (id === "run_5d02") {
        return delay({
          ...base,
          basis: "SIMULATED_ONLY" as const,
          title: "Báo cáo đơn hoàn tháng 10",
          total_orders_vnd: 3600000,
          total_allocated_vnd: 1200000,
          total_unresolved_vnd: 2400000,
          totals: [
            { label: "Tổng đơn hoàn", amount_vnd: 3600000, hint: "9 đơn" },
            { label: "Phân bổ được (mô phỏng)", amount_vnd: 1200000, hint: "trong hạn mức" },
            { label: "Vượt hạn mức", amount_vnd: 2400000, hint: "R-BUDGET-03" },
          ],
        });
      }
      return delay({
        ...base,
        basis: r.status === "COMMITTED" ? ("COMMITTED" as const) : ("SIMULATED_ONLY" as const),
        title: "Báo cáo đối soát tháng 11",
        date_start: "2026-11-01",
        date_end: "2026-11-30",
        created_at: at("10:56"),
        total_orders_vnd: 6850000,
        total_allocated_vnd: 2750000,
        total_unresolved_vnd: 4100000,
        totals: [
          { label: "Số tiền cần đối soát", amount_vnd: 6850000, hint: "8 đơn treo: 3 đã phân bổ, 5 trong 4 case" },
          { label: "Đã phân bổ", amount_vnd: 2750000, hint: "3 đơn · P100" },
          { label: "Chưa giải quyết", amount_vnd: 4100000, hint: "4 khoản" },
        ],
        unresolved_cases: CASES,
        evidence_ids: ["ev_8812", "ev_8813", "ev_8814", "ev_8815"],
        receipt: r.receipt,
        plan_revision: r.revision,
        out_of_scope_writes: 0,
        files: ["execution_plan.json", "policy_decision.json", "simulation_diff.json", "repair_result.json", "audit_log.json"],
        timeline: [
          { text: "Nạp và chuẩn hoá dữ liệu" },
          { text: "Đối soát xong: 3 khớp, 4 case, 1 trùng" },
          { text: "Agent lập kế hoạch v1" },
          { text: "Kiểm tra quyền: 5 hành động được phép" },
          { text: "Mô phỏng thấy P100 vượt 150.000 ₫", tone: "danger" as const },
          { text: "Sửa thành kế hoạch v2", tone: "warning" as const },
          { text: "Kiểm quyền và mô phỏng lại: đạt" },
          { text: "manager_a duyệt kế hoạch v2" },
          { text: "Ghi sổ trong một giao dịch" },
        ],
      });
    },
    getReportFile: (id, name) => delay({ mock: true, run_id: id, name }),
    getAudit: (id) => (runs[id] ? delay({ run_id: id, chain_valid: true, events: runs[id].trace, receipt: runs[id].receipt }) : notFound()),
    validateRule: (req) => delay("expression" in req && !/[<>=]/.test(req.expression) ? { valid: false, errors: ["Biểu thức thiếu phép so sánh"] } : { valid: true, activated: false, errors: [] }),
  };
}
