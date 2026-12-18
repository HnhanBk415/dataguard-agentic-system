import { useState, type ReactNode } from "react";
import { AppShell } from "../layout/AppShell";
import {
  Activity,
  Alert,
  ApiGapTag,
  Button,
  Card,
  Descriptions,
  ErrorAlert,
  Field,
  Loading,
  Modal,
  PageHeader,
  PanelSection,
  Radio,
  Stat,
  Table,
  Tag,
  Textarea,
  Toast,
  type TagColor,
} from "../components/ui";
import { api } from "../app/api";
import { useApi } from "../app/useApi";
import { navigate } from "../app/router";
import { describeError, discrepancyLabel, formatDateTime, formatVnd, isNotImplemented, shortHash } from "../app/format";
import type { CaseSummary, EvidenceView } from "../api/planned";
import type { EvidenceEligibility } from "../api/types";
import { ActivityPanel, RunLookup } from "./shared";
import { runPath } from "./run-shared";

export const caseOrders = (c: CaseSummary) => (c.order_ids?.length ? c.order_ids.join(" / ") : (c.order_id ?? "—"));
const needsMatch = (c: CaseSummary) => c.status === "NEEDS_MATCH" || c.discrepancy_type === "AMBIGUOUS_MATCH";

function caseTag(c: CaseSummary): [TagColor, string] {
  if (/^(resolved|closed)$/i.test(c.status)) return ["success", "Đã xử lý"];
  return needsMatch(c) ? ["turquoise", "Cần xác nhận ghép"] : ["warning", "Chưa giải quyết"];
}

export function CasesLookupPage() {
  return (
    <AppShell crumbs={["Dữ liệu", "Case cần xem"]} active="cases" panel={<ActivityPanel />}>
      <PageHeader title="Case cần xem" subtitle="Case thuộc về từng run. Nhập mã run để xem case và chứng cứ." />
      <Card>
        <RunLookup target={(id) => runPath(id, "/cases")} label="Xem case" />
      </Card>
    </AppShell>
  );
}

/* Figma 3.1 / 3.2 — GET /runs/{id}/cases; an ambiguous case opens the match dialog, others open their evidence. */
export function CasesPage({ runId }: { runId: string }) {
  const cases = useApi(() => api.getRunCases(runId), [runId]);
  const [selected, setSelected] = useState<CaseSummary | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const rows = cases.data?.cases ?? [];
  const unresolved = cases.data?.unresolved_vnd;

  function open(c: CaseSummary) {
    if (needsMatch(c)) setSelected(c);
    else if (c.evidence_ids[0]) navigate(runPath(runId, `/evidence/${encodeURIComponent(c.evidence_ids[0])}`));
    else setToast(`${c.case_id} chưa có chứng cứ liên kết`);
  }

  return (
    <AppShell crumbs={[{ label: runId, to: runPath(runId) }, "Case"]} active="cases" panel={<ActivityPanel title="Hoạt động run" about={runId} />}>
      {toast && (
        <Toast onDone={() => setToast(null)}>
          {toast}
        </Toast>
      )}
      <PageHeader title="Case cần xem" subtitle={[runId, cases.data?.title].filter(Boolean).join(" · ")} actions={<Button onClick={() => navigate(runPath(runId))}>Mở run</Button>} />
      {cases.loading && !cases.data && <Loading />}
      {cases.error !== null && <ErrorAlert error={cases.error} onRetry={cases.reload} />}
      {cases.data && (
        <>
          <div className="grid-3">
            <Stat title="Case mở" value={rows.length} hint="trong run này" />
            <Stat title="Cần xác nhận ghép" value={rows.filter(needsMatch).length} hint="ứng viên mơ hồ" tint="turquoise" />
            <Stat title="Số tiền chưa giải quyết" value={formatVnd(unresolved, true)} hint={`${rows.length} khoản`} />
          </div>
          <Card plain>
            <Table
              rowKey={(c) => c.case_id}
              rows={rows}
              onRowClick={open}
              empty={<p className="empty">Run này không có case.</p>}
              columns={[
                { header: "Case", width: 110, mono: true, render: (c) => c.case_id },
                { header: "Loại chênh lệch", render: (c) => <span title={c.discrepancy_type}>{discrepancyLabel(c.discrepancy_type)}</span> },
                { header: "Đơn", width: 112, mono: true, render: caseOrders },
                { header: "Thanh toán", width: 110, mono: true, render: (c) => c.payment_id ?? "—" },
                { header: "Số tiền", width: 104, align: "right", render: (c) => formatVnd(c.amount_vnd) },
                {
                  header: "Trạng thái",
                  width: 164,
                  render: (c) => {
                    const [color, label] = caseTag(c);
                    return <Tag color={color}>{label}</Tag>;
                  },
                },
              ]}
            />
          </Card>
          <p className="t-small c-3">Bấm một case để xem chứng cứ. Case "Cần xác nhận ghép" mở hộp xác nhận.</p>
        </>
      )}
      {selected && (
        <MatchModal
          runId={runId}
          row={selected}
          onClose={() => setSelected(null)}
          onDone={(message) => {
            setSelected(null);
            setToast(message);
            cases.reload();
          }}
        />
      )}
    </AppShell>
  );
}

/* Figma 3.2 — candidates carry the version the person looked at; the server answers 409 when it moved on. */
function MatchModal({ runId, row, onClose, onDone }: { runId: string; row: CaseSummary; onClose: () => void; onDone: (message: string) => void }) {
  const list = useApi(() => api.getMatchCandidates(runId, row.case_id), [runId, row.case_id]);
  const [picked, setPicked] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const d = list.data;
  const ready = Boolean(d && picked && reason.trim()) && !busy;

  async function decide(decision: "confirm" | "reject") {
    if (!d || !picked || !ready) return;
    setBusy(true);
    setError(null);
    try {
      const res = await api.confirmMatch(runId, { candidate_id: picked, decision, expected_version: d.expected_version, reason: reason.trim() });
      onDone(decision === "reject" ? `Đã ghi nhận không ghép ${row.case_id}` : `Đã xác nhận ghép${res.evidence_id ? `, chứng cứ ${res.evidence_id}` : ""}`);
    } catch (err) {
      setError(err);
      // Never resend against a newer version silently: the person has to look at the candidates again.
      if (describeError(err).status === 409) {
        setPicked(null);
        list.reload();
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal
      title={`Xác nhận ghép ${row.payment_id ?? row.case_id}`}
      subtitle={`${row.case_id} · Thanh toán ${formatVnd(d?.amount_vnd ?? row.amount_vnd, true)}${d ? ` có ${d.candidates.length} đơn ứng viên.` : ""}`}
      onClose={onClose}
      width={560}
      footer={
        <>
          <Button variant="text" onClick={onClose}>
            Huỷ
          </Button>
          <Button variant="outline" disabled={!ready} onClick={() => decide("reject")}>
            Không ghép
          </Button>
          <Button variant="primary" disabled={!ready} onClick={() => decide("confirm")}>
            Xác nhận ghép
          </Button>
        </>
      }
    >
      {list.loading && !d && <Loading />}
      {isNotImplemented(list.error) ? (
        <Alert title="Chưa xem được đơn ứng viên">
          Backend chưa mở API ứng viên ghép cho case này. <ApiGapTag />
        </Alert>
      ) : (
        list.error !== null && <ErrorAlert error={list.error} onRetry={list.reload} />
      )}
      {error !== null && <ErrorAlert error={error} />}
      {d && (
        <>
          {d.candidates.map((c) => (
            <div key={c.candidate_id} className={`candidate ${picked === c.candidate_id ? "is-selected" : ""}`} onClick={() => setPicked(c.candidate_id)}>
              <Radio name="candidate" label={`Ghép với đơn ${c.order_id}`} checked={picked === c.candidate_id} onChange={() => setPicked(c.candidate_id)} />
              <span className="t-small c-3">{c.reason}</span>
            </div>
          ))}
          <Field label="Lý do (ghi vào nhật ký)">{(id) => <Textarea id={id} value={reason} onChange={(e) => setReason(e.target.value)} />}</Field>
          <p className="t-small c-3">Phiên bản ứng viên: v{d.expected_version}. Nếu dữ liệu đổi trong lúc bạn xem, hệ thống sẽ từ chối và yêu cầu tải lại.</p>
        </>
      )}
    </Modal>
  );
}

const ELIGIBILITY: Record<EvidenceEligibility, [TagColor, string]> = {
  VERIFIED_FOR_ALLOCATION: ["success", "Đủ điều kiện"],
  CONFIRMED_MANUAL: ["success", "Đã xác nhận tay"],
  REVIEW_ONLY: ["warning", "Chỉ để xem xét"],
  INELIGIBLE: ["danger", "Không đủ điều kiện"],
  REVOKED: ["danger", "Đã thu hồi"],
};

function SourceChain({ e }: { e: EvidenceView }) {
  // Without a server-built chain, list only the references the evidence itself carries.
  const chain = e.chain ?? [
    { actor: "system" as const, text: `Nguồn ${e.filename ?? e.source_locator.source_type}`, ref: e.source_locator.source_id },
    { actor: "system" as const, text: e.source_locator.row ? `Bản ghi dòng ${e.source_locator.row}` : "Bản ghi gốc", ref: e.source_record_id },
    ...(e.canonical_entity_ids ?? []).map((id) => ({ actor: "system" as const, text: id, ref: "bản ghi chuẩn" })),
  ];
  return (
    <PanelSection title="Chuỗi nguồn">
      {chain.map((c) => (
        <Activity key={`${c.text}:${c.ref}`} actor={c.actor} initials={c.actor === "agent" ? "AI" : "HT"} text={c.text} time={c.ref} />
      ))}
    </PanelSection>
  );
}

/* Figma 3.3 — GET /runs/{id}/evidence/{evidence_id}. */
export function EvidencePage({ runId, evidenceId }: { runId: string; evidenceId: string }) {
  const ev = useApi(() => api.getEvidence(runId, evidenceId), [runId, evidenceId]);
  const e = ev.data?.evidence;
  const bound = e?.amount_bound_vnd ?? e?.capability.amount_bound_vnd;
  const revoked = e?.capability.revoked;
  return (
    <AppShell crumbs={[{ label: runId, to: runPath(runId) }, evidenceId]} active="cases" panel={e && <SourceChain e={e} />}>
      {ev.loading && !e && <Loading />}
      {ev.error !== null && <ErrorAlert error={ev.error} onRetry={ev.reload} />}
      {e && (
        <>
          <PageHeader
            title={`Chứng cứ ${e.evidence_id}`}
            subtitle={e.payment_id && e.order_id ? `Liên kết thanh toán ${e.payment_id} với đơn ${e.order_id}` : (e.canonical_entity_ids ?? []).join(" · ") || undefined}
            badge={<Tag color={ELIGIBILITY[e.eligibility][0]}>{ELIGIBILITY[e.eligibility][1]}</Tag>}
            actions={<Button onClick={() => navigate(runPath(runId, "/cases"))}>Quay lại case</Button>}
          />
          <div className="grid-2 grid-cards">
            <Card title="Khẳng định">
              <p>{e.claim}</p>
              <Descriptions
                items={[
                  ["Quan hệ", e.relation, true],
                  ["Phiên bản", String(e.evidence_version ?? "—")],
                  ["Tạo lúc", formatDateTime(e.created_at)],
                ]}
              />
            </Card>
            <Card title="Nguồn gốc">
              <Descriptions
                items={[
                  ["Tệp", e.filename ?? e.source_locator.source_id],
                  ["Sheet · dòng", `${e.source_locator.sheet ?? "—"} · ${e.source_locator.row ?? "—"}`],
                  ["Mã bản ghi", e.source_record_id, true],
                  ["SHA-256 tệp", shortHash(e.source_locator.source_hash), true],
                ]}
              />
            </Card>
          </div>
          <Card title="Phạm vi được dùng">
            <Descriptions
              items={
                [
                  ["Chi nhánh", e.branch_scope.join(", ")],
                  ["Giới hạn số tiền", e.amount_total_vnd ? `${formatVnd(bound, true)} trong tổng ${formatVnd(e.amount_total_vnd, true)} của ${e.payment_id}` : formatVnd(bound, true)],
                  ["Mục đích", e.purpose ?? ((e.capability.allowed_uses ?? []).join(", ") || "—")],
                  ["Tin cậy", revoked ? "Đã thu hồi" : e.capability.trusted ? "Có · nguồn đã xác nhận mapping" : "Không"],
                ] as [ReactNode, ReactNode][]
              }
            />
            <Alert title="Số tiền hoặc ngày trùng nhau không đủ để ghi sổ">Chứng cứ phải truy được về bản ghi gốc và quan hệ cụ thể.</Alert>
          </Card>
        </>
      )}
    </AppShell>
  );
}
