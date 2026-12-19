/**
 * Typed API contracts mirrored 1:1 from docs/openapi.json (BE-01A Foundation Checkpoint).
 * Do not add fields absent from the frozen OpenAPI schema.
 */

export type Role = "requester" | "approver" | "admin" | "auditor";

export type RunStatus =
  | "PREPARING"
  | "AWAITING_APPROVAL"
  | "APPROVED"
  | "NEEDS_REVIEW"
  | "SAFE_STOP"
  | "NOTHING_TO_DO"
  | "REJECTED"
  | "DRIFTED"
  | "ROLLED_BACK"
  | "COMMITTED"
  | "PARTIAL_COMPLETED"
  | "FAILED";

export type EditOp = "REMOVE" | "REPLACE" | "ADJUST" | "DEFER" | "SPLIT";
export type DiffType = "PREDICTED" | "COMMITTED";
export type RowChangeOp = "INSERT" | "UPDATE" | "DELETE";
export type SolverStatus = "OPTIMAL" | "FEASIBLE" | "UNSAT" | "UNKNOWN" | "TIMEOUT" | "SKIPPED";
export type SmtStatus = "SAT" | "UNSAT" | "UNKNOWN";

export interface ApiErrorResponse {
  code: string;
  message: string;
  request_id: string;
  details?: Record<string, unknown> | null;
}

export interface EndpointReadiness {
  path: string;
  owner: string;
  planned_sprint: string;
  status: "ready" | "not_implemented";
}

export interface HealthResponse {
  status: "ready" | "degraded";
  service: string;
  api_prefix: string;
  db_reachable: boolean;
  schema_version: string;
  applied_migrations: string[];
  timestamp: string;
  endpoints: EndpointReadiness[];
}

export interface SessionLoginRequest {
  username: string;
  password: string;
}

export interface SessionUserInfo {
  user_id: string;
  username: string;
  tenant_id: string;
  roles: Role[];
  branch_ids: string[];
  permission_version: number;
}

export interface SessionLoginResponse {
  access_token: string;
  token_type: "bearer";
  expires_at: string;
  user: SessionUserInfo;
}

export type ImportSourceType = "csv" | "xlsx" | "sqlite";

export interface ImportUploadResponse {
  import_id: string;
  filename: string;
  source_type: ImportSourceType;
  file_sha256: string;
  row_count: number;
  mapping_status: "pending" | "confirmed" | "rejected";
  warnings: string[];
}

export interface ImportMetadataResponse {
  import_id: string;
  tenant_id: string;
  source_type: ImportSourceType;
  filename: string;
  file_sha256: string;
  schema_variant: string;
  mapping_version: number;
  mapping_status: "pending" | "confirmed" | "rejected";
  row_count: number;
  uploaded_by: string;
  created_at: string;
}

export interface ColumnMappingProposal {
  canonical_field: string;
  source_column: string;
  confidence: number;
  ambiguous: boolean;
}

export interface ImportSchemaPreviewResponse {
  import_id: string;
  source_version: number;
  detected_columns: string[];
  sample_rows: Record<string, unknown>[];
  proposed_mapping: ColumnMappingProposal[];
  warnings: string[];
  canonical_fields?: string[];
  table_name?: string | null;
  header_row?: number;
  value_proposal?: ValueProposal | null;
}

export type AmountFormat = "plain" | "dot" | "comma";
export type DateFormat = "iso" | "ymd" | "dmy" | "mdy";

/** null = the file does not settle it; a person has to choose. */
export interface ValueProposal {
  amount_format: AmountFormat | null;
  date_format: DateFormat | null;
  status_values: Record<string, string | null>;
  needs_default_currency: boolean;
  total_rows: number[];
}

export interface ValueRules {
  amount_format: AmountFormat;
  date_format: DateFormat;
  status_map: Record<string, string>;
  default_currency: "VND" | null;
  skipped_rows: number[];
}

export interface ConfirmMappingRequest {
  source_version: number;
  schema_variant: string;
  entity: "orders" | "payments" | "settlement_records";
  column_mapping: Record<string, string>;
  value_rules?: ValueRules;
}

export interface ConfirmMappingResponse {
  import_id: string;
  mapping_version: number;
  mapping_status: "confirmed";
  confirmed_by: string;
  confirmed_at: string;
}

export interface Action {
  action_id: string;
  tool: string;
  kind: "read" | "write";
  args: Record<string, unknown>;
  depends_on: string[];
  evidence_ids: string[];
  goal_ids: string[];
  optional: boolean;
  rationale: string;
}

export interface Plan {
  plan_id: string;
  task_id: string;
  revision: number;
  goal_refs: string[];
  actions: Action[];
  atomic_groups: { group_id: string; action_ids: string[] }[];
  trusted_context_ref?: string | null;
  source: "planner" | "epcr" | "controlled_fault_fixture";
}

export interface Violation {
  code: string;
  stage: "SCHEMA" | "POLICY" | "PROVENANCE" | "SIMULATION" | "VERIFICATION" | "COMMIT";
  severity: "HARD" | "SOFT";
  action_id?: string | null;
  rule_id: string;
  resource_keys: string[];
  magnitude?: number | null;
  baseline_delta: "NEW" | "WORSENED" | "UNCHANGED" | "RESOLVED";
  repairable: boolean;
  allowed_repair_ops: EditOp[];
  sanitized_detail: string;
  evidence_ids: string[];
}

export interface RowChange {
  table: string;
  pk: string;
  op: RowChangeOp;
  before?: Record<string, unknown> | null;
  after?: Record<string, unknown> | null;
  changed_fields: string[];
  induced: boolean;
  action_id?: string | null;
}

export interface DiscrepancyCaseSummary {
  case_id: string;
  branch_id: string;
  discrepancy_type: string;
  order_id?: string | null;
  payment_id?: string | null;
  amount_vnd: number;
  evidence_ids: string[];
  status: string;
}

export interface PlanEdit {
  op: EditOp;
  target_action_id: string;
  replacement_actions: Action[];
  evidence_ids: string[];
  reason: string;
  cost: number;
}

export interface RepairResult {
  status: SolverStatus;
  original_revision: number;
  repaired_revision?: number | null;
  edits: PlanEdit[];
  remaining_violations: Violation[];
  attempts: number;
  elapsed_ms: number;
  reason: string;
  repaired_plan?: Plan | null;
}

export interface TraceEvent {
  event_id: string;
  run_id: string;
  seq: number;
  stage: string;
  event_type: string;
  actor_id: string;
  timestamp: string;
  payload: Record<string, unknown>;
  prev_hash?: string | null;
  event_hash?: string | null;
}

export interface CommitReceipt {
  receipt_id: string;
  run_id: string;
  package_hash: string;
  idempotency_key: string;
  committed_by: string;
  committed_at: string;
  data_version_before: number;
  data_version_after: number;
  committed_diff: RowChange[];
  status: RunStatus;
  audit_head_hash: string;
}

export interface CreateRunRequest {
  query: string;
  import_ids: string[];
  branch_ids: string[];
  date_start: string;
  date_end_exclusive: string;
  allow_partial_completion?: boolean;
}

export interface CreateRunResponse {
  run_id: string;
  status: RunStatus;
  revision: number;
  parent_run_id?: string | null;
}

export interface RunDetailResponse {
  run_id: string;
  parent_run_id?: string | null;
  status: RunStatus;
  revision: number;
  plan?: Plan | null;
  cases: DiscrepancyCaseSummary[];
  violations: Violation[];
  trace: TraceEvent[];
  diff: RowChange[];
  repairs: RepairResult[];
  package_hash?: string | null;
  receipt?: CommitReceipt | null;
  unresolved_goals: string[];
  /** Orders that did not fit this plan's policy limits; a following run takes them. */
  remaining_order_count?: number;
}

export interface ApprovalDecisionRequest {
  package_hash: string;
  approved: boolean;
  reason?: string;
}

export interface ApprovalDecisionResponse {
  run_id: string;
  package_hash: string;
  status: RunStatus;
  approved: boolean;
  approver_id: string;
  decided_at: string;
}

export interface CommitRunRequest {
  package_hash: string;
}

export interface CommitRunResponse {
  run_id: string;
  status: RunStatus;
  receipt?: CommitReceipt | null;
  drift_detected: boolean;
  rolled_back: boolean;
  reason?: string | null;
}

export interface PlanDiffResponse {
  run_id: string;
  revision: number;
  diff_type: DiffType;
  verified: boolean;
  changes: RowChange[];
}

export interface ReportResponse {
  run_id: string;
  format: "json" | "markdown";
  basis: "COMMITTED" | "SIMULATED_ONLY";
  status: RunStatus;
  total_orders_vnd: number;
  total_allocated_vnd: number;
  total_unresolved_vnd: number;
  unresolved_cases: DiscrepancyCaseSummary[];
  evidence_ids: string[];
  markdown?: string | null;
}

export interface RunAuditResponse {
  run_id: string;
  chain_valid: boolean;
  events: TraceEvent[];
  receipt?: CommitReceipt | null;
}

export interface SmtComparisonResult {
  status: SmtStatus;
  witness?: Record<string, unknown> | null;
  reason: string;
  elapsed_ms: number;
}

export type EvidenceEligibility =
  | "VERIFIED_FOR_ALLOCATION"
  | "CONFIRMED_MANUAL"
  | "REVIEW_ONLY"
  | "INELIGIBLE"
  | "REVOKED";

export type EvidenceRelation =
  | "EXACT_ORDER_REF"
  | "SETTLEMENT_1_TO_N"
  | "SOURCE_DUPLICATE"
  | "AMOUNT_DATE_HEURISTIC"
  | "REVERSAL"
  | "MANUAL_CONFIRMATION";

export interface SourceLocator {
  source_id: string;
  source_type: string;
  source_hash: string;
  sheet?: string | null;
  row?: number | null;
  record_pk?: string | null;
}

export interface Capability {
  tenant_id: string;
  branch_scope: string[];
  allowed_uses?: string[];
  amount_bound_vnd?: number | null;
  classification?: string;
  revoked?: boolean;
  task_id?: string | null;
  trusted?: boolean;
}

export interface Evidence {
  evidence_id: string;
  tenant_id: string;
  branch_scope: string[];
  relation: EvidenceRelation;
  claim: string;
  source_locator: SourceLocator;
  source_record_id: string;
  eligibility: EvidenceEligibility;
  capability: Capability;
  amount_bound_vnd?: number | null;
  canonical_entity_ids?: string[];
  created_at?: string;
  evidence_version?: number;
  order_id?: string | null;
  payment_id?: string | null;
}

export interface RunCasesResponse {
  run_id: string;
  cases?: DiscrepancyCaseSummary[];
}

export interface RunEvidenceResponse {
  run_id: string;
  evidence: Evidence;
}

export interface ConfirmMatchRequest {
  candidate_id: string;
  decision: "confirm" | "reject";
  expected_version: number;
  reason?: string;
}

export interface ConfirmMatchResponse {
  run_id: string;
  candidate_id: string;
  decision: "confirm" | "reject";
  evidence_id?: string | null;
  new_run_id?: string | null;
}

export interface RetryRunResponse {
  run_id: string;
  parent_run_id: string;
  status: RunStatus;
}

export interface RuleValidationRequest {
  rule_id: string;
  timing: "ALWAYS" | "AT_END";
  severity: "HARD" | "SOFT";
  expression_ast: Record<string, unknown>;
  description: string;
}

export interface RuleValidationResponse {
  valid: boolean;
  activated?: boolean;
  errors?: string[];
}

export interface RunTraceResponse {
  run_id: string;
  status: RunStatus;
  events?: TraceEvent[];
  repairs?: RepairResult[];
  smt_results?: SmtComparisonResult[];
  violations?: Violation[];
}

/* ---------- Intake chat (/intake/sessions) ---------- */
export interface IntakeFileLive {
  file_id: string;
  filename: string;
  source_type: ImportSourceType;
  file_sha256: string;
  sheet?: string | null;
  sheets?: string[];
  header_row?: number | null;
  source_name?: string;
  row_count: number;
  size_bytes?: number | null;
  period_start?: string | null;
  period_end?: string | null;
  branch_column?: string | null;
  branch_ids?: string[];
}

export interface IntakeMessageLive {
  message_id: string;
  role: "user" | "assistant";
  content: string;
  files?: IntakeFileLive[];
  suggested_replies?: string[];
  created_at: string;
}

export interface IntakeSessionLive {
  session_id: string;
  data_status: "pending_upload" | "pending_mapping" | "confirmed";
  source_relationship: "same_ledger" | "independent_systems" | "unknown";
  files: IntakeFileLive[];
  messages: IntakeMessageLive[];
  draft: { query: string; branch_ids: string[]; date_start?: string | null; date_end?: string | null; status: "waiting_for_data" | "ready_for_run" };
  import_ids: string[];
}
