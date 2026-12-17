import { useState } from "react";
import { AppShell } from "../layout/AppShell";
import {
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
  Stat,
  Table,
  Tag,
  Textarea,
} from "../components/ui";
import { api } from "../app/api";
import { useApi } from "../app/useApi";
import { navigate } from "../app/router";
import { formatDateTime, formatVnd, shortHash } from "../app/format";
import type { DiscrepancyCaseSummary, EvidenceEligibility } from "../api/types";
import { RunLookup } from "./shared";

export function CasesLookupPage() {
  return (
    <AppShell crumbs={["Dữ liệu", "Case cần xem"]} active="cases">
      <PageHeader title="Case cần xem" subtitle="Case thuộc về từng run. Nhập mã run để xem case và chứng cứ." />
      <Card>
        <RunLookup target={(id) => `/runs/${encodeURIComponent(id)}/cases`} label="Xem case" />
      </Card>
    </AppShell>
  );
}

/* Figma 3.1 / 3.2 — GET /runs/{id}/cases; match confirmation modal. */
export function CasesPage({ runId }: { runId: string }) {
  const cases = useApi(() => api.getRunCases(runId), [runId]);
  const [selected, setSelected] = useState<DiscrepancyCaseSummary | null>(null);
  const rows = cases.data?.cases ?? [];
  const total = rows.reduce((s, c) => s + c.amount_vnd, 0);

  return (
    <AppShell crumbs={[runId, "Case"]} active="cases">
      <PageHeader
        title="Case cần xem"
        subtitle={`Run ${runId}`}
        actions={<Button onClick={() => navigate(`/runs/${encodeURIComponent(runId)}`)}>Mở run</Button>}
      />
      {cases.loading && <Loading />}
      {cases.error !== null && <ErrorAlert error={cases.error} onRetry={cases.reload} />}
      {cases.data && (
        <>
          <div className="grid-3">
            <Stat title="Case" value={rows.length} hint="trong run này" />
            <Stat title="Có chứng cứ" value={rows.filter((c) => c.evidence_ids.length).length} hint="bấm để xem nguồn gốc" tint="turquoise" />
            <Stat title="Số tiền liên quan" value={formatVnd(total, true)} hint="tổng số tiền các case" />
          </div>
          <Card plain>
            <Table
              rowKey={(c) => c.case_id}
              rows={rows}
              onRowClick={(c) =>
                c.evidence_ids[0]
                  ? navigate(`/runs/${encodeURIComponent(runId)}/evidence/${encodeURIComponent(c.evidence_ids[0])}`)
                  : setSelected(c)
              }
              empty={<p className="empty">Run này không có case.</p>}
              columns={[
                { header: "Case", width: 100, mono: true, render: (c) => c.case_id },
                { header: "Loại chênh lệch", render: (c) => c.discrepancy_type },
                { header: "Đơn", width: 80, mono: true, render: (c) => c.order_id ?? "—" },
                { header: "Thanh toán", width: 96, mono: true, render: (c) => c.payment_id ?? "—" },
                { header: "Số tiền", width: 110, align: "right", render: (c) => formatVnd(c.amount_vnd) },
                { header: "Trạng thái", width: 140, render: (c) => <Tag color="warning">{c.status}</Tag> },
                {
                  header: "",
                  width: 128,
                  render: (c) => (
                    <Button
                      variant="text"
                      onClick={(e) => {
                        e.stopPropagation();
                        setSelected(c);
                      }}
                    >
                      Xác nhận ghép
                    </Button>
                  ),
                },
              ]}
            />
          </Card>
          <p className="t-small c-3">Bấm một case để xem chứng cứ. Số tiền hoặc ngày trùng nhau không đủ để ghi sổ.</p>
        </>
      )}
      {selected && <MatchModal runId={runId} caseRow={selected} onClose={() => setSelected(null)} />}
    </AppShell>
  );
}

/* POST /runs/{id}/matches/confirm needs candidate_id + expected_version, which the case summary does not expose. */
function MatchModal({ runId, caseRow, onClose }: { runId: string; caseRow: DiscrepancyCaseSummary; onClose: () => void }) {
  const [reason, setReason] = useState("");
  return (
    <Modal
      title={`Xác nhận ghép ${caseRow.payment_id ?? caseRow.case_id}`}
      subtitle={`${caseRow.case_id} · ${formatVnd(caseRow.amount_vnd, true)} · run ${runId}`}
      onClose={onClose}
      footer={
        <>
          <Button variant="text" onClick={onClose}>
            Huỷ
          </Button>
          <Button variant="outline" disabled>
            Không ghép
          </Button>
          <Button variant="primary" disabled title="Cần API trả candidate_id và expected_version">
            Xác nhận ghép
          </Button>
        </>
      }
    >
      <Alert type="info" title="Chưa đủ dữ liệu để xác nhận">
        API xác nhận ghép cần <code className="t-mono">candidate_id</code> và <code className="t-mono">expected_version</code>, nhưng danh sách case chưa trả về các trường này. <ApiGapTag />
      </Alert>
      <Field label="Lý do (ghi vào nhật ký)">{(id) => <Textarea id={id} value={reason} onChange={(e) => setReason(e.target.value)} />}</Field>
    </Modal>
  );
}

const ELIGIBILITY: Record<EvidenceEligibility, [Parameters<typeof Tag>[0]["color"], string]> = {
  VERIFIED_FOR_ALLOCATION: ["success", "Đủ điều kiện phân bổ"],
  CONFIRMED_MANUAL: ["success", "Đã xác nhận tay"],
  REVIEW_ONLY: ["warning", "Chỉ để xem xét"],
  INELIGIBLE: ["danger", "Không đủ điều kiện"],
  REVOKED: ["danger", "Đã thu hồi"],
};

/* Figma 3.3 — GET /runs/{id}/evidence/{evidence_id}. */
export function EvidencePage({ runId, evidenceId }: { runId: string; evidenceId: string }) {
  const ev = useApi(() => api.getEvidence(runId, evidenceId), [runId, evidenceId]);
  const e = ev.data?.evidence;
  return (
    <AppShell
      crumbs={[runId, evidenceId]}
      active="cases"
      panel={
        e && (
          <PanelSection title="Chuỗi nguồn">
            <Descriptions
              items={[
                ["Nguồn", e.source_locator.source_id, true],
                ["Bản ghi", e.source_record_id, true],
                ["Thực thể", (e.canonical_entity_ids ?? []).join(", ") || "—", true],
              ]}
            />
          </PanelSection>
        )
      }
    >
      {ev.loading && <Loading />}
      {ev.error !== null && <ErrorAlert error={ev.error} onRetry={ev.reload} />}
      {e && (
        <>
          <PageHeader
            title={`Chứng cứ ${e.evidence_id}`}
            subtitle={[e.payment_id && `Thanh toán ${e.payment_id}`, e.order_id && `đơn ${e.order_id}`].filter(Boolean).join(" · ") || undefined}
            badge={<Tag color={ELIGIBILITY[e.eligibility][0]}>{ELIGIBILITY[e.eligibility][1]}</Tag>}
            actions={<Button onClick={() => navigate(`/runs/${encodeURIComponent(runId)}/cases`)}>Quay lại case</Button>}
          />
          <div className="grid-2">
            <Card title="Khẳng định">
              <p>{e.claim}</p>
              <Descriptions items={[["Quan hệ", e.relation, true], ["Phiên bản", String(e.evidence_version ?? "—")], ["Tạo lúc", formatDateTime(e.created_at)]]} />
            </Card>
            <Card title="Nguồn gốc">
              <Descriptions
                items={[
                  ["Loại nguồn", e.source_locator.source_type],
                  ["Sheet · dòng", `${e.source_locator.sheet ?? "—"} · ${e.source_locator.row ?? "—"}`],
                  ["Khoá bản ghi", e.source_locator.record_pk ?? "—", true],
                  ["SHA-256 tệp", shortHash(e.source_locator.source_hash), true],
                ]}
              />
            </Card>
          </div>
          <Card title="Phạm vi được dùng">
            <Descriptions
              items={[
                ["Chi nhánh", e.branch_scope.join(", ")],
                ["Giới hạn số tiền", formatVnd(e.amount_bound_vnd ?? e.capability.amount_bound_vnd, true)],
                ["Mục đích", (e.capability.allowed_uses ?? []).join(", ") || "—"],
                ["Tin cậy", e.capability.trusted ? "Có" : "Không"],
                ["Thu hồi", e.capability.revoked ? "Đã thu hồi" : "Không"],
              ]}
            />
            <Alert title="Số tiền hoặc ngày trùng nhau không đủ để ghi sổ">Chứng cứ phải truy được về bản ghi gốc và quan hệ cụ thể.</Alert>
          </Card>
        </>
      )}
    </AppShell>
  );
}
