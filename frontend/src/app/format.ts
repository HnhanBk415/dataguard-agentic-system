import { dataErrorText } from "./dataErrors";
import { DataGuardApiError } from "../api/client";
import type { ImportMetadataResponse, RowChange, RunStatus } from "../api/types";

const vnd = new Intl.NumberFormat("vi-VN");

export function formatVnd(value: number | null | undefined, withUnit = false): string {
  if (value === null || value === undefined) return "—";
  return withUnit ? `${vnd.format(value)} ₫` : vnd.format(value);
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return `${formatDate(iso)} ${formatTime(iso)}`;
}

const DAY_MS = 86_400_000;
const pad = (n: number) => String(n).padStart(2, "0");

/** dd/mm/yyyy. Date-only strings are calendar dates, so they must not shift with the browser time zone. */
export function formatDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const only = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso);
  if (only) return `${only[3]}/${only[2]}/${only[1]}`;
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : `${pad(d.getDate())}/${pad(d.getMonth() + 1)}/${d.getFullYear()}`;
}

/** "Hôm nay 10:38", "Hôm qua 16:20", "14/11 09:02" — as in the Figma lists. */
export function formatRelative(iso: string | null | undefined, sep = " "): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const midnight = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const days = Math.round((midnight(new Date()) - midnight(d)) / DAY_MS);
  if (days === 0) return `Hôm nay${sep}${formatTime(iso)}`;
  if (days === 1) return `Hôm qua${sep}${formatTime(iso)}`;
  return `${pad(d.getDate())}/${pad(d.getMonth() + 1)} ${formatTime(iso)}`;
}

/** "01/11–30/11/2026" (year once when it is shared). */
export function formatPeriod(start: string | null | undefined, end: string | null | undefined): string {
  if (!start || !end) return "—";
  const a = formatDate(start);
  const b = formatDate(end);
  return a.slice(-4) === b.slice(-4) ? `${a.slice(0, 5)}–${b}` : `${a}–${b}`;
}

export const DISCREPANCY_LABEL: Record<string, string> = {
  STATUS_MISMATCH: "Lệch trạng thái",
  PARTIAL_PAYMENT: "Thanh toán một phần",
  UNMATCHED_PAYMENT: "Đơn không có thanh toán khớp",
  POSSIBLE_DUPLICATE: "Nghi trùng giao dịch",
  CONFIRMED_SOURCE_DUPLICATE: "Trùng bản ghi nguồn",
  OVERPAYMENT: "Thanh toán thừa",
  ALLOCATION_OVERFLOW: "Phân bổ vượt thanh toán",
  REVERSED_PAYMENT: "Thanh toán đã đảo",
  CROSS_BRANCH_MISMATCH: "Lệch chi nhánh",
  REPORT_MISMATCH: "Lệch số tiền",
  AMBIGUOUS_MATCH: "Một thanh toán, nhiều đơn ứng viên",
};
export const discrepancyLabel = (type: string) => DISCREPANCY_LABEL[type] ?? type;

const VALUE_LABEL: Record<string, string> = {
  Pending: "Chờ thanh toán",
  Partial: "Thanh toán một phần",
  Paid: "Đã thanh toán",
  Review: "Cần xem lại",
  Reversed: "Đã đảo",
  Unallocated: "Chưa phân bổ",
  FullyAllocated: "Đã phân bổ hết",
  Valid: "Hợp lệ",
  SuspectedDuplicate: "Nghi trùng",
};
const FIELD_LABEL: Record<string, string> = {
  payment_status: "Trạng thái đối soát",
  allocation_status: "Trạng thái phân bổ",
  duplicate_status: "Đánh dấu trùng",
  branch_id: "Mã chi nhánh",
  amount_vnd: "Số tiền",
};
const OP_LABEL: Record<RowChange["op"], string> = { INSERT: "Thêm", UPDATE: "Cập nhật", DELETE: "Xoá" };
const TABLE_NOUN: Record<string, string> = { payment_allocations: "phân bổ", source_links: "liên kết nguồn", review_cases: "case" };

export function changeLabel(c: RowChange): string {
  if (c.op !== "UPDATE") return `${OP_LABEL[c.op]} ${TABLE_NOUN[c.table] ?? c.table}`;
  return c.changed_fields.map((f) => FIELD_LABEL[f] ?? f).join(", ") || OP_LABEL[c.op];
}

export function changeValue(c: RowChange, side: "before" | "after"): string {
  const rec = c[side];
  if (!rec) return "—";
  // A new allocation is described by its amount; the other inserted columns are keys already shown in "Khoá".
  const fields = c.table === "payment_allocations" && "amount_vnd" in rec ? ["amount_vnd"] : c.changed_fields.length ? c.changed_fields : Object.keys(rec);
  return fields
    .map((f) => {
      const v = rec[f];
      if (v === null || v === undefined || v === "") return "Để trống";
      if (typeof v === "number" && /amount|vnd/i.test(f)) return formatVnd(v);
      return VALUE_LABEL[String(v)] ?? String(v);
    })
    .join(", ");
}

/** A101, A102, A103 → "A101–A103" only when the numbers really are consecutive. */
export function joinIds(ids: string[]): string {
  if (ids.length < 3) return ids.join(", ");
  const parts = ids.map((id) => /^(.*?)(\d+)$/.exec(id));
  const run = parts.every((p, i) => p && (i === 0 || (p[1] === parts[0]![1] && Number(p[2]) === Number(parts[i - 1]![2]) + 1)));
  return run ? `${ids[0]}–${ids[ids.length - 1]}` : ids.join(", ");
}

/** Approval view: the same field change on several rows reads as one line (A101–A103). */
export function groupChanges(changes: RowChange[]): (RowChange & { pks: string[] })[] {
  const out: (RowChange & { pks: string[] })[] = [];
  for (const c of changes) {
    const same = out.find(
      (o) => c.op === "UPDATE" && o.op === "UPDATE" && o.table === c.table && o.induced === c.induced && changeLabel(o) === changeLabel(c) && changeValue(o, "before") === changeValue(c, "before") && changeValue(o, "after") === changeValue(c, "after"),
    );
    if (same) same.pks.push(c.pk);
    else out.push({ ...c, pks: [c.pk] });
  }
  return out;
}

export const STAGE_LABEL: Record<string, string> = {
  SCHEMA: "Cấu trúc",
  POLICY: "Kiểm tra quyền",
  PROVENANCE: "Chứng cứ",
  SIMULATION: "Mô phỏng",
  VERIFICATION: "Kiểm chứng",
  COMMIT: "Ghi sổ",
};

export const MAPPING_LABEL: Record<ImportMetadataResponse["mapping_status"], ["success" | "warning" | "danger", string]> = {
  pending: ["warning", "Chờ xác nhận"],
  confirmed: ["success", "Đã xác nhận"],
  rejected: ["danger", "Bị từ chối"],
};

export function formatTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleTimeString("vi-VN", { hour: "2-digit", minute: "2-digit" });
}

export function shortHash(hash: string | null | undefined): string {
  if (!hash) return "—";
  return hash.length > 12 ? `${hash.slice(0, 4)}…${hash.slice(-4)}` : hash;
}

export type StatusGroup = "processing" | "preparing" | "done" | "action" | "stopped" | "neutral";

export const STATUS_META: Record<RunStatus, { label: string; group: StatusGroup }> = {
  PREPARING: { label: "Đang chuẩn bị", group: "preparing" },
  AWAITING_APPROVAL: { label: "Chờ duyệt", group: "processing" },
  APPROVED: { label: "Đã duyệt", group: "processing" },
  COMMITTED: { label: "Đã ghi sổ", group: "done" },
  PARTIAL_COMPLETED: { label: "Hoàn tất một phần", group: "done" },
  NOTHING_TO_DO: { label: "Không cần thay đổi", group: "neutral" },
  NEEDS_REVIEW: { label: "Cần xem lại", group: "action" },
  DRIFTED: { label: "Dữ liệu đã đổi", group: "action" },
  SAFE_STOP: { label: "Dừng an toàn", group: "stopped" },
  REJECTED: { label: "Bị từ chối", group: "stopped" },
  ROLLED_BACK: { label: "Đã hoàn tác", group: "stopped" },
  FAILED: { label: "Lỗi", group: "stopped" },
};

export const GROUP_COLOR: Record<StatusGroup, string> = {
  processing: "var(--color-primary-6)",
  preparing: "var(--color-secondary-6)",
  done: "var(--color-success-6)",
  action: "var(--color-warning-6)",
  stopped: "var(--color-danger-6)",
  neutral: "var(--color-text-4)",
};

/** Map HTTP errors to user-facing Vietnamese messages (no guessing beyond status). */
export function describeError(err: unknown): { title: string; detail?: string; status?: number } {
  if (err instanceof DataGuardApiError) {
    const ref = `Mã yêu cầu ${err.requestId}`;
    switch (err.status) {
      case 401:
        return { title: "Phiên đăng nhập đã hết hạn", detail: "Đăng nhập lại để tiếp tục.", status: 401 };
      case 403:
        return { title: "Bạn không có quyền thực hiện thao tác này", detail: `${err.message}. ${ref}`, status: 403 };
      case 404:
        return { title: "Không tìm thấy hoặc ngoài phạm vi của bạn", detail: ref, status: 404 };
      case 409:
        return { title: "Dữ liệu đã thay đổi", detail: `${err.message}. Tải lại để xem bản mới nhất.`, status: 409 };
      case 410:
        return { title: "Mã mời đã hết hạn hoặc đã được dùng", detail: "Liên hệ quản trị viên để nhận mã mới.", status: 410 };
      case 422:
        return { title: "Dữ liệu gửi lên chưa hợp lệ", detail: dataErrorText(err.message), status: 422 };
      case 501:
        return {
          title: "Backend chưa mở endpoint này",
          detail: "Tính năng sẽ chạy khi API được triển khai (501 Not Implemented).",
          status: 501,
        };
      default:
        return { title: err.message || "Yêu cầu thất bại", detail: ref, status: err.status };
    }
  }
  return { title: "Không kết nối được tới backend", detail: "Kiểm tra API đang chạy và VITE_API_BASE_URL." };
}

export function newIdempotencyKey(prefix: string): string {
  const rand = crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  return `${prefix}-${rand}`;
}

export function isNotImplemented(err: unknown): boolean {
  return err instanceof DataGuardApiError && err.status === 501;
}
