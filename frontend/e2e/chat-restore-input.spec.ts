import { test, expect } from "@playwright/test";
import { RESTORE_SESSION_ID, forceEnglish, mockApi } from "./helpers";

// #432: a message sent while a saved session is still loading must not vanish.
const RESTORED_ANSWER = "It runs on structure, not embeddings.";
const FOLLOW_UP = "Ask a follow-up, or type / for commands…";

test("a message sent during the session load stays in the composer", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  let release = () => {};
  const gate = new Promise<void>((resolve) => (release = resolve));
  await page.route("**/api/v1/chat/sessions/load", async (route) => {
    await gate;
    await route.fallback();
  });
  const posts: unknown[] = [];
  await page.route("**/api/v1/chat", async (route) => {
    posts.push(route.request().postDataJSON());
    await route.fulfill({
      contentType: "text/event-stream",
      body: `event: final\ndata: ${JSON.stringify({ answer: "A fresh answer.", session_id: RESTORE_SESSION_ID })}\n\nevent: done\ndata: {}\n\n`,
    });
  });

  const loading = page.waitForRequest("**/api/v1/chat/sessions/load");
  await page.goto(`/#/chat/${RESTORE_SESSION_ID}`);
  await loading;
  const composer = page.getByPlaceholder(FOLLOW_UP);
  await composer.fill("Sent too early");
  await composer.press("Enter");

  await expect(composer).toHaveValue("Sent too early");
  expect(posts).toHaveLength(0);

  release();
  await expect(page.getByText(RESTORED_ANSWER)).toBeVisible();
  await composer.press("Enter");
  await expect(page.getByText("A fresh answer.")).toBeVisible();
  await expect(page.locator("main").getByText("Sent too early")).toBeVisible();
  expect(posts).toHaveLength(1);
});
