import { test, expect, type Page } from "@playwright/test";
import {
  FIXTURE_INVENTORY,
  FIXTURE_KBS,
  FIXTURE_PAGES,
  KB_ALPHA,
  KB_BRAVO,
  KB_ROOT,
  RESTORE_SESSION_ID,
  forceEnglish,
  mockApi,
} from "./helpers";

// Small findings of review part 10, one test each (#772).

const sse = (frames: [string, unknown][]) => ({
  contentType: "text/event-stream",
  body: frames.map(([e, d]) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`).join(""),
});
const setLanguage = (page: Page, lang: string) =>
  page.addInitScript((l) => window.localStorage.setItem("openkb_lang", l), lang);
/** Let nothing load but the page and its first script, until the returned call. */
async function onlyFirstScript(page: Page): Promise<() => void> {
  let seen = 0;
  let open = false;
  await page.route("**/assets/*.js", (route) =>
    open || seen++ === 0 ? route.continue() : route.abort(),
  );
  return () => (open = true);
}
const openDocuments = (page: Page) => page.getByRole("button", { name: /^Documents/ }).click();

test.describe("streams and errors", () => {
  test.beforeEach(async ({ page }) => {
    await mockApi(page);
    await forceEnglish(page);
  });

  test("an answer that breaks off is not shown as complete", async ({ page }) => {
    await page.route("**/api/v1/chat", (route) =>
      route.fulfill(
        sse([
          ["start", { session_id: RESTORE_SESSION_ID }],
          ["delta", { text: "Half of an" }],
        ]),
      ),
    );
    await page.goto(`/#/chat/${RESTORE_SESSION_ID}`);
    await expect(page.getByText("It runs on structure, not embeddings.")).toBeVisible();
    await page.locator("main textarea").fill("Who is Ginny?");
    await page.locator("main textarea").press("Enter");
    await expect(page.getByText("Half of an")).toBeVisible();
    await expect(
      page.locator("main").getByText(/The connection ended before the result was complete/),
    ).toBeVisible();
  });

  test("a recompile that breaks off says so", async ({ page }) => {
    await page.route("**/api/v1/recompile", (route) =>
      route.fulfill(
        sse([
          ["start", {}],
          ["doc", { doc_name: "one", type: "short", status: "ok" }],
        ]),
      ),
    );
    await page.goto(`/#/kb/${KB_ALPHA}`);
    await page.getByRole("button", { name: "Knowledge base settings" }).click();
    await page.getByRole("button", { name: "Recompile all" }).click();
    await page.getByRole("button", { name: "Recompile", exact: true }).click();
    await expect(
      page.getByRole("dialog").getByText("The connection ended before the result was complete."),
    ).toBeVisible();
  });

  test("a refused request names its reasons, not raw JSON", async ({ page }) => {
    const detail = [
      { type: "string_too_short", loc: ["body", "path"], msg: "String is too short", input: "" },
      { type: "missing", loc: ["body", "kb"], msg: "Field required", input: {} },
    ];
    await page.route("**/api/v1/page", (route) => route.fulfill({ status: 422, json: { detail } }));
    await page.goto(`/#/kb/${KB_ALPHA}`);
    await expect(page.getByText(/String is too short; Field required$/)).toBeVisible();
    await expect(page.getByText(/string_too_short/)).toHaveCount(0);
  });
});

test.describe("language", () => {
  test("the page names its language", async ({ page }) => {
    await mockApi(page);
    await setLanguage(page, "ru");
    await page.goto("/#/");
    await expect(page.locator("html")).toHaveAttribute("lang", "ru");
    await page.getByRole("button", { name: /язык/i }).click();
    await expect(page.locator("html")).toHaveAttribute("lang", "en");
  });

  test("no internal keys are visible when files load slowly or not at all", async ({ page }) => {
    await mockApi(page);
    await setLanguage(page, "ru");
    await onlyFirstScript(page);
    await page.goto("/#/settings");
    await expect(page.getByRole("button", { name: "Модель" })).toBeVisible();
    await expect(page.getByText(/tabs\.|credSection\./)).toHaveCount(0);
  });

  test("the About page and the close button are translated", async ({ page }) => {
    await mockApi(page);
    await setLanguage(page, "ru");
    await page.goto("/#/settings");
    await page.getByRole("button", { name: "О программе" }).click();
    await expect(page.getByText(/^Благодарим:/)).toBeVisible();
    await expect(page.getByText("Репозиторий форка — mike-011/OpenKB")).toBeVisible();
    await expect(page.getByText(/Thanks to|Forked repo|build:/)).toHaveCount(0);

    await page.getByRole("button", { name: "Общие" }).click();
    await page.getByRole("button", { name: "Изменить подключение" }).click();
    await expect(page.getByRole("dialog").getByRole("button", { name: "Закрыть" })).toBeVisible();
  });
});

test.describe("dialogs, keyboard and theme", () => {
  test.beforeEach(async ({ page }) => {
    await mockApi(page);
    await forceEnglish(page);
  });

  test("the dialog for a new knowledge base scrolls in a low window", async ({ page }) => {
    await page.setViewportSize({ width: 1000, height: 420 });
    await page.route("**/api/v1/init", (route) =>
      route.fulfill({ status: 400, json: { detail: "The path is not empty. ".repeat(6) } }),
    );
    await page.goto("/#/kb");
    await page.locator("main").getByRole("button", { name: "New knowledge base" }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabel("Name", { exact: true }).fill("ginny");
    await dialog.getByRole("button", { name: "Custom path" }).click();
    await dialog.getByLabel("Name", { exact: true }).press("Enter");
    await expect(dialog.getByText(/The path is not empty/)).toBeVisible();
    await dialog.hover();
    await page.mouse.wheel(0, 1000);
    const box = async () => (await dialog.getByRole("button", { name: "Create" }).boundingBox())!;
    await expect.poll(async () => (await box()).y + (await box()).height).toBeLessThan(420);
  });

  test("the field for entity types shows the keyboard focus", async ({ page }) => {
    await page.goto("/#/settings");
    await page.getByRole("button", { name: "General" }).click();
    const field = page.getByRole("textbox", { name: "Add a type, press Enter" });
    const shadow = () => field.locator("..").evaluate((el) => getComputedStyle(el).boxShadow);
    const before = await shadow();
    await field.focus();
    expect(await shadow()).not.toBe(before);
  });

  for (const system of ["dark", "light"] as const) {
    test(`the browser draws its own parts for a ${system} system`, async ({ page }) => {
      await page.emulateMedia({ colorScheme: system });
      await page.goto("/#/");
      await expect(page.locator("html")).toHaveCSS("color-scheme", system);
    });
  }
});

test.describe("lists and long texts", () => {
  test.beforeEach(async ({ page }) => {
    await mockApi(page);
    await forceEnglish(page);
  });

  test("the side bar has the new number of documents and marks the open one", async ({ page }) => {
    let documents = 11;
    await page.route("**/api/v1/kbs", (route) =>
      route.fulfill({
        json: {
          root: KB_ROOT,
          knowledge_bases: FIXTURE_KBS.map((kb) =>
            kb.name === KB_ALPHA ? { ...kb, document_count: documents } : kb,
          ),
        },
      }),
    );
    await page.route("**/api/v1/remove", (route) => {
      documents = 10;
      return route.fulfill({ json: { status: "removed" } });
    });
    await page.goto(`/#/kb/${KB_ALPHA}`);
    const row = page.locator("aside").getByRole("button", { name: KB_ALPHA });
    await expect(row).toContainText("11");
    await expect(row).toHaveAttribute("aria-current", "page");
    await expect(page.locator('aside button[aria-current="page"]')).toHaveCount(1);

    await openDocuments(page);
    await page.getByRole("button", { name: "Delete document" }).first().click();
    await page.getByRole("button", { name: "Delete", exact: true }).click();
    await expect(row).toContainText("10");

    await page.locator("aside").getByRole("button", { name: KB_BRAVO }).click();
    await expect(row).not.toHaveAttribute("aria-current", "page");
  });

  test("a long list of documents has pages", async ({ page }) => {
    const documents = Array.from({ length: 120 }, (_, i) => ({
      ...FIXTURE_INVENTORY.documents[0],
      hash: `hash${i}`,
      name: `note-${i}.pdf`,
    }));
    await page.route("**/api/v1/list", (route) =>
      route.fulfill({ json: { ...FIXTURE_INVENTORY, documents, document_count: 120 } }),
    );
    await page.goto(`/#/kb/${KB_ALPHA}`);
    await openDocuments(page);
    const rows = page.getByText(/^note-\d+\.pdf$/);
    await expect(page.getByText("Uploaded documents · 120")).toBeVisible();
    await expect(rows).toHaveCount(50);
    await page.getByRole("button", { name: "Next" }).click();
    await page.getByRole("button", { name: "Next" }).click();
    await expect(rows).toHaveCount(20);
    await expect(page.getByRole("button", { name: "Next" })).toBeDisabled();
  });

  for (const [name, part] of [
    ["formulas", "\\("],
    ["wikilinks", "[["],
    ["links", "["],
  ]) {
    test(`a long line of openings of ${name} does not block the page`, async ({ page }) => {
      const original = FIXTURE_PAGES["index.md"];
      FIXTURE_PAGES["index.md"] = `# Long\n\n${part.repeat(100_000 / part.length)}\n\nThe end`;
      try {
        await page.goto(`/#/kb/${KB_ALPHA}`);
        await expect(page.getByText("The end")).toBeVisible({ timeout: 4000 });
      } finally {
        FIXTURE_PAGES["index.md"] = original;
      }
    });
  }

  test("links, wikilinks and formulas next to stray openings still work", async ({ page }) => {
    const original = FIXTURE_PAGES["index.md"];
    FIXTURE_PAGES["index.md"] =
      "# Links\n\nopen [[ then [[concepts/one|One]] and [a [two](https://example.com/a_(b)) and \\( then \\(x+1\\)";
    try {
      await page.goto(`/#/kb/${KB_ALPHA}`);
      const main = page.locator("main");
      await expect(main.getByRole("button", { name: "One", exact: true })).toBeVisible();
      await expect(main.getByRole("link", { name: "two" })).toBeVisible();
      await expect(main.locator(".katex-html")).toHaveText(["x+1"]);
    } finally {
      FIXTURE_PAGES["index.md"] = original;
    }
  });
});

// The state that is reset while drawing (#651, #783).
test.describe("resets", () => {
  test.beforeEach(async ({ page }) => {
    await mockApi(page);
    await forceEnglish(page);
  });

  test("the command menu starts at its first entry after every letter", async ({ page }) => {
    await page.goto("/#/");
    const composer = page.locator("main textarea");
    await composer.fill("/");
    await expect(page.getByText("/skill", { exact: true })).toBeVisible();
    await composer.press("ArrowDown");
    await composer.press("ArrowDown");
    await composer.pressSequentially("de");
    await expect(page.getByText("/skill", { exact: true })).toHaveCount(0);
    await composer.press("Enter");
    await expect(composer).toHaveValue("");
    await expect(page.getByText("/deck", { exact: true })).toBeVisible();
  });

  test("the panel does not show the old graph while the new one loads", async ({ page }) => {
    let answer = () => {};
    let version = 0;
    await page.route("**/api/v1/graph", (route) => route.fulfill({ json: { nodes: [], edges: [] } }));
    await page.route("**/api/v1/graph/html**", async (route) => {
      if (++version > 1) await new Promise<void>((done) => (answer = done));
      await route.fulfill({ contentType: "text/html", body: `<p>graph ${version}</p>` });
    });
    await page.goto("/#/");
    const visualize = async () => {
      const composer = page.locator("main textarea");
      await composer.fill("/visualize");
      await composer.press("Enter");
      await composer.press("Enter");
    };
    await visualize();
    await page.getByRole("button", { name: /Knowledge graph/i }).click();
    const frame = page.locator("iframe");
    await expect(frame).toHaveCount(1);
    await visualize();
    await expect(frame).toHaveCount(0);
    await expect.poll(() => version).toBe(2);
    answer();
    await expect(page.frameLocator("iframe").getByText("graph 2")).toBeVisible();
  });

  test("a diagram that could not be drawn is tried again with a new theme", async ({ page }) => {
    const original = FIXTURE_PAGES["index.md"];
    FIXTURE_PAGES["index.md"] = "# D\n\n```mermaid\nflowchart LR\n  A[Raw docs] --> B\n```";
    const allowScripts = await onlyFirstScript(page);
    try {
      await page.goto(`/#/kb/${KB_ALPHA}`);
      const main = page.locator("main");
      await expect(main.locator("pre").filter({ hasText: "Raw docs" })).toBeVisible();
      allowScripts();
      await page.getByRole("button", { name: /theme/i }).click();
      await page.getByRole("button", { name: /theme/i }).click();
      await expect(main.locator('svg[id^="mmd-"]')).toHaveCount(1);
    } finally {
      FIXTURE_PAGES["index.md"] = original;
    }
  });
});
