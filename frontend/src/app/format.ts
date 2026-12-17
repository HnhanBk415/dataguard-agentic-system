import { DataGuardApiError } from "../api/client";
import type { RunStatus } from "../api/types";

const vnd = new Intl.NumberFormat("vi-VN");

export function formatVnd(value: number | null | undefined, withUnit = false): string {
  if (value === null || value === undefined) return "—";
  return withUnit ? `${vnd.format(value)} ₫` : vnd.format(value);
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("vi-VN", { dateStyle: "short", timeStyle: "short" });
}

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
      case 422:
        return { title: "Dữ liệu gửi lên chưa hợp lệ", detail: err.message, status: 422 };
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
