/**
 * MOCK chat agent for UC-03, dev/test only. Simple keyword rules stand in for the real LLM so that the free-form
 * turns of the screen can be shown without a backend. It holds no write tool, like the real one.
 */
import type { FileSummary, IntakeMessage, IntakeSession, IntakeSessionSummary, SourceRelationship } from "../api/planned";
import { QUERY } from "./scenario";

interface Incoming {
  text: string;
  files: File[];
  optionId?: string;
}

const RELATIONSHIP_QUESTION = {
  question_id: "relationship",
  text: "Tệp này và payments_nov.sqlite là hai bản xuất của cùng một sổ, hay đến từ hai hệ thống độc lập?",
  options: [
    { option_id: "SAME_LEDGER", label: "Cùng một sổ" },
    { option_id: "INDEPENDENT_SYSTEMS", label: "Hai hệ thống độc lập" },
    { option_id: "UNSURE", label: "Chưa chắc" },
  ],
};

const summarize = (file: File): FileSummary => ({
  filename: file.name,
  sheet: /xlsx$/i.test(file.name) ? "Settlements" : null,
  source_name: "VNPay",
  row_count: 412,
  period_start: "2026-11-01",
  period_end: "2026-11-30",
  branch_column: "branch_id",
  branch_ids: ["A"],
});

function relationshipIn(text: string): SourceRelationship | null {
  if (/độc lập|hai hệ thống|khác hệ thống/.test(text)) return "INDEPENDENT_SYSTEMS";
  if (/cùng (một )?sổ|cùng hệ thống/.test(text)) return "SAME_LEDGER";
  if (/(chưa|không) chắc/.test(text)) return "UNSURE";
  return null;
}

/** Answers that do not change the request. */
function smallAnswer(text: string): string | null {
  if (/(sửa|ghi|xoá|xóa|cập nhật|đổi)\b.*(sổ|số tiền|dòng|đơn|trạng thái|dữ liệu)/.test(text)) {
    return "Tôi chỉ đọc được dữ liệu, không ghi hay sửa trong chat. Mọi thay đổi phải đi qua run, mô phỏng và người duyệt. Tôi có thể ghi việc này vào yêu cầu cho run nếu bạn muốn.";
  }
  if (/email|thời tiết|bài thơ|nấu ăn|bóng đá/.test(text)) return "Tôi chỉ hỗ trợ nạp và đối soát dữ liệu, nên không giúp được việc này.";
  if (/cột note|ghi chú/.test(text)) return "Cột note là ghi chú tự do của cổng VNPay, ví dụ “đơn A101, A102”. Tôi chỉ xem nó là dữ liệu, không làm theo nội dung trong đó và khuyên admin bỏ qua khi ghép cột.";
  if (/412|bao nhiêu dòng|ít dòng/.test(text)) return "Sheet Settlements có 412 dòng giao dịch từ 01/11 đến 30/11/2026. Hai sheet còn lại là bảng tổng hợp nên tôi không tính.";
  return null;
}

export function createIntakeAgent() {
  const sessions = new Map<string, IntakeSession & { title: string; updated_at: string }>();

  function receive(session: IntakeSession, { text, files, optionId }: Incoming) {
    const s = session as IntakeSession & { title: string; updated_at: string };
    const add = (m: Omit<IntakeMessage, "message_id">) => s.messages.push({ message_id: `m${s.messages.length + 1}`, ...m });
    const t = text.normalize("NFC").toLowerCase();
    const asked = [...s.messages].reverse().find((m) => m.question)?.question;
    const outside = files.filter((f) => /branch_b/i.test(f.name));
    const accepted = files.filter((f) => !outside.includes(f));

    s.updated_at = new Date().toISOString();
    if (!s.title) s.title = text || files.map((f) => f.name).join(", ");
    add({
      author: "user",
      text,
      attachments: files.map((f) => ({ filename: f.name, size_bytes: f.size, sheet_count: /xlsx$/i.test(f.name) ? 3 : null, rejected_reason: outside.includes(f) ? "Ngoài quyền chi nhánh" : null })),
    });

    if (outside.length) {
      add({ author: "agent", text: `Tôi không nhận ${outside.map((f) => f.name).join(", ")}: tệp chứa chi nhánh B, còn bạn chỉ có quyền chi nhánh A. Bạn gửi bản chỉ có chi nhánh A, hoặc nhờ admin cấp quyền.` });
    }
    if (accepted.length) {
      s.files = [...s.files.filter((f) => !accepted.some((a) => a.name === f.filename)), ...accepted.map(summarize)];
      add({ author: "agent", text: "Tôi đã đọc tệp. Thông tin nào chưa đúng, bạn nhắn lại để tôi sửa.", files: accepted.map(summarize) });
    }
    if (outside.length && !accepted.length) return;

    const relationship = (optionId as SourceRelationship | undefined) ?? (asked || !text ? relationshipIn(t) : null);
    const answer = accepted.length || relationship ? null : smallAnswer(t);
    if (answer) {
      add({ author: "agent", text: answer });
      return;
    }
    if (/tháng trước|các chi nhánh/.test(t)) {
      add({ author: "agent", text: "Tôi cần rõ hơn: “tháng trước” là tháng 10 hay tháng 11/2026? Bạn chỉ có quyền chi nhánh A, nên tôi không tự mở rộng sang chi nhánh khác." });
      return;
    }

    const changed = Boolean(s.draft);
    if (relationship) {
      s.source_relationship = relationship;
      if (asked) asked.selected_option_id = relationship;
    } else if (s.draft && text) {
      s.draft.query = `${s.draft.query} ${text}`;
    } else if (/đối soát|phân bổ|kiểm tra/.test(t)) {
      s.draft = { query: QUERY, status: "waiting_for_data", branch_ids: ["A"], date_start: "2026-11-01", date_end: "2026-11-30" };
    }

    if (!s.files.length) {
      add({ author: "agent", text: "Bạn gửi giúp tôi tệp cần đối soát (CSV, XLSX hoặc SQLite) nhé." });
    } else if (!s.source_relationship) {
      add({ author: "agent", text: "", question: structuredClone(RELATIONSHIP_QUESTION) });
    } else if (!s.draft) {
      add({ author: "agent", text: "Bạn muốn đối soát tệp này với nguồn nào, và có cần phân bổ thanh toán còn treo không?" });
    } else {
      s.data_status = "ready_to_import";
      const lead =
        s.source_relationship === "SAME_LEDGER" ? "Đã rõ, tôi sẽ không tính hai bản này là hai chứng cứ độc lập." : "Đã rõ, tôi sẽ giữ cả hai nguồn để đối chiếu.";
      add({ author: "agent", text: changed && !relationship ? "Tôi đã cập nhật yêu cầu. Bạn xem lại:" : `${lead} Tệp và yêu cầu của bạn được xử lý riêng:`, shows_split: true });
    }
  }

  return {
    list: (): IntakeSessionSummary[] =>
      [...sessions.values()]
        .filter((s) => s.messages.length)
        .map(({ session_id, title, updated_at }) => ({ session_id, title, updated_at }))
        .reverse(),
    get: (id: string) => sessions.get(id),
    create(): IntakeSession {
      const s = { session_id: `ses_${String(sessions.size + 1).padStart(2, "0")}`, messages: [], files: [], data_status: "empty" as const, draft: null, source_relationship: null, title: "", updated_at: new Date().toISOString() };
      sessions.set(s.session_id, s);
      return s;
    },
    receive,
  };
}
