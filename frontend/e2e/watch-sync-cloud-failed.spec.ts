import { test, expect } from "@playwright/test";
import { forceEnglish, KB_ALPHA, mockApi } from "./helpers";

// #867: a cloud delete that fails during a folder watch or a source sync is
// shown with the document id, to delete it by hand.
const ID = "pi-00000000000000000000000000000001";

test("the settings name the documents that the watch could not delete", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  const event = (n: number, data: Record<string, unknown>) => ({
    ts: n,
    event: "file_done",
    data: { original_name: `doc${n}.pdf`, status: "added", ...data },
  });
  // The failed delete is older than the five events that the list shows.
  const events = [event(0, { cloud_failed: [ID] }), ...[1, 2, 3, 4, 5].map((n) => event(n, {}))];
  await page.route("**/api/v1/watch/status", (route) =>
    route.fulfill({ json: { kb: KB_ALPHA, active: true, counters: {}, recent_events: events } }),
  );
  await page.goto(`/#/kb/${KB_ALPHA}`);
  await page.getByRole("button", { name: "Knowledge base settings" }).click();

  const note = page.getByRole("alert").filter({ hasText: "PageIndex Cloud" });
  await expect(note.getByRole("listitem")).toHaveText([ID]);
});

test("a sync names the documents that it could not delete", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  const row = { name: "papers", provider: "s3", description: "s3://docs/", stale: true, error: null };
  await page.route("**/api/v1/connectors?*", (route) => route.fulfill({ json: { connectors: [row] } }));
  await page.route("**/api/v1/connectors/sync", (route) =>
    route.fulfill({
      json: { exit_code: 0, results: [{ name: "papers", not_processed: [], cloud_failed: [ID] }] },
    }),
  );
  await page.goto(`/#/kb/${KB_ALPHA}`);
  await page.getByRole("button", { name: "Documents" }).first().click();
  await page.getByRole("button", { name: "Sync", exact: true }).click();

  await expect(page.getByRole("list", { name: "PageIndex Cloud document ids" })).toContainText(ID);
});
