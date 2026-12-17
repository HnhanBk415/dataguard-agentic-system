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
