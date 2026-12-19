import { useRef, useState, type ReactNode } from "react";
import { AppShell } from "../layout/AppShell";
import {
  Alert,
  Button,
  Card,
  CheckList,
  Descriptions,
  ErrorAlert,
  Field,
  Loading,
  Modal,
  PageHeader,
  Stat,
  StatusBadge,
  Steps,
  Table,
  Tabs,
  Tag,
  Textarea,
  Toast,
  type StepStatus,
} from "../components/ui";
import { Icon } from "../components/Icon";
import { Pipeline } from "../components/plan";
import { api } from "../app/api";
import { useApi } from "../app/useApi";
import { useSession } from "../app/session";
import { navigate } from "../app/router";
import { changeLabel, changeValue, formatDateTime, formatPeriod, formatTime, formatVnd, newIdempotencyKey, shortHash, STAGE_LABEL, STATUS_META } from "../app/format";
import type { DriftChange, RunDetail } from "../api/planned";
import type { Violation } from "../api/types";
import { TracePanel } from "./shared";
import { actsAsApprover, ChangesToWrite, pipelineOf, runPath, runTitle, useRunCrumbs } from "./run-shared";

/* ---------- Four-step bar ---------- */

function stepsFor(r: RunDetail, approver: boolean): { status: StepStatus; title: string; description?: string }[] {
  const at = (who: string | null | undefined, when: string | null | undefined) => [who, when && formatTime(when)].filter(Boolean).join(" · ") || undefined;
  const prepared = at(r.created_by, r.created_at);
  const decided = at(r.approval?.approver_id, r.approval?.decided_at);
  const bar = (
    states: [StepStatus, StepStatus, StepStatus, StepStatus],
    notes: (string | undefined)[] = [],
    titles = ["Chuẩn bị", "Chờ duyệt", "Đã duyệt", "Đã ghi sổ"],
  ) => states.map((status, i) => ({ status, title: titles[i], description: notes[i] }));
  switch (r.status) {
    case "PREPARING":
      return bar(["process", "wait", "wait", "wait"], [prepared]);
    case "AWAITING_APPROVAL":
      return bar(["finish", "process", "wait", "wait"], [prepared, approver ? "bạn" : "người duyệt khác bạn"]);
    case "APPROVED":
      return bar(["finish", "finish", "process", "wait"], [prepared, decided, "chờ ghi sổ"]);
    case "COMMITTED":
    case "PARTIAL_COMPLETED":
      return bar(["finish", "finish", "finish", "finish"], [prepared, decided, decided, at(r.receipt?.committed_by, r.receipt?.committed_at)]);
    case "REJECTED":
      return bar(["finish", "error", "wait", "wait"], [prepared, decided], ["Chuẩn bị", "Bị từ chối", "Đã duyệt", "Đã ghi sổ"]);
    case "DRIFTED":
      return bar(["finish", "finish", "error", "wait"], [prepared, decided, "không ghi gì"], ["Chuẩn bị", "Chờ duyệt", "Dữ liệu đã đổi", "Đã ghi sổ"]);
    case "ROLLED_BACK":
      return bar(["finish", "finish", "finish", "error"], [prepared, decided, decided, "không ghi gì"], ["Chuẩn bị", "Chờ duyệt", "Đã duyệt", "Đã hoàn tác"]);
    case "SAFE_STOP":
      return bar(["finish", "error", "wait", "wait"], [prepared, "không có gói để duyệt"], ["Chuẩn bị", "Dừng an toàn", "Đã duyệt", "Đã ghi sổ"]);
    default:
      return bar(["error", "wait", "wait", "wait"], [prepared], [STATUS_META[r.status].label, "Chờ duyệt", "Đã duyệt", "Đã ghi sổ"]);
  }
}

function subtitleOf(r: RunDetail, approver: boolean): string {
  const time = (iso: string | null | undefined) => (iso ? ` lúc ${formatTime(iso)}` : "");
  if (r.receipt) return `${r.run_id} · ghi sổ bởi ${r.receipt.committed_by}${time(r.receipt.committed_at)}`;
  if (r.approval && (r.status === "APPROVED" || r.status === "DRIFTED")) return `${r.run_id} · duyệt bởi ${r.approval.approver_id} lúc ${formatDateTime(r.approval.decided_at)}`;
  const by = r.created_by ? ` · ${approver ? "gửi" : "tạo"} bởi ${r.created_by}${time(r.created_at)}` : "";
  return `${r.run_id}${by}${r.revision > 1 ? ` · bản sửa ${r.revision}` : ""}`;
}

/* ---------- Tabs of the sender view (4.4, 4.5) ---------- */

function ChangesTab({ run }: { run: RunDetail }) {
  const repaired = new Set(run.repairs.flatMap((r) => r.edits.map((e) => e.target_action_id)));
  return (
    <Card plain>
      <Table
        rowKey={(c) => `${c.table}:${c.pk}:${c.op}:${c.changed_fields.join()}`}
        rows={run.diff}
        empty={<p className="empty">Chưa có thay đổi nào để hiển thị.</p>}
        columns={[
          { header: "Bảng", width: 170, mono: true, render: (c) => c.table },
          { header: "Khoá", width: 120, mono: true, render: (c) => <span title={c.pk}>{c.pk}</span> },
          { header: "Thay đổi", render: (c) => <span title={c.changed_fields.join(", ")}>{changeLabel(c)}</span> },
          { header: "Trước", width: 140, align: "right", render: (c) => changeValue(c, "before") },
          { header: "Sau", width: 130, align: "right", render: (c) => changeValue(c, "after") },
          {
            header: "Ghi chú",
            width: 130,
            render: (c) =>
              c.action_id && repaired.has(c.action_id) ? <Tag color="turquoise">Agent đã sửa</Tag> : c.induced ? <Tag>Gián tiếp</Tag> : <span className="c-4">—</span>,
          },
        ]}
      />
      {run.allocated_vnd != null && run.diff.length > 0 && (
        <div className="table-total">
          <span className="grow">Tổng phân bổ</span>
          <span className="t-h2">{formatVnd(run.allocated_vnd, true)}</span>
        </div>
      )}
      <p className="t-small c-3">{run.receipt ? "Đây là thay đổi đã ghi." : "Đây là kết quả mô phỏng trên bản sao. Chưa có gì được ghi vào sổ."}</p>
    </Card>
  );
}

function CheckTab({ run }: { run: RunDetail }) {
  return (
    <>
      <Card title="Vi phạm tìm thấy">
        <Table
          rowKey={(v) => `${v.code}:${v.rule_id}:${v.action_id ?? ""}`}
          rows={run.violations}
          empty={<p className="c-3">Không có vi phạm.</p>}
          columns={[
            { header: "Mã", width: 230, mono: true, render: (v) => <span title={v.code}>{v.code}</span> },
            { header: "Rule", width: 130, mono: true, render: (v) => v.rule_id },
            { header: "Mức độ", render: (v) => <span title={v.sanitized_detail}>{v.sanitized_detail}</span> },
            { header: "Giai đoạn", width: 120, render: (v) => STAGE_LABEL[v.stage] ?? v.stage },
            {
              header: "Kết quả",
              width: 120,
              render: (v) => (v.baseline_delta === "RESOLVED" ? <Tag color="success">Đã sửa</Tag> : <Tag color={v.severity === "HARD" ? "danger" : "warning"}>Còn lại</Tag>),
            },
          ]}
        />
      </Card>
      {run.repairs.map((rep, i) => {
        const left = rep.remaining_violations.filter((v) => v.severity === "HARD").length;
        return (
          <div key={i} className="stack gap-28">
            <Card title="Agent đã sửa kế hoạch" extra={<Tag color="turquoise">EPCR · {rep.attempts} lần</Tag>}>
              <Table
                rowKey={(e) => `${e.op}:${e.target_action_id}`}
                rows={rep.edits}
                empty={<p className="c-3">{rep.reason}</p>}
                columns={[
                  { header: "Thao tác", width: 110, mono: true, render: (e) => e.op },
                  { header: "Hành động", width: 110, mono: true, render: (e) => (e.step ? `Bước ${e.step}` : e.target_action_id) },
                  { header: "Lý do", render: (e) => <span title={e.reason}>{e.reason}</span> },
                ]}
              />
            </Card>
            <div className="grid-2 grid-cards">
              <Card title="Solver">
                <Descriptions
                  items={[
                    ["Z3", `${rep.status} · ${rep.elapsed_ms} ms`],
                    ["Số lần sửa", run.max_repair_attempts ? `${rep.attempts} / tối đa ${run.max_repair_attempts}` : String(rep.attempts)],
                    ["Kết luận", rep.reason],
                  ]}
                />
              </Card>
              <Card title="Mô phỏng lại">
                <Descriptions
                  items={[
                    ["Bản sửa", `${rep.original_revision} → ${rep.repaired_revision ?? "—"}`],
                    ["Vi phạm hard còn lại", String(left)],
                    ["Kết quả", rep.repaired_revision && left === 0 ? "Đạt" : "Chưa đạt"],
                  ]}
                />
              </Card>
            </div>
          </div>
        );
      })}
    </>
  );
}

function EvidenceTab({ run }: { run: RunDetail }) {
  const rows = new Map<string, Set<string>>();
  for (const a of run.plan?.actions ?? []) for (const id of a.evidence_ids) rows.set(id, (rows.get(id) ?? new Set()).add(a.tool));
  for (const c of run.cases) for (const id of c.evidence_ids) rows.set(id, (rows.get(id) ?? new Set()).add(c.case_id));
  return (
    <Card plain>
      <Table
        rowKey={([id]) => id}
        rows={[...rows]}
        onRowClick={([id]) => navigate(runPath(run.run_id, `/evidence/${encodeURIComponent(id)}`))}
        empty={<p className="empty">Run này chưa có chứng cứ liên kết.</p>}
        columns={[
          { header: "Chứng cứ", width: 160, mono: true, render: ([id]) => id },
          { header: "Dùng cho", mono: true, render: ([, uses]) => [...uses].join(", ") },
        ]}
      />
    </Card>
  );
}

function TechTab({ run }: { run: RunDetail }) {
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
        ]}
      />
    </Card>
  );
}

function DetailTabs({ run }: { run: RunDetail }) {
  const [tab, setTab] = useState<"changes" | "check" | "evidence" | "tech">("changes");
  return (
    <>
      <Tabs
        value={tab}
        onChange={setTab}
        items={[
          { id: "changes", label: `Thay đổi (${run.diff.length})` },
          { id: "check", label: "Kiểm tra & sửa" },
          { id: "evidence", label: "Chứng cứ" },
          { id: "tech", label: "Chi tiết kỹ thuật" },
        ]}
      />
      {tab === "changes" && <ChangesTab run={run} />}
      {tab === "check" && <CheckTab run={run} />}
      {tab === "evidence" && <EvidenceTab run={run} />}
      {tab === "tech" && <TechTab run={run} />}
    </>
  );
}

/* ---------- Package review (5.2, 7.7) ---------- */

const openHard = (vs: Violation[]) => vs.filter((v) => v.severity === "HARD" && v.baseline_delta !== "RESOLVED");

/** Facts read from the run the server returned; nothing here can be ticked by hand. */
function preApprovalChecks(r: RunDetail, approver: boolean, username?: string): { label: string; ok: boolean }[] {
  const actions = r.plan?.actions ?? [];
  const deferred = actions.filter((a) => a.tool === "create_review_case").map((a) => String(a.args.order_id ?? a.args.payment_id ?? a.action_id));
  const allocations = actions.filter((a) => a.tool === "allocate_payment");
  const checks = [{ label: "Không còn vi phạm hard sau mô phỏng", ok: openHard(r.violations).length === 0 }];
  if (deferred.length) checks.push({ label: `${deferred.join(", ")} chuyển người kiểm tra, không ghi`, ok: true });
  if (allocations.length) checks.push({ label: "Mỗi phân bổ có chứng cứ theo bản ghi gốc", ok: allocations.every((a) => a.evidence_ids.length > 0) });
  if (r.created_by) checks.push(approver ? { label: "Bạn khác người gửi", ok: r.created_by !== username } : { label: "Người duyệt khác người gửi", ok: true });
  return checks;
}

function PackageReview({ run: r, approver }: { run: RunDetail; approver: boolean }) {
  const { user } = useSession();
  return (
    <>
      <div className="grid-2 grid-cards">
        <Card title={approver ? "Bạn đang duyệt" : "Gói gửi duyệt"}>
          <Descriptions
            items={[
              ["Gói thay đổi", shortHash(r.package_hash), true],
              ["Bản sửa", String(r.revision)],
              approver ? ["Người gửi", r.created_by ?? "—"] : ["Người duyệt", "người duyệt khác bạn"],
              ["Phạm vi", r.branch_ids ? `Chi nhánh ${r.branch_ids.join(", ")} · ${formatPeriod(r.date_start, r.date_end)}` : "—"],
              ["Phiên bản dữ liệu", r.data_version ?? "—", true],
              ["Policy / rule", r.policy_version ?? "—", true],
            ]}
          />
        </Card>
        <Card title="Kiểm tra trước khi duyệt">
          <ul className="checks checks--spaced">
            {preApprovalChecks(r, approver, user?.username).map((c) => (
              <li key={c.label}>
                <span className={`check-mark ${c.ok ? "" : "check-mark--off"}`}>
                  <Icon name={c.ok ? "check" : "x"} size={12} />
                </span>
                {c.label}
              </li>
            ))}
          </ul>
        </Card>
      </div>
      <Card title={`Thay đổi sẽ ghi (${r.diff.length})`}>
        <ChangesToWrite run={r} />
      </Card>
      <p className="t-small c-3">Duyệt gắn với đúng gói {shortHash(r.package_hash)}. Nếu dữ liệu hoặc quyền thay đổi trước khi ghi sổ, duyệt sẽ mất hiệu lực.</p>
    </>
  );
}

const WaitingAlert = ({ run }: { run: RunDetail }) => (
  <Alert title="Đang chờ người duyệt">Bạn không thể tự duyệt run của mình. Một người duyệt khác sẽ duyệt đúng gói {shortHash(run.package_hash)}.</Alert>
);

/* ---------- Other states ---------- */

function ApprovedBody({ run: r }: { run: RunDetail }) {
  return (
    <>
      <Alert title="Ghi sổ sẽ kiểm tra lại trước khi ghi">
        Hệ thống kiểm tra quyền hiện tại, phiên bản dữ liệu và chứng cứ. Nếu có thay đổi, run chuyển sang Dữ liệu đã đổi và không ghi gì.
      </Alert>
      <Card title="Gói đã duyệt">
        <Descriptions
          items={[
            ["Gói thay đổi", shortHash(r.package_hash), true],
            ["Bản sửa", String(r.revision)],
            ["Người duyệt", r.approval?.approver_id ?? "—"],
            ["Duyệt lúc", formatDateTime(r.approval?.decided_at)],
            ["Hết hạn duyệt", formatDateTime(r.approval?.expires_at)],
          ]}
        />
      </Card>
    </>
  );
}

function CommittedBody({ run: r }: { run: RunDetail }) {
  const receipt = r.receipt;
  return (
    <>
      {r.status === "PARTIAL_COMPLETED" && (
        <Alert type="warning" title="Hoàn tất một phần">
          {r.remaining_order_count ? `Còn ${r.remaining_order_count} đơn chưa xử lý vì mỗi run chỉ ghi được một số lượng giới hạn. Người tạo run bấm Làm tiếp để xử lý phần sau.` : "Phần chưa đủ điều kiện được để lại trong báo cáo."}
        </Alert>
      )}
      <div className="grid-3">
        <Stat title="Đã ghi" value={`${(receipt?.committed_diff ?? r.diff).length} thay đổi`} hint="khớp đúng diff đã duyệt" />
        <Stat title="Tổng phân bổ" value={formatVnd(r.allocated_vnd, true)} tint="turquoise" />
        <Stat title="Chưa giải quyết" value={formatVnd(r.unresolved_vnd, true)} hint={`${r.cases.length} khoản trong báo cáo`} />
      </div>
      <div className={r.commit_steps?.length ? "grid-2 grid-cards" : ""}>
        {receipt && (
          <Card title="Biên nhận">
            <Descriptions
              items={[
                ["Mã biên nhận", receipt.receipt_id, true],
                ["Gói thay đổi", shortHash(receipt.package_hash), true],
                ["Phiên bản dữ liệu", `${receipt.data_version_before} → ${receipt.data_version_after}`, true],
                ["Đầu chuỗi nhật ký", shortHash(receipt.audit_head_hash), true],
                ["Mã chống ghi trùng", receipt.idempotency_key, true],
              ]}
            />
          </Card>
        )}
        {r.commit_steps && r.commit_steps.length > 0 && (
          <Card title="Các bước ghi sổ">
            <CheckList items={r.commit_steps.map((label) => ({ label }))} />
          </Card>
        )}
      </div>
    </>
  );
}

function DriftBody({ run: r, changes }: { run: RunDetail; changes: DriftChange[] }) {
  const value = (v: DriftChange["current"], field: string) => (v === null ? "—" : typeof v === "number" && field !== "data_version" ? formatVnd(v) : String(v));
  return (
    <>
      <Alert type="warning" title="Dữ liệu đã thay đổi sau khi duyệt">
        Duyệt cũ hết hiệu lực; hệ thống không ghi gì.
      </Alert>
      {changes.length > 0 && (
        <Card title="Khác biệt phát hiện">
          <Table
            rowKey={(c) => `${c.table}:${c.pk}:${c.field}`}
            rows={changes}
            columns={[
              { header: "Bảng", width: 150, mono: true, render: (c) => c.table || "—" },
              { header: "Khoá", width: 100, mono: true, render: (c) => c.pk || "—" },
              { header: "Trường", mono: true, render: (c) => c.field },
              { header: "Lúc duyệt", width: 150, align: "right", render: (c) => value(c.at_approval, c.field) },
              { header: "Hiện tại", width: 150, align: "right", render: (c) => value(c.current, c.field) },
            ]}
          />
        </Card>
      )}
      <p className="t-small c-3">Chạy lại sẽ tạo run mới liên kết với {r.run_id}, mô phỏng lại và cần duyệt lại.</p>
    </>
  );
}

function SafeStopBody({ run: r }: { run: RunDetail }) {
  return (
    <>
      <Alert type="warning" title="Không tìm được kế hoạch hợp lệ trong giới hạn cho phép">
        Hệ thống dừng an toàn: không có gói thay đổi để duyệt và không có gì được ghi.
      </Alert>
      <Card title="Vi phạm còn lại">
        <Table
          rowKey={(v) => `${v.code}:${v.rule_id}`}
          rows={r.violations.filter((v) => v.baseline_delta !== "RESOLVED")}
          empty={<p className="c-3">Backend không trả vi phạm cụ thể; xem trace bên phải.</p>}
          columns={[
            { header: "Mã", width: 260, mono: true, render: (v) => <span title={v.code}>{v.code}</span> },
            { header: "Rule", width: 140, mono: true, render: (v) => v.rule_id || "—" },
            { header: "Chi tiết", render: (v) => <span title={v.sanitized_detail}>{v.sanitized_detail}</span> },
          ]}
        />
      </Card>
      <p className="c-2">Gợi ý: {r.suggestion ?? "chia nhỏ khoảng ngày hoặc giới hạn số đơn trong yêu cầu rồi tạo run mới."}</p>
    </>
  );
}

function NeedsReviewBody({ run: r }: { run: RunDetail }) {
  // The planner finished but could not settle everything: the request was clear, the findings need a person.
  if (!r.clarifications?.length && (r.cases.length > 0 || r.violations.length > 0)) {
    return (
      <>
        <Alert type="warning" title="Cần người xem lại">
          {r.violations.length > 0 ? "Không có kế hoạch hợp lệ để duyệt. " : ""}
          {r.cases.length > 0 ? `Còn ${r.cases.length} case chưa được xử lý. ` : ""}
          Hệ thống không ghi gì.
        </Alert>
        <DetailTabs run={r} />
      </>
    );
  }
  return (
    <>
      <Alert type="warning" title="Yêu cầu chưa đủ rõ để lập kế hoạch">
        Hệ thống không tự mở rộng phạm vi; hãy sửa yêu cầu và tạo lại.
      </Alert>
      {r.clarifications && r.clarifications.length > 0 && (
        <Card title="Cần làm rõ">
          <Descriptions items={r.clarifications.map((c) => [c.field, c.message] as [ReactNode, ReactNode])} />
        </Card>
      )}
      {r.original_query && (
        <Card title="Yêu cầu gốc">
          <p className="c-2">"{r.original_query}"</p>
        </Card>
      )}
    </>
  );
}

const OTHER_ALERT: Partial<Record<RunDetail["status"], ReactNode>> = {
  PREPARING: <Alert title="Run đang được chuẩn bị">Chưa thể duyệt hay ghi sổ.</Alert>,
  NOTHING_TO_DO: <Alert title="Không cần thay đổi">Không có thay đổi nào cần ghi trong phạm vi này.</Alert>,
  REJECTED: (
    <Alert type="error" title="Run bị từ chối">
      Người duyệt đã từ chối gói này. Lý do nằm trong nhật ký kiểm toán.
    </Alert>
  ),
  ROLLED_BACK: (
    <Alert type="error" title="Đã hoàn tác">
      Kết quả ghi không khớp diff đã duyệt nên giao dịch được hoàn tác. Sổ không đổi.
    </Alert>
  ),
  FAILED: (
    <Alert type="error" title="Run lỗi">
      Xem trace để biết lý do.
    </Alert>
  ),
};

/* ---------- Commit dialog (5.5) ---------- */

function CommitModal({ run: r, busy, onClose, onCommit }: { run: RunDetail; busy: boolean; onClose: () => void; onCommit: (serverKey?: string) => void }) {
  const preview = useApi(() => api.getCommitPreview(r.run_id), [r.run_id]);
  const p = preview.data;
  const stale = p !== null && p.package_hash !== r.package_hash;
  return (
    <Modal
      title={`Ghi sổ ${r.run_id}`}
      subtitle={p ? `${p.change_count} thay đổi, tổng phân bổ ${formatVnd(p.allocated_vnd, true)}.` : `${r.diff.length} thay đổi sẽ được ghi trong một giao dịch.`}
      onClose={onClose}
      footer={
        <>
          <Button variant="text" onClick={onClose}>
            Huỷ
          </Button>
          <Button variant="primary" onClick={() => onCommit(p?.idempotency_key)} disabled={busy || preview.loading || stale}>
            {busy ? "Đang ghi…" : "Ghi sổ"}
          </Button>
        </>
      }
    >
      <Descriptions
        items={[
          ["Gói thay đổi", shortHash(r.package_hash), true],
          p ? ["Phiên bản dữ liệu", `${p.data_version_before} → ${p.data_version_after}`, true] : ["Bản sửa", String(r.revision)],
          ...(p ? ([["Mã chống ghi trùng", p.idempotency_key, true]] as [ReactNode, ReactNode, boolean][]) : []),
        ]}
      />
      {stale && (
        <Alert type="error" title="Gói đã thay đổi">
          Tải lại trang trước khi ghi sổ.
        </Alert>
      )}
      <Alert type="warning" title="Không hoàn tác bằng nút này">
        Sau khi ghi, muốn đảo ngược phải tạo run mới và duyệt lại.
      </Alert>
    </Modal>
  );
}

/* ---------- Page ---------- */

/**
 * /runs/:id (4.4–4.7) and /runs/:id/approval (5.2–5.7, 7.7).
 * The body follows the server status; `approvalStage` only changes how a pending package is framed for its sender.
 */
export function RunDetailPage({ runId, approvalStage = false }: { runId: string; approvalStage?: boolean }) {
  const { can, user } = useSession();
  const nav = useRunCrumbs(runId);
  const run = useApi(() => api.getRun(runId), [runId]);
  const [modal, setModal] = useState<"reject" | "commit" | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [toast, setToast] = useState<string | null>(null);
  const [drift, setDrift] = useState<DriftChange[]>([]);
  const commitKey = useRef<string | null>(null);

  const r = run.data;
  const approver = r !== null && actsAsApprover(user, r);

  async function act(work: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await work();
    } catch (err) {
      setError(err);
    } finally {
      setModal(null);
      setBusy(false);
    }
  }

  const decide = (approved: boolean) =>
    act(async () => {
      if (!r?.package_hash) return;
      await api.decideRun(r.run_id, { package_hash: r.package_hash, approved, reason: approved ? undefined : reason.trim() });
      setToast(approved ? `Đã duyệt gói ${shortHash(r.package_hash)}` : `Đã từ chối ${r.run_id}`);
      run.reload();
    });

  const commit = (serverKey?: string) =>
    act(async () => {
      if (!r?.package_hash) return;
      // One key per package for the life of this page, so a retry after a lost response cannot write twice.
      commitKey.current ??= serverKey ?? newIdempotencyKey(`commit-${r.run_id}`);
      const res = await api.commitRun(r.run_id, { package_hash: r.package_hash }, commitKey.current);
      setDrift(res.drift_changes ?? []);
      setToast(res.drift_detected ? "Dữ liệu đã đổi, không ghi gì" : res.rolled_back ? "Đã hoàn tác" : `Đã ghi sổ ${r.run_id}`);
      run.reload();
    });

  const retry = () =>
    act(async () => {
      if (!r) return;
      const res = await api.retryRun(r.run_id);
      navigate(runPath(res.run_id));
    });

  function actions(r: RunDetail): ReactNode {
    const process = pipelineOf(r)[0].to;
    const processButton = process && <Button onClick={() => navigate(process)}>Xem quá trình agent</Button>;
    const casesButton = <Button onClick={() => navigate(runPath(r.run_id, "/cases"))}>Xem case ({r.cases.length})</Button>;
    const newRun = (label: string) =>
      can("requester") && (
        <Button variant="primary" onClick={() => navigate("/runs/new")}>
          {label}
        </Button>
      );
    const continues = r.status === "PARTIAL_COMPLETED" && Boolean(r.remaining_order_count) && can("requester") && r.created_by === user?.user_id;
    switch (r.status) {
      case "AWAITING_APPROVAL":
        if (!approver) return approvalStage ? casesButton : [processButton, casesButton].map((b, i) => <span key={i}>{b}</span>);
        return (
          <>
            {processButton}
            <Button variant="outline" onClick={() => setModal("reject")} disabled={busy || !r.package_hash}>
              Từ chối
            </Button>
            <Button variant="primary" onClick={() => decide(true)} disabled={busy || !r.package_hash}>
              Duyệt gói này
            </Button>
          </>
        );
      case "APPROVED":
        return can("approver") ? (
          <Button variant="primary" onClick={() => setModal("commit")} disabled={busy || !r.package_hash}>
            Ghi sổ
          </Button>
        ) : (
          casesButton
        );
      case "COMMITTED":
      case "PARTIAL_COMPLETED":
        return (
          <>
            <Button onClick={() => navigate(runPath(r.run_id, "/audit"))}>Nhật ký kiểm toán</Button>
            <Button variant={continues ? "outline" : "primary"} onClick={() => navigate(runPath(r.run_id, "/report"))}>
              Xem báo cáo
            </Button>
            {continues && (
              <Button variant="primary" onClick={retry} disabled={busy}>
                {busy ? "Đang tạo run…" : `Làm tiếp ${r.remaining_order_count} đơn`}
              </Button>
            )}
          </>
        );
      case "DRIFTED":
        return (
          <Button variant="primary" onClick={retry} disabled={busy}>
            Chạy lại trên dữ liệu mới
          </Button>
        );
      case "SAFE_STOP":
        return (
          <>
            <Button onClick={() => navigate(runPath(r.run_id, "/report"))}>Xem báo cáo mô phỏng</Button>
            {newRun("Tạo run mới")}
          </>
        );
      case "NEEDS_REVIEW":
        return r.clarifications?.length || !r.cases.length ? newRun("Sửa yêu cầu") : casesButton;
      default:
        return casesButton;
    }
  }

  function body(r: RunDetail): ReactNode {
    switch (r.status) {
      case "AWAITING_APPROVAL":
        if (approver) return <PackageReview run={r} approver />;
        return approvalStage ? (
          <>
            <WaitingAlert run={r} />
            <PackageReview run={r} approver={false} />
          </>
        ) : (
          <>
            <WaitingAlert run={r} />
            <DetailTabs run={r} />
          </>
        );
      case "APPROVED":
        return <ApprovedBody run={r} />;
      case "COMMITTED":
      case "PARTIAL_COMPLETED":
        return <CommittedBody run={r} />;
      case "DRIFTED":
        return <DriftBody run={r} changes={r.drift_changes ?? drift} />;
      case "SAFE_STOP":
        return <SafeStopBody run={r} />;
      case "NEEDS_REVIEW":
        return <NeedsReviewBody run={r} />;
      default:
        return (
          <>
            {OTHER_ALERT[r.status]}
            <DetailTabs run={r} />
          </>
        );
    }
  }

  const asPipeline = approvalStage && r?.status === "AWAITING_APPROVAL" && !approver;
  return (
    <AppShell {...nav} panel={r && <TracePanel events={r.trace} />}>
      {toast && <Toast onDone={() => setToast(null)}>{toast}</Toast>}
      {run.loading && !r && <Loading />}
      {run.error !== null && <ErrorAlert error={run.error} onRetry={run.reload} />}
      {r && (
        <>
          <PageHeader
            title={runTitle(r)}
            subtitle={asPipeline ? `${r.run_id} · gói kế hoạch v${r.revision} chờ người khác duyệt, sổ thật vẫn khoá` : subtitleOf(r, approver)}
            badge={<StatusBadge status={r.status} />}
            actions={actions(r)}
          />
          {asPipeline ? <Pipeline stages={pipelineOf(r)} current="approval" /> : r.status !== "NEEDS_REVIEW" && <Steps items={stepsFor(r, approver)} />}
          {error !== null && <ErrorAlert error={error} />}
          {(r.status === "AWAITING_APPROVAL" || r.status === "APPROVED") && Boolean(r.remaining_order_count) && (
            <Alert title={`Run này là một phần, còn ${r.remaining_order_count} đơn cho run sau`}>Quy định chỉ cho ghi một số thay đổi nhất định mỗi lần, nên phần còn lại được làm tiếp sau khi ghi sổ phần này.</Alert>
          )}
          {body(r)}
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
      {modal === "commit" && r && <CommitModal run={r} busy={busy} onClose={() => setModal(null)} onCommit={commit} />}
    </AppShell>
  );
}
