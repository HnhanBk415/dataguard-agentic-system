import { useState, type FormEvent } from "react";
import { AppShell } from "../layout/AppShell";
import {
  Activity,
  Alert,
  Button,
  Card,
  Descriptions,
  ErrorAlert,
  Field,
  Input,
  Loading,
  PageHeader,
  PanelSection,
  Select,
  Stat,
  StatusBadge,
  Table,
  Tag,
  Textarea,
} from "../components/ui";
import { api } from "../app/api";
import { useApi } from "../app/useApi";
import { formatTime, formatVnd, shortHash } from "../app/format";
import type { RuleValidationRequest, RuleValidationResponse } from "../api/types";
import { RunLookup, actorOf } from "./shared";

export function ReportLookupPage({ audit }: { audit: boolean }) {
  return (
    <AppShell crumbs={["Báo cáo", audit ? "Nhật ký kiểm toán" : "Báo cáo"]} active={audit ? "audit" : "reports"}>
      <PageHeader
        title={audit ? "Nhật ký kiểm toán" : "Báo cáo"}
        subtitle={audit ? "Toàn bộ sự kiện của một run, có kiểm tra chuỗi băm." : "Báo cáo đối soát theo từng run."}
      />
      <Card>
        <RunLookup
          target={(id) => `/runs/${encodeURIComponent(id)}/${audit ? "audit" : "report"}`}
          label={audit ? "Xem nhật ký" : "Xem báo cáo"}
        />
      </Card>
    </AppShell>
  );
}

function download(name: string, content: string, type: string) {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}

/* Figma 6.1 / 6.2 — GET /runs/{id}/report. Totals come from the backend; never recomputed here. */
export function ReportPage({ runId }: { runId: string }) {
  const rep = useApi(() => api.getReport(runId, "json"), [runId]);
  const r = rep.data;

  async function exportMarkdown() {
    const md = await api.getReport(runId, "markdown");
    // Markdown is downloaded as plain text, never rendered as HTML.
    download(`report-${runId}.md`, md.markdown ?? "", "text/markdown");
  }

  return (
    <AppShell crumbs={["Báo cáo", runId]} active="reports">
      {rep.loading && <Loading />}
      {rep.error !== null && <ErrorAlert error={rep.error} onRetry={rep.reload} />}
      {r && (
        <>
          <PageHeader
            title={`Báo cáo đối soát ${r.run_id}`}
            badge={r.basis === "COMMITTED" ? <Tag color="success">Theo sổ đã ghi</Tag> : <Tag color="warning">Chỉ mô phỏng</Tag>}
            actions={
              <>
                <Button icon="download" onClick={exportMarkdown}>
                  Tải Markdown
                </Button>
                <Button icon="download" onClick={() => download(`report-${runId}.json`, JSON.stringify(r, null, 2), "application/json")}>
                  Tải JSON
                </Button>
              </>
            }
          />
          <div className="row gap-8">
            <span className="c-3">Trạng thái run:</span>
            <StatusBadge status={r.status} />
          </div>
          {r.basis === "SIMULATED_ONLY" && (
            <Alert type="warning" title="Số liệu dưới đây là mô phỏng">
              Sổ không thay đổi. Không dùng báo cáo này làm chứng từ ghi sổ.
            </Alert>
          )}
          <div className="grid-3">
            <Stat title="Tổng đơn trong kỳ" value={formatVnd(r.total_orders_vnd, true)} />
            <Stat title="Đã phân bổ" value={formatVnd(r.total_allocated_vnd, true)} tint="turquoise" />
            <Stat title="Chưa giải quyết" value={formatVnd(r.total_unresolved_vnd, true)} hint={`${r.unresolved_cases.length} khoản`} />
          </div>
          <Card title="Khoản chưa giải quyết">
            <Table
              rowKey={(c) => c.case_id}
              rows={r.unresolved_cases}
              empty={<p className="c-3">Không còn khoản nào chưa giải quyết.</p>}
              columns={[
                { header: "Case", width: 120, mono: true, render: (c) => c.case_id },
                { header: "Lý do", render: (c) => c.discrepancy_type },
                { header: "Đơn", width: 120, mono: true, render: (c) => c.order_id ?? "—" },
                { header: "Số tiền", width: 140, align: "right", render: (c) => formatVnd(c.amount_vnd) },
              ]}
            />
          </Card>
          <Card title="Căn cứ">
            <Descriptions items={[["Chứng cứ dùng", r.evidence_ids.join(", ") || "—", true]]} />
          </Card>
        </>
      )}
    </AppShell>
  );
}

/* Figma 6.3 — GET /runs/{id}/audit. */
export function AuditPage({ runId }: { runId: string }) {
  const audit = useApi(() => api.getAudit(runId), [runId]);
  const a = audit.data;
  return (
    <AppShell
      crumbs={["Báo cáo", `Nhật ký · ${runId}`]}
      active="audit"
      panel={
        a?.receipt && (
          <PanelSection title="Biên nhận">
            <Activity actor="system" initials="HT" text={`${a.receipt.receipt_id} · dữ liệu ${a.receipt.data_version_before} → ${a.receipt.data_version_after}`} time={formatTime(a.receipt.committed_at)} />
            <Activity actor="system" initials="HT" text={`Đầu chuỗi ${shortHash(a.receipt.audit_head_hash)}`} time="audit head" />
          </PanelSection>
        )
      }
    >
      {audit.loading && <Loading />}
      {audit.error !== null && <ErrorAlert error={audit.error} onRetry={audit.reload} />}
      {a && (
        <>
          <PageHeader
            title="Nhật ký kiểm toán"
            subtitle={`${a.run_id} · ${a.events.length} sự kiện`}
            badge={a.chain_valid ? <Tag color="success">Chuỗi băm hợp lệ</Tag> : <Tag color="danger">Chuỗi băm bị đứt</Tag>}
            actions={
              <Button icon="download" onClick={() => download(`audit-${runId}.json`, JSON.stringify(a, null, 2), "application/json")}>
                Tải JSON
              </Button>
            }
          />
          {!a.chain_valid && <Alert type="error" title="Chuỗi băm không khớp">Nhật ký có thể đã bị thay đổi. Báo cho quản trị viên.</Alert>}
          <Card plain>
            <Table
              rowKey={(e) => e.event_id}
              rows={a.events}
              empty={<p className="empty">Chưa có sự kiện.</p>}
              columns={[
                { header: "#", width: 50, align: "right", render: (e) => e.seq },
                { header: "Giờ", width: 80, render: (e) => formatTime(e.timestamp) },
                { header: "Giai đoạn", width: 120, mono: true, render: (e) => e.stage },
                { header: "Sự kiện", render: (e) => e.event_type },
                { header: "Ai", width: 140, render: (e) => `${actorOf(e.actor_id).initials === "AI" ? "agent" : e.actor_id}` },
                { header: "Băm", width: 110, mono: true, render: (e) => shortHash(e.event_hash) },
              ]}
            />
          </Card>
        </>
      )}
    </AppShell>
  );
}

/* Figma 6.4 — POST /rules/validate (admin). Validation never activates a rule. */
export function RuleValidatePage() {
  const [ruleId, setRuleId] = useState("");
  const [severity, setSeverity] = useState<RuleValidationRequest["severity"]>("HARD");
  const [timing, setTiming] = useState<RuleValidationRequest["timing"]>("AT_END");
  const [description, setDescription] = useState("");
  const [ast, setAst] = useState("");
  const [astError, setAstError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [result, setResult] = useState<RuleValidationResponse | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    let parsed: Record<string, unknown>;
    try {
      parsed = JSON.parse(ast) as Record<string, unknown>;
      if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) throw new Error("not object");
      setAstError(null);
    } catch {
      setAstError("Biểu thức phải là một object JSON hợp lệ.");
      return;
    }
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      setResult(await api.validateRule({ rule_id: ruleId.trim(), severity, timing, description: description.trim(), expression_ast: parsed }));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <AppShell crumbs={["Kiểm soát", "Kiểm tra rule"]} active="rules">
      <form className="stack gap-28" onSubmit={submit}>
        <PageHeader
          title="Kiểm tra rule"
          subtitle="Kiểm tra cú pháp và tính nhất quán của rule đề xuất. Màn này không kích hoạt rule."
          actions={
            <Button type="submit" variant="primary" disabled={busy || !ruleId.trim() || !description.trim() || !ast.trim()}>
              {busy ? "Đang kiểm tra…" : "Kiểm tra"}
            </Button>
          }
        />
        <Card title="Rule đề xuất">
          <div className="grid-3" style={{ gap: 20 }}>
            <Field label="Mã rule">{(id) => <Input id={id} value={ruleId} placeholder="R-ALLOC-04" onChange={(e) => setRuleId(e.target.value)} />}</Field>
            <Field label="Mức độ">
              {(id) => (
                <Select id={id} value={severity} onChange={(e) => setSeverity(e.target.value as RuleValidationRequest["severity"])}>
                  <option value="HARD">HARD</option>
                  <option value="SOFT">SOFT</option>
                </Select>
              )}
            </Field>
            <Field label="Thời điểm kiểm tra">
              {(id) => (
                <Select id={id} value={timing} onChange={(e) => setTiming(e.target.value as RuleValidationRequest["timing"])}>
                  <option value="AT_END">AT_END</option>
                  <option value="ALWAYS">ALWAYS</option>
                </Select>
              )}
            </Field>
          </div>
          <Field label="Mô tả">{(id) => <Input id={id} value={description} onChange={(e) => setDescription(e.target.value)} />}</Field>
          <Field label="Biểu thức (AST, JSON)" error={astError}>
            {(id) => <Textarea id={id} className="t-mono" value={ast} aria-invalid={Boolean(astError)} onChange={(e) => setAst(e.target.value)} />}
          </Field>
        </Card>
        {error !== null && <ErrorAlert error={error} />}
        {result &&
          (result.valid ? (
            <Alert type="success" title="Rule hợp lệ">
              {result.activated ? "Rule đã được kích hoạt." : "Rule chưa được kích hoạt; kích hoạt cần phiên bản registry mới do admin phê duyệt."}
            </Alert>
          ) : (
            <Alert type="error" title="Rule chưa hợp lệ">
              <ul style={{ margin: 0, paddingLeft: 18 }}>
                {(result.errors ?? []).map((err) => (
                  <li key={err}>{err}</li>
                ))}
              </ul>
            </Alert>
          ))}
      </form>
    </AppShell>
  );
}

