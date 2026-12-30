import { test, expect } from "@playwright/test";
import { forceEnglish, KB_ALPHA, mockApi } from "./helpers";

// #977: an entry of config.yaml whose name is damaged or missing is removed by its id.
const REASON = "This entry of .openkb/config.yaml cannot be used: S3 bucket is required.";
const bad = (id: string, name: string, provider: string) => ({
  name, provider, description: REASON, stale: true, error: REASON, entry_id: id,
});
const good = { name: "papers", provider: "s3", description: "s3://docs/", stale: true, error: null };

test("entries that cannot be used can be removed", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  let rows: { name: string; entry_id?: string }[] = [
    good,
    bad("id-half", "h\\ud800", "s3"),
    bad("id-none", "(no name)", "s3"),
    bad("id-other", "(no name)", ""),
  ];
  const bodies: Record<string, string>[] = [];
  await page.route("**/api/v1/connectors?*", (route) => route.fulfill({ json: { connectors: rows } }));
  await page.route("**/api/v1/connectors/remove", (route) => {
    const body = route.request().postDataJSON();
    bodies.push(body);
    rows = rows.filter((row) => (body.entry_id ? row.entry_id !== body.entry_id : row.name !== body.name));
    return route.fulfill({ json: { message: "Removed" } });
  });
  await page.goto(`/#/kb/${KB_ALPHA}`);
  await page.getByRole("button", { name: "Documents" }).first().click();

  // Without a known provider no card shows it.
  const other = page.getByRole("region", { name: "Entries of config.yaml that cannot be used" });
  await expect(other.getByRole("listitem")).toHaveCount(1);
  await expect(other).toContainText(REASON);
  await other.getByRole("button", { name: "Remove" }).click();
  await expect(other).toHaveCount(0);

  for (const name of ["h\\ud800", "(no name)", "papers"]) {
    const row = page.getByRole("listitem").filter({ hasText: name });
    await row.getByRole("button", { name: "Remove" }).click();
    await expect(row).toHaveCount(0);
  }
  expect(bodies).toEqual([
    { kb: KB_ALPHA, entry_id: "id-other" },
    { kb: KB_ALPHA, entry_id: "id-half" },
    { kb: KB_ALPHA, entry_id: "id-none" },
    { kb: KB_ALPHA, name: "papers" },
  ]);
});
