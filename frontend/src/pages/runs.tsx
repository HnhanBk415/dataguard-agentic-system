import { useEffect, useRef, useState, type FormEvent } from "react";
import spinner from "../assets/icons/spinner.svg";
import { AppShell } from "../layout/AppShell";
import {
  Alert,
  ApiGapTag,
  Button,
  Card,
  Checkbox,
  ErrorAlert,
  Field,
  Input,
  Loading,
  PageHeader,
  Select,
  Stat,
  StatusBadge,
  Switch,
  Table,
  Tabs,
  Tag,
  Textarea,
  type Column,
} from "../components/ui";
import { api } from "../app/api";
import { clearDraft, readDraft } from "../app/draft";
import { useApi } from "../app/useApi";
import { useSession } from "../app/session";
import { navigate } from "../app/router";
import { formatRelative, formatVnd, isNotImplemented, newIdempotencyKey, STATUS_META } from "../app/format";
import type { RunListItem } from "../api/planned";
import { ActivityPanel, ListApiGap, NextSteps, RunLookup } from "./shared";

const openRun = (r: RunListItem) => navigate(`/runs/${encodeURIComponent(r.run_id)}`);
const RUN_COLUMNS: Column<RunListItem>[] = [
  { header: "Run", width: 120, mono: true, render: (r) => r.run_id },
  { header: "Yêu cầu", render: (r) => <span title={r.title}>{r.title}</span> },
  { header: "Trạng thái", width: 190, render: (r) => <StatusBadge status={r.status} /> },
  { header: "Phân bổ", width: 120, align: "right", render: (r) => formatVnd(r.allocated_vnd) },
  { header: "Thời điểm", width: 130, render: (r) => formatRelative(r.created_at) },
];

/* Figma 4.1 — GET /dashboard/summary + GET /runs. */
export function DashboardPage() {
  const { can, user } = useSession();
  const summary = useApi(() => api.getDashboardSummary(), []);
  const runs = useApi(() => api.listRuns(), []);
  const s = summary.data;
  const gap = isNotImplemented(summary.error) || isNotImplemented(runs.error);
  const now = new Date();
  return (
    <AppShell crumbs={["DataGuard", "Tổng quan"]} active="dashboard" panel={<ActivityPanel />}>
      <PageHeader
        title="Tổng quan"
        subtitle={`Chi nhánh ${user?.branch_ids.join(", ") || "—"} · tháng ${now.getMonth() + 1}/${now.getFullYear()}`}
        badge={gap && <ApiGapTag />}
        actions={
          can("requester") ? (
            <Button variant="primary" onClick={() => navigate("/runs/new")}>
              Tạo run
            </Button>
          ) : undefined
        }
      />
      {summary.error !== null && !isNotImplemented(summary.error) && <ErrorAlert error={summary.error} onRetry={summary.reload} />}
      <div className="grid-3">
        <Stat title="Run chờ duyệt" value={s?.runs_awaiting_approval ?? "—"} hint={s && (s.awaiting_run_ids?.join(", ") || "trong phạm vi của bạn")} />
        <Stat
          title="Case mở"
          value={s?.open_cases ?? "—"}
          hint={s && (s.open_cases_vnd != null ? `${formatVnd(s.open_cases_vnd, true)} chưa giải quyết` : "trong phạm vi của bạn")}
          tint="turquoise"
        />
        <Stat title="Tệp chờ mapping" value={s?.imports_pending_mapping ?? "—"} hint={s && (s.pending_import_filenames?.join(", ") || "chờ admin xác nhận")} />
      </div>
      {runs.loading && <Loading />}
      {runs.data && (
        <Card plain title="Run gần đây">
          <Table rowKey={(r) => r.run_id} rows={runs.data.items.slice(0, 5)} columns={RUN_COLUMNS} onRowClick={openRun} empty={<p className="empty">Chưa có run nào.</p>} />
        </Card>
      )}
      {runs.error !== null && !isNotImplemented(runs.error) && <ErrorAlert error={runs.error} onRetry={runs.reload} />}
      {isNotImplemented(runs.error) && (
        <Card title="Mở một run">
          <p className="c-3">Backend chưa có danh sách run. Nhập mã run để xem chi tiết, duyệt hoặc xem báo cáo.</p>
          <RunLookup target={(id) => `/runs/${encodeURIComponent(id)}`} />
        </Card>
      )}
    </AppShell>
  );
}

function plusOneDay(date: string): string {
  const d = new Date(`${date}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + 1);
  return d.toISOString().slice(0, 10);
}

/* Figma 4.2 / 4.3 — request and data come from the intake chat; one synchronous POST /runs with Idempotency-Key. */
export function NewRunPage() {
  const { user } = useSession();
  const branches = user?.branch_ids ?? [];
  const [draft] = useState(() => readDraft(user?.username));
  const [query, setQuery] = useState(draft?.query ?? "");
  const [branch, setBranch] = useState(branches[0] ?? "");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [picked, setPicked] = useState<string[]>(draft?.importIds ?? []);
  const [typed, setTyped] = useState(draft?.importIds.join(", ") ?? "");
  const [partial, setPartial] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const keyRef = useRef<{ key: string; payload: string } | null>(null);

  const imports = useApi(() => api.listImports("confirmed"), []);
  const session = useApi(draft?.sessionId ? () => api.getIntakeSession(draft.sessionId!) : null, [draft?.sessionId]);
  const choices = imports.data?.items.filter((i) => !i.rulebook_version && i.mapping_status === "confirmed");

  useEffect(() => {
    const d = session.data?.draft;
    if (!d) return;
    // Prefill only what the user has not typed yet; the branch must stay inside their own scope.
    setStart((v) => v || (d.date_start ?? ""));
    setEnd((v) => v || (d.date_end ?? ""));
    const b = d.branch_ids?.find((x) => branches.includes(x));
    if (b) setBranch(b);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session.data]);

  const isChoice = (id: string) => Boolean(choices?.some((c) => c.import_id === id));
  const importIds = choices ? picked.filter(isChoice) : typed.split(/[\s,]+/).filter(Boolean);
  const waiting = choices ? picked.filter((id) => !isChoice(id)) : [];
  const valid = query.trim() && branch && start && end && end >= start;

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!valid || busy) return;
    const payload = {
      query: query.trim(),
      branch_ids: [branch],
      date_start: `${start}T00:00:00+07:00`,
      date_end_exclusive: `${plusOneDay(end)}T00:00:00+07:00`,
      import_ids: importIds,
      allow_partial_completion: partial,
      // A session id only exists when the backend has the intake API, so older backends never see this field.
      ...(draft?.sessionId ? { intake_session_id: draft.sessionId } : {}),
    };
    const body = JSON.stringify(payload);
    // Reuse the key only for the identical payload (retry after unknown outcome).
    if (!keyRef.current || keyRef.current.payload !== body) keyRef.current = { key: newIdempotencyKey("run"), payload: body };
    setBusy(true);
    setError(null);
    try {
      const res = await api.createRun(payload, keyRef.current.key);
      clearDraft();
      navigate(`/runs/${encodeURIComponent(res.run_id)}`);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <AppShell
      crumbs={[{ label: "Runs", to: "/runs" }, "Tạo run"]}
      active="new-run"
      panel={
        !busy && (
          <NextSteps
            title="Sau khi bấm Tạo run"
            items={[
              ["Agent lập kế hoạch", `Chỉ đọc dữ liệu trong phạm vi chi nhánh ${branch || "của bạn"}`],
              ["Kiểm tra rule (Z3)", "Vi phạm sẽ được agent sửa trong giới hạn"],
              ["Mô phỏng trên bản sao", "Tạo danh sách thay đổi trước/sau"],
              ["Chờ người duyệt", "Người duyệt phải khác bạn"],
            ]}
          />
        )
      }
    >
      <form className="stack gap-28" onSubmit={submit}>
        <PageHeader
          title="Tạo run mới"
          subtitle={busy ? query : "Kiểm tra yêu cầu và dữ liệu lấy từ chat, rồi tạo run. Nếu yêu cầu chưa rõ, run sẽ dừng ở trạng thái Cần xem lại."}
          actions={
            <Button type="submit" variant="primary" disabled={!valid || busy}>
              {busy ? "Đang tạo run…" : "Tạo run"}
            </Button>
          }
        />
        {error !== null && <ErrorAlert error={error} />}
        {busy ? (
          <Card>
            <div className="empty" role="status" aria-live="polite" style={{ padding: "56px 0", gap: 16 }}>
              <img className="spinner" src={spinner} alt="" />
              <span className="t-h2" style={{ color: "var(--color-text-1)" }}>
                Hệ thống đang chuẩn bị run
              </span>
              <p style={{ maxWidth: 520 }}>
                Lập kế hoạch, kiểm tra rule và mô phỏng diễn ra trong một yêu cầu. Màn này không hiển thị tiến độ giả; kết quả và trace sẽ hiện khi xong.
              </p>
              <p className="t-small">Nếu mất kết nối, gửi lại cùng yêu cầu ở màn này; hệ thống không tạo run trùng.</p>
            </div>
          </Card>
        ) : (
          <>
            <Card title="Yêu cầu" extra={draft && <Tag color="blue">Lấy từ chat nạp dữ liệu</Tag>}>
              <Field label="Yêu cầu cho agent" hint="Bạn sửa được trước khi tạo run. Agent chỉ đề xuất; mọi thay đổi phải qua kiểm tra rule, mô phỏng và người duyệt.">
                {(id) => (
                  <Textarea
                    id={id}
                    value={query}
                    placeholder="Ví dụ: Đối soát settlement tháng 11 của chi nhánh A với đơn hàng, phân bổ thanh toán còn treo."
                    onChange={(e) => setQuery(e.target.value)}
                  />
                )}
              </Field>
              <div className="grid-3" style={{ gap: 20 }}>
                <Field label="Chi nhánh" hint="Chỉ hiện chi nhánh trong quyền của bạn.">
                  {(id) => (
                    <Select id={id} value={branch} onChange={(e) => setBranch(e.target.value)}>
                      {branches.map((b) => (
                        <option key={b} value={b}>
                          {b}
                        </option>
                      ))}
                    </Select>
                  )}
                </Field>
                <Field label="Từ ngày">{(id) => <Input id={id} type="date" value={start} onChange={(e) => setStart(e.target.value)} />}</Field>
                <Field label="Đến hết ngày" error={end && start && end < start ? "Ngày kết thúc trước ngày bắt đầu." : undefined}>
                  {(id) => <Input id={id} type="date" value={end} onChange={(e) => setEnd(e.target.value)} />}
                </Field>
              </div>
            </Card>
            <Card title="Dữ liệu dùng cho run" extra={isNotImplemented(imports.error) && <ApiGapTag />}>
              {imports.loading && <Loading />}
              {choices?.length === 0 && <p className="c-3">Chưa có tệp nào được xác nhận mapping.</p>}
              {choices?.map((i) => (
                <Checkbox
                  key={i.import_id}
                  label={`${i.filename} · ${i.row_count.toLocaleString("vi-VN")} dòng · đã xác nhận`}
                  checked={picked.includes(i.import_id)}
                  onChange={(on) => setPicked((prev) => (on ? [...prev, i.import_id] : prev.filter((x) => x !== i.import_id)))}
                />
              ))}
              {waiting.length > 0 && (
                <Alert type="warning" title={`${waiting.join(", ")} chưa được xác nhận mapping`}>
                  Tệp này chưa dùng được cho run. Chờ admin xác nhận rồi mở lại màn này.
                </Alert>
              )}
              {imports.error !== null && (
                <Field label="Mã lần nạp đã xác nhận" hint="Cách nhau bằng dấu phẩy. Không tải được danh sách lần nạp để chọn.">
                  {(id) => <Input id={id} value={typed} placeholder="imp_4a20, imp_39fe" onChange={(e) => setTyped(e.target.value)} />}
                </Field>
              )}
              <Switch label="Cho phép hoàn tất một phần" checked={partial} onChange={setPartial} />
              <p className="t-small c-3">Bật khi chấp nhận ghi phần an toàn và để lại phần chưa đủ chứng cứ cho báo cáo.</p>
            </Card>
          </>
        )}
      </form>
    </AppShell>
  );
}

type Filter = "all" | "awaiting" | "done" | "stopped";
function inFilter(f: Filter, r: RunListItem): boolean {
  const group = STATUS_META[r.status].group;
  if (f === "awaiting") return r.status === "AWAITING_APPROVAL";
  if (f === "done") return group === "done";
  if (f === "stopped") return group === "stopped" || r.status === "DRIFTED";
  return true;
}

/* Figma 4.8 — GET /runs. A requester sees their own runs; approvers and admins see every run in scope. */
export function RunsListPage() {
  const { can, user } = useSession();
  const mine = can("requester") && !can("approver");
  const runs = useApi(() => api.listRuns({ mine }), [mine]);
  const [filter, setFilter] = useState<Filter>("all");
  const gap = isNotImplemented(runs.error);
  const title = mine ? "Runs của tôi" : "Runs";
  const scope = `chi nhánh ${user?.branch_ids.join(", ") || "—"}`;
  return (
    <AppShell crumbs={["Runs", title]} active="runs" panel={<ActivityPanel />}>
      <PageHeader
        title={title}
        subtitle={mine ? `Các run bạn đã tạo trong ${scope}.` : `Các run trong ${scope}.`}
        badge={gap && <ApiGapTag />}
        actions={
          can("requester") ? (
            <Button variant="primary" onClick={() => navigate("/runs/new")}>
              Tạo run
            </Button>
          ) : undefined
        }
      />
      {runs.loading && <Loading />}
      {gap && <ListApiGap what="run" endpoint={`GET /api/v1/runs${mine ? "?mine=true" : ""}`} lookup={<RunLookup target={(id) => `/runs/${encodeURIComponent(id)}`} />} />}
      {runs.error !== null && !gap && <ErrorAlert error={runs.error} onRetry={runs.reload} />}
      {runs.data && (
        <>
          <Tabs
            value={filter}
            onChange={setFilter}
            items={[
              { id: "all", label: "Tất cả" },
              { id: "awaiting", label: "Chờ duyệt" },
              { id: "done", label: "Đã ghi sổ" },
              { id: "stopped", label: "Dừng / lỗi" },
            ]}
          />
          <Card plain>
            <Table
              rowKey={(r) => r.run_id}
              rows={runs.data.items.filter((r) => inFilter(filter, r))}
              columns={RUN_COLUMNS}
              onRowClick={openRun}
              empty={<p className="empty">Không có run nào ở mục này.</p>}
            />
          </Card>
        </>
      )}
    </AppShell>
  );
}

/* Figma 5.1 — GET /approvals/inbox. The server already leaves out runs created by this approver. */
export function InboxPage() {
  const { user } = useSession();
  const inbox = useApi(() => api.getApprovalsInbox(), []);
  const d = inbox.data;
  const gap = isNotImplemented(inbox.error);
  return (
    <AppShell crumbs={["Làm việc", "Hộp duyệt"]} active="inbox" panel={<ActivityPanel />}>
      <PageHeader
        title="Hộp duyệt"
        subtitle={`Run của chi nhánh ${user?.branch_ids.join(", ") || "—"} đang chờ bạn. Bạn không thấy run do chính mình tạo.`}
        badge={gap && <ApiGapTag />}
      />
      {inbox.loading && <Loading />}
      {gap && <ListApiGap what="run chờ duyệt" endpoint="GET /api/v1/approvals/inbox" lookup={<RunLookup target={(id) => `/runs/${encodeURIComponent(id)}/approval`} />} />}
      {inbox.error !== null && !gap && <ErrorAlert error={inbox.error} onRetry={inbox.reload} />}
      {d && (
        <>
          <div className="grid-3">
            <Stat title="Chờ bạn duyệt" value={d.awaiting_count} hint={d.oldest_awaiting_at ? `cũ nhất từ ${formatRelative(d.oldest_awaiting_at).toLowerCase()}` : "không có run chờ"} />
            <Stat title="Đã duyệt, chờ ghi sổ" value={d.approved_pending_commit_count} hint={d.approved_run_ids?.join(", ") || "—"} tint="turquoise" />
            <Stat title="Đã ghi sổ tuần này" value={d.committed_this_week_count} hint={formatVnd(d.committed_this_week_vnd, true)} />
          </div>
          <Card plain>
            <Table
              rowKey={(r) => r.run_id}
              rows={d.items}
              onRowClick={(r) => navigate(`/runs/${encodeURIComponent(r.run_id)}/approval`)}
              empty={<p className="empty">Không có run nào chờ bạn.</p>}
              columns={[
                { header: "Run", width: 120, mono: true, render: (r) => r.run_id },
                { header: "Yêu cầu", render: (r) => <span title={r.title}>{r.title}</span> },
                { header: "Người gửi", width: 130, render: (r) => r.created_by },
                { header: "Thay đổi", width: 90, align: "right", render: (r) => r.change_count ?? "—" },
                { header: "Phân bổ", width: 120, align: "right", render: (r) => formatVnd(r.allocated_vnd) },
                { header: "Trạng thái", width: 170, render: (r) => <StatusBadge status={r.status} /> },
              ]}
            />
          </Card>
        </>
      )}
    </AppShell>
  );
}
