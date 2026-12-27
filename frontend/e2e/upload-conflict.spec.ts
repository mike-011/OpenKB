import { expect, test, type Page } from "@playwright/test";
import { FIXTURE_INVENTORY, KB_ALPHA, forceEnglish, mockApi } from "./helpers";

// Replace or keep both (#577): a chosen file that is named like a document is
// uploaded only after the user has said what to do with it.

const KNOWN = FIXTURE_INVENTORY.documents[2].name;

/** Opens the documents pane; the returned list gets the body of every upload. */
async function openDocuments(page: Page): Promise<string[]> {
  const uploads: string[] = [];
  await mockApi(page);
  await page.route("**/api/v1/add", (route) => {
    uploads.push(route.request().postDataBuffer()?.toString("utf-8") ?? "");
    const final = { kb: KB_ALPHA, files: [], added_count: 1, skipped_count: 0, failed_count: 0 };
    return route.fulfill({
      contentType: "text/event-stream",
      body: `event: final\ndata: ${JSON.stringify(final)}\n\nevent: done\ndata: {}\n\n`,
    });
  });
  await forceEnglish(page);
  await page.goto(`/#/kb/${KB_ALPHA}`);
  await page.getByRole("button", { name: /^Documents/ }).click();
  return uploads;
}

function choose(page: Page, name: string): Promise<void> {
  return page
    .locator('input[type="file"]')
    .setInputFiles({ name, mimeType: "text/markdown", buffer: Buffer.from("# New") });
}

const choice = (value: string) => new RegExp(`name="on_conflict"\\s+${value}\\s`);

for (const [button, value] of [
  ["Replace", "replace"],
  ["Keep both", "keep_both"],
]) {
  test(`a known name asks first, "${button}" sends ${value}`, async ({ page }) => {
    const uploads = await openDocuments(page);
    await choose(page, KNOWN);

    const dialog = page.getByRole("alertdialog");
    await expect(dialog).toContainText(KNOWN);
    expect(uploads).toHaveLength(0);
    await dialog.getByRole("button", { name: button, exact: true }).click();

    await expect(page.getByText("Upload complete: 1 added")).toBeVisible();
    await expect(dialog).toHaveCount(0);
    expect(uploads).toHaveLength(1);
    expect(uploads[0]).toMatch(choice(value));
  });
}

test("Cancel uploads nothing", async ({ page }) => {
  const uploads = await openDocuments(page);
  await choose(page, KNOWN);
  await page.getByRole("alertdialog").getByRole("button", { name: "Cancel" }).click();

  await expect(page.getByRole("alertdialog")).toHaveCount(0);
  await expect(page.getByText("Upload progress")).toHaveCount(0);
  expect(uploads).toHaveLength(0);
});

test("a new name is uploaded without a question", async ({ page }) => {
  const uploads = await openDocuments(page);
  await choose(page, "luna-messi-notes.md");

  await expect(page.getByText("Upload complete: 1 added")).toBeVisible();
  await expect(page.getByRole("alertdialog")).toHaveCount(0);
  expect(uploads[0]).toMatch(choice("keep_both"));
});
