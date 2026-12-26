import { test, expect, type Page } from "@playwright/test";
import {
  ADOPTED_SESSION_ID,
  CONCEPT_1,
  CONCEPT_2,
  FIXTURE_INVENTORY,
  FIXTURE_META,
  FIXTURE_SESSION_LOAD,
  KB_ALPHA,
  KB_NEW,
  KB_ROOT,
  RESTORE_SESSION_ID,
  closeSse,
  feedSse,
  forceEnglish,
  installChatStream,
  mockApi,
  waitForChatRequest,
} from "./helpers";

// Functional-testing leg (#96): Playwright coverage over the full UI map —
// Home (recent sessions), ChatSession (open, send, stream), KbList (cards,
// create dialog), KbDetail (overview, pages list, settings sheet), Settings
// tabs (Model, General, Data sources, About). Every assertion pins REAL text
// or REAL behavior in the English UI; all API traffic is mocked with long
// fake-id fixtures so the widgets render (a fresh empty app has no cards to
// interact with — see helpers.ts on the fixture pools; values are fake, per
// the data-hygiene rule).
//
// Locator discipline: page-content queries are scoped to `main` (the sidebar
// renders duplicate KB buttons and a second "New knowledge base" trigger),
// dialogs are found via their portal role, and page-list entries match by
// EXACT accessible name (a [[wikilink]] button contains the same stem as a
// substring). Heading queries against fixture ids are exact for the same
// reason: the rendered index page carries its own h1 "<kb> wiki" (#313).

const HOME_COMPOSER = "Ask your knowledge base, or type / for commands…";

async function openApp(page: Page, url: string): Promise<void> {
  await mockApi(page);
  await forceEnglish(page);
  await page.goto(url);
}

// ---------------------------------------------------------------------------
// Home (recent sessions)
// ---------------------------------------------------------------------------

test.describe("Home (recent sessions)", () => {
  test("greeting, compiled counts and the recent-session cards render (EN)", async ({
    page,
  }) => {
    await openApp(page, "/#/");

    await expect(
      page.getByRole("heading", { name: "What would you like to ask?" }),
    ).toBeVisible();
    // Real merged counts across the four fixture KBs (11+134+21+0 docs).
    await expect(
      page.locator("p").filter({ hasText: "Knowledge compiled" }),
    ).toHaveText("Knowledge compiled · 166 docs · 4 KBs");
    await expect(page.getByText("Recent sessions", { exact: true })).toBeVisible();

    // Sessions from ALL KBs merge into one recency-sorted list (4 of 4 shown;
    // the empty KB contributes none). The timestamp filter pins the cards
    // themselves, newest first.
    const cards = page
      .getByRole("button")
      .filter({ hasText: /\d{4}-\d{2}-\d{2} \d{2}:\d{2}/ });
    await expect(cards).toHaveCount(4);
    await expect(cards.nth(0)).toContainText("Harry Kane on quidditch scheduling");
    await expect(cards.nth(1)).toContainText("Lionel Messi indexing notes");
    // Long titles wrap inside the card, long KB ids truncate (title attr).
    await expect(cards.nth(1)).toContainText(
      "a session title long enough to wrap gracefully",
    );
    await expect(cards.nth(2)).toContainText(KB_ALPHA);
    await expect(cards.nth(3)).toContainText("Ronald Weasley entity extraction");

    // The composer is the primary action on Home.
    await expect(page.getByPlaceholder(HOME_COMPOSER)).toBeVisible();
  });

  test("a recent-session card IS a button and opens that chat session", async ({
    page,
  }) => {
    await openApp(page, "/#/");
    const card = page
      .getByRole("button")
      .filter({ hasText: "Ronald Weasley entity extraction" });
    await expect(card).toHaveCount(1); // "looks like a button = a button"
    await card.click();
    await expect(page).toHaveURL(/#\/chat\/s00000000000000000000000004$/);
  });
});

// ---------------------------------------------------------------------------
// ChatSession (open, send, stream)
// ---------------------------------------------------------------------------

test.describe("ChatSession (open, send, stream)", () => {
  test("opening a saved session restores its turns and interleaved trace", async ({
    page,
  }) => {
    await openApp(page, `/#/chat/${RESTORE_SESSION_ID}`);

    // Header title = first user turn, cut to 24 chars (the app's own slice).
    const title = FIXTURE_SESSION_LOAD.user_turns[0].slice(0, 24);
    await expect(page.getByText(title, { exact: true })).toBeVisible();
    // User bubble + both assistant text steps (narration and answer).
    await expect(
      page.getByText(FIXTURE_SESSION_LOAD.user_turns[0], { exact: true }),
    ).toBeVisible();
    await expect(
      page.getByText("Let me check the wiki first.", { exact: true }),
    ).toBeVisible();
    await expect(
      page.getByText("It runs on structure, not embeddings.", { exact: true }),
    ).toBeVisible();
    // The persisted tool read re-renders as a settled, clickable step.
    const chip = page
      .getByRole("button")
      .filter({ hasText: `Read concepts/${CONCEPT_1}` });
    await expect(chip).toHaveCount(1);
    await expect(chip.locator("svg.text-emerald-500")).toHaveCount(1); // ✅ when resolved
  });

  test("sending streams a reply progressively and adopts the session id", async ({
    page,
  }) => {
    await mockApi(page);
    await installChatStream(page);
    await forceEnglish(page);
    await page.goto("/#/");

    // Send straight from the Home composer — the Home→/chat/new handoff.
    await page.getByPlaceholder(HOME_COMPOSER).fill("How do I index long documents?");
    await page.getByPlaceholder(HOME_COMPOSER).press("Enter");
    await waitForChatRequest(page);

    await expect(
      page.getByText("How do I index long documents?", { exact: true }),
    ).toBeVisible();
    // Before any step exists the turn shows the thinking affordance.
    await expect(page.getByText("Thinking…", { exact: true })).toBeVisible();

    // First delta arrives WHILE the stream is still open — progressive reveal.
    await feedSse(page, "start", {});
    await feedSse(page, "delta", { text: "Retrieval runs on structure, " });
    await expect(
      page.getByText("Retrieval runs on structure,", { exact: true }),
    ).toBeVisible();

    // A whitelisted read becomes a live tool step (a real button), still
    // spinning until a later event settles it.
    await feedSse(page, "tool_call", {
      name: "read_file",
      arguments: `{"path":"concepts/${CONCEPT_1}"}`,
    });
    const chip = page
      .getByRole("button")
      .filter({ hasText: `Read concepts/${CONCEPT_1}` });
    await expect(chip).toHaveCount(1);
    await expect(chip.locator("svg.text-emerald-500")).toHaveCount(0); // not done yet

    await feedSse(page, "delta", { text: "not embeddings." });
    await expect(page.getByText("not embeddings.", { exact: true })).toBeVisible();

    // Terminal frames: the streamed narration is NOT duplicated by final.answer,
    // the chip settles to ✅ and the created session becomes addressable.
    await feedSse(page, "final", {
      answer: "Retrieval runs on structure, not embeddings.",
      session_id: ADOPTED_SESSION_ID,
      turn_count: 1,
    });
    await feedSse(page, "done", {});
    await closeSse(page);

    await expect(page).toHaveURL(new RegExp(`#/chat/${ADOPTED_SESSION_ID}$`));
    await expect(chip.locator("svg.text-emerald-500")).toHaveCount(1);
    // Two streamed steps stay two steps; final.answer never re-renders as one
    // duplicate paragraph (the phrase exists nowhere as one contiguous text).
    await expect(
      page.getByText("Retrieval runs on structure, not embeddings."),
    ).toHaveCount(0);

    // The step is clickable provenance: it opens the real wiki page.
    await chip.click();
    await expect(
      page.getByText(`wiki/concepts/${CONCEPT_1}`, { exact: true }),
    ).toBeVisible();
    await expect(
      page.getByRole("heading", { name: "Vectorless retrieval algorithm notes" }),
    ).toBeVisible();
  });
});

// ---------------------------------------------------------------------------
// KbList (cards, create dialog)
// ---------------------------------------------------------------------------

test.describe("KbList (cards, create dialog)", () => {
  test("cards carry name, docs, raw state and compile time (EN)", async ({ page }) => {
    await openApp(page, "/#/kb");
    const main = page.locator("main");

    await expect(
      page.getByRole("heading", { name: "Knowledge bases" }),
    ).toBeVisible();
    await expect(
      page.getByText(
        "Each knowledge base is a continuously-compiled wiki that can bind multiple data sources",
        { exact: true },
      ),
    ).toBeVisible();

    const alpha = main.getByRole("button").filter({ hasText: KB_ALPHA });
    await expect(alpha).toHaveCount(1); // the card itself is the control
    await expect(alpha).toContainText("11");
    await expect(alpha).toContainText("Docs");
    await expect(alpha).toContainText("raw/ ready");
    await expect(alpha).toContainText("Updated 2026-07-29 23:34");

    const charlie = main.getByRole("button").filter({ hasText: "charlie_kb_" });
    await expect(charlie).toContainText("No raw/");
    await expect(charlie).toContainText("Updated 2026-08-17 21:34");

    const delta = main.getByRole("button").filter({ hasText: "delta_kb_" });
    await expect(delta).toContainText("Not compiled yet");

    // Card click navigates to the KB detail page.
    await alpha.click();
    await expect(page).toHaveURL(new RegExp(`#/kb/${KB_ALPHA}$`));
  });

  test("create dialog previews the target path and creates a KB", async ({ page }) => {
    const state = await mockApi(page);
    await forceEnglish(page);
    await page.goto("/#/kb");

    // The page header trigger (the sidebar "+" is a different control).
    await page
      .locator("main")
      .getByRole("button", { name: "New knowledge base" })
      .click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(
      dialog.getByText("Give your new knowledge base a name."),
    ).toBeVisible();

    // Live target-path preview: <root>/<name> (ellipsis before a name is typed).
    await expect(
      dialog.getByText(/Will be created at \/data\/openkb-kbs\//),
    ).toBeVisible();
    await dialog.getByLabel("Name", { exact: true }).fill(KB_NEW);
    await expect(
      dialog.getByText(`Will be created at /data/openkb-kbs/${KB_NEW}`, {
        exact: true,
      }),
    ).toBeVisible();

    // Advanced custom path is an explicit opt-in, revealed by its toggle.
    await dialog.getByRole("button", { name: "Custom path" }).click();
    await expect(dialog.getByLabel("Custom path", { exact: true })).toBeVisible();
    await expect(
      dialog.getByText("Leave empty to use the default root"),
    ).toBeVisible();
    await dialog
      .getByLabel("Custom path", { exact: true })
      .fill("/data/scattered/echo_kb_00000000000000000005");

    await dialog.getByRole("button", { name: "Create" }).click();
    // Resolution is by name: create landed and the dialog navigated to the KB.
    await expect(page).toHaveURL(new RegExp(`#/kb/${KB_NEW}$`));
    expect(state.initCalls).toEqual([
      { kb: KB_NEW, path: "/data/scattered/echo_kb_00000000000000000005" },
    ]);
  });

  test("create dialog surfaces backend errors inline and stays open", async ({
    page,
  }) => {
    await mockApi(page, {
      initStatus: 409,
      initDetail: "Knowledge base already exists.",
    });
    await forceEnglish(page);
    await page.goto("/#/kb");

    await page
      .locator("main")
      .getByRole("button", { name: "New knowledge base" })
      .click();
    const dialog = page.getByRole("dialog");
    // Submit stays disabled until a name is typed.
    await expect(dialog.getByRole("button", { name: "Create" })).toBeDisabled();
    await dialog.getByLabel("Name", { exact: true }).fill(KB_ALPHA);
    await dialog.getByRole("button", { name: "Create" }).click();

    await expect(dialog.getByText("Knowledge base already exists.")).toBeVisible();
    await expect(dialog).toBeVisible(); // error is inline; the dialog stays open
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(dialog).toBeHidden();
  });
});

// ---------------------------------------------------------------------------
// KbDetail (overview, pages list, settings sheet)
// ---------------------------------------------------------------------------

test.describe("KbDetail (overview, pages list, settings sheet)", () => {
  test("lands on index with six overview cards carrying live counts", async ({
    page,
  }) => {
    await openApp(page, `/#/kb/${KB_ALPHA}`);
    const main = page.locator("main");

    // Exact name: the rendered index page adds a second h1 "<kb> wiki", which a
    // substring match would also hit (strict-mode violation, #313).
    await expect(
      page.getByRole("heading", { name: KB_ALPHA, exact: true }),
    ).toBeVisible();
    const inv = FIXTURE_INVENTORY;
    const expected: Array<[string, string, string]> = [
      ["Index", "wiki root", "1"],
      ["Concepts", "cross-linked", String(inv.concepts.length)],
      ["Entities", "people · orgs", String(inv.entities.length)],
      ["Summaries", "per-document", String(inv.summaries.length)],
      ["Reports", "lint · recompile", String(inv.reports.length)],
      ["Documents", "compiled docs", String(inv.document_count)],
    ];
    for (const [label, caption, count] of expected) {
      const row = main
        .getByRole("button")
        .filter({ hasText: caption })
        .filter({ hasText: label });
      await expect(row, `overview card "${label}"`).toHaveCount(1);
      await expect(row.getByText(count, { exact: true })).toHaveCount(1);
    }

    // The index page is the wiki home and renders as Markdown in the reader.
    await expect(page.getByText("wiki/index.md", { exact: true })).toBeVisible();
    await expect(
      page.locator("p").filter({ hasText: "Everything here is plain Markdown." }),
    ).toHaveCount(1);
    // Both h1s are on the page now, so the page-title locator must still resolve
    // to exactly one element: a non-exact name fails here every time (#313).
    await expect(
      page.getByRole("heading", { name: KB_ALPHA, exact: true }),
    ).toHaveCount(1);
  });

  test("pages list opens pages in the reader with breadcrumb and edit affordances", async ({
    page,
  }) => {
    await openApp(page, `/#/kb/${KB_ALPHA}`);
    const main = page.locator("main");

    // A type card auto-selects its first page; the sidebar lists the type.
    await main.getByRole("button").filter({ hasText: "cross-linked" }).click();
    await expect(
      main.getByRole("button", { name: CONCEPT_1, exact: true }),
    ).toHaveCount(1);
    await expect(
      page.getByText(
        "wiki/ is a plain Markdown folder on this machine — your data is always yours",
        { exact: true },
      ),
    ).toBeVisible();
    await expect(
      page.getByRole("heading", { name: "Vectorless retrieval algorithm notes" }),
    ).toBeVisible();
    await expect(
      page.getByText(`wiki/concepts/${CONCEPT_1}.md`, { exact: true }),
    ).toBeVisible();

    // Open the second (long-id) page from the list. Exact name matching: the
    // rendered page carries a [[concepts/<stem>]] wikilink BUTTON that contains
    // the same stem as a substring.
    await main.getByRole("button", { name: CONCEPT_2, exact: true }).click();
    await expect(page.getByRole("heading", { name: CONCEPT_2 })).toBeVisible();

    // Concept pages are editable + deletable — both are real buttons.
    const edit = main.getByRole("button", { name: "Edit" });
    await expect(edit).toHaveCount(1);
    await expect(main.getByRole("button", { name: "Delete" })).toHaveCount(1);

    await edit.click();
    const editor = page.getByLabel("Page source (Markdown)");
    await expect(editor).toHaveValue(
      /A long unbreakable identifier must never escape/,
    );
    await expect(page.getByText("Page links", { exact: true })).toBeVisible();
    await expect(
      page.getByText(
        "Manual edits may be overwritten the next time this KB is recompiled.",
        { exact: true },
      ),
    ).toBeVisible();
    await main.getByRole("button", { name: "Cancel" }).click();
    await expect(page.getByLabel("Page source (Markdown)")).toHaveCount(0);
  });

  test("settings sheet shows config, maintenance and danger sections (EN)", async ({
    page,
  }) => {
    const state = await mockApi(page);
    await forceEnglish(page);
    await page.goto(`/#/kb/${KB_ALPHA}`);

    await page.getByRole("button", { name: "Knowledge base settings" }).click();
    const sheet = page.getByRole("dialog");
    await expect(sheet.getByText("Knowledge base settings")).toBeVisible();

    for (const heading of [
      "Config",
      "Credentials (this KB's .env)",
      "Maintenance",
      "Danger zone",
    ]) {
      await expect(sheet.getByText(heading, { exact: true })).toBeVisible();
    }
    // Inherited values render as names/values with their source badge.
    await expect(sheet.getByText("Inherited · global (mimo-v2.6-flash)")).toBeVisible();
    await expect(sheet.getByText("Inherited · global (English)")).toBeVisible();
    await expect(sheet.getByText("Inherited · global (20)")).toBeVisible();

    // Write-only key discipline: presence is shown, the value never is.
    await expect(
      sheet.getByText("Key set (never echoed; enter a new value to rotate)"),
    ).toBeVisible();
    await expect(sheet.getByRole("button", { name: "Clear" })).toHaveCount(1);
    await expect(sheet.getByText("API Base URL (optional)")).toBeVisible();

    // Maintenance: the watcher toggles against the real watch endpoints.
    await expect(sheet.getByText("File watching", { exact: true })).toBeVisible();
    await expect(
      sheet.getByText("Not running · new files auto-compile once started", {
        exact: true,
      }),
    ).toBeVisible();
    await expect(sheet.getByRole("button", { name: "Recompile all" })).toHaveCount(1);
    await expect(sheet.getByRole("button", { name: "Structure check" })).toHaveCount(1);

    await sheet.getByRole("button", { name: "Start watching" }).click();
    await expect(page.getByText("File watching started")).toBeVisible(); // toast
    await expect(
      sheet.getByText(`Watching · /data/openkb-kbs/${KB_ALPHA}/raw`, {
        exact: true,
      }),
    ).toBeVisible();
    await expect(sheet.getByRole("button", { name: "Stop" })).toHaveCount(1);
    expect(state.watchCalls).toEqual(["start"]);

    // Danger zone confirms by typing the KB name before deletion is armed.
    await sheet.getByRole("button", { name: "Delete this knowledge base" }).click();
    await expect(
      sheet.getByText(`Type the KB name (${KB_ALPHA}) to confirm`),
    ).toBeVisible();
    await expect(
      sheet.getByRole("button", { name: "Delete permanently" }),
    ).toHaveCount(1);

    await sheet.getByRole("button", { name: "Close" }).click();
    await expect(sheet).toBeHidden();
  });
});

// ---------------------------------------------------------------------------
// Settings tabs (Model, General, Data sources, About)
// ---------------------------------------------------------------------------

test.describe("Settings tabs", () => {
  test("Model tab: fields, inline validation and a minimal save patch", async ({
    page,
  }) => {
    const state = await mockApi(page);
    await forceEnglish(page);
    await page.goto("/#/settings"); // Model is the default tab

    await expect(page.getByText("Model & threshold", { exact: true })).toBeVisible();
    await expect(
      page.getByText("Default credentials", { exact: true }),
    ).toBeVisible();

    // The scalars are plain inputs (their labels are siblings, not programmatic
    // associations), so they are located by their documented placeholders.
    const threshold = page.getByPlaceholder("20");
    await expect(
      page.getByText("PageIndex threshold (pages)", { exact: true }),
    ).toBeVisible();
    await expect(page.getByPlaceholder("gpt-5.4")).toHaveValue("mimo-v2.6-flash");
    await expect(threshold).toHaveValue("20");
    await expect(page.getByPlaceholder("Not set · enter to enable")).toBeVisible();
    await expect(
      page.getByPlaceholder(/Blank uses the provider default/),
    ).toBeVisible();

    const save = page.getByRole("button", { name: "Save changes" });
    await expect(save).toBeDisabled(); // nothing dirty yet

    // Real validation: a non-whole threshold flags inline.
    await threshold.fill("0.5");
    await expect(threshold).toHaveAttribute("aria-invalid", "true");
    await expect(
      page.getByText("Threshold must be a whole number of 1 or more."),
    ).toBeVisible();

    await threshold.fill("25");
    await expect(page.getByText("Unsaved changes")).toBeVisible();
    await expect(save).toBeEnabled();
    await save.click();

    // Minimal merge-patch: only the changed scalar, RFC-7386 style.
    await expect
      .poll(() => state.globalPatches)
      .toEqual([{ config: { pageindex_threshold: 25 } }]);
    await expect(page.getByText("Global defaults saved")).toBeVisible(); // toast
    await expect(page.getByText("Unsaved changes")).toHaveCount(0);
  });

  test("General tab: language picker, entity vocabulary and KB root", async ({
    page,
  }) => {
    await openApp(page, "/#/settings");
    await page.getByRole("button", { name: "General" }).click();

    await expect(
      page.getByText(
        "The language the compiler writes the wiki in, chosen from the list.",
        { exact: true },
      ),
    ).toBeVisible();
    const lang = page.getByLabel("Wiki output language", { exact: true });
    await expect(lang).toHaveRole("combobox");

    await expect(
      page.locator("p").filter({
        hasText: "The vocabulary used to classify entities extracted at compile time",
      }),
    ).toHaveCount(1);
    await expect(page.getByText("always included")).toBeVisible(); // the "other" chip
    await expect(page.getByText("organization", { exact: true })).toBeVisible();

    await expect(page.getByText("Knowledge base root", { exact: true })).toBeVisible();
    await expect(page.getByPlaceholder("e.g. ~/openkb")).toHaveValue(KB_ROOT);
    await expect(page.getByRole("button", { name: "Save changes" })).toBeVisible();
  });

  test("Data sources tab: honest note and three connector cards", async ({ page }) => {
    await openApp(page, "/#/settings");
    await page.getByRole("button", { name: "Data sources" }).click();

    await expect(
      page.getByText(
        "Amazon S3, Google Drive, and OneDrive are connected from a knowledge base page.",
        { exact: true },
      ),
    ).toBeVisible();
    // The cards never fake a connection — with no KB open they say so.
    await expect(
      page.getByText("Open a knowledge base to connect Amazon S3.", { exact: true }),
    ).toBeVisible();
    await expect(
      page.getByText("Open a knowledge base to connect Google Drive.", {
        exact: true,
      }),
    ).toBeVisible();
    await expect(
      page.getByText("Open a knowledge base to connect OneDrive.", { exact: true }),
    ).toBeVisible();
    for (const label of ["Google Drive", "Amazon S3", "OneDrive"]) {
      await expect(
        page.locator("a, button").filter({ hasText: label }),
        `connector card "${label}" must be a link or button`,
      ).toHaveCount(1);
    }
  });

  test("About tab: version train, build line, fork credit and thanks", async ({
    page,
  }) => {
    await openApp(page, "/#/settings");
    await page.getByRole("button", { name: "About" }).click();

    await expect(page.getByText(`v${FIXTURE_META.version}`, { exact: true })).toBeVisible();
    await expect(page.getByText("Apache-2.0")).toBeVisible();
    // The build stamp sits on its own line: `build: <stamp> · <channel>`.
    await expect(
      page.getByText(
        `build: ${FIXTURE_META.build} · ${FIXTURE_META.channel}`,
        { exact: true },
      ),
    ).toBeVisible();
    await expect(
      page.getByText("fork: OpenKB Community Edition by sysadmins", { exact: true }),
    ).toBeVisible();
    await expect(page.getByText("Forked repo — mike-011/OpenKB")).toBeVisible();
    await expect(page.getByText("Thanks to:")).toBeVisible();
  });
});

// ---------------------------------------------------------------------------
// English UI sweep
// ---------------------------------------------------------------------------

test.describe("English UI", () => {
  const CYRILLIC = /[\u0400-\u04FF]/;

  test("every page renders English copy only (no Cyrillic)", async ({ page }) => {
    await mockApi(page);
    await forceEnglish(page);

    for (const [url, anchor] of [
      ["/#/", "What would you like to ask?"],
      [`/#/chat/${RESTORE_SESSION_ID}`, "Let me check the wiki first."],
      ["/#/kb", "Each knowledge base is a continuously-compiled wiki"],
      [`/#/kb/${KB_ALPHA}`, KB_ALPHA],
      ["/#/settings", "Model & threshold"],
    ] as const) {
      await page.goto(url);
      await expect(page.getByText(anchor).first()).toBeVisible();
      const text = await page.locator("body").innerText();
      expect(
        text.match(CYRILLIC),
        `${url} must render English copy only, found: ${text.match(CYRILLIC)?.[0]}`,
      ).toBeNull();
      // The shared nav chrome is English on every route (sidebar duplicates
      // the "Knowledge bases" label as a section header).
      await expect(page.getByText("Home", { exact: true }).first()).toBeVisible();
      await expect(
        page.getByText("Knowledge bases", { exact: true }).first(),
      ).toBeVisible();
      await expect(page.getByText("Settings", { exact: true }).first()).toBeVisible();
    }
  });
});
