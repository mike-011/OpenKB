import { test, expect } from "@playwright/test";
import {
  CONCEPT_1,
  ENTITY_1,
  FIXTURE_SESSION_LOAD,
  RESTORE_SESSION_ID,
  feedSse,
  forceEnglish,
  installChatStream,
  mockApi,
  waitForChatRequest,
} from "./helpers";

// #767: `read_files` reads several pages in one call, and it is the tool the
// agent is told to prefer. Every page of it is shown.
const PATHS = [`concepts/${CONCEPT_1}`, `entities/${ENTITY_1}`];
const CALL = { name: "read_files", arguments: JSON.stringify({ paths: [...PATHS, PATHS[0], "", 5] }) };

test("the pages of read_files are shown while the answer runs", async ({ page }) => {
  await mockApi(page);
  await installChatStream(page);
  await forceEnglish(page);
  await page.goto(`/#/chat/${RESTORE_SESSION_ID}`);
  await expect(page.getByText("It runs on structure, not embeddings.")).toBeVisible();
  const composer = page.locator("main textarea");
  await composer.fill("Who is it?");
  await composer.press("Enter");
  await waitForChatRequest(page);

  await feedSse(page, "tool_call", CALL);
  const steps = page.locator("main").getByRole("button", { name: /^Read / });
  // One of them belongs to the loaded turn above.
  await expect(steps).toHaveCount(1 + PATHS.length);
  await expect(steps.nth(1)).toHaveText(`Read ${PATHS[0]}`);
  await expect(steps.nth(2)).toHaveText(`Read ${PATHS[1]}`);
  await expect(steps.locator("svg.animate-spin")).toHaveCount(PATHS.length);

  await feedSse(page, "final", { answer: "Harry Kane Dumbledore.", session_id: RESTORE_SESSION_ID });
  await feedSse(page, "done", {});
  await expect(steps.locator("svg.animate-spin")).toHaveCount(0);
  await steps.nth(2).click();
  await expect(page.getByRole("dialog").getByText("A footballer-wizard mix")).toBeVisible();
});

test("the pages of read_files are shown in a loaded chat", async ({ page }) => {
  await mockApi(page);
  await page.route("**/api/v1/chat/sessions/load", (route) =>
    route.fulfill({
      json: {
        ...FIXTURE_SESSION_LOAD,
        assistant_traces: [[{ kind: "tool", ...CALL }, { kind: "text", text: "Done." }]],
      },
    }),
  );
  await forceEnglish(page);
  await page.goto(`/#/chat/${RESTORE_SESSION_ID}`);
  const steps = page.locator("main").getByRole("button", { name: /^Read / });
  await expect(steps).toHaveText(PATHS.map((p) => `Read ${p}`));
});
