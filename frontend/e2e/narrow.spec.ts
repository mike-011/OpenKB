import { test, expect, type Page } from "@playwright/test";
import { FIXTURE_INVENTORY, KB_ALPHA, KB_BRAVO, forceEnglish, mockApi } from "./helpers";

// #771: the interface in a window 390 pixels wide. The layout of every page is
// measured in responsive.spec.ts; here is what one does with it.
test.use({ viewport: { width: 390, height: 800 } });

const open = async (page: Page, url: string) => {
  await mockApi(page);
  await forceEnglish(page);
  await page.goto(url);
};

test("the side bar opens with a button and closes on navigation", async ({ page }) => {
  await open(page, `/#/kb/${KB_ALPHA}`);
  const bar = page.locator("aside");
  const menu = page.getByRole("button", { name: "Menu" });
  await expect(page.getByRole("heading", { name: KB_ALPHA, exact: true })).toBeVisible();
  await expect(bar).toHaveCount(0);

  await menu.click();
  await bar.getByRole("button", { name: KB_BRAVO }).click();
  await expect(page.getByRole("heading", { name: KB_BRAVO, exact: true })).toBeVisible();
  await expect(bar).toHaveCount(0);

  // The page that is open already is a choice too.
  await menu.click();
  await bar.getByRole("button", { name: KB_BRAVO }).click();
  await expect(bar).toHaveCount(0);

  await menu.click();
  await expect(bar).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(bar).toHaveCount(0);

  // A wide window has the side bar again, without a button.
  await page.setViewportSize({ width: 1280, height: 800 });
  await expect(bar).toBeVisible();
  await expect(menu).toHaveCount(0);
});

test("Back does not open the side bar again", async ({ page }) => {
  await open(page, "/#/");
  const bar = page.locator("aside");
  await page.getByRole("button", { name: "Menu" }).click();
  await bar.getByRole("button", { name: KB_BRAVO }).click();
  const title = page.getByRole("heading", { name: KB_BRAVO, exact: true });
  await expect(title).toBeVisible();
  await expect(bar).toHaveCount(0);

  await page.goBack();
  await expect(title).toHaveCount(0);
  await page.waitForTimeout(500);
  await expect(bar).toHaveCount(0);

  // Back also closes the side bar that is open, and Forward leaves it closed.
  await page.goForward();
  await expect(title).toBeVisible();
  await page.getByRole("button", { name: "Menu" }).click();
  await expect(bar).toBeVisible();
  await page.goBack();
  await expect(bar).toHaveCount(0);
  await page.goForward();
  await expect(title).toBeVisible();
  await page.waitForTimeout(500);
  await expect(bar).toHaveCount(0);
});

test("Back between two addresses typed by hand closes the side bar", async ({ page }) => {
  await open(page, `/#/kb/${KB_ALPHA}`);
  await expect(page.getByRole("heading", { name: KB_ALPHA, exact: true })).toBeVisible();
  await page.goto(`/#/kb/${KB_BRAVO}`); // only the part after "#" changes: no reload
  await expect(page.getByRole("heading", { name: KB_BRAVO, exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Menu" }).click();
  await expect(page.locator("aside")).toBeVisible();
  await page.goBack();
  await expect(page.locator("aside")).toHaveCount(0);
  await expect(page.getByRole("heading", { name: KB_ALPHA, exact: true })).toBeVisible();
});

test("a knowledge base can be created from the opened side bar", async ({ page }) => {
  await open(page, "/#/");
  await page.getByRole("button", { name: "Menu" }).click();
  await page.locator("aside").getByRole("button", { name: "New knowledge base" }).click();
  await page.getByLabel("Name", { exact: true }).fill("ginny_kb");
  await page.getByRole("button", { name: "Create", exact: true }).click();
  await expect(page.getByRole("heading", { name: "ginny_kb", exact: true })).toBeVisible();
  await expect(page.locator("aside")).toHaveCount(0);
});

test("a graph covers the chat and can be closed", async ({ page }) => {
  await open(page, "/#/");
  await page.route("**/api/v1/graph", (route) => route.fulfill({ json: { nodes: [], edges: [] } }));
  await page.route("**/api/v1/graph/html**", (route) =>
    route.fulfill({ contentType: "text/html", body: "<p>the graph</p>" }),
  );
  await page.locator("main textarea").fill("/visualize");
  await page.locator("main textarea").press("Enter");
  await page.locator("main textarea").press("Enter");
  await page.getByRole("button", { name: /Knowledge graph/i }).first().click();
  const panel = page.getByRole("complementary");
  await expect(panel).toBeVisible();
  await expect(panel).toHaveCSS("width", "390px");
  await panel.getByRole("button", { name: "Close" }).click();
  await expect(panel).toHaveCount(0);
});

test("a long list of pages scrolls above the open page", async ({ page }) => {
  await open(page, "/#/");
  const concepts = Array.from({ length: 60 }, (_, i) => `quidditch-note-${i}`);
  await page.route("**/api/v1/list", (route) =>
    route.fulfill({ json: { ...FIXTURE_INVENTORY, concepts } }),
  );
  await page.goto(`/#/kb/${KB_ALPHA}`);
  await page.locator("main").getByRole("button").filter({ hasText: "cross-linked" }).click();
  const last = page.getByRole("button", { name: "quidditch-note-49", exact: true });
  await expect(last).not.toBeInViewport();
  await last.scrollIntoViewIfNeeded();
  await last.click();
  await expect(page.getByText("wiki/concepts/quidditch-note-49.md")).toBeInViewport();
  await expect(page.getByRole("button", { name: "Next" })).toBeInViewport();
});
