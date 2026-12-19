import type {
  ApiErrorResponse,
  ApprovalDecisionRequest,
  ApprovalDecisionResponse,
  CommitRunRequest,
  ConfirmMatchRequest,
  ConfirmMatchResponse,
  ConfirmMappingRequest,
  ConfirmMappingResponse,
  CreateRunResponse,
  HealthResponse,
  ImportSourceType,
  ImportUploadResponse,
  IntakeSessionLive,
  PlanDiffResponse,
  RetryRunResponse,
  RuleValidationResponse,
  RunAuditResponse,
  RunTraceResponse,
  SessionLoginRequest,
  SessionLoginResponse,
} from "./types";
import type {
  AcceptInvitationRequest,
  AcceptInvitationResponse,
  ActivityResponse,
  ApprovalsInboxResponse,
  CommitPreview,
  CommitResult,
  CreateRunInput,
  DashboardSummary,
  EvidenceView,
  ImportListResponse,
  ImportMetadata,
  ImportSchemaPreview,
  IntakeSession,
  IntakeSessionListResponse,
  MatchCandidatesResponse,
  PlanListResponse,
  PlanRevisionDetail,
  ReconciliationResponse,
  ReportView,
  RuleValidationInput,
  RunCases,
  RunDetail,
  RunListResponse,
  SubmitIntakeResponse,
} from "./planned";
import { toIntakeSession } from "./intake";
import { tokenStore } from "./tokenStore";

const DEFAULT_API_BASE = "http://127.0.0.1:8000";

export class DataGuardApiError extends Error {
  public readonly status: number;
  public readonly code: string;
  public readonly requestId: string;
  public readonly details?: Record<string, unknown> | null;

  constructor(status: number, payload: ApiErrorResponse) {
    super(payload.message);
    this.name = "DataGuardApiError";
    this.status = status;
    this.code = payload.code;
    this.requestId = payload.request_id;
    this.details = payload.details;
  }
}

export interface ApiClientConfig {
  baseUrl?: string;
  getToken?: () => string | null;
  onUnauthorized?: () => void;
}

/**
 * Typed HTTP client bound to /api/v1 OpenAPI contract.
 * Never logs bearer tokens or fabricates success responses.
 */
export class DataGuardApiClient {
  private readonly baseUrl: string;
  private readonly getToken: () => string | null;
  private readonly onUnauthorized: () => void;

  constructor(config: ApiClientConfig = {}) {
    const envBase = import.meta.env.VITE_API_BASE_URL as string | undefined;
    this.baseUrl = (config.baseUrl ?? envBase ?? DEFAULT_API_BASE).replace(/\/+$/, "");
    this.getToken = config.getToken ?? (() => null);
    this.onUnauthorized = config.onUnauthorized ?? (() => undefined);
  }

  private async request<T>(
    path: string,
    init: RequestInit = {},
    extraHeaders: Record<string, string> = {},
  ): Promise<T> {
    const headers: Record<string, string> = {
      Accept: "application/json",
      ...extraHeaders,
    };
    if (init.body && !(init.body instanceof FormData)) {
      headers["Content-Type"] = "application/json";
    }
    const token = this.getToken();
    if (token) {
      headers.Authorization = `Bearer ${token}`;
    }

    const response = await fetch(`${this.baseUrl}/api/v1${path}`, {
      ...init,
      headers,
    });

    if (!response.ok) {
      if (response.status === 401) {
        this.onUnauthorized();
      }
      let errorPayload: ApiErrorResponse;
      try {
        errorPayload = (await response.json()) as ApiErrorResponse;
      } catch {
        errorPayload = {
          code: `HTTP_${response.status}`,
          message: response.statusText || "Request failed",
          request_id: response.headers.get("X-Request-ID") ?? "unknown",
        };
      }
      // The API always answers with a coded envelope. A 404/405 without one means the route itself does not
      // exist on this backend, which is different from "record not found or out of scope".
      if ((response.status === 404 || response.status === 405) && !errorPayload?.code) {
        throw new DataGuardApiError(501, {
          code: "ENDPOINT_NOT_AVAILABLE",
          message: `${init.method ?? "GET"} ${path.split("?")[0]} is not available on this backend`,
          request_id: response.headers.get("X-Request-ID") ?? "unknown",
        });
      }
      throw new DataGuardApiError(response.status, errorPayload);
    }

    return (await response.json()) as T;
  }

  getHealth(): Promise<HealthResponse> {
    return this.request<HealthResponse>("/health", { method: "GET" });
  }

  login(payload: SessionLoginRequest): Promise<SessionLoginResponse> {
    return this.request<SessionLoginResponse>("/session", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  uploadImport(
    file: File,
    sourceType: ImportSourceType,
    tableName?: string,
  ): Promise<ImportUploadResponse> {
    const form = new FormData();
    form.append("file", file);
    form.append("source_type", sourceType);
    if (tableName) {
      form.append("table_name", tableName);
    }
    return this.request<ImportUploadResponse>("/imports", { method: "POST", body: form });
  }

  getImport(importId: string): Promise<ImportMetadata> {
    return this.request<ImportMetadata>(`/imports/${encodeURIComponent(importId)}`);
  }

  getImportSchema(
    importId: string,
    entity?: ConfirmMappingRequest["entity"],
  ): Promise<ImportSchemaPreview> {
    const query = entity ? `?entity=${encodeURIComponent(entity)}` : "";
    return this.request<ImportSchemaPreview>(
      `/imports/${encodeURIComponent(importId)}/schema${query}`,
    );
  }

  confirmMapping(
    importId: string,
    payload: ConfirmMappingRequest,
  ): Promise<ConfirmMappingResponse> {
    return this.request<ConfirmMappingResponse>(
      `/imports/${encodeURIComponent(importId)}/mapping`,
      { method: "PUT", body: JSON.stringify(payload) },
    );
  }

  createRun(payload: CreateRunInput, idempotencyKey?: string): Promise<CreateRunResponse> {
    const headers: Record<string, string> = {};
    if (idempotencyKey) {
      headers["Idempotency-Key"] = idempotencyKey;
    }
    return this.request<CreateRunResponse>(
      "/runs",
      { method: "POST", body: JSON.stringify(payload) },
      headers,
    );
  }

  getRun(runId: string): Promise<RunDetail> {
    return this.request<RunDetail>(`/runs/${encodeURIComponent(runId)}`);
  }

  decideRun(
    runId: string,
    payload: ApprovalDecisionRequest,
  ): Promise<ApprovalDecisionResponse> {
    return this.request<ApprovalDecisionResponse>(
      `/runs/${encodeURIComponent(runId)}/decision`,
      { method: "POST", body: JSON.stringify(payload) },
    );
  }

  commitRun(
    runId: string,
    payload: CommitRunRequest,
    idempotencyKey: string,
  ): Promise<CommitResult> {
    return this.request<CommitResult>(
      `/runs/${encodeURIComponent(runId)}/commit`,
      { method: "POST", body: JSON.stringify(payload) },
      { "Idempotency-Key": idempotencyKey },
    );
  }

  getPlanDiff(runId: string, revision: number): Promise<PlanDiffResponse> {
    return this.request<PlanDiffResponse>(
      `/runs/${encodeURIComponent(runId)}/plans/${revision}/diff`,
    );
  }

  getReport(runId: string, format: "json" | "markdown" = "json"): Promise<ReportView> {
    return this.request<ReportView>(
      `/runs/${encodeURIComponent(runId)}/report?format=${format}`,
    );
  }

  getAudit(runId: string): Promise<RunAuditResponse> {
    return this.request<RunAuditResponse>(`/runs/${encodeURIComponent(runId)}/audit`);
  }

  getRunTrace(runId: string): Promise<RunTraceResponse> {
    return this.request<RunTraceResponse>(`/runs/${encodeURIComponent(runId)}/trace`);
  }

  getRunCases(runId: string): Promise<RunCases> {
    return this.request<RunCases>(`/runs/${encodeURIComponent(runId)}/cases`);
  }

  getEvidence(runId: string, evidenceId: string): Promise<{ run_id: string; evidence: EvidenceView }> {
    return this.request<{ run_id: string; evidence: EvidenceView }>(
      `/runs/${encodeURIComponent(runId)}/evidence/${encodeURIComponent(evidenceId)}`,
    );
  }

  confirmMatch(runId: string, payload: ConfirmMatchRequest): Promise<ConfirmMatchResponse> {
    return this.request<ConfirmMatchResponse>(
      `/runs/${encodeURIComponent(runId)}/matches/confirm`,
      { method: "POST", body: JSON.stringify(payload) },
    );
  }

  retryRun(runId: string): Promise<RetryRunResponse> {
    return this.request<RetryRunResponse>(`/runs/${encodeURIComponent(runId)}/retry`, {
      method: "POST",
    });
  }

  validateRule(payload: RuleValidationInput): Promise<RuleValidationResponse> {
    return this.request<RuleValidationResponse>("/rules/validate", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  /* ---------- Planned endpoints (see planned.ts). Until the backend ships them they surface as 501. ---------- */

  acceptInvitation(code: string, payload: AcceptInvitationRequest): Promise<AcceptInvitationResponse> {
    return this.request(`/auth/invitations/${encodeURIComponent(code)}/accept`, { method: "POST", body: JSON.stringify(payload) });
  }

  listIntakeSessions(): Promise<IntakeSessionListResponse> {
    return this.request("/intake/sessions");
  }

  createIntakeSession(): Promise<IntakeSession> {
    return this.request<IntakeSessionLive>("/intake/sessions", { method: "POST" }).then(toIntakeSession);
  }

  getIntakeSession(sessionId: string): Promise<IntakeSession> {
    return this.request<IntakeSessionLive>(`/intake/sessions/${encodeURIComponent(sessionId)}`).then(toIntakeSession);
  }

  /** Text is the user's request; files travel as separate parts and are never merged into it. */
  sendIntakeMessage(sessionId: string, message: { text: string; files: File[]; optionId?: string; clientMessageId: string }): Promise<unknown> {
    const form = new FormData();
    form.append("content", message.text);
    // Same id on a resend, so a message whose reply was lost is not stored twice.
    form.append("client_message_id", message.clientMessageId);
    message.files.forEach((f) => form.append("files", f));
    return this.request(`/intake/sessions/${encodeURIComponent(sessionId)}/messages`, { method: "POST", body: form });
  }

  /** Correct the sheet or header row of an attached file before it is submitted. */
  updateIntakeFile(sessionId: string, fileId: string, change: { sheet?: string; header_row?: number }): Promise<IntakeSession> {
    return this.request<IntakeSessionLive>(`/intake/sessions/${encodeURIComponent(sessionId)}/files/${encodeURIComponent(fileId)}`, {
      method: "PATCH",
      body: JSON.stringify(change),
    }).then(toIntakeSession);
  }

  submitIntake(sessionId: string): Promise<SubmitIntakeResponse> {
    return this.request(`/intake/sessions/${encodeURIComponent(sessionId)}/submit`, { method: "POST" });
  }

  listImports(status?: "pending" | "confirmed" | "rejected"): Promise<ImportListResponse> {
    return this.request(`/imports${status ? `?status=${status}` : ""}`);
  }

  rejectMapping(importId: string, reason: string): Promise<unknown> {
    return this.request(`/imports/${encodeURIComponent(importId)}/mapping/reject`, { method: "POST", body: JSON.stringify({ reason }) });
  }

  listRuns(filter: { mine?: boolean } = {}): Promise<RunListResponse> {
    return this.request(`/runs${filter.mine ? "?mine=true" : ""}`);
  }

  getApprovalsInbox(): Promise<ApprovalsInboxResponse> {
    return this.request("/approvals/inbox");
  }

  getDashboardSummary(): Promise<DashboardSummary> {
    return this.request("/dashboard/summary");
  }

  getActivity(): Promise<ActivityResponse> {
    return this.request("/activity");
  }

  getReconciliation(runId: string): Promise<ReconciliationResponse> {
    return this.request(`/runs/${encodeURIComponent(runId)}/reconciliation`);
  }

  listPlans(runId: string): Promise<PlanListResponse> {
    return this.request(`/runs/${encodeURIComponent(runId)}/plans`);
  }

  getPlan(runId: string, revision: number): Promise<PlanRevisionDetail> {
    return this.request(`/runs/${encodeURIComponent(runId)}/plans/${revision}`);
  }

  getMatchCandidates(runId: string, caseId: string): Promise<MatchCandidatesResponse> {
    return this.request(`/runs/${encodeURIComponent(runId)}/cases/${encodeURIComponent(caseId)}/candidates`);
  }

  getCommitPreview(runId: string): Promise<CommitPreview> {
    return this.request(`/runs/${encodeURIComponent(runId)}/commit-preview`);
  }

  /** Raw attachment text; downloaded as-is, never rendered. */
  getReportFile(runId: string, name: string): Promise<unknown> {
    return this.request(`/runs/${encodeURIComponent(runId)}/report/files/${encodeURIComponent(name)}`);
  }
}

export const apiClient = new DataGuardApiClient({
  getToken: () => tokenStore.getToken(),
  onUnauthorized: () => tokenStore.expire(),
});
