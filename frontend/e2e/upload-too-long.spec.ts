import { test, expect } from "@playwright/test";
import { forceEnglish, KB_ALPHA, mockApi } from "./helpers";

// #708: a document over `context_length` is refused, and the page says why with
// its size and the limit, in the answer of an upload and of a cloud sync.
const NUMBERS = { size: 71086, limit: 55854, context_length: 65536 };
const TOO_LONG = { reason_code: "document_too_long", reason_details: NUMBERS };
const EN =
  "The document is too long: it needs about 71086 tokens in one request (a rough estimate), but at most 55854 fit into context_length 65536.";
const RU =
  "Документ слишком длинный: ему нужно около 71086 токенов в одном запросе (грубая оценка), а в context_length 65536 помещается не больше 55854.";

for (const [lang, text] of [["en", EN], ["ru", RU]]) {
  test(`an upload shows both numbers (${lang})`, async ({ page }) => {
    await mockApi(page);
    await page.addInitScript((l) => localStorage.setItem("openkb_lang", l), lang);
    const file = {
      original_name: "big.md",
      saved_path: null,
      status: "skipped",
      message: "server text",
      ...TOO_LONG,
    };
    const final = { kb: KB_ALPHA, files: [file], added_count: 0, skipped_count: 1, failed_count: 0 };
    const frames: [string, unknown][] = [
      ["file_start", { original_name: "big.md" }],
      ["file_done", file],
      ["final", final],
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
    await page
      .locator('input[type="file"]')
      .setInputFiles({ name: "big.md", mimeType: "text/plain", buffer: Buffer.from("x") });
    await expect(page.getByText(text)).toBeVisible();
    await expect(page.getByText(/big\.md/).first()).toBeVisible();
    await expect(page.getByText(/^(Failed|Ошибка)$/)).toHaveCount(0);
  });
}

test("a cloud sync shows both numbers", async ({ page }) => {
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
          { name: "papers", not_processed: [{ name: "big.md", message: "server text", ...TOO_LONG }] },
        ],
      },
    }),
  );
  await page.goto(`/#/kb/${KB_ALPHA}`);
  await page.getByRole("button", { name: /Documents/ }).first().click();
  await page.getByRole("button", { name: "Sync", exact: true }).click();
  await expect(page.getByText(`big.md: ${EN}`)).toBeVisible();
});
