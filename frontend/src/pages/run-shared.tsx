import type { ReactNode } from "react";
import { AppShell } from "../layout/AppShell";
import { Button, ErrorAlert, Loading, PageHeader, StatusBadge, Table } from "../components/ui";
import { Pipeline, type PipelineStage, type StageKey } from "../components/plan";
import { api } from "../app/api";
import { useApi } from "../app/useApi";
import { navigate } from "../app/router";
import { useSession } from "../app/session";
import { changeLabel, changeValue, groupChanges, joinIds } from "../app/format";
import type { RunDetail, TraceEventView } from "../api/planned";
import type { RowChange, SessionUserInfo } from "../api/types";
import { TracePanel } from "./shared";

export const runPath = (runId: string, rest = "") => `/runs/${encodeURIComponent(runId)}${rest}`;
export const runTitle = (r: RunDetail) => r.title || `Run ${r.run_id}`;

/** Display only: the server decides who may approve. A run you created is always shown as the sender sees it. */
export function actsAsApprover(user: SessionUserInfo | null, r: RunDetail): boolean {
  return Boolean(user?.roles.includes("approver")) && r.created_by !== user?.username;
}

export function useRunCrumbs(runId: string) {
  const { shellRole } = useSession();
  const first =
    shellRole === "approver" ? { label: "Hộp duyệt", to: "/inbox" } : { label: shellRole === "requester" ? "Runs của tôi" : "Runs", to: "/runs" };
  return { crumbs: [first, runId] as [typeof first, string], active: shellRole === "approver" ? ("inbox" as const) : ("runs" as const) };
}

/** Which of the six stages this run really went through; a stage that never ran has no target. */
export function pipelineOf(r: RunDetail): PipelineStage[] {
  const planned = r.status !== "PREPARING" && r.status !== "NEEDS_REVIEW" && r.revision > 0;
  const repaired = r.repairs.length > 0 && r.revision > 1;
  const packaged = Boolean(r.package_hash);
  const approved = r.status === "APPROVED" || r.status === "COMMITTED" || r.status === "PARTIAL_COMPLETED";
  const plan = (view: string) => (planned ? runPath(r.run_id, `/plans/1?view=${view}`) : null);
  return [
    { key: "reconciliation", to: r.status === "PREPARING" ? null : runPath(r.run_id, "/reconciliation"), done: r.status !== "PREPARING" },
    { key: "plan", to: plan("plan"), done: planned },
    { key: "policy", to: plan("policy"), done: planned },
    { key: "simulation", to: plan("simulation"), done: planned },
    { key: "repair", to: repaired ? runPath(r.run_id, `/plans/${r.revision}?view=repair`) : null, done: repaired },
    { key: "approval", to: packaged ? runPath(r.run_id, "/approval") : null, done: approved },
  ];
}

/** Frame shared by every 7.x screen: header, pipeline and trace, with the stage content inside. */
export function RunStagePage({
  runId,
  stage,
  subtitle,
  actions,
  filterTrace,
  children,
}: {
  runId: string;
  stage: StageKey;
  subtitle: string;
  actions?: ReactNode;
  filterTrace?: (events: TraceEventView[]) => TraceEventView[];
  children: (run: RunDetail) => ReactNode;
}) {
  const nav = useRunCrumbs(runId);
  const run = useApi(() => api.getRun(runId), [runId]);
  const r = run.data;
  return (
    <AppShell {...nav} panel={r && <TracePanel events={filterTrace ? filterTrace(r.trace) : r.trace} />}>
      {run.loading && !r && <Loading />}
      {run.error !== null && <ErrorAlert error={run.error} onRetry={run.reload} />}
      {r && (
        <>
          <PageHeader
            title={runTitle(r)}
            subtitle={`${r.run_id} · ${subtitle}`}
            badge={<StatusBadge status={r.status} />}
            actions={
              <>
                <Button onClick={() => navigate(runPath(r.run_id, "/cases"))}>Xem case ({r.cases.length})</Button>
                {actions}
              </>
            }
          />
          <Pipeline stages={pipelineOf(r)} current={stage} />
          {children(r)}
        </>
      )}
    </AppShell>
  );
}

/* Figma 5.2 / 7.7 — what will be written, grouping identical status changes. */
export function ChangesToWrite({ run }: { run: RunDetail }) {
  const repaired = new Set(run.repairs.flatMap((r) => r.edits.map((e) => e.target_action_id)));
  const note = (c: RowChange) => (c.induced ? " (gián tiếp)" : c.action_id && repaired.has(c.action_id) ? " (agent sửa)" : "");
  return (
    <Table
      rowKey={(c) => `${c.table}:${c.pks.join()}:${c.changed_fields.join()}`}
      rows={groupChanges(run.diff)}
      empty={<p className="c-3">Không có thay đổi nào.</p>}
      columns={[
        { header: "Bảng", width: 170, mono: true, render: (c) => c.table },
        { header: "Khoá", width: 120, mono: true, render: (c) => <span title={c.pks.join(", ")}>{joinIds(c.pks)}</span> },
        { header: "Thay đổi", render: (c) => changeLabel(c) + note(c) },
        { header: "Trước", width: 140, align: "right", render: (c) => changeValue(c, "before") },
        { header: "Sau", width: 140, align: "right", render: (c) => changeValue(c, "after") },
      ]}
    />
  );
}
