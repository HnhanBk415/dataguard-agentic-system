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
  Table,
  Tag,
  Textarea,
} from "../components/ui";
import { api } from "../app/api";
import { useApi } from "../app/useApi";
import { discrepancyLabel, formatDateTime, formatPeriod, formatTime, formatVnd, shortHash, STATUS_META } from "../app/format";
import type { RuleValidationRequest, RuleValidationResponse } from "../api/types";
import type { TraceEventView } from "../api/planned";
import { ActivityPanel, RunLookup, actorOf } from "./shared";
import { caseOrders } from "./cases";
import { runPath } from "./run-shared";

export function ReportLookupPage({ audit }: { audit: boolean }) {
  return (
    <AppShell crumbs={["Báo cáo", audit ? "Nhật ký kiểm toán" : "Báo cáo"]} active={audit ? "audit" : "reports"} panel={<ActivityPanel />}>
      <PageHeader
        title={audit ? "Nhật ký kiểm toán" : "Báo cáo"}
        subtitle={audit ? "Toàn bộ sự kiện của một run, có kiểm tra chuỗi băm." : "Báo cáo đối soát theo từng run."}
      />
      <Card>
        <RunLookup target={(id) => runPath(id, audit ? "/audit" : "/report")} label={audit ? "Xem nhật ký" : "Xem báo cáo"} />
      </Card>
    </AppShell>
  );
}

/** Saves text as a file; report and audit content is never rendered as HTML. */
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
  const [error, setError] = useState<unknown>(null);
  const r = rep.data;
  const simulated = r?.basis === "SIMULATED_ONLY";

  async function save(work: () => Promise<void>) {
    setError(null);
    try {
      await work();
    } catch (err) {
      setError(err);
    }
  }
  const saveMarkdown = () =>
    save(async () => {
      const md = await api.getReport(runId, "markdown");
      download(`report-${runId}.md`, md.markdown ?? "", "text/markdown");
    });
  const saveFile = (name: string) => save(async () => download(name, JSON.stringify(await api.getReportFile(runId, name), null, 2), "application/json"));

  const totals = r
    ? (r.totals ?? [
        { label: "Số tiền cần đối soát", amount_vnd: r.total_orders_vnd },
        { label: "Đã phân bổ", amount_vnd: r.total_allocated_vnd },
        { label: "Chưa giải quyết", amount_vnd: r.total_unresolved_vnd, hint: `${r.unresolved_cases.length} khoản` },
      ])
    : [];
  return (
    <AppShell crumbs={[{ label: "Báo cáo", to: "/reports" }, runId]} active="reports" panel={<ActivityPanel about={runId} />}>
      {rep.loading && !r && <Loading />}
      {rep.error !== null && <ErrorAlert error={rep.error} onRetry={rep.reload} />}
      {r && (
        <>
          <PageHeader
            title={r.title || `Báo cáo đối soát ${r.run_id}`}
            subtitle={
              simulated
                ? `${r.run_id} · ${STATUS_META[r.status].label.toLowerCase()} · không có gì được ghi`
                : [r.run_id, r.branch_ids && `chi nhánh ${r.branch_ids.join(", ")}`, r.date_start && formatPeriod(r.date_start, r.date_end)].filter(Boolean).join(" · ")
            }
            badge={simulated ? <Tag color="warning">Chỉ mô phỏng</Tag> : <Tag color="success">Theo sổ đã ghi</Tag>}
            actions={
              <>
                <Button onClick={saveMarkdown}>Tải Markdown</Button>
                <Button onClick={() => download(`report-${runId}.json`, JSON.stringify(r, null, 2), "application/json")}>Tải JSON</Button>
              </>
            }
          />
          {error !== null && <ErrorAlert error={error} />}
          {simulated && (
            <Alert type="warning" title="Số liệu dưới đây là mô phỏng">
              Sổ không thay đổi. Không dùng báo cáo này làm chứng từ ghi sổ.
            </Alert>
          )}
          <div className="grid-3">
            {totals.map((t, i) => (
              <Stat key={t.label} title={t.label} value={formatVnd(t.amount_vnd, true)} hint={t.hint} tint={i === 1 ? "turquoise" : "blue"} />
            ))}
          </div>
          {(!simulated || r.unresolved_cases.length > 0) && (
            <Card title="Khoản chưa giải quyết">
              <Table
                rowKey={(c) => c.case_id}
                rows={r.unresolved_cases}
                empty={<p className="c-3">Không còn khoản nào chưa giải quyết.</p>}
                columns={[
                  { header: "Case", width: 110, mono: true, render: (c) => c.case_id },
                  { header: "Lý do", render: (c) => <span title={c.discrepancy_type}>{c.status === "NEEDS_MATCH" ? "Chờ xác nhận ghép" : discrepancyLabel(c.discrepancy_type)}</span> },
                  { header: "Đơn", width: 120, mono: true, render: caseOrders },
                  { header: "Số tiền", width: 140, align: "right", render: (c) => formatVnd(c.amount_vnd) },
                ]}
              />
            </Card>
          )}
          {!simulated && (
            <div className={r.timeline?.length ? "grid-2 grid-cards" : ""}>
              <Card title="Căn cứ">
                <Descriptions
                  items={[
                    ["Biên nhận", r.receipt?.receipt_id ?? "—", true],
                    ["Chứng cứ dùng", r.evidence_ids.join(", ") || "—", true],
                    ["Tạo lúc", formatDateTime(r.created_at)],
                    ["Kế hoạch đã ghi", r.plan_revision ? `v${r.plan_revision}` : "—"],
                    ["Ghi ngoài phạm vi", r.out_of_scope_writes ?? "—"],
                  ]}
                />
                {r.files && r.files.length > 0 && (
                  <div className="stack gap-8">
                    <span className="t-small c-3">Tệp kèm theo</span>
                    <div className="row gap-8 wrap">
                      {r.files.map((f) => (
                        <button key={f} type="button" className="link-btn t-mono" onClick={() => saveFile(f)}>
                          {f}
                        </button>
                      ))}
                    </div>
                  </div>
                )}
              </Card>
              {r.timeline && r.timeline.length > 0 && (
                <Card title="Dòng thời gian">
                  <ol className="timeline">
                    {r.timeline.map((t, i) => (
                      <li key={i}>
                        <span className="c-3">{i + 1}</span>
                        <span className={t.tone === "danger" ? "c-danger" : t.tone === "warning" ? "c-warning" : ""}>{t.text}</span>
                      </li>
                    ))}
                  </ol>
                </Card>
              )}
            </div>
          )}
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
      crumbs={[{ label: "Báo cáo", to: "/audit" }, `Nhật ký · ${runId}`]}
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
      {audit.loading && !a && <Loading />}
      {audit.error !== null && <ErrorAlert error={audit.error} onRetry={audit.reload} />}
      {a && (
        <>
          <PageHeader
            title="Nhật ký kiểm toán"
            subtitle={`${a.run_id} · ${a.events.length} sự kiện`}
            badge={a.chain_valid ? <Tag color="success">Chuỗi băm hợp lệ</Tag> : <Tag color="danger">Chuỗi băm bị đứt</Tag>}
            actions={<Button onClick={() => download(`audit-${runId}.json`, JSON.stringify(a, null, 2), "application/json")}>Tải JSON</Button>}
          />
          {!a.chain_valid && (
            <Alert type="error" title="Chuỗi băm không khớp">
              Nhật ký có thể đã bị thay đổi. Báo cho quản trị viên.
            </Alert>
          )}
          <Card plain>
            <Table
              rowKey={(e) => e.event_id}
              rows={a.events as TraceEventView[]}
              empty={<p className="empty">Chưa có sự kiện.</p>}
              columns={[
                { header: "#", width: 50, align: "right", render: (e) => e.seq },
                { header: "Giờ", width: 80, render: (e) => formatTime(e.timestamp) },
                { header: "Giai đoạn", width: 110, mono: true, render: (e) => <span title={e.stage}>{e.stage}</span> },
                { header: "Sự kiện", render: (e) => <span title={e.event_type}>{e.description || e.event_type}</span> },
                { header: "Ai", width: 130, render: (e) => (actorOf(e.actor_id).actor === "agent" ? "agent" : e.actor_id) },
                { header: "Băm", width: 90, mono: true, render: (e) => <span title={e.event_hash ?? undefined}>{e.event_hash ? `${e.event_hash.slice(0, 4)}…` : "—"}</span> },
              ]}
            />
          </Card>
        </>
      )}
    </AppShell>
  );
}

/** Text expression, or the JSON AST the live backend accepts today. */
function parseExpression(text: string): { expression: string } | { expression_ast: Record<string, unknown> } | null {
  if (!text.trimStart().startsWith("{")) return { expression: text.trim() };
  try {
    return { expression_ast: JSON.parse(text) as Record<string, unknown> };
  } catch {
    return null;
  }
}

/* Figma 6.4 — POST /rules/validate (admin). Validation never activates a rule. */
export function RuleValidatePage() {
  const [ruleId, setRuleId] = useState("");
  const [severity, setSeverity] = useState<RuleValidationRequest["severity"]>("HARD");
  const [timing, setTiming] = useState<RuleValidationRequest["timing"]>("AT_END");
  const [description, setDescription] = useState("");
  const [text, setText] = useState("");
  const [badJson, setBadJson] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [result, setResult] = useState<RuleValidationResponse | null>(null);
  const rulebook = useApi(() => api.listImports(), []);
  const active = rulebook.data?.items.find((i) => i.rulebook_version);

  async function submit(e: FormEvent) {
    e.preventDefault();
    const expression = parseExpression(text);
    setBadJson(expression === null);
    setError(null);
    setResult(null);
    if (!expression) return;
    setBusy(true);
    try {
      setResult(await api.validateRule({ rule_id: ruleId.trim(), severity, timing, description: description.trim(), ...expression }));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <AppShell crumbs={["Kiểm soát", "Kiểm tra rule"]} active="rules" panel={<ActivityPanel title="Gần đây" about="kiểm tra" />}>
      <form className="stack gap-28" onSubmit={submit}>
        <PageHeader
          title="Kiểm tra rule"
          subtitle={`Kiểm tra cú pháp và tính nhất quán của rule đề xuất. Màn này không kích hoạt rule.${active ? ` Rule đang dùng: ${active.filename}, bản ${active.rulebook_version}.` : ""}`}
          actions={
            <Button type="submit" variant="primary" disabled={busy || !ruleId.trim() || !description.trim() || !text.trim()}>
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
                  <option>HARD</option>
                  <option>SOFT</option>
                </Select>
              )}
            </Field>
            <Field label="Thời điểm kiểm tra">
              {(id) => (
                <Select id={id} value={timing} onChange={(e) => setTiming(e.target.value as RuleValidationRequest["timing"])}>
                  <option>AT_END</option>
                  <option>ALWAYS</option>
                </Select>
              )}
            </Field>
          </div>
          <Field label="Mô tả">
            {(id) => <Input id={id} value={description} placeholder="Tổng phân bổ cho một thanh toán không vượt số tiền thanh toán" onChange={(e) => setDescription(e.target.value)} />}
          </Field>
          <Field label="Biểu thức (AST)" error={badJson && "AST dạng JSON chưa hợp lệ."} hint="Nhập biểu thức chữ hoặc AST dạng JSON. Backend hiện tại chỉ nhận AST dạng JSON.">
            {(id) => (
              <Textarea
                id={id}
                className="t-mono"
                value={text}
                aria-invalid={badJson}
                placeholder="sum(allocations[payment_id].amount_vnd) <= payments[payment_id].amount_vnd"
                onChange={(e) => setText(e.target.value)}
              />
            )}
          </Field>
        </Card>
        {error !== null && <ErrorAlert error={error} />}
        {result &&
          (result.valid ? (
            <Alert type="success" title="Rule hợp lệ">
              {result.activated ? "Rule đã được kích hoạt." : "Không có lỗi. Rule chưa được kích hoạt; kích hoạt cần phiên bản registry mới do admin phê duyệt."}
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
