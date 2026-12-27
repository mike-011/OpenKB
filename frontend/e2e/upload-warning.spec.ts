import { test, expect, type Page } from "@playwright/test";
import { KB_ALPHA, mockApi } from "./helpers";

// #958: a file that was added with another reader says so next to its name and in
// the message, in the language of the interface.
const added = {
  original_name: "page.xls",
  saved_path: "raw/page.xls",
  status: "added",
  message: "Added: page.xls. Check the result.",
};

async function upload(page: Page, language: string, extra: object) {
  const file = { ...added, ...extra };
  const summary = { kb: KB_ALPHA, files: [file], added_count: 1, skipped_count: 0, failed_count: 0 };
  const frames: [string, unknown][] = [
    ["file_start", { original_name: file.original_name }],
    ["file_done", file],
    ["final", summary],
    ["done", {}],
  ];
  await mockApi(page);
  await page.addInitScript((lang) => localStorage.setItem("openkb_lang", lang), language);
  await page.route("**/api/v1/add", (route) =>
    route.fulfill({
      contentType: "text/event-stream",
      body: frames.map(([e, d]) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`).join(""),
    }),
  );
  await page.goto(`/#/kb/${KB_ALPHA}`);
  await page.getByRole("button", { name: /Documents|Документы/ }).first().click();
  await page.locator('input[type="file"]').setInputFiles({
    name: file.original_name,
    mimeType: "application/vnd.ms-excel",
    buffer: Buffer.from("x"),
  });
}

const toast = (page: Page) => page.locator("[data-sonner-toast]");

for (const [language, text] of [
  ["en", /The reader for \.xls files could not be used/],
  ["ru", /Обычный способ чтения \.xls не сработал/],
] as const) {
  test(`the warning is shown next to the file and in the message (${language})`, async ({ page }) => {
    await upload(page, language, { warning_code: "xls_other_reader" });
    await expect(page.locator("main").getByText(text)).toBeVisible();
    await expect(toast(page).getByText(text)).toBeVisible();
    await expect(toast(page)).toHaveAttribute("data-type", "warning");
  });
}

test("an unknown warning falls back to the server's message", async ({ page }) => {
  await upload(page, "en", { warning_code: "something_new" });
  await expect(page.locator("main").getByText(added.message, { exact: true })).toBeVisible();
});

test("a file without a warning is a plain success", async ({ page }) => {
  await upload(page, "en", {});
  await expect(toast(page)).toHaveAttribute("data-type", "success");
  await expect(page.getByText(added.message)).toHaveCount(0);
});
