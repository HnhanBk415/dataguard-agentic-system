/**
 * Contracts the Figma screens need but docs/openapi.json does not have yet
 * (from "Kế hoạch chỉnh code DataGuard theo Figma và README", sections 7, 8 and 11).
 *
 * Kept apart from types.ts on purpose: types.ts mirrors the live OpenAPI 1:1. When the backend ships one of
 * these, regenerate the type there and delete it here. Every extra field on a live response is optional, so
 * pages must render correctly without it.
 */
import type {
  CommitReceipt,
  CommitRunResponse,
  CreateRunRequest,
  DiscrepancyCaseSummary,
  EditOp,
  Evidence,
  ImportMetadataResponse,
  ImportSchemaPreviewResponse,
  PlanEdit,
  RepairResult,
  ReportResponse,
  Role,
  RuleValidationRequest,
  RunCasesResponse,
  RunDetailResponse,
  RunStatus,
  SmtStatus,
  SolverStatus,
  TraceEvent,
  Violation,
} from "./types";

/* ---------- Account (1.7–1.9) ---------- */
export interface AcceptInvitationRequest {
  username: string;
  password: string;
}
export interface AcceptInvitationResponse {
  username: string;
  roles: Role[];
  branch_ids: string[];
}

/* ---------- Intake chat (2.1) ---------- */
export interface IntakeAttachment {
  filename: string;
  size_bytes: number;
  sheet_count?: number | null;
  /** Set when the server refused the file, e.g. it holds a branch outside the sender's scope. */
  rejected_reason?: string | null;
}
export interface FileSummary {
  file_id?: string;
  filename: string;
  source_type?: string;
  sheet?: string | null;
  /** Every readable sheet; more than one means the sender may switch. */
  sheets?: string[];
  header_row?: number | null;
  source_name?: string | null;
  row_count: number;
  period_start?: string | null;
  period_end?: string | null;
  branch_column?: string | null;
  branch_ids: string[];
}
/** A question is asked in plain text; the options are optional shortcuts, never the only way to answer. */
export interface IntakeQuestion {
  question_id: string;
  text: string;
  options: { option_id: string; label: string }[];
  selected_option_id?: string | null;
}
export interface IntakeMessage {
  message_id: string;
  author: "user" | "agent";
  text: string;
  attachments?: IntakeAttachment[];
  files?: FileSummary[];
  question?: IntakeQuestion | null;
  /** The agent split the conversation into "data to import" and "request for the agent". */
  shows_split?: boolean;
}
export type SourceRelationship = "SAME_LEDGER" | "INDEPENDENT_SYSTEMS" | "UNSURE";
export interface DraftRequest {
  query: string;
  status: "waiting_for_data" | "ready" | "used";
  branch_ids?: string[];
  date_start?: string | null;
  date_end?: string | null;
}
export interface IntakeSession {
  session_id: string;
  messages: IntakeMessage[];
  files: FileSummary[];
  data_status: "empty" | "ready_to_import" | "imported";
  draft?: DraftRequest | null;
  source_relationship?: SourceRelationship | null;
  import_ids?: string[];
}
export interface IntakeSessionSummary {
  session_id: string;
  title: string;
  updated_at: string;
}
export interface IntakeSessionListResponse {
  items: IntakeSessionSummary[];
}
export interface SubmitIntakeResponse {
  import_ids: string[];
}

/* ---------- Imports (2.2–2.5) ---------- */
export type ImportMetadata = ImportMetadataResponse & {
  sheet?: string | null;
  entity?: string | null;
  confirmed_by?: string | null;
  confirmed_at?: string | null;
  ignored_columns?: string[];
  rejected_reason?: string | null;
};
export type ImportSchemaPreview = ImportSchemaPreviewResponse & {
  warnings_by_column?: Record<string, string>;
};
export interface ImportListItem {
  import_id: string;
  filename: string;
  source_type: string;
  row_count: number;
  uploaded_by: string;
  mapping_status: "pending" | "confirmed" | "rejected";
  created_at: string;
  /** Rule files only, e.g. "2026.12-r3". */
  rulebook_version?: string | null;
}
export interface ImportListResponse {
  items: ImportListItem[];
  next_cursor?: string | null;
}

/* ---------- Run lists, dashboard, activity (4.1, 4.8, 5.1) ---------- */
export interface RunListItem {
  run_id: string;
  title: string;
  status: RunStatus;
  created_by: string;
  created_at: string;
  allocated_vnd?: number | null;
  change_count?: number | null;
}
export interface RunListResponse {
  items: RunListItem[];
  next_cursor?: string | null;
}
export interface DashboardSummary {
  runs_awaiting_approval: number;
  open_cases: number;
  imports_pending_mapping: number;
  awaiting_run_ids?: string[];
  open_cases_vnd?: number | null;
  pending_import_filenames?: string[];
}
export interface ApprovalsInboxResponse {
  items: RunListItem[];
  awaiting_count: number;
  oldest_awaiting_at?: string | null;
  approved_pending_commit_count: number;
  approved_run_ids?: string[];
  committed_this_week_count: number;
  committed_this_week_vnd?: number | null;
}
export interface ActivityItem {
  event_id: string;
  actor_id: string;
  text: string;
  timestamp: string;
}
export interface ActivityResponse {
  items: ActivityItem[];
}

/* ---------- Run core (4.4–4.7, 7.x) ---------- */
export type TraceEventView = TraceEvent & { description?: string | null };
export interface RunStage {
  name: string;
  actor: string;
  at?: string | null;
}
export interface Clarification {
  field: string;
  message: string;
}
export interface DriftChange {
  table: string;
  pk: string;
  field: string;
  at_approval: string | number | null;
  current: string | number | null;
}
export interface ApprovalInfo {
  approver_id: string;
  decided_at: string;
  expires_at?: string | null;
}
export type CaseSummary = DiscrepancyCaseSummary & { order_ids?: string[] };
export type RepairSummary = Omit<RepairResult, "edits"> & { edits: (PlanEdit & { step?: number | null })[] };
export type RunDetail = Omit<RunDetailResponse, "cases" | "trace" | "repairs"> & {
  repairs: RepairSummary[];
  cases: CaseSummary[];
  trace: TraceEventView[];
  title?: string | null;
  created_by?: string | null;
  created_at?: string | null;
  branch_ids?: string[];
  date_start?: string | null;
  date_end?: string | null;
  data_version?: number | null;
  policy_version?: string | null;
  stages?: RunStage[];
  clarifications?: Clarification[];
  original_query?: string | null;
  approval?: ApprovalInfo | null;
  allocated_vnd?: number | null;
  unresolved_vnd?: number | null;
  drift_changes?: DriftChange[];
  commit_steps?: string[];
  max_repair_attempts?: number | null;
  suggestion?: string | null;
};
export type RunCases = Omit<RunCasesResponse, "cases"> & {
  cases?: CaseSummary[];
  title?: string | null;
  unresolved_vnd?: number | null;
};
export type CreateRunInput = CreateRunRequest & { intake_session_id?: string };

export type MatchResult = "MATCHED" | "NO_PAYMENT" | "NEEDS_CONFIRMATION" | "AMOUNT_MISMATCH" | "MISSING_DOCUMENT" | "SUSPECTED_DUPLICATE";
export interface ReconciliationRow {
  order_ids: string[];
  amount_due_vnd?: number | null;
  payment_id?: string | null;
  settlement_row?: number | null;
  settlement_vnd?: number | null;
  result: MatchResult;
  difference_vnd?: number | null;
  duplicate_of?: string | null;
  evidence_id?: string | null;
  case_id?: string | null;
}
export interface ReconciliationResponse {
  run_id: string;
  sources: { filename: string; entity: string; row_count: number; ready: boolean }[];
  source_relationship?: SourceRelationship | null;
  relationship_confirmed_by?: string | null;
  rows: ReconciliationRow[];
  totals: { matched: number; cases: number; duplicates: number };
  note?: string | null;
}

export type StepTraceStatus = "PASSED" | "VIOLATED" | "SKIPPED" | "WAITING_HUMAN";
export interface ResourceEffect {
  resource: string;
  target: string;
  before: number;
  delta: number;
  after: number;
  limit: number;
}
export interface PlanStepLine {
  target: string;
  amount_vnd: number;
  evidence_id?: string | null;
}
export interface PlanStep {
  number: number;
  title: string;
  /** Compact label for the v1/v2 comparison. */
  short_title?: string | null;
  short_value?: string | null;
  target: string;
  change: string;
  basis: string;
  depends_on: number[];
  action_ids: string[];
  needs_human?: boolean;
  lines: PlanStepLine[];
}
export interface ActionDecision {
  step?: number | null;
  content: string;
  allowed: boolean;
  reason: string;
  /** Illustrates something always denied; not part of this plan. */
  example?: boolean;
}
export interface RepairCandidate {
  op?: EditOp | null;
  label: string;
  paid_orders?: number | null;
  total_orders?: number | null;
  verdict: "INVALID" | "GOAL_NOT_MET" | "FEASIBLE" | "CHOSEN";
}
export interface PlanRepairDetail {
  fault: { rule_id: string; action: string; magnitude_vnd?: number | null; affected: string };
  evidence?: { evidence_id: string; filename: string; locator: string; fact_label: string; fact: string } | null;
  candidates: RepairCandidate[];
  chosen_index?: number | null;
  solver: string;
  solver_status: SolverStatus;
  elapsed_ms: number;
  checks: { label: string; passed: boolean }[];
  note?: string | null;
}
export interface PlanRevisionSummary {
  revision: number;
  source: string;
  valid: boolean;
}
export interface PlanListResponse {
  run_id: string;
  revisions: PlanRevisionSummary[];
}
export interface PlanRevisionDetail extends PlanRevisionSummary {
  run_id: string;
  query: string;
  branch_ids: string[];
  date_start: string;
  date_end: string;
  allow_partial_completion: boolean;
  context: { orders: number; payments: number; evidence: number; rulebook: string };
  steps: PlanStep[];
  resource?: { resource: string; used_vnd: number; limit_vnd: number } | null;
  policy: {
    layers: { label: string; value: string }[];
    compiled: string;
    escalation?: {
      attempt: string;
      question: string;
      result: SmtStatus;
      counterexample?: string | null;
      note: string;
    } | null;
  };
  action_decisions: ActionDecision[];
  provenance?: { title: string; nodes: { title: string; detail: string }[] } | null;
  snapshot_data_version: number;
  trace: { step: number; status: StepTraceStatus; resource_effects: ResourceEffect[] }[];
  violations: Violation[];
  outcome?: { title: string; detail: string } | null;
  repair?: PlanRepairDetail | null;
}

/* ---------- Cases and evidence (3.x) ---------- */
export interface MatchCandidatesResponse {
  run_id: string;
  case_id: string;
  payment_id?: string | null;
  amount_vnd: number;
  expected_version: number;
  candidates: { candidate_id: string; order_id: string; reason: string }[];
}
export type EvidenceView = Evidence & {
  filename?: string | null;
  purpose?: string | null;
  amount_total_vnd?: number | null;
  chain?: { actor: "system" | "agent"; text: string; ref: string }[];
};

/* ---------- Commit and report (5.5–6.2) ---------- */
export interface CommitPreview {
  change_count: number;
  allocated_vnd: number;
  package_hash: string;
  data_version_before: number;
  data_version_after: number;
  idempotency_key: string;
}
export type CommitResult = CommitRunResponse & { drift_changes?: DriftChange[]; commit_steps?: string[] };
export type ReportView = Omit<ReportResponse, "unresolved_cases"> & {
  unresolved_cases: CaseSummary[];
  title?: string | null;
  branch_ids?: string[];
  date_start?: string | null;
  date_end?: string | null;
  created_at?: string | null;
  receipt?: CommitReceipt | null;
  plan_revision?: number | null;
  out_of_scope_writes?: number | null;
  timeline?: { text: string; tone?: "normal" | "danger" | "warning" }[];
  files?: string[];
  /** Backend-labelled totals; a simulated-only report groups by violated rule instead of the three defaults. */
  totals?: { label: string; amount_vnd: number; hint?: string | null }[];
};
export type RuleValidationInput = Omit<RuleValidationRequest, "expression_ast"> &
  ({ expression_ast: Record<string, unknown> } | { expression: string });
