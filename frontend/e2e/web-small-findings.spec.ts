import { test, expect, type Locator, type Page } from "@playwright/test";
import {
  CONCEPT_1,
  CONCEPT_2,
  KB_ALPHA,
  RESTORE_SESSION_ID,
  closeSse,
  feedSse,
  forceEnglish,
  installChatStream,
  mockApi,
  waitForChatRequest,
} from "./helpers";

// Small findings of the review of the web pages and the chat (#586).

const FIRST = "Ask your knowledge base, or type / for commands…";
const FOLLOW_UP = "Ask a follow-up, or type / for commands…";

async function openChat(page: Page, question = "First question"): Promise<void> {
  await mockApi(page);
  await forceEnglish(page);
  await installChatStream(page);
  await page.goto("/#/");
  const composer = page.getByPlaceholder(FIRST);
  await composer.fill(question);
  await composer.press("Enter");
  await waitForChatRequest(page);
}

/** The stream of `installChatStream` does not listen to Stop; end it then. */
async function stop(page: Page): Promise<void> {
  await page.getByRole("button", { name: "Stop" }).click();
  await closeSse(page);
}

async function finish(page: Page, answer: string, sessionId = "s-new"): Promise<void> {
  await feedSse(page, "final", { answer, session_id: sessionId, turn_count: 1 });
  await feedSse(page, "done", {});
  await closeSse(page);
}

const distanceToEnd = (page: Page) =>
  page.evaluate(() => {
    const el = document.querySelector("main .overflow-y-auto")!;
    return el.scrollHeight - el.scrollTop - el.clientHeight;
  });

/** The distance to the end, once the view has stopped moving. */
const restingDistance = async (page: Page) => {
  await page.evaluate(
    () =>
      new Promise<void>((resolve) => {
        const el = document.querySelector("main .overflow-y-auto")!;
        let top = el.scrollTop;
        let still = 0;
        const frame = () => {
          still = el.scrollTop === top ? still + 1 : 0;
          top = el.scrollTop;
          if (still < 20) requestAnimationFrame(frame);
          else resolve();
        };
        requestAnimationFrame(frame);
      }),
  );
  return distanceToEnd(page);
};

/** Wait until a long answer is on the page and the view is at its end. The box
 *  counts as at its end while it is still empty, and the app's own scroll down
 *  passes every distance on the way: wait for the text first (#835). */
async function atEndOf(page: Page, lastLine: Locator): Promise<void> {
  await expect(lastLine).toBeAttached();
  await expect.poll(() => distanceToEnd(page)).toBeLessThan(5);
}

// #810: the text is there before the box has moved and said so.
for (const [how, wheel] of [["far", -900], ["a little", -30]] as const) {
  test(`text that arrives with the wheel does not pull the reader back (${how})`, async ({ page }) => {
    await openChat(page);
    await feedSse(page, "delta", { text: "Line\n\n".repeat(60) });
    await atEndOf(page, page.getByText("Line", { exact: true }).nth(59));
    expect(await restingDistance(page)).toBeLessThan(5);
    await page.evaluate(() => {
      const chat = (window as unknown as {
        __openkbChatStream: { current: { send: (event: string, data: unknown) => void } };
      }).__openkbChatStream;
      document.querySelector("main .overflow-y-auto")!.addEventListener(
        "wheel",
        () => chat.current.send("delta", { text: `${"More\n\n".repeat(30)}The last line.` }),
        { once: true },
      );
    });

    await page.mouse.move(600, 300);
    await page.mouse.wheel(0, wheel);
    await expect(page.getByText("The last line.")).toBeAttached();
    expect(await restingDistance(page)).toBeGreaterThan(1000);
  });
}

// The same for the other ways to scroll: the next text comes in the same task.
for (const how of ["a key", "a finger", "the scrollbar"] as const) {
  test(`text that arrives with ${how} does not pull the reader back`, async ({ page }) => {
    await openChat(page);
    await feedSse(page, "delta", { text: "Line\n\n".repeat(60) });
    await atEndOf(page, page.getByText("Line", { exact: true }).nth(59));
    expect(await restingDistance(page)).toBeLessThan(5);
    await page.evaluate((how) => {
      const chat = (window as unknown as {
        __openkbChatStream: { current: { send: (event: string, data: unknown) => void } };
      }).__openkbChatStream;
      const el = document.querySelector("main .overflow-y-auto")!;
      if (how === "a key") {
        el.dispatchEvent(new KeyboardEvent("keydown", { key: "PageUp", bubbles: true }));
      } else if (how === "a finger") {
        for (const [type, clientY] of [["touchstart", 100], ["touchmove", 130]] as const) {
          const touch = new Touch({ identifier: 1, target: el, clientY });
          el.dispatchEvent(new TouchEvent(type, { touches: [touch], bubbles: true }));
        }
      } else {
        el.scrollTop -= 30; // its scroll event is not here yet
      }
      chat.current.send("delta", { text: `${"More\n\n".repeat(30)}The last line.` });
    }, how);

    await expect(page.getByText("The last line.")).toBeAttached();
    expect(await restingDistance(page)).toBeGreaterThan(1000);
  });
}

test("the reader of a long answer can scroll up while it is written", async ({ page }) => {
  await openChat(page);
  const more = (from: number) =>
    feedSse(page, "delta", {
      text: Array.from({ length: 60 }, (_, i) => `Line ${from + i}\n\n`).join(""),
    });
  await more(0);
  await atEndOf(page, page.getByText("Line 59", { exact: true }));

  await page.mouse.move(600, 300);
  await page.mouse.wheel(0, -900);
  await expect.poll(() => distanceToEnd(page)).toBeGreaterThan(500);
  await more(60);
  await expect(page.getByText("Line 119", { exact: true })).toBeAttached();
  expect(await restingDistance(page)).toBeGreaterThan(1000);

  // Back at the end, the view follows again.
  await page.mouse.wheel(0, 100_000);
  await expect.poll(() => distanceToEnd(page)).toBeLessThan(5);
  // The app learns of the move from the scroll event, which comes a frame later.
  expect(await restingDistance(page)).toBeLessThan(5);
  await more(120);
  await expect(page.getByText("Line 179", { exact: true })).toBeAttached();
  await expect.poll(() => distanceToEnd(page)).toBeLessThan(5);
});

test("line breaks of the user's message are shown", async ({ page }) => {
  await openChat(page, "First line\nSecond line");
  const bubble = page.locator("main").getByText("Second line").last();
  await expect.poll(() => bubble.evaluate((el: HTMLElement) => el.innerText)).toBe(
    "First line\nSecond line",
  );
});

test("the next question can be typed while the answer is written", async ({ page }) => {
  await openChat(page);
  const composer = page.getByPlaceholder(FOLLOW_UP);
  await expect(composer).toBeFocused();
  await composer.fill("Next question");
  await composer.press("Enter");
  // Not sent yet: the composer keeps it.
  await expect(composer).toHaveValue("Next question");
  await finish(page, "An answer.");
  await expect(composer).toBeFocused();
  await expect(composer).toHaveValue("Next question");
});

test("the composer has the focus after Stop", async ({ page }) => {
  await openChat(page);
  await stop(page);
  await expect(page.getByPlaceholder(FOLLOW_UP)).toBeFocused();
});

for (const end of ["stopped", "failed"]) {
  test(`after a ${end} first answer the next question stays in the session`, async ({ page }) => {
    await openChat(page);
    await page.evaluate(() => {
      const bodies: unknown[] = [];
      (window as unknown as { bodies: unknown[] }).bodies = bodies;
      const next = window.fetch;
      window.fetch = (input, init) => {
        if (String(input).endsWith("/api/v1/chat")) bodies.push(JSON.parse(String(init?.body)));
        return next(input, init);
      };
    });
    await feedSse(page, "start", { endpoint: "chat", session_id: "s-started" });
    await expect(page).toHaveURL(/#\/chat\/s-started$/);
    if (end === "stopped") {
      await stop(page);
    } else {
      await feedSse(page, "error", { message: "provider down" });
      await feedSse(page, "done", {});
      await closeSse(page);
    }
    const composer = page.getByPlaceholder(FOLLOW_UP);
    await composer.fill("Second question");
    await composer.press("Enter");
    await expect
      .poll(() => page.evaluate(() => (window as unknown as { bodies: unknown[] }).bodies))
      .toMatchObject([{ session_id: "s-started", message: "Second question" }]);
  });
}

test("the panel of a source page hides the technical header", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await page.route("**/api/v1/page", (route) =>
    route.fulfill({
      json: {
        path: "x",
        content: '---\ntype: "Concept"\nsources: ["notes.pdf"]\n---\n# Body of the page\n',
      },
    }),
  );
  await page.goto(`/#/chat/${RESTORE_SESSION_ID}`);
  await page.getByRole("button", { name: /vectorless-retrieval/ }).click();
  const panel = page.getByRole("dialog");
  await expect(panel.getByText("Body of the page")).toBeVisible();
  await expect(panel.getByText(/sources:/)).toHaveCount(0);
});

test("a second /visualize refreshes the open panel", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  let version = 0;
  await page.route("**/api/v1/graph", (route) =>
    route.fulfill({ json: { nodes: [], edges: [], types: [] } }),
  );
  await page.route("**/api/v1/graph/html**", (route) =>
    route.fulfill({ contentType: "text/html", body: `<p>graph version ${++version}</p>` }),
  );
  await page.goto("/#/");
  const visualize = async (placeholder: string) => {
    const composer = page.getByPlaceholder(placeholder);
    await composer.fill("/visualize");
    await composer.press("Enter"); // picks the command
    await page.locator("textarea").press("Enter");
  };
  await visualize(FIRST);
  await page.getByRole("button", { name: /Knowledge graph/i }).click();
  const frame = page.frameLocator("iframe");
  await expect(frame.getByText("graph version 1")).toBeVisible();
  await visualize(FOLLOW_UP);
  await expect(frame.getByText("graph version 2")).toBeVisible();
});

test("a second /deck of the same name refreshes the open panel", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  let version = 0;
  const sse = (event: string, data: unknown) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
  await page.route("**/api/v1/deck", (route) =>
    route.fulfill({
      contentType: "text/event-stream",
      body:
        sse("final", { name: "talk", status: "done", path: "/kb/output/decks/talk" }) +
        sse("done", {}),
    }),
  );
  await page.route("**/api/v1/deck/talk**", (route) =>
    route.fulfill({ contentType: "text/html", body: `<p>deck version ${++version}</p>` }),
  );
  await page.goto("/#/");
  const deck = async (placeholder: string) => {
    const composer = page.getByPlaceholder(placeholder);
    await composer.fill("/deck");
    await composer.press("Enter");
    await page.locator("textarea").fill("talk about indexing");
    await page.locator("textarea").press("Enter");
  };
  await deck(FIRST);
  await page.getByRole("button", { name: /talk/ }).last().click();
  const frame = page.frameLocator("iframe");
  await expect(frame.getByText("deck version 1")).toBeVisible();
  await deck(FOLLOW_UP);
  await expect(frame.getByText("deck version 2")).toBeVisible();
});

test("a list of knowledge bases that cannot be loaded says why", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await page.route("**/api/v1/kbs", (route) =>
    route.fulfill({ status: 500, json: { detail: "disk is gone" } }),
  );
  await page.goto("/#/kb");
  await expect(page.locator("main").getByText(/disk is gone/)).toBeVisible();
});

test("a knowledge base that does not exist says so", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await page.route("**/api/v1/list", (route) =>
    route.fulfill({ status: 404, json: { detail: "Unknown knowledge base: nope" } }),
  );
  await page.route("**/api/v1/page", (route) =>
    route.fulfill({ status: 404, json: { detail: "Unknown knowledge base: nope" } }),
  );
  await page.goto("/#/kb/nope");
  await expect(page.locator("main").getByText(/Unknown knowledge base/)).toBeVisible();
  await expect(page.getByText("Select a page")).toHaveCount(0);
});

test("a refused upload leaves no file waiting", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await page.route("**/api/v1/add", (route) =>
    route.fulfill({ status: 413, json: { detail: "Upload request is too large." } }),
  );
  await page.goto(`/#/kb/${KB_ALPHA}`);
  await page.locator("main").getByRole("button", { name: /Docs|Documents/ }).first().click();
  await page.locator('input[type="file"]').setInputFiles([
    { name: "one.md", mimeType: "text/markdown", buffer: Buffer.from("1") },
    { name: "two.md", mimeType: "text/markdown", buffer: Buffer.from("2") },
  ]);
  const rows = page.locator("main li, main div").filter({ hasText: /^one\.md/ });
  await expect(page.locator("main").getByText("Upload request is too large.").first()).toBeVisible();
  await expect(rows.first()).toBeVisible();
  await expect(page.locator("main").getByText("Waiting", { exact: true })).toHaveCount(0);
});

test("an opened page is part of the address", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await page.goto("/#/kb");
  await page.goto(`/#/kb/${KB_ALPHA}`);
  const main = page.locator("main");
  await main.getByRole("link", { name: new RegExp(CONCEPT_1) })
    .or(main.getByRole("button", { name: new RegExp(CONCEPT_1) }))
    .first()
    .click();
  await expect(main.getByRole("heading", { name: "Vectorless retrieval algorithm notes" })).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`page=concepts.*${CONCEPT_1}`));
  const linked = page.url();
  const second = main.getByRole("heading", { name: CONCEPT_2 });
  await main.getByRole("link", { name: new RegExp(CONCEPT_2) })
    .or(main.getByRole("button", { name: new RegExp(CONCEPT_2) }))
    .last()
    .click();
  await expect(second).toBeVisible();

  await page.goBack();
  await expect(main.getByRole("heading", { name: "Vectorless retrieval algorithm notes" })).toBeVisible();
  await page.goBack();
  await expect(main.getByRole("heading", { name: `${KB_ALPHA} wiki` })).toBeVisible();

  await page.goForward();
  await page.reload();
  await expect(main.getByRole("heading", { name: "Vectorless retrieval algorithm notes" })).toBeVisible();
  // A link that was sent to someone.
  await page.goto("/#/kb");
  await page.goto(linked);
  await expect(main.getByRole("heading", { name: "Vectorless retrieval algorithm notes" })).toBeVisible();
});

test("a typed API key stays when another setting is switched", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await page.goto(`/#/kb/${KB_ALPHA}`);
  await page.getByRole("button", { name: "Knowledge base settings" }).click();
  const sheet = page.getByRole("dialog");
  const key = sheet.locator('input[type="password"]');
  await key.fill("typed-but-not-saved");
  const saved = page.waitForResponse(
    (r) => r.url().endsWith("/api/v1/kb/config") && r.request().method() === "PATCH",
  );
  await sheet.getByRole("switch").first().click();
  await saved;
  await expect(sheet.getByRole("switch").first()).toBeEnabled();
  await expect(key).toHaveValue("typed-but-not-saved");
});

test.describe("in another time zone", () => {
  test.use({ timezoneId: "Asia/Tokyo" });

  test("the time of a session is the local one", async ({ page }) => {
    await mockApi(page);
    await forceEnglish(page);
    await page.route("**/api/v1/chat/sessions", (route) =>
      route.fulfill({
        json: {
          kb: "x",
          sessions: [
            { id: "s1", title: "Night talk", turn_count: 1, updated_at: "2026-12-01T20:30:00Z", model: "m" },
          ],
        },
      }),
    );
    await page.goto("/#/");
    await expect(page.getByText("2026-12-02 05:30").first()).toBeVisible();
  });
});

test("unsaved text is asked about once when the address changes", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await page.goto(`/#/kb/${KB_ALPHA}`);
  await page.locator("main").getByRole("button", { name: /Concepts/ }).click();
  await page.getByRole("button", { name: "Edit", exact: true }).click();
  const editor = page.getByLabel("Page source (Markdown)");
  await editor.fill("Typed and not saved");

  let asked = 0;
  let leave = false;
  page.on("dialog", (dialog) => {
    asked += 1;
    void (leave ? dialog.accept() : dialog.dismiss());
  });
  await page.goBack();
  await expect.poll(() => asked).toBe(1);
  await expect(editor).toHaveValue("Typed and not saved");
  await expect(page).toHaveURL(new RegExp(CONCEPT_1));

  leave = true;
  await page.locator("main").getByRole("button", { name: /Index/ }).first().click();
  await expect(page.getByRole("heading", { name: `${KB_ALPHA} wiki` })).toBeVisible();
  expect(asked).toBe(2);
});

test("a stopped answer is marked", async ({ page }) => {
  await openChat(page);
  await feedSse(page, "delta", { text: "Half an" });
  await stop(page);
  await expect(page.getByText("Stopped. The answer is not complete.")).toBeVisible();
});

test("a finished answer is not marked", async ({ page }) => {
  await openChat(page);
  await finish(page, "A whole answer.");
  await expect(page.getByText("A whole answer.", { exact: true })).toBeVisible();
  await expect(page.getByText(/The answer is not complete/)).toHaveCount(0);
});

test("unfinished turns are shown after a reload", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await page.route("**/api/v1/chat/sessions/load", (route) =>
    route.fulfill({
      json: {
        session_id: RESTORE_SESSION_ID,
        title: "Unfinished",
        turn_count: 3,
        user_turns: ["Whole question", "Stopped question", "Failed question"],
        assistant_texts: ["Whole answer.", "Half an", ""],
        assistant_traces: [
          [{ kind: "text", text: "Whole answer." }],
          [{ kind: "text", text: "Half an" }, { kind: "stopped" }],
          [{ kind: "failed" }],
        ],
      },
    }),
  );
  await page.goto(`/#/chat/${RESTORE_SESSION_ID}`);
  const main = page.locator("main");
  const check = async () => {
    for (const text of ["Stopped question", "Half an", "Failed question"]) {
      await expect(main.getByText(text, { exact: true })).toBeVisible();
    }
    await expect(main.getByText("Stopped. The answer is not complete.")).toHaveCount(1);
    await expect(main.getByText("Failed. The answer is not complete.")).toHaveCount(1);
  };
  await check();
  await page.reload();
  await check();
});
