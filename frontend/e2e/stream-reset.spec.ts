import { test, expect } from "@playwright/test";
import {
  closeSse,
  feedSse,
  forceEnglish,
  installChatStream,
  mockApi,
  waitForChatRequest,
} from "./helpers";

// #394: the server sends `reset` when it retries a streamed attempt. What
// arrived before it belongs to the failed attempt and must leave the view.
test("a reset drops the failed attempt's text and reads", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await installChatStream(page);
  await page.goto("/#/");
  const composer = page.getByPlaceholder("Ask your knowledge base, or type / for commands…");
  await composer.fill("How do I index long documents?");
  await composer.press("Enter");
  await waitForChatRequest(page);

  await feedSse(page, "start", {});
  await feedSse(page, "delta", { text: "Fragment of the failed attempt." });
  await feedSse(page, "tool_call", {
    name: "read_file",
    arguments: '{"path":"concepts/abandoned-read"}',
  });
  await expect(page.getByText("Fragment of the failed attempt.")).toBeVisible();

  await feedSse(page, "reset", { attempt: 2, reason: "retry" });
  await expect(page.getByText("Fragment of the failed attempt.")).toHaveCount(0);
  await expect(page.getByText("concepts/abandoned-read")).toHaveCount(0);
  await expect(page.getByText("Thinking…", { exact: true })).toBeVisible();

  await feedSse(page, "delta", { text: "The retried answer." });
  await feedSse(page, "final", {
    answer: "The retried answer.",
    session_id: "fake-session-000000000001",
    turn_count: 1,
  });
  await feedSse(page, "done", {});
  await closeSse(page);
  await expect(page.getByText("The retried answer.", { exact: true })).toBeVisible();
  await expect(page.getByText("Fragment of the failed attempt.")).toHaveCount(0);
});
