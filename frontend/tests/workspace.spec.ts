import { expect, test, type Page } from "@playwright/test";

async function login(page: Page, route: string, username = "accountant_a") {
  await page.goto(`/#${route}`);
  await expect(page.getByRole("button", { name: "Đăng nhập", exact: true })).toBeVisible();
  await page.getByLabel("Tên đăng nhập").fill(username);
  await page.getByLabel("Mật khẩu", { exact: true }).fill("dataguard-demo-2026");
  await page.getByRole("button", { name: "Đăng nhập", exact: true }).click();
  await expect(page.getByRole("button", { name: "Đăng xuất" })).toBeVisible();
}

test("production preview authenticates against the local API", async ({ page }) => {
  await login(page, "/");
  await expect(page.getByRole("heading", { name: "Tổng quan" })).toBeVisible();
});

test("intake preserves the message, file preview and reply after reopening", async ({ page }) => {
  await login(page, "/imports/new");
  const query = "Đối soát đơn hàng tháng 11 chi nhánh A";
  await page.getByLabel("Chọn tệp").setInputFiles({
    name: "orders_chat.csv",
    mimeType: "text/csv",
    buffer: Buffer.from("order_id,branch_id,order_date,amount_vnd\nA901,A,2026-11-15,500000\n"),
  });
  await page.getByLabel("Tin nhắn").fill(query);
  await page.getByLabel("Tin nhắn").press("Enter");
  await expect(page.getByText(/Tôi đã đọc 1 tệp/)).toBeVisible();
  await page.reload();
  await expect(page.locator(".chat__bubble")).toHaveText(query);
  await expect(page.locator(".chat__facts")).toContainText("orders_chat.csv");
  const submit = page.getByRole("button", { name: "Nạp dữ liệu", exact: true });
  await expect(submit).toBeDisabled();
  await page.getByRole("button", { name: "Hai hệ thống độc lập" }).click();
  await expect(page.locator(".chat__part").last()).toContainText(query);
  await expect(submit).toBeEnabled();
});

test("login restores the full mapping link", async ({ page }) => {
  const route = "/imports?view=mapping&source=a%26b";
  await login(page, route, "admin");
  await expect(page).toHaveURL(`/#${route}`);
  await expect(page.getByRole("heading", { name: "Xác nhận mapping" })).toBeVisible();
});

test("a requester can navigate and dismiss the menu on mobile", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await login(page, "/");
  const toggle = page.getByRole("button", { name: "Menu điều hướng" });
  const nav = page.getByRole("navigation");
  await toggle.click();
  await expect(nav.getByRole("link", { name: "Hộp duyệt" })).toHaveCount(0);
  await nav.getByRole("link", { name: "Nạp dữ liệu" }).focus();
  await page.keyboard.press("Escape");
  await expect(toggle).toBeFocused();
  await expect(nav).toBeHidden();
  await toggle.click();
  await nav.getByRole("link", { name: "Nạp dữ liệu" }).click();
  await expect(page.getByRole("heading", { name: "Nạp dữ liệu mới" })).toBeVisible();
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
});

for (const [end, next] of [["2026-11-30", "2026-12-01"], ["2024-02-29", "2024-03-01"], ["2026-12-31", "2027-01-01"]]) {
  test(`run includes the entire business day ${end}`, async ({ page }) => {
    await login(page, "/runs/new");
    // Capture the form payload without starting a reconciliation run.
    await page.route("**/api/v1/runs", (route) => route.abort());
    await page.locator("textarea").fill("Đối soát chi nhánh A");
    await page.getByLabel("Từ ngày").fill(end);
    await page.getByLabel("Đến hết ngày").fill(end);
    const request = page.waitForRequest((r) => r.method() === "POST" && r.url().endsWith("/api/v1/runs"));
    await page.getByRole("button", { name: "Tạo run", exact: true }).click();
    expect((await request).postDataJSON()).toMatchObject({
      date_start: `${end}T00:00:00+07:00`,
      date_end_exclusive: `${next}T00:00:00+07:00`,
    });
  });
}

test("files sent in the chat go through mapping, run, approval and commit", async ({ page }) => {
  test.setTimeout(90_000);
  page.on("pageerror", (err) => {
    throw err;
  });
  const missing: string[] = [];
  page.on("response", (r) => {
    if ([404, 405, 501].includes(r.status())) missing.push(`${r.status()} ${r.url()}`);
  });
  const raw = "../datasets/minimart_001/raw/";
  const submit = page.getByRole("button", { name: "Nạp dữ liệu", exact: true });
  await login(page, "/imports/new");
  const box = page.getByLabel("Tin nhắn", { exact: true });
  await box.fill("Đối soát chi nhánh A ngày 9/12");
  await box.press("Enter");
  await expect(page.locator(".chat__bubble")).toHaveText("Đối soát chi nhánh A ngày 9/12");
  await expect(submit).toBeDisabled();

  // The conversation is saved: it is listed, and it opens again after leaving it.
  await page.getByRole("button", { name: "Chat mới" }).click();
  await expect(page.locator(".chat__bubble")).toHaveCount(0);
  await page.getByRole("link", { name: /Đối soát chi nhánh A ngày 9/ }).click();
  await expect(page.locator(".chat__bubble")).toHaveText("Đối soát chi nhánh A ngày 9/12");

  // A branch outside the user's scope is refused with a reason, and the message can be corrected.
  const outside = "order_id,branch_id\nZ1,C\n";
  await page.getByLabel("Chọn tệp").setInputFiles({ name: "branch_c.csv", mimeType: "text/csv", buffer: Buffer.from(outside) });
  await page.getByRole("button", { name: "Gửi", exact: true }).click();
  await expect(page.getByText("Tệp có chi nhánh ngoài quyền của bạn")).toBeVisible();
  await page.getByRole("button", { name: "Bỏ tệp branch_c.csv" }).click();

  await page.getByLabel("Chọn tệp").setInputFiles([`${raw}don_hang_pos.csv`, `${raw}sao_ke_ngan_hang.csv`, `${raw}bang_ke_quyet_toan.csv`]);
  await page.getByRole("button", { name: "Gửi", exact: true }).click();
  await expect(page.getByText("A, B · từ cột ma_chi_nhanh")).toBeVisible();
  await page.getByRole("button", { name: "Hai hệ thống độc lập" }).click();
  await expect(page.locator(".chat__bubble").last()).toHaveText("Hai hệ thống độc lập");
  await expect(page.locator(".chat__part").first()).toContainText("Chờ nạp");
  await submit.click();
  await expect(page.getByRole("heading", { name: "Lịch sử nạp" })).toBeVisible();
  await expect(page.getByRole("cell", { name: "don_hang_pos.csv" })).toBeVisible();

  const signOut = () => page.getByRole("button", { name: "Đăng xuất" }).click();
  await signOut();
  await login(page, "/imports?view=mapping", "admin");
  for (const [file, entity, rows] of [["don_hang_pos.csv", "orders", 5], ["sao_ke_ngan_hang.csv", "payments", 3], ["bang_ke_quyet_toan.csv", "settlement_records", 3]]) {
    await page.goto("/#/imports?view=mapping");
    await page.getByRole("cell", { name: String(file) }).click();
    await page.getByLabel("Bảng chuẩn").selectOption(String(entity));
    await expect(page.getByText("M101").or(page.getByText("MM-TXN-100")).first()).toBeVisible();
    await page.getByRole("button", { name: "Xác nhận mapping" }).click();
    await expect(page.getByText(`${rows} dòng đã vào bảng`)).toBeVisible();
  }

  // The files also hold branch B; this run asks for branch A only.
  await signOut();
  await login(page, "/runs/new");
  for (const file of ["don_hang_pos", "sao_ke_ngan_hang", "bang_ke_quyet_toan"]) await page.getByLabel(new RegExp(file)).check();
  await page.getByLabel("Yêu cầu cho agent").fill("Đối soát chi nhánh A ngày 9/12");
  await page.getByLabel("Từ ngày").fill("2026-12-09");
  await page.getByLabel("Đến hết ngày").fill("2026-12-09");
  await page.getByRole("button", { name: "Tạo run", exact: true }).click();
  await expect(page).toHaveURL(/#\/runs\/RUN-/);
  const run = new URL(page.url()).hash.slice(1);
  await expect(page.getByText("Chờ duyệt").first()).toBeVisible();

  await signOut();
  await login(page, `${run}/approval`, "manager_a");
  await page.getByRole("button", { name: "Duyệt gói này" }).click();
  await page.getByRole("button", { name: "Ghi sổ", exact: true }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Ghi sổ", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Biên nhận" })).toBeVisible();
  await expect(page.getByText("800.000").first()).toBeVisible();
  expect(missing).toEqual([]);
});

test("a Vietnamese report is confirmed only after the unclear parts are chosen", async ({ page }) => {
  page.on("pageerror", (err) => {
    throw err;
  });
  const report = ["Báo cáo bán hàng", "", "Mã đơn;Chi nhánh;Ngày đặt;Tổng tiền;Trạng thái", "V1;A;05/12/2026;250.000đ;Đã thanh toán", "V2;A;09/12/2026;1.200.000;Ghi nợ", "Tổng cộng;;;1.450.000;"].join("\n");
  const attach = (name: string, text: string) => page.getByLabel("Chọn tệp").setInputFiles({ name, mimeType: "text/csv", buffer: Buffer.from(text) });
  const send = () => page.getByRole("button", { name: "Gửi", exact: true }).click();
  await login(page, "/imports/new");
  await attach("viec_lam.csv", "Công ty;Vị trí\nX;Y\n");
  await send();
  await expect(page.getByText("không có dữ liệu đơn hàng, giao dịch hoặc quyết toán")).toBeVisible();
  await page.getByRole("button", { name: "Bỏ tệp viec_lam.csv" }).click();

  await attach("bao_cao.csv", report);
  await send();
  const header = page.getByLabel("Dòng tên cột của bao_cao.csv");
  await expect(header).toHaveValue("3");
  await header.fill("4");
  await page.getByRole("button", { name: "Đổi", exact: true }).click();
  await expect(page.getByText("Vẫn dùng lựa chọn cũ")).toBeVisible();
  await expect(page.getByRole("button", { name: "Nạp dữ liệu", exact: true })).toBeDisabled();
  await page.getByRole("button", { name: "Chưa chắc" }).click();
  await page.getByRole("button", { name: "Nạp dữ liệu", exact: true }).click();
  await expect(page.getByText("Chờ admin xác nhận", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Đăng xuất" }).click();
  await login(page, "/imports?view=mapping", "admin");
  await page.getByRole("cell", { name: "bao_cao.csv" }).click();
  await page.getByLabel("Bảng chuẩn").selectOption("orders");
  const confirm = page.getByRole("button", { name: "Xác nhận mapping" });
  await expect(page.getByText("Chưa rõ thứ tự ngày và tháng")).toBeVisible();
  await expect(page.getByLabel("Số tiền", { exact: true })).toHaveValue("dot");
  await expect(page.getByLabel("Trạng thái “Đã thanh toán”")).toHaveValue("Paid");
  await page.getByLabel("Ngày", { exact: true }).selectOption("dmy");
  await page.getByLabel("Trạng thái “Ghi nợ”").selectOption("Pending");
  await page.getByText("mọi số tiền là VND").click();
  await expect(confirm).toBeDisabled();
  await page.getByText("Bỏ qua dòng tổng cộng (dòng 6)").click();
  await confirm.click();
  await expect(page.getByText(/2 dòng đã vào bảng/)).toBeVisible();
});

test("a reconciliation too large for one plan continues after the commit", async ({ page, request }) => {
  test.setTimeout(90_000);
  const api = "http://127.0.0.1:8000/api/v1";
  const token = async (username: string) => ({ Authorization: `Bearer ${(await (await request.post(`${api}/session`, { data: { username, password: "dataguard-demo-2026" } })).json()).access_token}` });
  const [user, admin] = [await token("accountant_a"), await token("admin")];
  const rows = Array.from({ length: 30 }, (_, i) => String(i).padStart(2, "0"));
  const files = {
    orders: ["order_id,branch_id,order_date,amount_vnd,currency,payment_status", ...rows.map((i) => `L${i},A,2026-10-05T08:${i}:00+07:00,1000,VND,Pending`)],
    payments: ["provider_id,provider_txn_id,branch_scope,amount_vnd,currency,status,occurred_at,reference_note", ...rows.map((i) => `VCB,LT${i},A,1000,VND,Confirmed,2026-10-05T09:${i}:00+07:00,Don L${i}`)],
  };
  for (const [entity, lines] of Object.entries(files)) {
    const file = { name: `large_${entity}.csv`, mimeType: "text/csv", buffer: Buffer.from(lines.join("\n")) };
    const { import_id } = await (await request.post(`${api}/imports`, { headers: user, multipart: { source_type: "csv", file } })).json();
    const schema = await (await request.get(`${api}/imports/${import_id}/schema?entity=${entity}`, { headers: admin })).json();
    const column_mapping = Object.fromEntries(schema.proposed_mapping.map((p: { canonical_field: string; source_column: string }) => [p.canonical_field, p.source_column]));
    expect((await request.put(`${api}/imports/${import_id}/mapping`, { headers: admin, data: { source_version: 1, schema_variant: "large", entity, column_mapping } })).ok()).toBe(true);
  }

  await login(page, "/runs/new");
  for (const entity of Object.keys(files)) await page.getByLabel(new RegExp(`large_${entity}`)).check();
  await page.getByLabel("Yêu cầu cho agent").fill("Đối soát chi nhánh A ngày 5/10");
  await page.getByLabel("Từ ngày").fill("2026-10-05");
  await page.getByLabel("Đến hết ngày").fill("2026-10-05");
  await page.getByRole("button", { name: "Tạo run", exact: true }).click();
  await expect(page.getByText("Run này là một phần, còn 5 đơn cho run sau")).toBeVisible();
  const first = new URL(page.url()).hash.slice(1);

  await page.getByRole("button", { name: "Đăng xuất" }).click();
  await login(page, `${first}/approval`, "manager_a");
  await page.getByRole("button", { name: "Duyệt gói này" }).click();
  await page.getByRole("button", { name: "Ghi sổ", exact: true }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Ghi sổ", exact: true }).click();
  await expect(page.getByText(/Còn 5 đơn chưa xử lý/)).toBeVisible();
  await expect(page.getByRole("button", { name: /Làm tiếp/ })).toHaveCount(0);

  await page.getByRole("button", { name: "Đăng xuất" }).click();
  await login(page, first);
  await page.getByRole("button", { name: "Làm tiếp 5 đơn" }).click();
  await expect(page).not.toHaveURL(new RegExp(first));
  await expect(page.getByText("Chờ duyệt").first()).toBeVisible();
  await expect(page.getByText(/Run này là một phần/)).toHaveCount(0);
});
