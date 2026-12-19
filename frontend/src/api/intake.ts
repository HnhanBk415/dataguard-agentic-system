import type { DraftRequest, FileSummary, IntakeSession, SourceRelationship } from "./planned";

// Fields consumed from core/intake.py. File summaries do not carry branch IDs.
type ApiFile = Omit<FileSummary, "branch_ids">;
interface ApiSession {
  session_id: string;
  data_status: "pending_upload" | "pending_mapping" | "confirmed";
  source_relationship: "unknown" | "same_ledger" | "independent_systems";
  files: ApiFile[];
  import_ids: string[];
  draft: Omit<DraftRequest, "status"> & { status: "waiting_for_data" | "ready_for_run" };
  messages: {
    message_id: string;
    role: "user" | "assistant";
    content: string;
    files: ApiFile[];
    suggested_replies: string[];
  }[];
}

const relationships: Record<ApiSession["source_relationship"], SourceRelationship> = {
  unknown: "UNSURE",
  same_ledger: "SAME_LEDGER",
  independent_systems: "INDEPENDENT_SYSTEMS",
};

function summarize(file: ApiFile): FileSummary {
  return { ...file, branch_ids: [] };
}

export function toIntakeSession(raw: ApiSession): IntakeSession {
  const imported = raw.data_status !== "pending_upload" || raw.import_ids.length > 0;
  const ready = raw.files.length > 0 && raw.source_relationship !== "unknown" && !!raw.draft.query.trim();
  return {
    session_id: raw.session_id,
    files: raw.files.map(summarize),
    import_ids: raw.import_ids,
    source_relationship: relationships[raw.source_relationship],
    data_status: imported ? "imported" : ready ? "ready_to_import" : "empty",
    draft: { ...raw.draft, status: raw.draft.status === "ready_for_run" ? "ready" : "waiting_for_data" },
    messages: raw.messages.map((m, index) => ({
      message_id: m.message_id,
      author: m.role === "user" ? "user" : "agent",
      text: m.content,
      // The API repeats the same summaries on both turns.
      files: m.role === "assistant" ? m.files.map(summarize) : [],
      question: m.suggested_replies.length ? {
        question_id: m.message_id,
        text: "",
        options: m.suggested_replies.map(label => ({ option_id: label, label })),
      } : null,
      shows_split: (ready || imported) && index === raw.messages.length - 1 && m.role === "assistant",
    })),
  };
}

export type { ApiSession };
