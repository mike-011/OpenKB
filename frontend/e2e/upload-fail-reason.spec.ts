import { test, expect, type Page } from "@playwright/test";
import { forceEnglish, KB_ALPHA, mockApi } from "./helpers";

// #665: a file that was not added shows why, next to its name, in the language
// of the interface.
const failed = {
  original_name: "scan.pdf",
  saved_path: null,
  status: "failed",
  message: "Failed to add: scan.pdf: the file has no text",
  reason_code: "no_text",
};

async function upload(page: Page, file: typeof failed) {
  const summary = { kb: KB_ALPHA, files: [file], added_count: 0, skipped_count: 0, failed_count: 1 };
  const frames: [string, unknown][] = [
    ["file_start", { original_name: file.original_name }],
    ["file_done", file],
    ["final", summary],
    ["done", {}],
  ];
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
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.4"),
  });
}

test("the reason of a failed upload is shown next to the file", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await upload(page, failed);
  await expect(
    page.getByText("The file has no text. If it is a scan, run text recognition (OCR) on it first.", {
      exact: true,
    }),
  ).toBeVisible();
});

test("the reason is shown in Russian", async ({ page }) => {
  await mockApi(page);
  await page.addInitScript(() => localStorage.setItem("openkb_lang", "ru"));
  await upload(page, failed);
  await expect(
    page.getByText("В файле нет текста. Если это скан, сначала распознайте текст (OCR).", {
      exact: true,
    }),
  ).toBeVisible();
});

test("an unknown code falls back to the server's message", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await upload(page, { ...failed, reason_code: "something_new" });
  await expect(page.getByText(failed.message, { exact: true })).toBeVisible();
});

test("a file that was not tried says so in Russian", async ({ page }) => {
  await mockApi(page);
  await page.addInitScript(() => localStorage.setItem("openkb_lang", "ru"));
  await upload(page, { ...failed, reason_code: "not_tried" });
  await expect(page.getByText(/^Файл не обрабатывался: сервер модели не принимает/)).toBeVisible();
});
