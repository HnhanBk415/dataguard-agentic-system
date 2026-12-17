import { useEffect, useMemo, useRef, useState, type DragEvent } from "react";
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
  PageHeader,
  PanelSection,
  Select,
  Table,
  Tag,
  Textarea,
  Toast,
} from "../components/ui";
import { Icon } from "../components/Icon";
import { api } from "../app/api";
import { useApi } from "../app/useApi";
import { useSession } from "../app/session";
import { navigate } from "../app/router";
import { describeError, formatDateTime, shortHash } from "../app/format";
import type { ConfirmMappingRequest, ImportMetadataResponse, ImportSourceType } from "../api/types";
import { ListApiGap } from "./shared";

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} byte`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

const SOURCE_BY_EXT: Record<string, ImportSourceType> = {
  csv: "csv",
  xlsx: "xlsx",
  sqlite: "sqlite",
  db: "sqlite",
  sqlite3: "sqlite",
};

const MAPPING_TAG: Record<ImportMetadataResponse["mapping_status"], [Parameters<typeof Tag>[0]["color"], string]> = {
  pending: ["warning", "Chờ admin xác nhận"],
  confirmed: ["success", "Đã xác nhận"],
  rejected: ["danger", "Bị từ chối"],
};

export function MappingTag({ status }: { status: ImportMetadataResponse["mapping_status"] }) {
  const [color, label] = MAPPING_TAG[status];
  return <Tag color={color}>{label}</Tag>;
}

function UploadSteps() {
  return (
    <PanelSection title="Sau khi bấm Nạp">
      {[
        ["1. Lưu bản gốc + SHA-256", "Tệp đã nạp trước đó sẽ mở lại lần nạp cũ"],
        ["2. Kiểm tra cấu trúc", "Sai cột hoặc kiểu báo 422"],
        ["3. Admin xác nhận mapping", "Sau đó mới tạo run được"],
      ].map(([a, b]) => (
        <div key={a} className="stack gap-2">
          <span>{a}</span>
          <span className="t-small c-3">{b}</span>
        </div>
      ))}
    </PanelSection>
  );
}

/* Figma 2.1 — POST /imports (file, source_type, table_name). Branch is read from the file server-side. */
export function UploadPage() {
  const [file, setFile] = useState<File | null>(null);
  const [sourceType, setSourceType] = useState<ImportSourceType>("csv");
  const [tableName, setTableName] = useState("");
  const [over, setOver] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  function pick(f: File | null) {
    setFile(f);
    setError(null);
    const ext = f?.name.split(".").pop()?.toLowerCase() ?? "";
    if (SOURCE_BY_EXT[ext]) setSourceType(SOURCE_BY_EXT[ext]);
  }

  function onDrop(e: DragEvent) {
    e.preventDefault();
    setOver(false);
    pick(e.dataTransfer.files[0] ?? null);
  }

  async function submit() {
    if (!file || busy) return;
    setBusy(true);
    setError(null);
    try {
      const res = await api.uploadImport(file, sourceType, tableName.trim() || undefined);
      navigate(`/imports/${encodeURIComponent(res.import_id)}?uploaded=1`);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  const needsTable = sourceType !== "csv";
  return (
    <AppShell crumbs={["Dữ liệu", "Nạp dữ liệu"]} active="upload" panel={<UploadSteps />}>
      <PageHeader
        title="Nạp dữ liệu mới"
        subtitle="Tệp gốc được giữ nguyên. Admin xác nhận mapping trước khi dữ liệu dùng được cho run."
        actions={
          <>
            <Button onClick={() => pick(null)} disabled={!file || busy}>
              Huỷ
            </Button>
            <Button variant="primary" onClick={submit} disabled={!file || busy}>
              {busy ? "Đang nạp…" : "Nạp dữ liệu"}
            </Button>
          </>
        }
      />
      {error !== null && <ErrorAlert error={error} />}

      <div
        className={`dropzone ${over ? "is-over" : ""} ${error ? "is-error" : ""}`}
        role="button"
        tabIndex={0}
        onClick={() => inputRef.current?.click()}
        onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && inputRef.current?.click()}
        onDragOver={(e) => {
          e.preventDefault();
          setOver(true);
        }}
        onDragLeave={() => setOver(false)}
        onDrop={onDrop}
      >
        <Icon name="upload" size={24} />
        <span className="t-h3">{file ? file.name : over ? "Thả tệp để tải lên" : "Kéo thả tệp vào đây hoặc bấm để chọn"}</span>
        <span className="t-small c-3">{file ? formatSize(file.size) : "CSV, XLSX hoặc SQLite"}</span>
        <input
          ref={inputRef}
          type="file"
          accept=".csv,.xlsx,.sqlite,.sqlite3,.db"
          onChange={(e) => pick(e.target.files?.[0] ?? null)}
        />
      </div>

      <Card title="Đọc tệp">
        <div className="grid-2">
          <Field label="Loại nguồn" hint="Tự nhận theo đuôi tệp.">
            {(id) => (
              <Select id={id} value={sourceType} onChange={(e) => setSourceType(e.target.value as ImportSourceType)}>
                <option value="csv">CSV (.csv)</option>
                <option value="xlsx">Excel (.xlsx)</option>
                <option value="sqlite">SQLite (.sqlite)</option>
              </Select>
            )}
          </Field>
          <Field label={needsTable ? "Sheet / bảng cần nạp" : "Sheet / bảng"} hint={needsTable ? "Để trống nếu tệp chỉ có một bảng." : "Không dùng cho CSV."}>
            {(id) => <Input id={id} value={tableName} disabled={!needsTable} placeholder="Settlements" onChange={(e) => setTableName(e.target.value)} />}
          </Field>
        </div>
      </Card>

      <Card title="Ghi chú cho lần nạp" extra={<ApiGapTag />}>
        <p className="t-small c-3">
          Giúp người duyệt biết dữ liệu này là gì. POST /imports chưa nhận các trường này nên chưa được gửi đi. Agent không đọc ghi chú như mệnh lệnh.
        </p>
        <Field label="Mô tả">{(id) => <Textarea id={id} disabled placeholder="Ví dụ: sao kê settlement tháng 11 từ cổng thanh toán" />}</Field>
        <div className="grid-2">
          <Field label="Đối tác / nguồn">{(id) => <Input id={id} disabled placeholder="VNPay" />}</Field>
          <Field label="Kỳ dữ liệu">{(id) => <Input id={id} disabled placeholder="01/11/2026 – 30/11/2026" />}</Field>
        </div>
      </Card>
    </AppShell>
  );
}

/* Figma 2.2 / 2.3 / 2.4 — metadata + schema preview; admin confirms mapping (PUT), others read-only. */
export function ImportDetailPage({ importId, justUploaded }: { importId: string; justUploaded: boolean }) {
  const { can } = useSession();
  const isAdmin = can("admin");
  const meta = useApi(() => api.getImport(importId), [importId]);
  const [entity, setEntity] = useState<ConfirmMappingRequest["entity"] | "">("");
  const schema = useApi(() => api.getImportSchema(importId, entity || undefined), [importId, entity]);
  const [mapping, setMapping] = useState<Record<string, string>>({});
  const [variant, setVariant] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [toast, setToast] = useState<string | null>(justUploaded ? "Đã nạp tệp, đang chờ xác nhận mapping" : null);

  useEffect(() => {
    if (schema.data) {
      setMapping(Object.fromEntries(schema.data.proposed_mapping.map((p) => [p.canonical_field, p.source_column])));
    }
  }, [schema.data]);
  useEffect(() => {
    if (meta.data && !variant) setVariant(meta.data.schema_variant);
  }, [meta.data, variant]);

  const columns = schema.data?.detected_columns ?? [];
  const duplicate = useMemo(() => {
    const used = Object.values(mapping).filter(Boolean);
    return used.length !== new Set(used).size;
  }, [mapping]);

  async function confirm() {
    if (!schema.data || !entity || busy) return;
    setBusy(true);
    setError(null);
    try {
      const res = await api.confirmMapping(importId, {
        source_version: schema.data.source_version,
        schema_variant: variant,
        entity,
        column_mapping: Object.fromEntries(Object.entries(mapping).filter(([, v]) => v)),
      });
      setToast(`Đã xác nhận mapping phiên bản ${res.mapping_version}`);
      meta.reload();
    } catch (err) {
      setError(err);
      if (describeError(err).status === 409) schema.reload();
    } finally {
      setBusy(false);
    }
  }

  const m = meta.data;
  const editable = isAdmin && m?.mapping_status === "pending";
  return (
    <AppShell
      crumbs={[isAdmin ? "Xác nhận mapping" : "Lịch sử nạp", importId]}
      active={isAdmin ? "mapping" : "imports"}
      panel={
        m && (
          <PanelSection title="Thông tin">
            <Descriptions items={[["Người nạp", m.uploaded_by], ["Thời điểm", formatDateTime(m.created_at)]]} />
          </PanelSection>
        )
      }
    >
      {toast && <Toast onDone={() => setToast(null)}>{toast}</Toast>}
      {meta.loading && <Loading />}
      {meta.error !== null && <ErrorAlert error={meta.error} onRetry={meta.reload} />}
      {m && (
        <>
          <PageHeader
            title={m.filename}
            subtitle={`Nạp bởi ${m.uploaded_by} · ${formatDateTime(m.created_at)}`}
            badge={<MappingTag status={m.mapping_status} />}
            actions={
              editable ? (
                <Button variant="primary" onClick={confirm} disabled={busy || !entity || duplicate || !schema.data}>
                  {busy ? "Đang xác nhận…" : "Xác nhận mapping"}
                </Button>
              ) : (
                <Button onClick={() => navigate("/imports/new")}>Nạp tệp khác</Button>
              )
            }
          />
          {m.mapping_status === "pending" && !isAdmin && (
            <Alert type="info" title="Đang chờ admin xác nhận mapping">
              Bạn có thể xem cấu trúc bên dưới. Dữ liệu chưa dùng được cho run cho tới khi mapping được xác nhận.
            </Alert>
          )}
          {m.mapping_status === "confirmed" && (
            <Alert type="success" title={`Đã xác nhận mapping phiên bản ${m.mapping_version}`}>
              {m.row_count} dòng đã vào bảng chuẩn và dùng được khi tạo run.
            </Alert>
          )}
          {error !== null && <ErrorAlert error={error} />}

          <Card title="Thông tin tệp">
            <Descriptions
              items={[
                ["Mã lần nạp", m.import_id, true],
                ["Loại nguồn", m.source_type],
                ["Số dòng", m.row_count.toLocaleString("vi-VN")],
                ["SHA-256", shortHash(m.file_sha256), true],
                ["Biến thể schema", m.schema_variant, true],
                ["Phiên bản mapping", String(m.mapping_version)],
              ]}
            />
          </Card>

          <Card title={editable ? "Ghép cột" : "Mapping đề xuất"} extra={editable ? undefined : <Tag>Chỉ xem</Tag>}>
            {editable && (
              <div className="grid-2">
                <Field label="Bảng chuẩn" hint="Một trong orders, payments, settlement_records.">
                  {(id) => (
                    <Select id={id} value={entity} onChange={(e) => setEntity(e.target.value as ConfirmMappingRequest["entity"])}>
                      <option value="">Chọn bảng chuẩn…</option>
                      <option value="orders">orders</option>
                      <option value="payments">payments</option>
                      <option value="settlement_records">settlement_records</option>
                    </Select>
                  )}
                </Field>
                <Field label="Biến thể schema">{(id) => <Input id={id} value={variant} onChange={(e) => setVariant(e.target.value)} />}</Field>
              </div>
            )}
            {schema.loading && <Loading label="Đang đọc cấu trúc…" />}
            {schema.error !== null && <ErrorAlert error={schema.error} onRetry={schema.reload} />}
            {schema.data && (
              <>
                {schema.data.warnings.map((w) => (
                  <Alert key={w} type="warning" title={w} />
                ))}
                <Table
                  rowKey={(r) => r.canonical_field}
                  rows={schema.data.proposed_mapping}
                  columns={[
                    { header: "Trường chuẩn", mono: true, render: (r) => r.canonical_field },
                    {
                      header: "Cột trong tệp",
                      render: (r) =>
                        editable ? (
                          <Select
                            aria-label={`Cột cho ${r.canonical_field}`}
                            value={mapping[r.canonical_field] ?? ""}
                            aria-invalid={r.ambiguous}
                            onChange={(e) => setMapping((prev) => ({ ...prev, [r.canonical_field]: e.target.value }))}
                          >
                            <option value="">Bỏ qua</option>
                            {columns.map((c) => (
                              <option key={c} value={c}>
                                {c}
                              </option>
                            ))}
                          </Select>
                        ) : (
                          <span className="t-mono">{r.source_column}</span>
                        ),
                    },
                    {
                      header: "Tin cậy",
                      width: 120,
                      align: "right",
                      render: (r) => (r.ambiguous ? <Tag color="warning">Chưa rõ · {r.confidence.toFixed(2)}</Tag> : r.confidence.toFixed(2)),
                    },
                  ]}
                />
                {duplicate && <Alert type="error" title="Một cột trong tệp đang được ghép cho nhiều trường chuẩn." />}
                <Alert type="info" title="Văn bản tự do trong tệp không được dùng làm rule hay chỉ dẫn cho agent." />
              </>
            )}
          </Card>
        </>
      )}
    </AppShell>
  );
}

/* Figma 2.5 — needs GET /imports (list). Offer lookup by ID meanwhile. */
export function ImportHistoryPage({ mappingView }: { mappingView: boolean }) {
  const { can } = useSession();
  return (
    <AppShell crumbs={["Dữ liệu", mappingView ? "Xác nhận mapping" : "Lịch sử nạp"]} active={mappingView ? "mapping" : "imports"}>
      <PageHeader
        title={mappingView ? "Xác nhận mapping" : "Lịch sử nạp"}
        subtitle="Các lần nạp trong phạm vi chi nhánh của bạn."
        badge={<ApiGapTag />}
        actions={
          can("admin") || can("requester") ? (
            <Button variant="primary" onClick={() => navigate("/imports/new")}>
              Nạp dữ liệu
            </Button>
          ) : undefined
        }
      />
      <ListApiGap what="lần nạp" endpoint="GET /api/v1/imports" lookup={<ImportLookup />} />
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
