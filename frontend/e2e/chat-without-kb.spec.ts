import { test, expect } from "@playwright/test";
import { forceEnglish, mockApi } from "./helpers";

// #501: a question sent without a knowledge base must not vanish.
const PLACEHOLDER = "Ask your knowledge base, or type / for commands…";

for (const path of ["/", "/#/chat/new"]) {
  test(`a question without a knowledge base stays in the composer (${path})`, async ({ page }) => {
    await mockApi(page);
    await forceEnglish(page);
    await page.route("**/api/v1/kbs", (route) =>
      route.fulfill({ json: { root: "/data", knowledge_bases: [] } }),
    );
    await page.goto(path);
    const composer = page.locator("main textarea");
    await composer.fill("Where do I start?");
    await composer.press("Enter");

    await expect(page.getByText("Create a knowledge base first.")).toBeVisible();
    await expect(composer).toHaveValue("Where do I start?");
  });
}

test("the composer still sends once a knowledge base is chosen", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await page.goto("/");
  await page.getByPlaceholder(PLACEHOLDER).fill("Hello");
  await page.getByPlaceholder(PLACEHOLDER).press("Enter");
  await expect(page).toHaveURL(/chat/);
});
