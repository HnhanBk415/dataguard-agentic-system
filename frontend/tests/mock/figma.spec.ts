import { expect, test, type Page } from "@playwright/test";

const RUN = "/runs/run_7f3a2c";

async function login(page: Page, username: string, route = "/") {
  await page.goto(`/#${route}`);
  await page.getByLabel("Tên đăng nhập").fill(username);
  await page.getByLabel("Mật khẩu", { exact: true }).fill("dataguard-demo-2026");
  await page.getByRole("button", { name: "Đăng nhập", exact: true }).click();
  await expect(page.getByRole("button", { name: "Đăng xuất" })).toBeVisible();
}
/** Change screen inside the same page: the mock keeps its state in memory. */
const go = (page: Page, route: string) => page.evaluate((r) => void (window.location.hash = r), route);
const step = (page: Page, name: string) => page.getByRole("navigation", { name: "Các bước của run" }).getByRole("button", { name: new RegExp(`\\d ?${name}$`) }).click();

test.beforeEach(({ page }) => {
  page.on("pageerror", (err) => {
    throw err;
  });
});

const say = async (page: Page, text: string, file?: string) => {
  if (file) await page.getByLabel("Chọn tệp").setInputFiles({ name: file, mimeType: "application/octet-stream", buffer: Buffer.from("x") });
  await page.getByLabel("Tin nhắn").fill(text);
  await page.getByLabel("Tin nhắn").press("Enter");
  await expect(page.locator(".chat__bubble").last()).toHaveText(text);
  await expect(page.getByText(/^Đang (trả lời|đọc tệp)…$/)).toHaveCount(0);
};

test("intake chat is free-form: questions, typed answers, corrections, then import and run form", async ({ page }) => {
  await login(page, "accountant_a", "/imports/new");
  const submit = page.getByRole("button", { name: "Nạp dữ liệu" });
  await say(page, "Đối soát settlement tháng 11 của VNPay, phân bổ thanh toán còn treo.");
  await expect(page.getByText("Bạn gửi giúp tôi tệp cần đối soát")).toBeVisible();
  await say(page, "Tệp đây.", "settlements_dec.xlsx");
  await expect(page.getByText("A · từ cột branch_id")).toBeVisible();
  await expect(page.getByRole("button", { name: "Chưa chắc" })).toBeVisible();
  // Ignore the suggested answers and ask something else first.
  await say(page, "Sao chỉ có 412 dòng?");
  await expect(page.getByText("Hai sheet còn lại là bảng tổng hợp")).toBeVisible();
  await expect(page.getByRole("button", { name: "Chưa chắc" })).toHaveCount(0);
  await say(page, "Sửa số tiền đơn A101 thành 0 giúp tôi");
  await expect(page.getByText("Tôi chỉ đọc được dữ liệu")).toBeVisible();
  await expect(submit).toBeDisabled();
  await say(page, "Hai hệ thống độc lập: cổng VNPay và phần mềm bán hàng.");
  await expect(page.getByText("Chờ nạp")).toBeVisible();
  // Still editable after the recap; only the newest recap shows the cards.
  await say(page, "Bỏ qua đơn A108.");
  await expect(page.getByText("Chờ nạp")).toHaveCount(1);
  await expect(page.locator(".chat__part").last()).toContainText("Bỏ qua đơn A108.");
  await submit.click();
  await expect(page.getByText("Chờ admin xác nhận", { exact: true })).toBeVisible();

  await go(page, "/runs/new");
  await expect(page.getByLabel("Yêu cầu cho agent")).toHaveValue(/Đối soát settlement tháng 11.*Bỏ qua đơn A108/);
  await expect(page.getByLabel("Từ ngày")).toHaveValue("2026-11-01");
  // The new file is not confirmed yet, so it cannot be picked.
  await expect(page.getByText("chưa được xác nhận mapping")).toBeVisible();
  await page.getByLabel(/orders_nov_branch_a\.csv/).check();
  await page.getByRole("button", { name: "Tạo run", exact: true }).click();
  await expect(page.getByText("Hệ thống đang chuẩn bị run")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Đối soát settlement tháng 11" })).toBeVisible();
});

test("intake chat: a suggested answer works, a duplicate file is refused, and history reopens", async ({ page }) => {
  await login(page, "accountant_a", "/imports/new");
  await say(page, "Đối soát giúp tôi", "orders_branch_b.csv");
  await expect(page.getByText("bạn chỉ có quyền chi nhánh A")).toBeVisible();
  await say(page, "Đối soát tệp này", "settlements_nov.xlsx");
  await page.getByRole("button", { name: "Hai hệ thống độc lập" }).click();
  await expect(page.getByRole("button", { name: "Hai hệ thống độc lập" })).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: "Nạp dữ liệu" }).click();
  await expect(page.getByText("Tệp này đã được nạp trước đó")).toBeVisible();

  await page.getByRole("button", { name: "Chat mới" }).click();
  await expect(page.locator(".chat__bubble")).toHaveCount(0);
  await expect(page.getByText("Tệp này đã được nạp trước đó")).toHaveCount(0);
  await page.getByRole("link", { name: /Đối soát giúp tôi/ }).click();
  await expect(page.locator(".chat__bubble")).toHaveCount(3);
  await say(page, "Viết email cho sếp giúp tôi");
  await expect(page.getByText("Tôi chỉ hỗ trợ nạp và đối soát dữ liệu")).toBeVisible();
});

test("admin confirms a mapping with the unsure column ignored", async ({ page }) => {
  await login(page, "admin", "/imports/imp_5b61");
  await expect(page.getByLabel("Trường chuẩn cho note")).toHaveValue("");
  await page.getByLabel("Trường chuẩn cho note").selectOption("payment_id");
  await expect(page.getByRole("button", { name: "Xác nhận mapping" })).toBeDisabled();
  await page.getByLabel("Trường chuẩn cho note").selectOption("");
  await page.getByRole("button", { name: "Xác nhận mapping" }).click();
  await expect(page.getByText("412 dòng đã vào bảng settlement_records")).toBeVisible();
});

test("core demo: every stage shows the stored result and the replay follows the trace", async ({ page }) => {
  await login(page, "accountant_a", `${RUN}/reconciliation`);
  await expect(page.getByText("Kết quả so khớp 8 đơn còn treo")).toBeVisible();
  await expect(page.getByText("Lệch 15.000")).toBeVisible();

  await step(page, "Kế hoạch");
  await expect(page.getByText("Chưa chạy", { exact: true })).toHaveCount(4);
  await step(page, "Kiểm tra quyền");
  await expect(page.getByText("SAT · có vượt")).toBeVisible();

  await step(page, "Mô phỏng");
  await expect(page.getByText("Dừng ở bước 3 / 5")).toBeVisible();
  await expect(page.getByText("Vượt 150.000", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Chạy lại" }).click();
  const next = page.getByRole("button", { name: "Bước tiếp theo" });
  for (const n of [1, 2, 3]) {
    await expect(page.getByText(`Đang chạy bước ${n} / 5`)).toBeVisible();
    await expect(page.getByText("Mô phỏng v1: P100 vượt 150.000")).toHaveCount(0);
    await next.click();
  }
  await expect(page.getByText("Dừng ở bước 3 / 5")).toBeVisible();

  await page.getByRole("button", { name: "Sửa kế hoạch" }).last().click();
  await expect(page.getByText("ADJUST · sửa về đúng 430.000 phải thu")).toBeVisible();
  await expect(page.getByText("2.900.000 / 2.750.000 ₫")).toBeVisible();
  await page.getByRole("button", { name: "Mô phỏng lại v2" }).click();
  await expect(page.getByText("Đạt 4 / 5 · 1 chờ người")).toBeVisible();
  await page.getByRole("button", { name: "Gửi duyệt" }).click();
  await expect(page.getByText("Gói gửi duyệt")).toBeVisible();
  await expect(page.getByRole("button", { name: "Duyệt gói này" })).toHaveCount(0);
});

test("approver approves and commits; the report reads from the ledger", async ({ page }) => {
  await login(page, "manager_a", "/inbox");
  await page.getByRole("row", { name: /run_7f3a2c/ }).click();
  await expect(page.getByText("Thay đổi sẽ ghi (9)")).toBeVisible();
  await expect(page.getByText("A101–A103")).toBeVisible();
  await page.getByRole("button", { name: "Duyệt gói này" }).click();
  await expect(page.getByText("17/12/2026 22:52")).toBeVisible();
  await page.getByRole("button", { name: "Ghi sổ" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("41 → 42")).toBeVisible();
  await dialog.getByRole("button", { name: "Ghi sổ" }).click();
  await expect(page.getByText("rcpt_31a9")).toBeVisible();
  await page.getByRole("button", { name: "Xem báo cáo" }).click();
  await expect(page.getByText("Theo sổ đã ghi")).toBeVisible();
  await expect(page.getByText("4.100.000 ₫")).toBeVisible();
});

test("rejecting needs a reason and typing keeps focus in the field", async ({ page }) => {
  await login(page, "manager_a", `${RUN}/approval`);
  await page.getByRole("button", { name: "Từ chối" }).click();
  const confirm = page.getByRole("dialog").getByRole("button", { name: "Từ chối" });
  await expect(confirm).toBeDisabled();
  await page.getByLabel("Lý do từ chối").pressSequentially("Cần đối chiếu thêm");
  await expect(page.getByLabel("Lý do từ chối")).toHaveValue("Cần đối chiếu thêm");
  await confirm.click();
  await expect(page.getByText("Run bị từ chối")).toBeVisible();
});

test("ambiguous case is confirmed with a candidate and a reason", async ({ page }) => {
  await login(page, "accountant_a", `${RUN}/cases`);
  await page.getByRole("row", { name: /CASE-032/ }).click();
  const ok = page.getByRole("button", { name: "Xác nhận ghép", exact: true });
  await page.getByLabel("Ghép với đơn A105").check();
  await expect(ok).toBeDisabled();
  await page.getByLabel("Lý do (ghi vào nhật ký)").fill('Nội dung chuyển khoản ghi "TT A105".');
  await ok.click();
  await expect(page.getByText("chứng cứ ev_8816")).toBeVisible();
});

test("other run states and activation", async ({ page }) => {
  await page.goto("/#/activate");
  await page.getByLabel("Mã mời").fill("INV-7Q2K-91");
  await page.getByLabel("Tên đăng nhập").fill("accountant_c");
  await page.getByLabel("Mật khẩu mới").fill("matkhau-dai-10");
  await page.getByLabel("Nhập lại mật khẩu").fill("matkhau-dai-10");
  const activate = page.getByRole("button", { name: "Kích hoạt tài khoản" });
  await activate.click();
  await expect(page.getByText("Mã mời đã hết hạn hoặc đã được dùng")).toBeVisible();
  await page.getByLabel("Mã mời").fill("INV-1111-11");
  await activate.click();
  await expect(page.getByRole("heading", { name: "Tài khoản đã sẵn sàng" })).toBeVisible();

  await login(page, "accountant_a");
  for (const [route, text] of [
    ["/runs/run_5d02", "Không tìm được kế hoạch hợp lệ"],
    ["/runs/run_7f40", "Chưa rõ: tháng 10 hay tháng 11/2026?"],
    ["/runs/run_4c77", "3.750.000"],
    ["/runs/run_5d02/report", "Chỉ mô phỏng"],
    ["/runs/unknown", "Không tìm thấy hoặc ngoài phạm vi của bạn"],
    ["/inbox", "Bạn không có quyền xem trang này"],
  ]) {
    await go(page, route);
    await expect(page.getByText(text).first()).toBeVisible();
  }
});
