import type {
  ApiErrorResponse,
  ApprovalDecisionRequest,
  ApprovalDecisionResponse,
  CommitRunRequest,
  CommitRunResponse,
  ConfirmMappingRequest,
  ConfirmMappingResponse,
  CreateRunRequest,
  CreateRunResponse,
  HealthResponse,
  ImportMetadataResponse,
  ImportSchemaPreviewResponse,
  ImportSourceType,
  ImportUploadResponse,
  PlanDiffResponse,
  ReportResponse,
  RunAuditResponse,
  RunDetailResponse,
  SessionLoginRequest,
  SessionLoginResponse,
} from "./types";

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
}

/**
 * Typed HTTP client bound to /api/v1 OpenAPI contract.
 * Never logs bearer tokens or fabricates success responses.
 */
export class DataGuardApiClient {
  private readonly baseUrl: string;
  private readonly getToken: () => string | null;

  constructor(config: ApiClientConfig = {}) {
    const envBase = import.meta.env.VITE_API_BASE_URL as string | undefined;
    this.baseUrl = (config.baseUrl ?? envBase ?? DEFAULT_API_BASE).replace(/\/+$/, "");
    this.getToken = config.getToken ?? (() => null);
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

  getImport(importId: string): Promise<ImportMetadataResponse> {
    return this.request<ImportMetadataResponse>(`/imports/${encodeURIComponent(importId)}`);
  }

  getImportSchema(
    importId: string,
    entity?: ConfirmMappingRequest["entity"],
  ): Promise<ImportSchemaPreviewResponse> {
    const query = entity ? `?entity=${encodeURIComponent(entity)}` : "";
    return this.request<ImportSchemaPreviewResponse>(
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

  createRun(payload: CreateRunRequest, idempotencyKey?: string): Promise<CreateRunResponse> {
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

  getRun(runId: string): Promise<RunDetailResponse> {
    return this.request<RunDetailResponse>(`/runs/${encodeURIComponent(runId)}`);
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
  ): Promise<CommitRunResponse> {
    return this.request<CommitRunResponse>(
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

  getReport(runId: string, format: "json" | "markdown" = "json"): Promise<ReportResponse> {
    return this.request<ReportResponse>(
      `/runs/${encodeURIComponent(runId)}/report?format=${format}`,
    );
  }

  getAudit(runId: string): Promise<RunAuditResponse> {
    return this.request<RunAuditResponse>(`/runs/${encodeURIComponent(runId)}/audit`);
  }
}

export const apiClient = new DataGuardApiClient();
