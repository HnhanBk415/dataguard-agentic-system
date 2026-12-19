import type { FileSummary, IntakeMessage, IntakeSession, SourceRelationship } from "./planned";
import type { IntakeFileLive, IntakeSessionLive } from "./types";

const RELATIONSHIP: Record<IntakeSessionLive["source_relationship"], SourceRelationship> = {
  same_ledger: "SAME_LEDGER",
  independent_systems: "INDEPENDENT_SYSTEMS",
  unknown: "UNSURE",
};

const toFile = (f: IntakeFileLive): FileSummary => ({ ...f, source_name: f.source_name || null, branch_ids: f.branch_ids ?? [] });

/** Live /intake/sessions payload → the shape the chat screens (and the MOCK API) use. */
export function toIntakeSession(live: IntakeSessionLive): IntakeSession {
  const imported = live.data_status !== "pending_upload";
  const query = live.draft.query.trim();
  // Ask where the files come from before importing. "Chưa chắc" is an answer too, although the relationship stays unknown.
  const answered = live.source_relationship !== "unknown" || live.messages.some((m, i) => m.role === "user" && live.messages[i - 1]?.suggested_replies?.includes(m.content));
  const lastReply = live.messages.reduce((found, m, i) => (m.role === "assistant" ? i : found), -1);
  const messages = live.messages.map((m, i): IntakeMessage => {
    if (m.role === "user") {
      return {
        message_id: m.message_id,
        author: "user",
        text: m.content,
        attachments: (m.files ?? []).map((f) => ({ filename: f.filename, size_bytes: f.size_bytes ?? 0 })),
      };
    }
    const options = (m.suggested_replies ?? []).map((label) => ({ option_id: label, label }));
    const answer = live.messages[i + 1]?.content;
    return {
      message_id: m.message_id,
      author: "agent",
      text: m.content,
      files: (m.files ?? []).map(toFile),
      // The reply text already contains the question; a suggestion is sent back as plain text.
      question: options.length ? { question_id: m.message_id, text: "", options, selected_option_id: options.find((o) => o.label === answer)?.option_id ?? null } : null,
      shows_split: i === lastReply && live.files.length > 0,
    };
  });
  return {
    session_id: live.session_id,
    messages,
    files: live.files.map(toFile),
    data_status: imported ? "imported" : live.files.length && answered ? "ready_to_import" : "empty",
    // "Tạo run" itself warns when an import still waits for the admin.
    draft: query ? { ...live.draft, query, status: imported ? "ready" : "waiting_for_data" } : null,
    source_relationship: RELATIONSHIP[live.source_relationship],
    import_ids: live.import_ids,
  };
}
