import { test, expect, type Page } from "@playwright/test";
import { FIXTURE_INVENTORY, KB_ALPHA, forceEnglish, mockApi } from "./helpers";

// #768: the server adds a document also when some of its wiki pages could not be
// written (`added_partial`, `partial`). The interface says so everywhere.

const sse = (frames: [string, unknown][]) => ({
  contentType: "text/event-stream",
  body: frames.map(([e, d]) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`).join(""),
});

async function upload(page: Page, statuses: string[]) {
  const files = statuses.map((status, i) => ({
    original_name: `file-${i}.md`,
    saved_path: null,
    status,
    message: "",
  }));
  const count = (status: string) => statuses.filter((s) => s === status).length;
  await page.route("**/api/v1/add", (route) =>
    route.fulfill(
      sse([
        ...files.flatMap((file): [string, unknown][] => [
          ["file_start", { original_name: file.original_name }],
          ["file_done", file],
        ]),
        [
          "final",
          {
            kb: KB_ALPHA,
            files,
            added_count: count("added"),
            added_partial_count: count("added_partial"),
            skipped_count: count("skipped"),
            failed_count: count("failed"),
          },
        ],
        ["done", {}],
      ]),
    ),
  );
  await page.goto(`/#/kb/${KB_ALPHA}`);
  await page.getByRole("button", { name: /^(Documents|Документы)/ }).click();
  await page.locator('input[type="file"]').setInputFiles(
    files.map((f) => ({ name: f.original_name, mimeType: "text/markdown", buffer: Buffer.from("# x") })),
  );
}
const row = (page: Page, name: string) =>
  page.locator("main div.rounded-xl").filter({ has: page.getByText(name, { exact: true }) });

test("a document that was added incompletely is not called an existing one", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await upload(page, ["added_partial"]);
  await expect(page.getByText("Added, but not completely: 0 added · 1 added incompletely.")).toBeVisible();
  await expect(row(page, "file-0.md")).toContainText("Added, incomplete");
  await expect(row(page, "file-0.md")).toContainText("Recompile the knowledge base in its settings.");
});

test("mixed results and an unknown status have texts, not keys", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await upload(page, ["added", "added_partial", "failed", "brand_new"]);
  await expect(
    page.getByText("Partial success: 1 added · 1 added incompletely · 1 failed"),
  ).toBeVisible();
  await expect(row(page, "file-3.md")).toContainText("Unknown result");
  await expect(page.getByText(/fileStatus|brand_new|added_partial/)).toHaveCount(0);
});

test("the same texts exist in Russian", async ({ page }) => {
  await mockApi(page);
  await page.addInitScript(() => window.localStorage.setItem("openkb_lang", "ru"));
  await upload(page, ["added_partial", "brand_new"]);
  await expect(page.getByText(/^Документы добавлены не полностью/)).toBeVisible();
  await expect(row(page, "file-0.md")).toContainText("Добавлено не полностью");
  await expect(row(page, "file-1.md")).toContainText("Неизвестный результат");
});

test("an incomplete document is marked in the list", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  const documents = FIXTURE_INVENTORY.documents.map((d, i) => ({
    ...d,
    status: i === 1 ? "partial" : "complete",
    missing_concepts: i === 1 ? ["veil"] : [],
    missing_entities: [],
  }));
  await page.route("**/api/v1/list", (route) =>
    route.fulfill({ json: { ...FIXTURE_INVENTORY, documents } }),
  );
  await page.goto(`/#/kb/${KB_ALPHA}`);
  await page.getByRole("button", { name: /^Documents/ }).click();
  const marked = page.getByRole("button").filter({ hasText: "Incomplete" });
  await expect(marked).toHaveCount(1);
  await expect(marked).toContainText(documents[1].name);
});

test("a recompile that stopped says how many documents were not tried", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await page.route("**/api/v1/recompile", (route) =>
    route.fulfill(
      sse([
        ["start", {}],
        ["doc", { doc_name: "one", type: "short", status: "error" }],
        ["final", { total: 3, recompiled: 0, partial: 0, skipped: 1, not_tried: 2 }],
      ]),
    ),
  );
  await page.goto(`/#/kb/${KB_ALPHA}`);
  await page.getByRole("button", { name: "Knowledge base settings" }).click();
  await page.getByRole("button", { name: "Recompile all" }).click();
  await page.getByRole("button", { name: "Recompile", exact: true }).click();
  await expect(page.getByText("refuses connections. Documents not tried: 2.")).toBeVisible();
});

test("a recompile names incomplete documents", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  const doc = (name: string, status: string) => ["doc", { doc_name: name, type: "short", status }] as [string, unknown];
  await page.route("**/api/v1/recompile", (route) =>
    route.fulfill(
      sse([
        ["start", {}],
        doc("one", "ok"),
        doc("two", "partial"),
        doc("three", "error"),
        doc("four", "brand_new"),
        ["final", { total: 4, recompiled: 1, partial: 1, skipped: 2 }],
      ]),
    ),
  );
  await page.goto(`/#/kb/${KB_ALPHA}`);
  await page.getByRole("button", { name: "Knowledge base settings" }).click();
  await page.getByRole("button", { name: "Recompile all" }).click();
  await page.getByRole("button", { name: "Recompile", exact: true }).click();
  await expect(page.getByText("4 total · 1 compiled · 1 incomplete · 2 skipped")).toBeVisible();
  for (const text of ["Compiled", "Incomplete", "Error", "Unknown result"]) {
    await expect(page.getByRole("dialog").getByText(text, { exact: true })).toBeVisible();
  }
});
