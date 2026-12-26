import { test, expect, type Page } from "@playwright/test";
import { forceEnglish, KB_ALPHA, mockApi } from "./helpers";

// #680: empty files and files without text are listed as not processed, in the
// answer of an upload and of a cloud sync. They are not failures.
const EMPTY_TEXT = "The file is empty and will not be processed.";

const item = (name: string, status: string, reason_code?: string) => ({
  original_name: name,
  saved_path: null,
  status,
  message: `${status}: ${name}`,
  ...(reason_code ? { reason_code } : {}),
});

async function upload(page: Page, files: ReturnType<typeof item>[]) {
  const count = (status: string) => files.filter((f) => f.status === status).length;
  const frames: [string, unknown][] = files.flatMap((file): [string, unknown][] => [
    ["file_start", { original_name: file.original_name }],
    ["file_done", file],
  ]);
  frames.push([
    "final",
    {
      kb: KB_ALPHA,
      files,
      added_count: count("added"),
      skipped_count: count("skipped"),
      failed_count: count("failed"),
    },
  ]);
  frames.push(["done", {}]);
  await page.route("**/api/v1/add", (route) =>
    route.fulfill({
      contentType: "text/event-stream",
      body: frames.map(([e, d]) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`).join(""),
    }),
  );
  await page.goto(`/#/kb/${KB_ALPHA}`);
  await page.getByRole("button", { name: /Documents|Документы/ }).first().click();
  await page.locator('input[type="file"]').setInputFiles(
    files.map((file) => ({
      name: file.original_name,
      mimeType: "text/plain",
      buffer: Buffer.from(""),
    })),
  );
}

test("empty files are named and do not count as failed", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await upload(page, [item("blank.md", "skipped", "empty"), item("void.txt", "skipped", "empty")]);
  await expect(page.getByText(EMPTY_TEXT, { exact: true })).toHaveCount(2);
  await expect(page.getByText("Nothing to add, not processed: blank.md, void.txt")).toBeVisible();
  await expect(page.getByText("Failed", { exact: true })).toHaveCount(0);
});

test("an empty file among good ones is shown with its reason", async ({ page }) => {
  await mockApi(page);
  await page.addInitScript(() => localStorage.setItem("openkb_lang", "ru"));
  await upload(page, [item("good.md", "added"), item("blank.md", "skipped", "empty")]);
  await expect(page.getByText("Файл пустой, он не будет обработан.", { exact: true })).toHaveCount(1);
  await expect(page.getByText(/Загрузка завершена/)).toBeVisible();
});

test("a cloud sync lists the files it did not process", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await page.route("**/api/v1/connectors?*", (route) =>
    route.fulfill({
      json: {
        connectors: [
          { name: "papers", provider: "s3", description: "s3://papers", stale: false, error: null },
        ],
      },
    }),
  );
  await page.route("**/api/v1/connectors/sync", (route) =>
    route.fulfill({
      json: {
        exit_code: 0,
        results: [
          {
            name: "papers",
            not_processed: [{ name: "blank.md", reason_code: "empty", message: "Not processed" }],
          },
        ],
      },
    }),
  );
  await page.goto(`/#/kb/${KB_ALPHA}`);
  await page.getByRole("button", { name: /Documents/ }).first().click();
  await page.getByRole("button", { name: "Sync", exact: true }).click();
  await expect(page.getByText(`blank.md: ${EMPTY_TEXT}`)).toBeVisible();
});
