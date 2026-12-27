import { test, expect, type Page } from "@playwright/test";
import { forceEnglish, mockApi } from "./helpers";

// #581: the first message from the start page is sent once. Reload and Back must
// not send it again.
const HOME_COMPOSER = "Ask your knowledge base, or type / for commands…";

/** Count the POSTs to `path` and answer each with one SSE event. */
async function countPosts(page: Page, path: string, event: string, data: object) {
  const posts: unknown[] = [];
  await page.route(`**${path}`, async (route) => {
    posts.push(route.request().postDataJSON());
    await route.fulfill({
      contentType: "text/event-stream",
      body: `event: ${event}\ndata: ${JSON.stringify(data)}\n\nevent: done\ndata: {}\n\n`,
    });
  });
  return posts;
}

async function startDeck(page: Page) {
  await mockApi(page);
  await forceEnglish(page);
  const posts = await countPosts(page, "/api/v1/deck", "final", {
    name: "demo-deck",
    status: "ok",
    path: "output/decks/demo-deck/index.html",
  });
  await page.goto("/#/");
  const composer = page.getByPlaceholder(HOME_COMPOSER);
  await composer.fill("/deck");
  await composer.press("Enter"); // pick the command
  await page.locator("textarea").fill("demo-deck about retrieval");
  await page.locator("textarea").press("Enter");
  await expect.poll(() => posts.length).toBe(1);
  await expect(page.locator("main").getByText("demo-deck about retrieval").first()).toBeVisible();
  return posts;
}

/** Wait until the page is up and any replayed message had time to be posted. */
async function settle(page: Page) {
  await expect(page.locator("textarea")).toBeVisible();
  await page.waitForLoadState("networkidle");
  await page.waitForTimeout(500);
}

test("a reload does not run /deck again", async ({ page }) => {
  const posts = await startDeck(page);

  await page.reload();
  await settle(page);

  expect(posts).toHaveLength(1);
});

test("leaving the chat and going Back does not run /deck again", async ({ page }) => {
  const posts = await startDeck(page);

  await page.goto("/#/settings");
  await page.goBack();
  await expect(page).toHaveURL(/#\/chat\/new$/);
  await settle(page);

  expect(posts).toHaveLength(1);
});

test("a reload does not send a failed question again", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  const posts = await countPosts(page, "/api/v1/chat", "error", { message: "model is down" });
  await page.goto("/#/");
  const composer = page.getByPlaceholder(HOME_COMPOSER);
  await composer.fill("How do I index long documents?");
  await composer.press("Enter");
  await expect(page.getByText("model is down").first()).toBeVisible();
  expect(posts).toHaveLength(1);

  await page.reload();
  await settle(page);

  expect(posts).toHaveLength(1);
});
