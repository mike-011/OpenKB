import { test, expect, type Page } from "@playwright/test";
import { forceEnglish, KB_ALPHA, mockApi } from "./helpers";

// #720: the delete dialog names the PageIndex Cloud documents before it asks,
// and a delete the cloud refuses is shown with the document id.
const id = (n: number) => `pi-${String(n).padStart(32, "0")}`;
const many = Array.from({ length: 40 }, (_, n) => id(n + 1));

type Answer = { doc_ids?: string[]; readable?: boolean; failed?: string[] };

async function openDialog(page: Page, answer: Answer) {
  const { doc_ids = [], readable = true, failed = [] } = answer;
  await page.route("**/api/v1/kb/cloud-documents*", (route) =>
    route.fulfill({ json: { doc_ids, readable } }),
  );
  await page.route("**/api/v1/kb/delete", (route) =>
    route.fulfill({
      json: { deleted: true, kb: KB_ALPHA, path: "/data/kb", kept: [], cloud_failed: failed },
    }),
  );
  await page.goto(`/#/kb/${KB_ALPHA}`);
  await page.getByRole("button", { name: /Knowledge base settings|Настройки базы знаний/ }).click();
  await page.getByRole("button", { name: /Delete this knowledge base|Удалить эту базу знаний/ }).click();
}

async function confirm(page: Page) {
  await page.getByPlaceholder(KB_ALPHA).fill(KB_ALPHA);
  await page.getByRole("button", { name: /Delete permanently|Удалить безвозвратно/ }).click();
}

test("the dialog names the cloud documents, many of them in a scrolling list", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await openDialog(page, { doc_ids: many });
  await expect(
    page.getByText("40 uploaded documents in your PageIndex Cloud account will be deleted too:"),
  ).toBeVisible();
  const list = page.getByRole("list", { name: "PageIndex Cloud document ids" });
  await expect(list.getByRole("listitem")).toHaveCount(40);
  const box = (await list.boundingBox())!;
  expect(box.height).toBeLessThanOrEqual(128);
  expect(await list.evaluate((el) => el.scrollHeight > el.clientHeight)).toBe(true);
  // no id leaves the list sideways
  expect(await list.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
});

test("the dialog counts the documents in Russian", async ({ page }) => {
  await mockApi(page);
  await page.addInitScript(() => localStorage.setItem("openkb_lang", "ru"));
  await openDialog(page, { doc_ids: many.slice(0, 2) });
  await expect(
    page.getByText("Также будут удалены 2 загруженных документа в вашем аккаунте PageIndex Cloud:"),
  ).toBeVisible();
});

test("the delete waits until the documents are named", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  let release!: () => void;
  const held = new Promise<void>((resolve) => (release = resolve));
  await page.route("**/api/v1/kb/cloud-documents*", async (route) => {
    await held;
    await route.fulfill({ json: { doc_ids: [id(1)], readable: true } });
  });
  await page.goto(`/#/kb/${KB_ALPHA}`);
  await page.getByRole("button", { name: "Knowledge base settings" }).click();
  await page.getByRole("button", { name: "Delete this knowledge base" }).click();
  await page.getByPlaceholder(KB_ALPHA).fill(KB_ALPHA);
  const button = page.getByRole("button", { name: "Delete permanently" });
  await expect(button).toBeDisabled();
  release();
  await expect(button).toBeEnabled();
});

test("an unreadable list is said before the delete", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await openDialog(page, { readable: false });
  await expect(page.getByText(/The list of documents cannot be read/)).toBeVisible();
});

test("documents the cloud kept are named after the delete", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await openDialog(page, { doc_ids: many, failed: many });
  await confirm(page);
  const toast = page.locator("[data-sonner-toast]").filter({ hasText: "not deleted" });
  await expect(toast).toContainText("40 documents were not deleted from PageIndex Cloud");
  await expect(toast.getByRole("listitem")).toHaveCount(40);
  const box = (await toast.boundingBox())!;
  expect(box.height).toBeLessThan(260);
  // it stays: the ids are needed to delete the documents by hand
  await page.waitForTimeout(6000);
  await expect(toast).toBeVisible();
});

test("a document the cloud kept is named after removing a document", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await page.route("**/api/v1/remove", (route) =>
    route.fulfill({ json: { status: "removed", name: "notes.pdf", cloud_failed: [id(7)] } }),
  );
  await page.goto(`/#/kb/${KB_ALPHA}`);
  await page.getByRole("button", { name: /Documents/ }).first().click();
  await page.getByRole("button", { name: "Delete document" }).first().click();
  await page.getByRole("button", { name: "Delete", exact: true }).click();
  await expect(page.getByText("1 document was not deleted from PageIndex Cloud")).toBeVisible();
  await expect(page.getByText(id(7))).toBeVisible();
});

test("a document the cloud kept is named after an upload", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  const file = {
    original_name: "notes.pdf",
    saved_path: "raw/notes.pdf",
    status: "added",
    message: "Added: notes.pdf",
    cloud_failed: [id(9)],
  };
  const summary = { kb: KB_ALPHA, files: [file], added_count: 1, skipped_count: 0, failed_count: 0 };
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
  await page.getByRole("button", { name: /Documents/ }).first().click();
  await page.locator('input[type="file"]').setInputFiles({
    name: file.original_name,
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.4"),
  });
  await expect(page.getByText("1 document was not deleted from PageIndex Cloud")).toBeVisible();
  await expect(page.getByText(id(9))).toBeVisible();
});
