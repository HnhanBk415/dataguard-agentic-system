import { useState, type ReactNode } from "react";
import { Alert, Button, Card, CheckList, Descriptions, ErrorAlert, Loading, Table, Tag, type TagColor } from "../components/ui";
import { Icon, type IconName } from "../components/Icon";
import { PlanSteps, STATE_OF_TRACE, StepProgress, type StepView } from "../components/plan";
import { api } from "../app/api";
import { useApi, type ApiState } from "../app/useApi";
import { navigate } from "../app/router";
import { formatPeriod, formatVnd } from "../app/format";
import type { MatchResult, PlanRevisionDetail, ReconciliationRow, RepairCandidate, SourceRelationship } from "../api/planned";
import type { EditOp } from "../api/types";
import { RunStagePage, runPath } from "./run-shared";

function Loaded<T>({ state, children }: { state: ApiState<T>; children: (data: T) => ReactNode }) {
  if (state.error !== null) return <ErrorAlert error={state.error} onRetry={state.reload} />;
  if (!state.data) return <Loading />;
  return <>{children(state.data)}</>;
}

/* ---------- 7.1 Đối soát đa nguồn ---------- */

const ENTITY_LABEL: Record<string, string> = { orders: "Đơn hàng", payments: "Thanh toán", settlement_records: "Settlement" };
const RELATIONSHIP: Record<SourceRelationship, [string, string]> = {
  INDEPENDENT_SYSTEMS: ["Settlement và thanh toán là hai hệ thống độc lập", "Hệ thống giữ cả hai nguồn để đối chiếu, không gộp."],
  SAME_LEDGER: ["Settlement và thanh toán là hai bản xuất của cùng một sổ", "Hệ thống không tính hai bản này là hai chứng cứ độc lập."],
  UNSURE: ["Chưa chắc settlement và thanh toán có độc lập hay không", "Hệ thống giữ cả hai nguồn và chưa coi chúng là chứng cứ độc lập."],
};

function resultTag(r: ReconciliationRow): [TagColor, string] {
  const tags: Record<MatchResult, [TagColor, string]> = {
    MATCHED: ["success", "Khớp"],
    NO_PAYMENT: ["warning", "Không có thanh toán"],
    NEEDS_CONFIRMATION: ["blue", "Cần xác nhận ghép"],
    AMOUNT_MISMATCH: ["danger", `Lệch ${formatVnd(r.difference_vnd)}`],
    MISSING_DOCUMENT: ["warning", "Thiếu chứng từ"],
    SUSPECTED_DUPLICATE: ["warning", `Nghi trùng với ${r.duplicate_of ?? "giao dịch khác"}`],
  };
  return tags[r.result];
}

export function ReconciliationPage({ runId }: { runId: string }) {
  const state = useApi(() => api.getReconciliation(runId), [runId]);
  return (
    <RunStagePage runId={runId} stage="reconciliation" subtitle="so khớp ba nguồn trước khi agent lập kế hoạch">
      {() => (
        <Loaded state={state}>
          {(d) => (
            <>
              <div className="grid-3">
                {d.sources.map((s) => (
                  <section key={s.filename} className="db">
                    <div className="db__head" style={{ minHeight: 20 }}>
                      <Icon name="database" />
                      <span className="t-h3" title={s.filename}>
                        {s.filename}
                      </span>
                    </div>
                    <div className="row gap-8">
                      <span className="t-small c-3 grow">
                        {ENTITY_LABEL[s.entity] ?? s.entity} · {s.row_count.toLocaleString("vi-VN")} dòng
                      </span>
                      <Tag color={s.ready ? "success" : "warning"}>{s.ready ? "Sẵn sàng" : "Chưa sẵn sàng"}</Tag>
                    </div>
                  </section>
                ))}
              </div>
              {d.source_relationship && (
                <Alert title={RELATIONSHIP[d.source_relationship][0]}>
                  {d.relationship_confirmed_by && `Do ${d.relationship_confirmed_by} xác nhận trong chat. `}
                  {RELATIONSHIP[d.source_relationship][1]}
                </Alert>
              )}
              <Card
                title={`Kết quả so khớp ${new Set(d.rows.flatMap((r) => r.order_ids)).size} đơn còn treo`}
                extra={
                  <>
                    <Tag color="success">{d.totals.matched} đơn khớp</Tag>
                    <Tag color="warning">{d.totals.cases} case cần xem</Tag>
                    <Tag color="warning">{d.totals.duplicates} giao dịch trùng</Tag>
                  </>
                }
              >
                <Table
                  rowKey={(r) => `${r.order_ids.join()}:${r.payment_id ?? ""}`}
                  rows={d.rows}
                  empty={<p className="c-3">Không có đơn nào còn treo.</p>}
                  onRowClick={(r) => navigate(r.evidence_id ? runPath(runId, `/evidence/${encodeURIComponent(r.evidence_id)}`) : runPath(runId, "/cases"))}
                  columns={[
                    { header: "Đơn", width: 116, mono: true, render: (r) => r.order_ids.join(" / ") || "—" },
                    { header: "Phải thu", width: 110, align: "right", render: (r) => formatVnd(r.amount_due_vnd) },
                    { header: "Thanh toán", width: 104, mono: true, render: (r) => r.payment_id ?? "—" },
                    { header: "Settlement", render: (r) => (r.settlement_row ? `Dòng ${r.settlement_row} · ${formatVnd(r.settlement_vnd)}` : "—") },
                    {
                      header: "Kết quả",
                      width: 190,
                      render: (r) => {
                        const [color, label] = resultTag(r);
                        return <Tag color={color}>{label}</Tag>;
                      },
                    },
                    { header: "Chứng cứ / case", width: 124, mono: true, render: (r) => r.evidence_id ?? r.case_id ?? "—" },
                  ]}
                />
              </Card>
              <p className="t-small c-3">{d.note ? `${d.note} ` : ""}Trùng số tiền hoặc ngày chưa đủ để tính là khớp.</p>
            </>
          )}
        </Loaded>
      )}
    </RunStagePage>
  );
}

/* ---------- 7.2 Kế hoạch của agent ---------- */

const idleViews = (p: PlanRevisionDetail): StepView[] => p.steps.map((step) => ({ step, state: step.needs_human ? "human" : "idle", effects: [] }));

function PlanView({ plan: p }: { plan: PlanRevisionDetail }) {
  return (
    <>
      <Card
        title="Yêu cầu của bạn"
        icon="bot"
        extra={
          <>
            <Tag color="blue">Chi nhánh {p.branch_ids.join(", ")}</Tag>
            <Tag color="blue">{formatPeriod(p.date_start, p.date_end)}</Tag>
            {p.allow_partial_completion && <Tag color="blue">Cho phép hoàn tất một phần</Tag>}
          </>
        }
      >
        <p>{p.query}</p>
        <div className="row gap-8 wrap">
          <span className="t-small c-3">Agent đã đọc</span>
          <Tag>{p.context.orders} đơn treo</Tag>
          <Tag>{p.context.payments} thanh toán</Tag>
          <Tag>{p.context.evidence} chứng cứ</Tag>
          <Tag>{p.context.rulebook}</Tag>
        </div>
      </Card>
      <Card
        title={`Kế hoạch v${p.revision}`}
        extra={
          <>
            <Tag color="warning">Đề xuất · chưa chạy</Tag>
            <Button variant="primary" onClick={() => navigate(runPath(p.run_id, `/plans/${p.revision}?view=simulation`))}>
              Mô phỏng kế hoạch này
            </Button>
          </>
        }
      >
        <PlanSteps views={idleViews(p)} />
      </Card>
    </>
  );
}

/* ---------- 7.3 Kiểm tra quyền ---------- */

function PolicyView({ plan: p }: { plan: PlanRevisionDetail }) {
  const z = p.policy.escalation;
  const own = p.action_decisions.filter((d) => !d.example);
  const denied = own.filter((d) => !d.allowed).length;
  return (
    <>
      <div className="grid-2 grid-cards">
        <Card title="Quyền hiệu lực của run" icon="shield-check">
          <Descriptions items={p.policy.layers.map((l) => [l.label, l.value] as [ReactNode, ReactNode])} />
          <pre className="code-block">{p.policy.compiled}</pre>
        </Card>
        {z && (
          <Card
            title="Không tự nới quyền (Z3)"
            icon="lock"
            extra={z.result === "UNSAT" ? <Tag color="success">Không vượt quyền</Tag> : <Tag color="danger">Từ chối</Tag>}
          >
            <Descriptions
              items={[
                ["Quyền thử nới", z.attempt],
                ["Điều kiện kiểm", z.question],
                ["Solver", z.result === "SAT" ? "SAT · có vượt" : z.result === "UNSAT" ? "UNSAT · không vượt" : "UNKNOWN · coi như vượt"],
                ["Phản ví dụ", z.counterexample ?? "—"],
              ]}
            />
            <p className="t-small c-3">{z.note}</p>
          </Card>
        )}
      </div>
      <Card
        title="Quyết định cho từng hành động"
        extra={
          <>
            {denied > 0 && <Tag color="danger">{denied} bị từ chối</Tag>}
            <Tag color="success">{own.length - denied} được phép</Tag>
          </>
        }
      >
        <Table
          rowKey={(d) => `${d.step ?? "x"}:${d.content}`}
          rows={p.action_decisions}
          columns={[
            { header: "Hành động", width: 100, mono: true, render: (d) => (d.example ? "Ví dụ" : `Bước ${d.step}`) },
            { header: "Nội dung", render: (d) => <span title={d.content}>{d.content}</span> },
            { header: "Quyết định", width: 130, render: (d) => <Tag color={d.allowed ? "success" : "danger"}>{d.allowed ? "Được phép" : "Từ chối"}</Tag> },
            { header: "Lý do", width: 310, render: (d) => <span title={d.reason}>{d.reason}</span> },
          ]}
        />
        {own.length < p.action_decisions.length && <p className="t-small c-3">Các dòng "Ví dụ" minh hoạ hành động luôn bị từ chối, không thuộc kế hoạch này.</p>}
      </Card>
      {p.provenance && (
        <Card title={p.provenance.title}>
          <div className="chain">
            {p.provenance.nodes.flatMap((n, i) => [
              i > 0 ? <Icon key={`a${i}`} name="arrow-right" /> : null,
              <div key={n.title} className="chain__node">
                <span className="t-h3">{n.title}</span>
                <span className="t-small c-3">{n.detail}</span>
              </div>,
            ])}
          </div>
        </Card>
      )}
    </>
  );
}

/* ---------- 7.4 / 7.4a / 7.4b / 7.6 Mô phỏng ---------- */

function resultViews(p: PlanRevisionDetail): StepView[] {
  return p.steps.map((step) => {
    const t = p.trace.find((x) => x.step === step.number);
    return { step, state: t ? STATE_OF_TRACE[t.status] : "idle", effects: t?.resource_effects ?? [] };
  });
}

/** Replays the stored trace up to the step at `cursor`. Nothing is executed and no progress is invented. */
function replayViews(result: StepView[], cursor: number): StepView[] {
  return result.map((v, i) => {
    if (v.state === "human" || i < cursor) return v;
    return { ...v, state: i === cursor ? "running" : "idle", effects: [] };
  });
}

function DbCard({ icon, title, tag, detail }: { icon: IconName; title: string; tag: ReactNode; detail: string }) {
  return (
    <section className="db">
      <div className="db__head">
        <Icon name={icon} />
        <span className="t-h3 grow">{title}</span>
        {tag}
      </div>
      <span className="t-small c-3">{detail}</span>
    </section>
  );
}

function SimulationView({
  plan: p,
  cursor,
  setCursor,
  hasRepair,
  packaged,
  latest,
}: {
  plan: PlanRevisionDetail;
  cursor: number | null;
  setCursor: (n: number | null) => void;
  hasRepair: boolean;
  packaged: boolean;
  latest: number;
}) {
  const result = resultViews(p);
  // Only steps that really ran can be replayed; skipped and human steps never do.
  const executed = result.flatMap((v, i) => (v.state === "passed" || v.state === "violated" ? [i] : []));
  const playing = cursor !== null;
  const views = playing ? replayViews(result, cursor) : result;
  const total = p.steps.length;
  const failed = result.find((v) => v.state === "violated");
  const passed = result.filter((v) => v.state === "passed").length;
  const waiting = result.filter((v) => v.state === "human").length;

  function next() {
    setCursor(executed.find((i) => i > (cursor ?? -1)) ?? null);
  }

  return (
    <>
      <div className="grid-2 grid-cards">
        <DbCard icon="database" title="Sổ thật" tag={<Tag>Không đổi</Tag>} detail={`Phiên bản dữ liệu ${p.snapshot_data_version}`} />
        <DbCard
          icon="copy"
          title="Bản sao mô phỏng"
          tag={<Tag color="turquoise">{playing ? "Đang chạy" : "Đã chạy thử"}</Tag>}
          detail={`Chụp từ phiên bản ${p.snapshot_data_version}, tách riêng`}
        />
      </div>
      <Card
        title={`Chạy kế hoạch v${p.revision} trên bản sao`}
        extra={
          playing ? (
            <>
              <Tag color="blue">
                Đang chạy bước {p.steps[cursor].number} / {total}
              </Tag>
              <Button onClick={next}>Bước tiếp theo</Button>
            </>
          ) : (
            <>
              {failed ? (
                <Tag color="danger">
                  Dừng ở bước {failed.step.number} / {total}
                </Tag>
              ) : (
                <Tag color="success">
                  Đạt {passed} / {total}
                  {waiting > 0 && ` · ${waiting} chờ người`}
                </Tag>
              )}
              {executed.length > 0 && (
                <Button icon="refresh" onClick={() => setCursor(executed[0])} title="Phát lại trace đã lưu, không chạy lại trên máy chủ">
                  Chạy lại
                </Button>
              )}
              {failed && hasRepair && p.revision < latest && (
                <Button variant="primary" onClick={() => navigate(runPath(p.run_id, `/plans/${latest}?view=repair`))}>
                  Sửa kế hoạch
                </Button>
              )}
              {!failed && packaged && p.revision === latest && (
                <Button variant="primary" onClick={() => navigate(runPath(p.run_id, "/approval"))}>
                  Gửi duyệt
                </Button>
              )}
            </>
          )
        }
      >
        <StepProgress views={views} />
        <PlanSteps views={views} />
      </Card>
      {playing ? (
        <Alert title="Mô phỏng chạy đúng thứ tự của kế hoạch">
          Đang phát lại trace đã lưu. Mỗi bước chỉ chạy khi bước nó phụ thuộc đã đạt. Sổ thật không bị đụng tới.
        </Alert>
      ) : (
        p.outcome && (
          <Alert type={failed ? "error" : "success"} title={p.outcome.title}>
            {p.outcome.detail}
          </Alert>
        )
      )}
    </>
  );
}

/* ---------- 7.5 Sửa kế hoạch (EPCR) ---------- */

const OPS: EditOp[] = ["REMOVE", "REPLACE", "ADJUST", "DEFER", "SPLIT"];
const VERDICT: Record<RepairCandidate["verdict"], [TagColor, string]> = {
  INVALID: ["danger", "Không hợp lệ"],
  GOAL_NOT_MET: ["danger", "Không đạt mục tiêu"],
  FEASIBLE: ["warning", "Khả thi, kém hơn"],
  CHOSEN: ["success", "Được chọn"],
};

function CompareCard({ plan: p, changed }: { plan: PlanRevisionDetail; changed: Set<number> }) {
  const tone = p.valid ? "passed" : "violated";
  const over = p.resource && p.resource.used_vnd > p.resource.limit_vnd;
  return (
    <Card title={`Kế hoạch v${p.revision}`} extra={<Tag color={p.valid ? "success" : "danger"}>{p.valid ? "Hợp lệ" : "Vi phạm"}</Tag>}>
      <div className="stack gap-8">
        {p.steps.map((s) => (
          <div key={s.number} className={`mini-step ${changed.has(s.number) ? `mini-step--${tone}` : ""}`}>
            <span className="t-h3">
              {s.number} · {s.short_title ?? s.title}
            </span>
            <span>{s.short_value ?? s.target}</span>
          </div>
        ))}
      </div>
      {p.resource && (
        <div className="row gap-8">
          <span className="c-3 grow">Dùng từ {p.resource.resource}</span>
          <span className={`t-h3 ${over ? "c-danger" : ""}`}>
            {formatVnd(p.resource.used_vnd)} / {formatVnd(p.resource.limit_vnd, true)}
          </span>
        </div>
      )}
    </Card>
  );
}

function RepairView({ plan: p }: { plan: PlanRevisionDetail }) {
  const before = useApi(p.revision > 1 ? () => api.getPlan(p.run_id, p.revision - 1) : null, [p.run_id, p.revision]);
  const rep = p.repair;
  if (!rep) return <Alert title="Bản kế hoạch này không qua bước sửa">Kế hoạch đạt mọi ràng buộc ngay từ lần mô phỏng đầu.</Alert>;
  const chosen = rep.chosen_index != null ? rep.candidates[rep.chosen_index]?.op : null;
  const old = before.data;
  const changed = new Set(
    p.steps.filter((s) => {
      const o = old?.steps.find((x) => x.number === s.number);
      return o && JSON.stringify([o.change, o.lines, o.short_value]) !== JSON.stringify([s.change, s.lines, s.short_value]);
    }).map((s) => s.number),
  );
  const verified = rep.checks.length > 0 && rep.checks.every((c) => c.passed);
  return (
    <>
      <div className="grid-2 grid-cards">
        <Card title="Lỗi cần sửa" extra={<Tag color="danger">{rep.fault.rule_id}</Tag>}>
          <Descriptions
            items={[
              ["Hành động lỗi", rep.fault.action],
              ["Mức vượt", formatVnd(rep.fault.magnitude_vnd, true)],
              ["Bị ảnh hưởng", rep.fault.affected],
            ]}
          />
        </Card>
        {rep.evidence && (
          <Card title="Chứng cứ để sửa" extra={<Tag color="success">{rep.evidence.evidence_id}</Tag>}>
            <Descriptions
              items={[
                ["Nguồn", rep.evidence.filename],
                ["Vị trí", rep.evidence.locator],
                [rep.evidence.fact_label, rep.evidence.fact],
              ]}
            />
          </Card>
        )}
      </div>
      <Card
        title="Phương án sửa, chọn bằng Z3"
        extra={
          <span className="t-small c-3">
            {rep.solver} · {rep.solver_status} · {rep.elapsed_ms} ms
          </span>
        }
      >
        <div className="row gap-8 wrap">
          {OPS.map((op) => (
            <Tag key={op} color={op === chosen ? "blue" : "gray"}>
              {op}
            </Tag>
          ))}
        </div>
        <Table
          rowKey={(c) => c.label}
          rows={rep.candidates}
          columns={[
            { header: "Phương án cho bước lỗi", render: (c) => (c.op ? `${c.op} · ${c.label}` : c.label) },
            { header: "Đơn được trả đủ", width: 180, align: "right", render: (c) => (c.paid_orders != null ? `${c.paid_orders} / ${c.total_orders ?? "—"}` : "—") },
            { header: "Kết quả", width: 260, render: (c) => <Tag color={VERDICT[c.verdict][0]}>{VERDICT[c.verdict][1]}</Tag> },
          ]}
        />
        {rep.note && <p className="t-small c-3">{rep.note}</p>}
      </Card>
      {before.error !== null && <ErrorAlert error={before.error} onRetry={before.reload} />}
      {old && (
        <div className="grid-2 grid-cards">
          <CompareCard plan={old} changed={changed} />
          <CompareCard plan={p} changed={changed} />
        </div>
      )}
      {rep.checks.length > 0 && (
        <Card title={`Kiểm chứng lại kế hoạch v${p.revision}`}>
          <CheckList inline items={rep.checks.map((c) => ({ label: `${c.label}: ${c.passed ? "đạt" : "không đạt"}`, passed: c.passed }))} />
        </Card>
      )}
      {verified && (
        <Alert type="success" title={`Kế hoạch v${p.revision} đã được kiểm chứng`}>
          Sẵn sàng cho người duyệt. Chưa có gì được ghi vào sổ.
        </Alert>
      )}
    </>
  );
}

/* ---------- /runs/:id/plans/:rev?view= ---------- */

export type PlanViewKey = "plan" | "policy" | "simulation" | "repair";
export const isPlanView = (v: string | null): v is PlanViewKey => v === "plan" || v === "policy" || v === "simulation" || v === "repair";

export function PlanRevisionPage({ runId, revision, view }: { runId: string; revision: number; view: PlanViewKey }) {
  const plan = useApi(() => api.getPlan(runId, revision), [runId, revision]);
  const [cursor, setCursor] = useState<number | null>(null);
  const subtitle: Record<PlanViewKey, string> = {
    plan: "agent chỉ đọc dữ liệu và đề xuất, không ghi",
    policy: "mỗi hành động phải được phép trước khi mô phỏng",
    simulation: revision > 1 ? `chạy lại kế hoạch v${revision} trên bản sao mới, sổ thật không bị đụng tới` : "chạy thử kế hoạch v1, sổ thật không bị đụng tới",
    repair: "sửa theo đúng lỗi tìm thấy, dựa trên chứng cứ",
  };
  return (
    <RunStagePage
      runId={runId}
      stage={view}
      subtitle={subtitle[view]}
      actions={
        view === "repair" && plan.data?.repair ? (
          <Button variant="primary" onClick={() => navigate(runPath(runId, `/plans/${revision}?view=simulation`))}>
            Mô phỏng lại v{revision}
          </Button>
        ) : undefined
      }
      // During a replay the panel must not give away events that come after the step being shown.
      filterTrace={
        view === "simulation" && cursor !== null
          ? (events) => {
              const first = events.findIndex((e) => e.stage.toLowerCase().startsWith("simul"));
              return first < 0 ? events : events.slice(0, first);
            }
          : undefined
      }
    >
      {(run) => (
        <Loaded state={plan}>
          {(p) => {
            if (view === "plan") return <PlanView plan={p} />;
            if (view === "policy") return <PolicyView plan={p} />;
            if (view === "repair") return <RepairView plan={p} />;
            return (
              <SimulationView plan={p} cursor={cursor} setCursor={setCursor} hasRepair={run.repairs.length > 0} packaged={Boolean(run.package_hash)} latest={run.revision} />
            );
          }}
        </Loaded>
      )}
    </RunStagePage>
  );
}
