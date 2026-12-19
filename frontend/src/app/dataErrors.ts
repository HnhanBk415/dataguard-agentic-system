/** Loader, scope and value errors from the API (English, code first) in words the uploader can act on. */
const FIELD: Record<string, string> = {
  order_id: "mã đơn hàng",
  branch_id: "chi nhánh",
  branch_scope: "chi nhánh",
  order_date: "ngày đặt hàng",
  occurred_at: "ngày giao dịch",
  amount_vnd: "số tiền",
  currency: "tiền tệ",
  payment_status: "trạng thái thanh toán",
  effective_status: "trạng thái giao dịch",
  provider_id: "ngân hàng",
  provider_txn_id: "mã giao dịch",
  settlement_ref: "mã bảng kê",
};

const LOAD: Record<string, string> = {
  MISSING_HEADER: "Không tìm thấy dòng tên cột. Mỗi cột có dữ liệu cần một tên ở cùng một dòng",
  DUPLICATE_HEADER: "Có hai cột trùng tên",
  ROW_WIDTH_MISMATCH: "Số ô không khớp với dòng tên cột",
  EMPTY_SOURCE: "Tệp không có dữ liệu",
  TYPE_MISMATCH: "Nội dung tệp không đúng với đuôi tệp",
  ENCODING_ERROR: "Tệp CSV cần lưu ở dạng UTF-8",
  FILE_TOO_LARGE: "Tệp quá lớn",
  TOO_MANY_ROWS: "Tệp có quá nhiều dòng",
  TOO_MANY_COLUMNS: "Tệp có quá nhiều cột",
  MALFORMED: "Tệp bị hỏng hoặc không đọc được",
};

const TEXT: [RegExp, (m: RegExpMatchArray) => string][] = [
  [/no order, payment or settlement columns/, () => "Tệp này không có dữ liệu đơn hàng, giao dịch hoặc quyết toán, nên không đối soát được"],
  [/exactly one branch column/, () => "Tệp cần đúng một cột chi nhánh, ví dụ “Chi nhánh” hoặc “ma_chi_nhanh”"],
  [/row (\d+) has no valid branch/, (m) => `Dòng ${m[1]} chưa có chi nhánh`],
  [/unknown branch/, () => "Tệp có mã chi nhánh chưa có trong hệ thống"],
  [/select one table with table_name from (.+)/, (m) => `Tệp có nhiều sheet, cần chọn một: ${m[1]}`],
];

export function dataErrorText(message: string): string {
  const value = message.match(/^(?:row (\d+), )?(\w+): INVALID_OR_MISSING/);
  if (value) return `${value[1] ? `Dòng ${value[1]}: ` : ""}${FIELD[value[2]] ?? value[2]} bị trống hoặc không đọc được theo cách đã chọn`;
  for (const [pattern, text] of TEXT) {
    const m = message.match(pattern);
    if (m) return text(m);
  }
  const code = message.match(/^([A-Z_]+): /)?.[1];
  if (!code || !LOAD[code]) return message;
  const sheet = message.match(/\[table '(.+?)'\]/)?.[1];
  const row = message.match(/\[row (\d+)\]/)?.[1];
  const where = [sheet && `sheet “${sheet}”`, row && code !== "MISSING_HEADER" && `dòng ${row}`].filter(Boolean).join(", ");
  return where ? `${LOAD[code]} (${where})` : LOAD[code];
}
