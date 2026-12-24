import { test, expect, type Page } from "@playwright/test";
import {
  KB_ALPHA,
  KB_BRAVO,
  RESTORE_SESSION_ID,
  forceEnglish,
  mockApi,
} from "./helpers";

// #421: a chat session lives inside one KB. Its id must never be posted with
// another KB, and a "not found" answer must not repeat forever.
const RESTORED_ANSWER = "It runs on structure, not embeddings.";
const FOLLOW_UP = "Ask a follow-up, or type / for commands…";

type Post = { kb: string; session_id: string | null };

/** Record every chat POST; `answer` decides what the server says to it. */
async function recordChat(page: Page, answer: (n: number) => number): Promise<Post[]> {
  const posts: Post[] = [];
  await page.route("**/api/v1/chat", async (route) => {
    posts.push(route.request().postDataJSON() as Post);
    const status = answer(posts.length);
    if (status !== 200) {
      await route.fulfill({
        status,
        json: { detail: `Chat session not found: ${RESTORE_SESSION_ID}` },
      });
      return;
    }
    const data = { answer: "A fresh answer.", session_id: "fake-session-000000000002", turn_count: 1 };
    await route.fulfill({
      contentType: "text/event-stream",
      body: `event: final\ndata: ${JSON.stringify(data)}\n\nevent: done\ndata: {}\n\n`,
    });
  });
  return posts;
}

async function openSavedSession(page: Page): Promise<void> {
  await forceEnglish(page);
  await page.goto(`/#/chat/${RESTORE_SESSION_ID}`);
  await expect(page.getByText(RESTORED_ANSWER)).toBeVisible();
}

async function ask(page: Page, text: string): Promise<void> {
  const composer = page.getByPlaceholder(FOLLOW_UP);
  await composer.fill(text);
  await composer.press("Enter");
}

test("switching the KB under an open session starts a new chat there", async ({ page }) => {
  const state = await mockApi(page);
  const posts = await recordChat(page, () => 200);
  await openSavedSession(page);
  const own = state.sessionLoads[0].kb;
  const other = own === KB_ALPHA ? KB_BRAVO : KB_ALPHA;

  await page.locator("main").getByRole("button", { name: own }).click();
  await page.getByRole("menuitem", { name: other }).click();

  await expect(page).toHaveURL(/#\/chat\/new$/);
  await expect(page.getByText(RESTORED_ANSWER)).toHaveCount(0);
  await expect(page.locator("main").getByRole("button", { name: other })).toBeVisible();
  await ask(page, "A question for the other knowledge base");
  await expect(page.getByText("A fresh answer.")).toBeVisible();
  expect(posts[0]).toMatchObject({ kb: other, session_id: null });
});

test("a missing session is explained once and the next message starts a new one", async ({
  page,
}) => {
  await mockApi(page);
  const posts = await recordChat(page, (n) => (n === 1 ? 404 : 200));
  await openSavedSession(page);

  await ask(page, "First try");
  await expect(
    page.locator("main").getByText("deleted or belongs to another one", { exact: false }),
  ).toBeVisible();
  // The dead id leaves the address too, so a reload does not reopen it.
  await expect(page).toHaveURL(/#\/chat\/new$/);

  await ask(page, "Second try");
  await expect(page.getByText("A fresh answer.")).toBeVisible();
  expect(posts.map((p) => p.session_id)).toEqual([RESTORE_SESSION_ID, null]);
});
