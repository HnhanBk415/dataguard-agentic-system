import { Alert, Card, Checkbox, Field, Select } from "../components/ui";
import type { AmountFormat, ConfirmMappingRequest, DateFormat, ValueProposal, ValueRules } from "../api/types";

type Entity = ConfirmMappingRequest["entity"];

const AMOUNT: Record<AmountFormat, string> = {
  plain: "Chỉ có chữ số: 250000",
  dot: "Dấu chấm ngăn hàng nghìn: 250.000đ",
  comma: "Dấu phẩy ngăn hàng nghìn: 250,000 VND",
};
const DATE: Record<DateFormat, string> = {
  iso: "Đầy đủ múi giờ: 2026-12-09T09:15:00+07:00",
  ymd: "Năm-tháng-ngày, giờ Việt Nam: 2026-12-09",
  dmy: "Ngày/tháng/năm, giờ Việt Nam: 09/12/2026 là 9 tháng 12",
  mdy: "Tháng/ngày/năm, giờ Việt Nam: 12/09/2026 là 9 tháng 12",
};
const STATUS: Partial<Record<Entity, [string, string][]>> = {
  orders: [
    ["Pending", "Chưa thanh toán"],
    ["Partial", "Thanh toán một phần"],
    ["Paid", "Đã thanh toán"],
    ["Review", "Cần xem lại"],
    ["Reversed", "Đã hoàn tiền"],
  ],
  payments: [
    ["Confirmed", "Thành công"],
    ["Pending", "Đang xử lý"],
    ["Reversed", "Đã hoàn tiền"],
  ],
};

/** What the admin has settled so far. "" = still undecided, so the mapping cannot be confirmed. */
export interface ValueChoices {
  amount: AmountFormat | "";
  date: DateFormat | "";
  status: Record<string, string>;
  assumeVnd: boolean;
  skipTotals: boolean;
}

export const initialChoices = (p: ValueProposal | null | undefined): ValueChoices => ({
  amount: p?.amount_format ?? "",
  date: p?.date_format ?? "",
  status: Object.fromEntries(Object.entries(p?.status_values ?? {}).map(([raw, s]) => [raw, s ?? ""])),
  assumeVnd: false,
  skipTotals: false,
});

const hasDate = (entity: Entity | "") => entity === "orders" || entity === "payments";
const needsCurrency = (entity: Entity | "", used: string[]) => hasDate(entity) && !used.includes("currency");

export function choicesComplete(p: ValueProposal, c: ValueChoices, entity: Entity | "", used: string[]): boolean {
  return (
    c.amount !== "" &&
    (!hasDate(entity) || c.date !== "") &&
    Object.values(c.status).every(Boolean) &&
    (!needsCurrency(entity, used) || c.assumeVnd) &&
    (p.total_rows.length === 0 || c.skipTotals)
  );
}

/** Undefined when the file is already canonical, so the request stays as it always was. */
export function toValueRules(p: ValueProposal, c: ValueChoices, entity: Entity | "", used: string[]): ValueRules | undefined {
  const rules: ValueRules = {
    amount_format: c.amount || "plain",
    date_format: c.date || "iso",
    status_map: c.status,
    default_currency: needsCurrency(entity, used) && c.assumeVnd ? "VND" : null,
    skipped_rows: c.skipTotals ? p.total_rows : [],
  };
  const canonical = rules.amount_format === "plain" && rules.date_format === "iso" && !Object.keys(c.status).length && !rules.default_currency && !rules.skipped_rows.length;
  return canonical ? undefined : rules;
}

export function ValueRulesCard({ proposal: p, choices: c, entity, used, onChange }: { proposal: ValueProposal; choices: ValueChoices; entity: Entity | ""; used: string[]; onChange: (next: ValueChoices) => void }) {
  const dateUnsure = hasDate(entity) && !p.date_format;
  return (
    <Card title="Cách đọc dữ liệu">
      <p className="c-3">Hệ thống chỉ đề xuất. Chọn sai sẽ làm sai số tiền hoặc ngày, nên hãy so với tệp gốc.</p>
      <div className="grid-2">
        <Field label="Số tiền">
          {(id) => (
            <Select id={id} value={c.amount} aria-invalid={!c.amount} onChange={(e) => onChange({ ...c, amount: e.target.value as AmountFormat })}>
              {!c.amount && <option value="">Chọn cách ghi…</option>}
              {Object.entries(AMOUNT).map(([v, label]) => (
                <option key={v} value={v}>
                  {label}
                </option>
              ))}
            </Select>
          )}
        </Field>
        {hasDate(entity) && (
          <Field label="Ngày">
            {(id) => (
              <Select id={id} value={c.date} aria-invalid={!c.date} onChange={(e) => onChange({ ...c, date: e.target.value as DateFormat })}>
                {!c.date && <option value="">Chọn thứ tự ngày…</option>}
                {Object.entries(DATE).map(([v, label]) => (
                  <option key={v} value={v}>
                    {label}
                  </option>
                ))}
              </Select>
            )}
          </Field>
        )}
        {Object.keys(c.status).map((raw) => (
          <Field key={raw} label={`Trạng thái “${raw}”`}>
            {(id) => (
              <Select id={id} value={c.status[raw]} aria-invalid={!c.status[raw]} onChange={(e) => onChange({ ...c, status: { ...c.status, [raw]: e.target.value } })}>
                {!c.status[raw] && <option value="">Chọn nghĩa…</option>}
                {(STATUS[entity || "orders"] ?? []).map(([v, label]) => (
                  <option key={v} value={v}>
                    {label}
                  </option>
                ))}
              </Select>
            )}
          </Field>
        ))}
      </div>
      {dateUnsure && !c.date && (
        <Alert type="warning" title="Chưa rõ thứ tự ngày và tháng">
          Các ngày trong tệp đọc được theo cả hai cách, hoặc có ngày không đọc được.
        </Alert>
      )}
      {needsCurrency(entity, used) && <Checkbox label="Tệp không có cột tiền tệ: mọi số tiền là VND" checked={c.assumeVnd} onChange={(v) => onChange({ ...c, assumeVnd: v })} />}
      {p.total_rows.length > 0 && <Checkbox label={`Bỏ qua dòng tổng cộng (dòng ${p.total_rows.join(", ")})`} checked={c.skipTotals} onChange={(v) => onChange({ ...c, skipTotals: v })} />}
    </Card>
  );
}
