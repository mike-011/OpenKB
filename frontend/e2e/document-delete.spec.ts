import { test, expect, type Page } from "@playwright/test";
import { FIXTURE_INVENTORY, KB_ALPHA, forceEnglish, mockApi } from "./helpers";

// (#582) Documents are deleted by hash: two can have the same name, and one
// that another tab has deleted must not take a similar name along.

const DOCS = ["a", "b"].map((c) => ({
  hash: c.repeat(64),
  name: "same.md",
  type: "short",
  display_type: "Markdown",
  pages: null,
}));

async function deleteSecond(page: Page, status: number): Promise<{ sent: string[] }> {
  const sent: string[] = [];
  await mockApi(page);
  await page.route("**/api/v1/list", (route) =>
    route.fulfill({ json: { ...FIXTURE_INVENTORY, documents: DOCS } }),
  );
  await page.route("**/api/v1/remove", (route) => {
    sent.push(route.request().postDataJSON().identifier);
    return route.fulfill({
      status,
      json: status === 200 ? { status: "removed", name: "same.md" } : { detail: "Document not found." },
    });
  });
  await forceEnglish(page);
  await page.goto(`/#/kb/${KB_ALPHA}`);
  await page.getByRole("button", { name: /Documents/ }).first().click();
  await page.getByRole("button", { name: "Delete document" }).nth(1).click();
  await expect(page.getByText("Delete?")).toHaveCount(1);
  await page.getByRole("button", { name: "Delete", exact: true }).click();
  return { sent };
}

test("deletes exactly the document in the row", async ({ page }) => {
  const { sent } = await deleteSecond(page, 200);
  await expect(page.getByText("Deleted same.md")).toBeVisible();
  expect(sent).toEqual(["b".repeat(64)]);
});

test("says that a document is already gone", async ({ page }) => {
  await deleteSecond(page, 404);
  await expect(page.getByText("same.md was already deleted")).toBeVisible();
});
