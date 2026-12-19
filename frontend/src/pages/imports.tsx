import { useEffect, useMemo, useState } from "react";
import { AppShell } from "../layout/AppShell";
import { Alert, ApiGapTag, Button, Card, Descriptions, ErrorAlert, Field, Input, Loading, Modal, PageHeader, Select, Table, Tag, Textarea, Toast } from "../components/ui";
import { api } from "../app/api";
import { useApi } from "../app/useApi";
import { useSession } from "../app/session";
import { navigate } from "../app/router";
import { describeError, formatDateTime, formatRelative, formatTime, formatVnd, isNotImplemented, MAPPING_LABEL, shortHash } from "../app/format";
import type { ConfirmMappingRequest } from "../api/types";
import type { ImportListItem, ImportSchemaPreview } from "../api/planned";
import { ActivityPanel, ListApiGap } from "./shared";
import { choicesComplete, initialChoices, toValueRules, ValueRulesCard, type ValueChoices } from "./value-rules";

type Entity = ConfirmMappingRequest["entity"];
const ENTITIES: Entity[] = ["orders", "payments", "settlement_records"];

/** Source column → canonical field ("" = ignore). An unsure proposal starts ignored so nobody confirms it by accident. */
function initialMapping(schema: ImportSchemaPreview): Record<string, string> {
  const out: Record<string, string> = Object.fromEntries(schema.detected_columns.map((c) => [c, ""]));
  for (const p of schema.proposed_mapping) if (!p.ambiguous && p.source_column in out) out[p.source_column] = p.canonical_field;
  return out;
}

function sampleOf(schema: ImportSchemaPreview, column: string): string {
  const v = schema.sample_rows.find((r) => r[column] !== null && r[column] !== undefined && r[column] !== "")?.[column];
  return v === undefined ? "—" : typeof v === "number" ? formatVnd(v) : String(v);
}

/* Figma 2.2 / 2.3 / 2.4 — metadata + schema preview; admin confirms (PUT) or rejects the mapping, others read only. */
export function ImportDetailPage({ importId, justUploaded }: { importId: string; justUploaded: boolean }) {
  const { can } = useSession();
  const isAdmin = can("admin");
  const meta = useApi(() => api.getImport(importId), [importId]);
  const m = meta.data;
  const [chosen, setEntity] = useState<Entity | "">("");
  const entity = chosen || (ENTITIES.find((e) => e === m?.entity) ?? "");
  // Wait for the metadata: a second schema load after the entity is known would wipe edits already made.
  const schema = useApi(m ? () => api.getImportSchema(importId, entity || undefined) : null, [importId, Boolean(m), entity]);
  const [mapping, setMapping] = useState<Record<string, string>>({});
  const [variant, setVariant] = useState("");
  const [choices, setChoices] = useState<ValueChoices>(() => initialChoices(null));
  const [busy, setBusy] = useState(false);
  const [rejecting, setRejecting] = useState(false);
  const [reason, setReason] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [toast, setToast] = useState<string | null>(justUploaded ? "Đã nạp tệp, đang chờ xác nhận mapping" : null);

  useEffect(() => {
    if (!schema.data) return;
    setMapping(initialMapping(schema.data));
    setChoices(initialChoices(schema.data.value_proposal));
  }, [schema.data]);
  useEffect(() => {
    if (m) setVariant((v) => v || m.schema_variant);
  }, [m]);

  const s = schema.data;
  const proposalOf = (column: string) => s?.proposed_mapping.find((p) => p.source_column === column);
  const fields = useMemo(() => (s?.canonical_fields?.length ? s.canonical_fields : [...new Set((s?.proposed_mapping ?? []).map((p) => p.canonical_field))]), [s]);
  const used = Object.values(mapping).filter(Boolean);
  const duplicate = used.length !== new Set(used).size;
  // The note is optional and a missing currency is settled in the value card.
  const missing = (s?.canonical_fields ?? []).filter((f) => !used.includes(f) && f !== "reference_note" && !(f === "currency" && s?.value_proposal));
  const values = entity ? s?.value_proposal : null;
  const undecided = values ? !choicesComplete(values, choices, entity, used) : false;
  const unsure = s?.proposed_mapping.filter((p) => p.ambiguous) ?? [];
  const columnWarnings = Object.entries(s?.warnings_by_column ?? {});

  async function confirm() {
    if (!s || !entity || busy) return;
    setBusy(true);
    setError(null);
    try {
      await api.confirmMapping(importId, {
        source_version: s.source_version,
        schema_variant: variant,
        entity,
        // Ignored columns are simply absent: the live contract rejects unknown fields.
        column_mapping: Object.fromEntries(Object.entries(mapping).flatMap(([column, field]) => (field ? [[field, column]] : []))),
        ...(values ? { value_rules: toValueRules(values, choices, entity, used) } : {}),
      });
      setToast(`Đã xác nhận mapping ${importId}`);
      meta.reload();
    } catch (err) {
      setError(err);
      if (describeError(err).status === 409) schema.reload();
    } finally {
      setBusy(false);
    }
  }

  async function reject() {
    if (busy || !reason.trim()) return;
    setBusy(true);
    setError(null);
    try {
      await api.rejectMapping(importId, reason.trim());
      setToast(`Đã từ chối mapping ${importId}`);
      meta.reload();
    } catch (err) {
      setError(err);
    } finally {
      setRejecting(false);
      setBusy(false);
    }
  }

  const editable = isAdmin && m?.mapping_status === "pending";
  const confirmed = m?.mapping_status === "confirmed";
  const rows = m?.row_count.toLocaleString("vi-VN");
  return (
    <AppShell
      crumbs={[isAdmin ? { label: "Xác nhận mapping", to: "/imports?view=mapping" } : { label: "Lịch sử nạp", to: "/imports" }, importId]}
      active={isAdmin ? "mapping" : "imports"}
      panel={m && <ActivityPanel about={m.filename} />}
    >
      {toast && <Toast onDone={() => setToast(null)}>{toast}</Toast>}
      {meta.loading && !m && <Loading />}
      {meta.error !== null && <ErrorAlert error={meta.error} onRetry={meta.reload} />}
      {m && (
        <>
          {editable ? (
            <PageHeader
              title="Xác nhận mapping"
              subtitle={`${m.filename} · ${rows} dòng · nạp bởi ${m.uploaded_by}`}
              actions={
                <>
                  <Button onClick={() => setRejecting(true)} disabled={busy}>
                    Từ chối
                  </Button>
                  <Button variant="primary" onClick={confirm} disabled={busy || !entity || duplicate || used.length === 0 || !s || missing.length > 0 || undecided}>
                    {busy ? "Đang xác nhận…" : "Xác nhận mapping"}
                  </Button>
                </>
              }
            />
          ) : (
            <PageHeader
              title={m.filename}
              subtitle={
                confirmed
                  ? `Mapping phiên bản ${m.mapping_version}${m.confirmed_by ? ` · xác nhận bởi ${m.confirmed_by} lúc ${formatTime(m.confirmed_at)}` : ""}`
                  : `Nạp lúc ${formatDateTime(m.created_at)} bởi ${m.uploaded_by}`
              }
              badge={<Tag color={MAPPING_LABEL[m.mapping_status][0]}>{m.mapping_status === "pending" ? "Chờ admin xác nhận" : MAPPING_LABEL[m.mapping_status][1]}</Tag>}
              actions={confirmed ? <Button onClick={() => navigate("/imports")}>Xem lịch sử nạp</Button> : <Button onClick={() => navigate("/imports/new")}>Nạp tệp khác</Button>}
            />
          )}
          {error !== null && <ErrorAlert error={error} />}

          {m.mapping_status === "pending" && !isAdmin && (
            <Alert title="Đang chờ admin xác nhận mapping">Bạn có thể xem cấu trúc bên dưới. Dữ liệu chưa dùng được cho run cho tới khi mapping được xác nhận.</Alert>
          )}
          {m.mapping_status === "rejected" && (
            <Alert type="error" title="Mapping bị từ chối">
              {m.rejected_reason ?? "Kiểm tra lại cấu trúc tệp rồi nạp bản mới."}
            </Alert>
          )}
          {confirmed && (
            <>
              <Alert type="success" title="Đã xác nhận mapping">
                {rows} dòng đã vào bảng {m.entity ?? "chuẩn"}. Người dùng có quyền chi nhánh tương ứng có thể chọn tệp này khi tạo run.
              </Alert>
              <Card title="Kết quả">
                <Descriptions
                  items={[
                    ["Bảng chuẩn", m.entity ?? "—", true],
                    ["Phiên bản mapping", String(m.mapping_version)],
                    ["Xác nhận bởi", m.confirmed_by ?? "—"],
                    ["Thời điểm", formatDateTime(m.confirmed_at)],
                    ["Cột bỏ qua", m.ignored_columns?.join(", ") || "—", true],
                  ]}
                />
              </Card>
            </>
          )}

          {editable && (
            <>
              <Card title="Loại dữ liệu">
                <div className="grid-2">
                  <Field label="Bảng chuẩn" hint="Một trong orders, payments, settlement_records.">
                    {(id) => (
                      <Select id={id} value={entity} onChange={(e) => setEntity(e.target.value as Entity)}>
                        {!entity && <option value="">Chọn bảng chuẩn…</option>}
                        {ENTITIES.map((e) => (
                          <option key={e}>{e}</option>
                        ))}
                      </Select>
                    )}
                  </Field>
                  <Field label="Biến thể schema">{(id) => <Input id={id} value={variant} onChange={(e) => setVariant(e.target.value)} />}</Field>
                </div>
              </Card>
              <Card title="Ghép cột" extra={unsure.length > 0 && <Tag color="warning">{unsure.length} cột chưa rõ</Tag>}>
                {schema.loading && <Loading label="Đang đọc cấu trúc…" />}
                {schema.error !== null && <ErrorAlert error={schema.error} onRetry={schema.reload} />}
                {s && (
                  <>
                    <Table
                      rowKey={(c) => c}
                      rows={s.detected_columns}
                      columns={[
                        { header: "Cột trong tệp", width: 160, mono: true, render: (c) => c },
                        { header: "Ví dụ", width: 180, render: (c) => <span title={sampleOf(s, c)}>{sampleOf(s, c)}</span> },
                        {
                          header: "Trường chuẩn",
                          render: (c) => (
                            <Select
                              aria-label={`Trường chuẩn cho ${c}`}
                              value={mapping[c] ?? ""}
                              aria-invalid={Boolean(proposalOf(c)?.ambiguous) || (Boolean(mapping[c]) && used.filter((f) => f === mapping[c]).length > 1)}
                              onChange={(e) => setMapping((prev) => ({ ...prev, [c]: e.target.value }))}
                            >
                              <option value="">Bỏ qua cột này</option>
                              {fields.map((f) => (
                                <option key={f}>{f}</option>
                              ))}
                            </Select>
                          ),
                        },
                        { header: "Tin cậy", width: 90, align: "right", render: (c) => proposalOf(c)?.confidence.toFixed(2) ?? "—" },
                      ]}
                    />
                    {duplicate && <Alert type="error" title="Một trường chuẩn đang được ghép với nhiều cột." />}
                    {missing.length > 0 && <Alert type="warning" title={`Chưa ghép: ${missing.join(", ")}`}>Chọn cột tương ứng ở bảng trên trước khi xác nhận.</Alert>}
                    {columnWarnings.map(([column, warning]) => (
                      <Alert key={column} type="warning" title={warning}>
                        Nên bỏ qua. Ghi chú trong tệp không được dùng làm rule hay chỉ dẫn cho agent.
                      </Alert>
                    ))}
                    {columnWarnings.length === 0 && s.warnings.map((w) => <Alert key={w} type="warning" title={w} />)}
                  </>
                )}
              </Card>
              {values && <ValueRulesCard proposal={values} choices={choices} entity={entity} used={used} onChange={setChoices} />}
            </>
          )}

          {!editable && !confirmed && (
            <>
              <Card title="Thông tin tệp">
                <Descriptions
                  items={[
                    ["Mã lần nạp", m.import_id, true],
                    ["Loại nguồn", m.sheet ? `${m.source_type} · sheet ${m.sheet}` : m.source_type],
                    ["Số dòng", rows],
                    ["SHA-256", shortHash(m.file_sha256), true],
                    ["Trạng thái mapping", `${m.mapping_status} · phiên bản ${m.mapping_version}`],
                  ]}
                />
              </Card>
              <Card title="Mapping đề xuất" extra={<Tag>Chỉ xem</Tag>}>
                {schema.loading && <Loading label="Đang đọc cấu trúc…" />}
                {schema.error !== null && <ErrorAlert error={schema.error} onRetry={schema.reload} />}
                {s && (
                  <Table
                    rowKey={(c) => c}
                    rows={s.detected_columns}
                    columns={[
                      { header: "Cột trong tệp", mono: true, render: (c) => c },
                      {
                        header: "Trường chuẩn",
                        mono: true,
                        render: (c) => {
                          const p = proposalOf(c);
                          return p && !p.ambiguous ? p.canonical_field : <Tag color="warning">Chưa rõ</Tag>;
                        },
                      },
                      { header: "Độ tin cậy", width: 120, align: "right", render: (c) => proposalOf(c)?.confidence.toFixed(2) ?? "—" },
                    ]}
                  />
                )}
              </Card>
            </>
          )}
        </>
      )}
      {rejecting && (
        <Modal
          title={`Từ chối mapping ${importId}`}
          subtitle="Người nạp thấy lý do của bạn và cần nạp lại tệp."
          onClose={() => setRejecting(false)}
          footer={
            <>
              <Button variant="text" onClick={() => setRejecting(false)}>
                Huỷ
              </Button>
              <Button variant="danger" onClick={reject} disabled={busy || !reason.trim()}>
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
    </AppShell>
  );
}

/* Figma 2.5 — GET /imports. Rule files are listed too; only data imports open a detail page. */
export function ImportHistoryPage({ mappingView }: { mappingView: boolean }) {
  const { can } = useSession();
  const list = useApi(() => api.listImports(mappingView ? "pending" : undefined), [mappingView]);
  const gap = isNotImplemented(list.error);
  const isRule = (r: ImportListItem) => Boolean(r.rulebook_version);
  return (
    <AppShell crumbs={["Dữ liệu", mappingView ? "Xác nhận mapping" : "Lịch sử nạp"]} active={mappingView ? "mapping" : "imports"} panel={<ActivityPanel title="Gần đây" />}>
      <PageHeader
        title={mappingView ? "Xác nhận mapping" : "Lịch sử nạp"}
        subtitle={mappingView ? "Các lần nạp đang chờ bạn xác nhận cột." : "Các lần nạp trong phạm vi chi nhánh của bạn. Tệp rule do admin nạp, áp dụng chung."}
        badge={gap && <ApiGapTag />}
        actions={
          can("admin") || can("requester") ? (
            <Button variant="primary" onClick={() => navigate("/imports/new")}>
              Nạp dữ liệu
            </Button>
          ) : undefined
        }
      />
      {list.loading && <Loading />}
      {gap && <ListApiGap what="lần nạp" endpoint="GET /api/v1/imports" lookup={<ImportLookup />} />}
      {list.error !== null && !gap && <ErrorAlert error={list.error} onRetry={list.reload} />}
      {list.data && (
        <Card plain>
          <Table
            rowKey={(r) => r.import_id}
            rows={list.data.items}
            empty={<p className="empty">{mappingView ? "Không có tệp nào chờ xác nhận." : "Chưa có lần nạp nào."}</p>}
            onRowClick={(r) => !isRule(r) && navigate(`/imports/${encodeURIComponent(r.import_id)}`)}
            columns={[
              { header: "Mã", width: 110, mono: true, render: (r) => r.import_id },
              { header: "Tệp", render: (r) => <span title={r.filename}>{r.filename}</span> },
              { header: "Loại", width: 70, render: (r) => r.source_type },
              { header: "Dòng", width: 80, align: "right", render: (r) => `${r.row_count.toLocaleString("vi-VN")}${isRule(r) ? " rule" : ""}` },
              { header: "Người nạp", width: 130, render: (r) => r.uploaded_by },
              {
                header: "Mapping",
                width: 150,
                render: (r) => (isRule(r) ? <Tag color="success">Bản {r.rulebook_version}</Tag> : <Tag color={MAPPING_LABEL[r.mapping_status][0]}>{MAPPING_LABEL[r.mapping_status][1]}</Tag>),
              },
              { header: "Thời điểm", width: 130, render: (r) => formatRelative(r.created_at) },
            ]}
          />
        </Card>
      )}
    </AppShell>
  );
}

function ImportLookup() {
  const [id, setId] = useState("");
  return (
    <form
      className="row gap-8"
      style={{ maxWidth: 520 }}
      onSubmit={(e) => {
        e.preventDefault();
        if (id.trim()) navigate(`/imports/${encodeURIComponent(id.trim())}`);
      }}
    >
      <Input placeholder="Ví dụ: imp_5b61" aria-label="Mã lần nạp" value={id} onChange={(e) => setId(e.target.value)} />
      <Button type="submit" variant="primary" disabled={!id.trim()}>
        Mở lần nạp
      </Button>
    </form>
  );
}
