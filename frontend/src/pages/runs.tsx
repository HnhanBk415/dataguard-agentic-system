import { useRef, useState, type FormEvent } from "react";
import { AppShell } from "../layout/AppShell";
import {
  Alert,
  ApiGapTag,
  Button,
  Card,
  Descriptions,
  ErrorAlert,
  Field,
  Input,
  Loading,
  Modal,
  PageHeader,
  Select,
  Stat,
  StatusBadge,
  Steps,
  Switch,
  Table,
  Tabs,
  Tag,
  Textarea,
  Toast,
  type StepStatus,
} from "../components/ui";
import { api } from "../app/api";
import { useApi } from "../app/useApi";
import { useSession } from "../app/session";
import { navigate } from "../app/router";
import { formatDateTime, formatVnd, newIdempotencyKey, shortHash, STATUS_META } from "../app/format";
import type { RowChange, RunDetailResponse, RunStatus } from "../api/types";
import { ListApiGap, RunLookup, TracePanel } from "./shared";

/* Figma 4.1 — dashboard. Aggregates need a list API; only quick actions are live. */
export function DashboardPage() {
  const { can, user } = useSession();
  return (
    <AppShell crumbs={["DataGuard", "Tổng quan"]} active="dashboard">
      <PageHeader
        title="Tổng quan"
        subtitle={`Xin chào ${user?.username ?? ""}. Phạm vi: chi nhánh ${user?.branch_ids.join(", ") || "—"}.`}
        badge={<ApiGapTag />}
        actions={
          can("requester") ? (
            <Button variant="primary" onClick={() => navigate("/runs/new")}>
              Tạo run
            </Button>
          ) : undefined
        }
      />
      <div className="grid-3">
        <Stat title={can("approver") ? "Chờ bạn duyệt" : "Run chờ duyệt"} value="—" hint="Cần API danh sách run" />
        <Stat title="Case mở" value="—" hint="Cần API tổng hợp case" tint="turquoise" />
        <Stat title="Tệp chờ mapping" value="—" hint="Cần GET /imports" />
      </div>
      <Card title="Mở một run">
        <p className="c-3">Backend mới có API lấy run theo mã. Nhập mã run để xem chi tiết, duyệt hoặc xem báo cáo.</p>
        <RunLookup target={(id) => `/runs/${encodeURIComponent(id)}`} />
      </Card>
    </AppShell>
  );
}

function plusOneDay(date: string): string {
  const d = new Date(`${date}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + 1);
  return d.toISOString().slice(0, 10);
}

/* Figma 4.2 / 4.3 — single request (no chat). POST /runs with Idempotency-Key; loading while the sync call runs. */
export function NewRunPage() {
  const { user } = useSession();
  const branches = user?.branch_ids ?? [];
  const [query, setQuery] = useState("");
  const [branch, setBranch] = useState(branches[0] ?? "");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [imports, setImports] = useState("");
  const [partial, setPartial] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const keyRef = useRef<{ key: string; payload: string } | null>(null);

  const valid = query.trim() && branch && start && end && end >= start;

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!valid || busy) return;
    const payload = {
      query: query.trim(),
      branch_ids: [branch],
      date_start: `${start}T00:00:00+07:00`,
      date_end_exclusive: `${plusOneDay(end)}T00:00:00+07:00`,
      import_ids: imports.split(/[\s,]+/).filter(Boolean),
      allow_partial_completion: partial,
    };
    const body = JSON.stringify(payload);
    // Reuse the key only for the identical payload (retry after unknown outcome).
    if (!keyRef.current || keyRef.current.payload !== body) keyRef.current = { key: newIdempotencyKey("run"), payload: body };
    setBusy(true);
    setError(null);
    try {
      const res = await api.createRun(payload, keyRef.current.key);
      navigate(`/runs/${encodeURIComponent(res.run_id)}`);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <AppShell
      crumbs={["Runs", "Tạo run"]}
      active="new-run"
      panel={
        <section className="stack gap-12">
          <h2 className="t-h3">Sau khi bấm Tạo run</h2>
          {[
            ["Agent lập kế hoạch", "Chỉ đọc dữ liệu trong phạm vi chi nhánh của bạn"],
            ["Kiểm tra rule (Z3)", "Vi phạm sẽ được agent sửa trong giới hạn"],
            ["Mô phỏng trên bản sao", "Tạo danh sách thay đổi trước/sau"],
            ["Chờ người duyệt", "Người duyệt phải khác bạn"],
          ].map(([a, b]) => (
            <div key={a} className="stack gap-2">
              <span>{a}</span>
              <span className="t-small c-3">{b}</span>
            </div>
          ))}
        </section>
      }
    >
      <form className="stack gap-28" onSubmit={submit}>
        <PageHeader
          title="Tạo run mới"
          subtitle="Mô tả việc cần đối soát trong một lần gửi. Hệ thống không trò chuyện qua lại; nếu yêu cầu chưa rõ, run sẽ dừng ở trạng thái Cần xem lại."
          actions={
            <Button type="submit" variant="primary" disabled={!valid || busy}>
              {busy ? "Đang tạo run…" : "Tạo run"}
            </Button>
          }
        />
        {error !== null && <ErrorAlert error={error} />}
        {busy ? (
          <Card>
            <div className="empty" role="status" aria-live="polite">
              <span className="t-h2" style={{ color: "var(--color-text-1)" }}>
                Hệ thống đang chuẩn bị run
              </span>
              <p style={{ maxWidth: 520 }}>
                Lập kế hoạch, kiểm tra rule và mô phỏng diễn ra trong một yêu cầu. Kết quả và trace hiện khi xong. Nếu mất kết nối, gửi lại sẽ dùng cùng mã chống trùng.
              </p>
            </div>
          </Card>
        ) : (
          <>
            <Card title="Yêu cầu">
              <Field label="Bạn muốn hệ thống làm gì?" hint="Agent chỉ đề xuất. Mọi thay đổi phải qua kiểm tra rule, mô phỏng và người duyệt.">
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
            <Card title="Dữ liệu dùng cho run" extra={<ApiGapTag />}>
              <Field label="Mã lần nạp đã xác nhận" hint="Cách nhau bằng dấu phẩy. Cần GET /imports để chọn từ danh sách.">
                {(id) => <Input id={id} value={imports} placeholder="imp_4a20, imp_39fe" onChange={(e) => setImports(e.target.value)} />}
              </Field>
              <Switch label="Cho phép hoàn tất một phần" checked={partial} onChange={setPartial} />
              <p className="t-small c-3">Bật khi chấp nhận ghi phần an toàn và để lại phần chưa đủ chứng cứ cho báo cáo.</p>
            </Card>
          </>
        )}
      </form>
    </AppShell>
  );
}

/* Figma 4.8 / 5.1 — lists need GET /runs. */
export function RunsListPage({ inbox }: { inbox: boolean }) {
  return (
    <AppShell crumbs={["Làm việc", inbox ? "Hộp duyệt" : "Runs"]} active={inbox ? "inbox" : "runs"}>
      <PageHeader
        title={inbox ? "Hộp duyệt" : "Runs của tôi"}
        subtitle={inbox ? "Run đang chờ bạn duyệt. Bạn không duyệt được run do chính mình tạo." : "Các run bạn đã tạo."}
        badge={<ApiGapTag />}
        actions={
          inbox ? undefined : (
            <Button variant="primary" onClick={() => navigate("/runs/new")}>
              Tạo run
            </Button>
          )
        }
      />
      <ListApiGap
        what={inbox ? "run chờ duyệt" : "run"}
        endpoint={inbox ? "GET /api/v1/runs?status=AWAITING_APPROVAL" : "GET /api/v1/runs?created_by=me"}
        lookup={<RunLookup target={(id) => `/runs/${encodeURIComponent(id)}`} />}
      />
    </AppShell>
  );
}

/* ---------- Run detail (Figma 4.4 – 4.7, 5.2 – 5.7) ---------- */

type StepsDef = { status: StepStatus; title: string; description?: string }[];

function stepsFor(status: RunStatus): StepsDef {
  const base = (s: [StepStatus, StepStatus, StepStatus, StepStatus], titles = ["Chuẩn bị", "Chờ duyệt", "Đã duyệt", "Đã ghi sổ"]) =>
    s.map((st, i) => ({ status: st, title: titles[i] }));
  switch (status) {
    case "PREPARING":
      return base(["process", "wait", "wait", "wait"]);
    case "AWAITING_APPROVAL":
      return base(["finish", "process", "wait", "wait"]);
    case "APPROVED":
      return base(["finish", "finish", "process", "wait"]);
    case "COMMITTED":
    case "PARTIAL_COMPLETED":
      return base(["finish", "finish", "finish", "finish"]);
    case "REJECTED":
      return base(["finish", "error", "wait", "wait"], ["Chuẩn bị", "Bị từ chối", "Đã duyệt", "Đã ghi sổ"]);
    case "DRIFTED":
      return base(["finish", "finish", "error", "wait"], ["Chuẩn bị", "Chờ duyệt", "Dữ liệu đã đổi", "Đã ghi sổ"]);
    case "ROLLED_BACK":
      return base(["finish", "finish", "finish", "error"], ["Chuẩn bị", "Chờ duyệt", "Đã duyệt", "Đã hoàn tác"]);
    default:
      return base(["error", "wait", "wait", "wait"], [STATUS_META[status].label, "Chờ duyệt", "Đã duyệt", "Đã ghi sổ"]);
  }
}

function StatusAlert({ run, isApprover }: { run: RunDetailResponse; isApprover: boolean }) {
  switch (run.status) {
    case "PREPARING":
      return <Alert title="Run đang được chuẩn bị">Chưa thể duyệt hay ghi sổ.</Alert>;
    case "AWAITING_APPROVAL":
      return isApprover ? (
        <Alert title="Kiểm tra trước khi duyệt">
          Duyệt gắn với đúng gói {shortHash(run.package_hash)}. Server từ chối nếu bạn chính là người gửi.
        </Alert>
      ) : (
        <Alert title="Đang chờ người duyệt">Bạn không thể tự duyệt run của mình. Người duyệt khác sẽ duyệt đúng gói {shortHash(run.package_hash)}.</Alert>
      );
    case "APPROVED":
      return <Alert title="Ghi sổ sẽ kiểm tra lại trước khi ghi">Hệ thống kiểm tra quyền hiện tại, phiên bản dữ liệu và chứng cứ. Nếu có thay đổi, run chuyển sang Dữ liệu đã đổi và không ghi gì.</Alert>;
    case "COMMITTED":
      return <Alert type="success" title="Đã ghi sổ">Thay đổi đã ghi khớp với gói đã duyệt.</Alert>;
    case "PARTIAL_COMPLETED":
      return <Alert type="warning" title="Hoàn tất một phần">Phần chưa đủ điều kiện được để lại trong báo cáo.</Alert>;
    case "DRIFTED":
      return <Alert type="warning" title="Dữ liệu đã thay đổi sau khi duyệt">Duyệt cũ hết hiệu lực; không có gì được ghi. Chạy lại để tạo run mới và duyệt lại.</Alert>;
    case "SAFE_STOP":
      return <Alert type="warning" title="Dừng an toàn">Không tìm được kế hoạch hợp lệ trong giới hạn cho phép. Không có gói để duyệt và không có gì được ghi.</Alert>;
    case "NEEDS_REVIEW":
      return <Alert type="warning" title="Yêu cầu cần xem lại">Hệ thống không tự mở rộng phạm vi. Sửa yêu cầu và tạo run mới.</Alert>;
    case "NOTHING_TO_DO":
      return <Alert title="Không cần thay đổi">Dữ liệu đã khớp, không có gì để ghi.</Alert>;
    case "REJECTED":
      return <Alert type="error" title="Run bị từ chối">Người duyệt đã từ chối gói này.</Alert>;
    case "ROLLED_BACK":
      return <Alert type="error" title="Đã hoàn tác">Kết quả ghi không khớp diff đã duyệt nên giao dịch được hoàn tác.</Alert>;
    case "FAILED":
      return <Alert type="error" title="Run lỗi">Xem trace để biết lý do.</Alert>;
  }
}

function fieldSummary(change: RowChange, side: "before" | "after"): string {
  const rec = change[side];
  if (!rec) return "—";
  const fields = change.changed_fields.length ? change.changed_fields : Object.keys(rec);
  return fields
    .map((f) => {
      const v = rec[f];
      return typeof v === "number" && /amount|vnd/i.test(f) ? formatVnd(v) : String(v ?? "—");
    })
    .join(", ");
}

const OP_LABEL: Record<RowChange["op"], string> = { INSERT: "Thêm", UPDATE: "Cập nhật", DELETE: "Xoá" };

function DiffTable({ run }: { run: RunDetailResponse }) {
  const repaired = new Set(run.repairs.flatMap((r) => r.edits.map((e) => e.target_action_id)));
  return (
    <Card plain>
      <Table
        rowKey={(r) => `${r.table}:${r.pk}:${r.op}`}
        rows={run.diff}
        empty={<p className="empty">Chưa có thay đổi nào để hiển thị.</p>}
        columns={[
          { header: "Bảng", width: 170, mono: true, render: (r) => r.table },
          { header: "Khoá", width: 110, mono: true, render: (r) => r.pk },
          {
            header: "Thay đổi",
            render: (r) => (
              <span title={r.changed_fields.join(", ")}>
                {OP_LABEL[r.op]} <span className="t-mono c-3">{r.changed_fields.join(", ") || "toàn bộ"}</span>
              </span>
            ),
          },
          { header: "Trước", width: 130, align: "right", render: (r) => fieldSummary(r, "before") },
          { header: "Sau", width: 130, align: "right", render: (r) => fieldSummary(r, "after") },
          {
            header: "Ghi chú",
            width: 120,
            render: (r) =>
              r.action_id && repaired.has(r.action_id) ? (
                <Tag color="turquoise">Agent đã sửa</Tag>
              ) : r.induced ? (
                <Tag>Gián tiếp</Tag>
              ) : (
                <span className="c-4">—</span>
              ),
          },
        ]}
      />
      <p className="t-small c-3" style={{ padding: "0 12px" }}>
        {run.receipt ? "Đây là thay đổi đã ghi." : "Đây là kết quả mô phỏng trên bản sao. Chưa có gì được ghi vào sổ."}
      </p>
    </Card>
  );
}

function CheckTab({ run }: { run: RunDetailResponse }) {
  return (
    <>
      <Card title="Vi phạm tìm thấy">
        <Table
          rowKey={(v) => `${v.code}:${v.rule_id}:${v.action_id ?? ""}`}
          rows={run.violations}
          empty={<p className="c-3">Không có vi phạm.</p>}
          columns={[
            { header: "Mã", width: 230, mono: true, render: (v) => v.code },
            { header: "Rule", width: 130, mono: true, render: (v) => v.rule_id },
            { header: "Chi tiết", render: (v) => v.sanitized_detail },
            { header: "Giai đoạn", width: 120, render: (v) => v.stage },
            {
              header: "Kết quả",
              width: 140,
              render: (v) =>
                v.baseline_delta === "RESOLVED" ? <Tag color="success">Đã sửa</Tag> : <Tag color={v.severity === "HARD" ? "danger" : "warning"}>{v.severity}</Tag>,
            },
          ]}
        />
      </Card>
      {run.repairs.map((rep, i) => (
        <Card key={i} title="Agent đã sửa kế hoạch" extra={<Tag color="turquoise">EPCR · {rep.attempts} lần</Tag>}>
          <Table
            rowKey={(e) => `${e.op}:${e.target_action_id}`}
            rows={rep.edits}
            empty={<p className="c-3">{rep.reason}</p>}
            columns={[
              { header: "Thao tác", width: 110, mono: true, render: (e) => e.op },
              { header: "Hành động", width: 110, mono: true, render: (e) => e.target_action_id },
              { header: "Lý do", render: (e) => e.reason },
            ]}
          />
          <Descriptions
            items={[
              ["Solver", `${rep.status} · ${rep.elapsed_ms} ms`, true],
              ["Bản sửa", `${rep.original_revision} → ${rep.repaired_revision ?? "—"}`],
              ["Vi phạm còn lại", String(rep.remaining_violations.length)],
            ]}
          />
        </Card>
      ))}
    </>
  );
}

function CasesTab({ run }: { run: RunDetailResponse }) {
  return (
    <Card plain>
      <Table
        rowKey={(c) => c.case_id}
        rows={run.cases}
        onRowClick={() => navigate(`/runs/${encodeURIComponent(run.run_id)}/cases`)}
        empty={<p className="empty">Run này không có case.</p>}
        columns={[
          { header: "Case", width: 120, mono: true, render: (c) => c.case_id },
          { header: "Loại", render: (c) => c.discrepancy_type },
          { header: "Số tiền", width: 140, align: "right", render: (c) => formatVnd(c.amount_vnd) },
          { header: "Trạng thái", width: 160, render: (c) => <Tag color="warning">{c.status}</Tag> },
        ]}
      />
    </Card>
  );
}

function TechTab({ run }: { run: RunDetailResponse }) {
  return (
    <Card title="Chi tiết kỹ thuật">
      <Descriptions
        items={[
          ["Mã run", run.run_id, true],
          ["Run gốc", run.parent_run_id ?? "—", true],
          ["Gói thay đổi", run.package_hash ?? "—", true],
          ["Bản sửa", String(run.revision)],
          ["Nguồn kế hoạch", run.plan?.source ?? "—", true],
          ["Số hành động", String(run.plan?.actions.length ?? 0)],
          ["Mục tiêu chưa đạt", run.unresolved_goals.join(", ") || "—", true],
          ["Biên nhận", run.receipt ? `${run.receipt.receipt_id} · dữ liệu ${run.receipt.data_version_before} → ${run.receipt.data_version_after}` : "—", true],
        ]}
      />
    </Card>
  );
}

export function RunDetailPage({ runId }: { runId: string }) {
  const { can } = useSession();
  const isApprover = can("approver");
  const run = useApi(() => api.getRun(runId), [runId]);
  const [tab, setTab] = useState<"changes" | "check" | "cases" | "tech">("changes");
  const [modal, setModal] = useState<"reject" | "commit" | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [toast, setToast] = useState<string | null>(null);
  const commitKey = useRef<string | null>(null);

  const r = run.data;

  async function decide(approved: boolean) {
    if (!r?.package_hash || busy) return;
    setBusy(true);
    setError(null);
    try {
      await api.decideRun(r.run_id, { package_hash: r.package_hash, approved, reason: approved ? undefined : reason.trim() });
      setModal(null);
      setToast(approved ? "Đã duyệt gói thay đổi" : "Đã từ chối run");
      run.reload();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  async function commit() {
    if (!r?.package_hash || busy) return;
    commitKey.current ??= newIdempotencyKey(`commit-${r.run_id}`);
    setBusy(true);
    setError(null);
    try {
      const res = await api.commitRun(r.run_id, { package_hash: r.package_hash }, commitKey.current);
      setModal(null);
      setToast(res.drift_detected ? "Dữ liệu đã đổi, không ghi gì" : res.rolled_back ? "Đã hoàn tác" : `Đã ghi sổ ${r.run_id}`);
      run.reload();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  async function retry() {
    if (!r || busy) return;
    setBusy(true);
    try {
      const res = await api.retryRun(r.run_id);
      navigate(`/runs/${encodeURIComponent(res.run_id)}`);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  const canDecide = isApprover && r?.status === "AWAITING_APPROVAL" && Boolean(r.package_hash);
  const canCommit = isApprover && r?.status === "APPROVED" && Boolean(r.package_hash);
  const actions = r && (
    <>
      <Button onClick={() => navigate(`/runs/${encodeURIComponent(r.run_id)}/cases`)}>Xem case ({r.cases.length})</Button>
      {(r.status === "COMMITTED" || r.status === "PARTIAL_COMPLETED" || r.status === "SAFE_STOP") && (
        <Button onClick={() => navigate(`/runs/${encodeURIComponent(r.run_id)}/report`)}>Xem báo cáo</Button>
      )}
      {canDecide && (
        <>
          <Button variant="outline" onClick={() => setModal("reject")} disabled={busy}>
            Từ chối
          </Button>
          <Button variant="primary" onClick={() => decide(true)} disabled={busy}>
            Duyệt gói này
          </Button>
        </>
      )}
      {canCommit && (
        <Button variant="primary" onClick={() => setModal("commit")} disabled={busy}>
          Ghi sổ
        </Button>
      )}
      {r.status === "DRIFTED" && (
        <Button variant="primary" onClick={retry} disabled={busy}>
          Chạy lại trên dữ liệu mới
        </Button>
      )}
      {(r.status === "SAFE_STOP" || r.status === "NEEDS_REVIEW") && can("requester") && (
        <Button variant="primary" onClick={() => navigate("/runs/new")}>
          Tạo run mới
        </Button>
      )}
    </>
  );

  return (
    <AppShell
      crumbs={[isApprover && !can("requester") ? "Hộp duyệt" : "Runs", runId]}
      active={isApprover && !can("requester") ? "inbox" : "runs"}
      panel={r && <TracePanel events={r.trace} />}
    >
      {toast && <Toast onDone={() => setToast(null)}>{toast}</Toast>}
      {run.loading && <Loading />}
      {run.error !== null && <ErrorAlert error={run.error} onRetry={run.reload} />}
      {r && (
        <>
          <PageHeader title={`Run ${r.run_id}`} subtitle={`Bản sửa ${r.revision} · gói ${shortHash(r.package_hash)}`} badge={<StatusBadge status={r.status} />} actions={actions} />
          <Steps items={stepsFor(r.status)} />
          <StatusAlert run={r} isApprover={isApprover} />
          {error !== null && <ErrorAlert error={error} />}
          <Tabs
            value={tab}
            onChange={setTab}
            items={[
              { id: "changes", label: `Thay đổi (${r.diff.length})` },
              { id: "check", label: "Kiểm tra & sửa" },
              { id: "cases", label: `Case (${r.cases.length})` },
              { id: "tech", label: "Chi tiết kỹ thuật" },
            ]}
          />
          {tab === "changes" && (r.status === "SAFE_STOP" || r.status === "FAILED" ? <Alert type="warning" title="Run không có diff để duyệt." /> : <DiffTable run={r} />)}
          {tab === "check" && <CheckTab run={r} />}
          {tab === "cases" && <CasesTab run={r} />}
          {tab === "tech" && <TechTab run={r} />}
          {r.receipt && (
            <Card title="Biên nhận">
              <Descriptions
                items={[
                  ["Mã biên nhận", r.receipt.receipt_id, true],
                  ["Ghi bởi", `${r.receipt.committed_by} · ${formatDateTime(r.receipt.committed_at)}`],
                  ["Phiên bản dữ liệu", `${r.receipt.data_version_before} → ${r.receipt.data_version_after}`, true],
                  ["Đầu chuỗi nhật ký", shortHash(r.receipt.audit_head_hash), true],
                  ["Mã chống ghi trùng", r.receipt.idempotency_key, true],
                ]}
              />
            </Card>
          )}
        </>
      )}

      {modal === "reject" && r && (
        <Modal
          title={`Từ chối ${r.run_id}`}
          subtitle="Run sẽ chuyển sang Bị từ chối. Người gửi thấy lý do của bạn."
          onClose={() => setModal(null)}
          footer={
            <>
              <Button variant="text" onClick={() => setModal(null)}>
                Huỷ
              </Button>
              <Button variant="danger" onClick={() => decide(false)} disabled={busy || !reason.trim()}>
                Từ chối
              </Button>
            </>
          }
        >
          <Field label="Lý do từ chối" hint="Bắt buộc. Ghi vào nhật ký kiểm toán.">
            {(id) => <Textarea id={id} value={reason} onChange={(e) => setReason(e.target.value)} />}
          </Field>
        </Modal>
      )}
      {modal === "commit" && r && (
        <Modal
          title={`Ghi sổ ${r.run_id}`}
          subtitle={`${r.diff.length} thay đổi sẽ được ghi trong một giao dịch.`}
          onClose={() => setModal(null)}
          footer={
            <>
              <Button variant="text" onClick={() => setModal(null)}>
                Huỷ
              </Button>
              <Button variant="primary" onClick={commit} disabled={busy}>
                {busy ? "Đang ghi…" : "Ghi sổ"}
              </Button>
            </>
          }
        >
          <Descriptions items={[["Gói thay đổi", shortHash(r.package_hash), true], ["Bản sửa", String(r.revision)]]} />
          <Alert type="warning" title="Không hoàn tác bằng nút này">
            Sau khi ghi, muốn đảo ngược phải tạo run mới và duyệt lại.
          </Alert>
        </Modal>
      )}
    </AppShell>
  );
}
