import { test, expect, type Page, type Locator } from "@playwright/test";

// Design-contract spring (#95): the wiki output language must be a CLOSED
// picker that shows language NAMES while the config stores ISO 639-1 CODES
// (helpers show names, never raw codes; autocomplete=off on code inputs).
// The pre-fix control was a free-text <input list=…> whose datalist offered
// NAMES as stored values while DEFAULT_CONFIG["language"] is the CODE "en" —
// so the very first expectation (a labelled <select>) fails on the old code.
// All /api/v1/config traffic is mocked (PATCH bodies are asserted, nothing
// writes to ~/.config/openkb/). Fixture values are fake (data-hygiene rule).
// Supported wiki-output languages (owner decision 2026-12-04): exactly English
// and Russian. Adding a language is one catalog entry in src/lib/languages.ts
// plus one entry in SUPPORTED — the list expectations below derive from it.
const SUPPORTED = [
  { code: "en", name: "English" },
  { code: "ru", name: "Русский" },
] as const;
const AUTONYMS = SUPPORTED.map((l) => l.name);
const CODES = SUPPORTED.map((l) => l.code);

function globalConfig(overrides: Record<string, unknown> = {}) {
  return {
    model: "gpt-5.4",
    language: "en",
    pageindex_threshold: 20,
    entity_types: ["other"],
    openai_api_base: null,
    has_api_key: false,
    kb_root: "/data/openkb-kbs",
    kb_root_env_pinned: false,
    ...overrides,
  };
}

interface Recorded {
  config: Record<string, unknown>;
  patches: Array<Record<string, unknown>>;
}

/** Stateful GET/PATCH mock: the GET serves the in-memory config so a reload
 *  round-trips exactly what the PATCH stored (AC3's persistence check). */
async function mockGlobalConfig(
  page: Page,
  initial: Record<string, unknown>,
): Promise<Recorded> {
  const state: Recorded = { config: initial, patches: [] };
  await page.route("**/api/v1/config*", async (route) => {
    const req = route.request();
    if (req.method() === "PATCH") {
      const body = req.postDataJSON();
      state.patches.push(body);
      state.config = {
        ...state.config,
        ...(body.config ?? {}),
        ...(body.kb_root !== undefined ? { kb_root: body.kb_root } : {}),
        ...(body.openai_api_base !== undefined
          ? { openai_api_base: body.openai_api_base }
          : {}),
      };
      await route.fulfill({ json: state.config });
    } else {
      await route.fulfill({ json: state.config });
    }
  });
  await page.route("**/api/v1/kbs*", (route) =>
    route.fulfill({
      json: { root: "/data/openkb-kbs", knowledge_bases: [] },
    }),
  );
  return state;
}

async function openGeneral(page: Page): Promise<void> {
  await page.goto("/#/settings");
  await page.getByText("General", { exact: true }).click();
}

function optionValues(select: Locator): Promise<string[]> {
  return select
    .locator("option")
    .evaluateAll((els) => els.map((e) => (e as HTMLOptionElement).value));
}

test("wiki language is a labelled <select> of language names (AC1, AC2, AC4)", async ({
  page,
}) => {
  await mockGlobalConfig(page, globalConfig());
  await openGeneral(page);

  const lang = page.getByLabel("Wiki output language", { exact: true });
  await expect(
    lang,
    "the wiki language field must be a labelled select/combobox, not free text",
  ).toHaveRole("combobox");
  await expect(lang).toHaveAttribute(
    "autocomplete",
    "off",
    // AC4: no browser autofill over a code-carrying control.
  );

  // AC1: no datalist suggestions and no list= hook on the field.
  await expect(page.locator("datalist")).toHaveCount(0);
  expect(await lang.getAttribute("list")).toBeNull();

  // AC2: labels are language names (autonyms), values are ISO 639-1 codes.
  expect(await lang.locator("option").allTextContents()).toEqual(AUTONYMS);
  expect(await optionValues(lang)).toEqual(CODES);

  // AC2: the helper under the field carries no raw codes, and is
  // programmatically tied to the control (aria-describedby).
  await expect(lang).toHaveAttribute("aria-describedby", "wiki-language-desc");
  const helper = page.locator("#wiki-language-desc");
  await expect(helper).toBeVisible();
  // The helper carries no raw codes (catalog codes or the legacy "ja") and
  // never echoes a legacy free-text value ("Japanese").
  const rawCodeRe = new RegExp(`\\b(${[...CODES, "ja"].join("|")})\\b`, "i");
  expect(await helper.innerText()).not.toMatch(rawCodeRe);
  expect(await helper.innerText()).not.toContain("Japanese");
});

// AC3 must hold for EVERY supported language: the pick is saved as the CODE
// and, after a reload, the picker shows the NAME again.
for (const { code, name } of SUPPORTED) {
  test(`save stores the code "${code}"; reload shows "${name}" (AC3)`, async ({
    page,
  }) => {
    // Start from the other supported language so picking this one is a change.
    const other = code === "en" ? "ru" : "en";
    const state = await mockGlobalConfig(page, globalConfig({ language: other }));
    await openGeneral(page);

    await page.getByLabel("Wiki output language", { exact: true }).selectOption(code);
    await page.getByRole("button", { name: "Save changes" }).click();

    // The PATCH body carries the CODE, and GET /api/v1/config now serves it.
    await expect.poll(() => state.patches).toHaveLength(1);
    expect(state.patches[0]).toMatchObject({ config: { language: code } });
    expect(state.config.language).toBe(code);

    // Reload: the selected language is shown by NAME and stays selected.
    await page.reload();
    await openGeneral(page);
    const lang = page.getByLabel("Wiki output language", { exact: true });
    await expect(lang).toHaveValue(code);
    await expect(lang.locator("option:checked")).toHaveText(name);
  });
}

test('legacy stored name "English" normalises to code "en" on the next save (AC6)', async ({
  page,
}) => {
  const state = await mockGlobalConfig(page, globalConfig({ language: "English" }));
  await openGeneral(page);

  // Recognised: the catalog code is selected and labelled by the autonym.
  const lang = page.getByLabel("Wiki output language", { exact: true });
  await expect(lang).toHaveValue("en");
  await expect(lang.locator("option:checked")).toHaveText("English");

  // The next save persists the normalised CODE, not the legacy name.
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect.poll(() => state.patches).toHaveLength(1);
  expect(state.patches[0]).toMatchObject({ config: { language: "en" } });
});

for (const unknown of ["Japanese", "ja"]) {
  test(`unknown stored value "${unknown}" is preserved, not swapped for the first option (AC6)`, async ({
    page,
  }) => {
    const state = await mockGlobalConfig(page, globalConfig({ language: unknown }));
    await openGeneral(page);

    // Not in the catalog: kept as its own option and still selected — the
    // field must never silently fall back to the first list element.
    const lang = page.getByLabel("Wiki output language", { exact: true });
    await expect(lang).toHaveValue(unknown);
    await expect(lang.locator("option:checked")).toHaveText(unknown);

    // Nothing to normalise: a bare save is a no-op and the value survives.
    await expect(page.getByRole("button", { name: "Save changes" })).toBeDisabled();
    expect(state.patches).toEqual([]);
    expect(state.config.language).toBe(unknown);

    // …until the user picks another language; then the CODE is stored.
    await lang.selectOption("ru");
    await page.getByRole("button", { name: "Save changes" }).click();
    await expect.poll(() => state.patches[0]).toMatchObject({ config: { language: "ru" } });
  });
}

// ---- Per-KB settings dialog (AC5) -----------------------------------------
const KB_CONFIG = {
  model: "gpt-5.4",
  language: "en",
  pageindex_threshold: 20,
  entity_types: ["other"],
  openai_api_base: null,
  has_api_key: false,
  sources: {
    model: "global",
    language: "global",
    pageindex_threshold: "default",
    entity_types: "default",
  },
  global_values: {
    model: "gpt-5.4",
    language: "en",
    pageindex_threshold: null,
    entity_types: null,
  },
};

const FIXTURE_KB = "alpha_kb_00000000000000000001";

async function mockKbDialog(
  page: Page,
  /** Hold every PATCH response this long (uniform and order-preserving — a
   *  slow server, not a reordering one) so a test can act while a save is
   *  still in flight. */
  patchHoldMs = 0,
): Promise<Array<Record<string, unknown>>> {
  const patches: Array<Record<string, unknown>> = [];
  await page.route("**/api/v1/kb/config*", async (route) => {
    const req = route.request();
    if (req.method() === "PATCH") {
      const body = req.postDataJSON();
      patches.push(body);
      if (patchHoldMs) await new Promise((r) => setTimeout(r, patchHoldMs));
      await route.fulfill({
        json: {
          ...KB_CONFIG,
          language: body.config?.language ?? KB_CONFIG.language,
          sources: {
            ...KB_CONFIG.sources,
            language: body.config?.language ? "kb" : "global",
          },
        },
      });
    } else {
      await route.fulfill({ json: KB_CONFIG });
    }
  });
  await page.route("**/api/v1/list*", (route) =>
    route.fulfill({
      json: {
        documents: [],
        document_count: 2,
        summaries: [],
        concepts: ["intro"],
        entities: [],
        reports: [],
      },
    }),
  );
  await page.route("**/api/v1/page*", (route) =>
    route.fulfill({ json: { path: "index.md", content: "# alpha\n" } }),
  );
  await page.route("**/api/v1/watch/status*", (route) =>
    route.fulfill({ json: { active: false, counters: {}, recent_events: [] } }),
  );
  await page.route("**/api/v1/kbs*", (route) =>
    route.fulfill({
      json: { root: "/data/openkb-kbs", knowledge_bases: [] },
    }),
  );
  return patches;
}

test("KB override language: same picker, badge shows the language name (AC5)", async ({
  page,
}) => {
  const patches = await mockKbDialog(page);
  await page.goto(`/#/kb/${FIXTURE_KB}`);
  await page.getByRole("button", { name: "Knowledge base settings" }).click();

  // Inherited state: the badge shows the language NAME, never the raw code.
  const badge = page.locator('[data-field="language"]');
  await expect(badge).toContainText("Inherited · global (English)");
  await expect(
    badge,
    "the inherited badge must show the language name, not the code",
  ).not.toContainText("(en)");

  // Override state: the same closed <select> of autonyms, storing codes.
  await page
    .getByRole("switch", { name: "Override Wiki output language for this KB" })
    .click();
  const lang = page.getByLabel("Wiki output language", { exact: true });
  await expect(
    lang,
    "the KB language override must be the same labelled select",
  ).toHaveRole("combobox");
  await expect(lang).toHaveValue("en");
  expect(await lang.locator("option").allTextContents()).toEqual(AUTONYMS);

  await lang.selectOption("ru");
  // The save is a network round-trip: wait for it to land instead of sampling
  // `patches` synchronously right after selectOption — that sampling race is
  // what red-ed main (CI run 47451447742: under 2-worker load the assertion ran
  // before the "ru" PATCH was recorded and saw the previous, "en" patch).
  await expect
    .poll(() => patches[patches.length - 1])
    .toMatchObject({ config: { language: "ru" } });
});

// Regression spring (#117): a pick made while another save is in flight must
// be APPLIED (persisted after the in-flight save) or VISIBLY IGNORED (the
// control disabled) — never silently swallowed. Before the fix the onChange
// guard `code !== effective` dropped such a pick: `effective` is the pre-save
// server value while a save is in flight, so the pick looked like a no-op and
// the in-flight save's response then snapped the picker back over it.
test("KB override language: a pick during an in-flight save is applied, never swallowed (#117)", async ({
  page,
}) => {
  // Uniform 250 ms hold per PATCH: a wide, order-preserving in-flight window.
  const patches = await mockKbDialog(page, 250);
  await page.goto(`/#/kb/${FIXTURE_KB}`);
  await page.getByRole("button", { name: "Knowledge base settings" }).click();

  // Save #1 seeds the override with the inherited value ("en").
  await page
    .getByRole("switch", { name: "Override Wiki output language for this KB" })
    .click();
  const lang = page.getByLabel("Wiki output language", { exact: true });
  await expect(lang).toHaveValue("en");

  // Save #2: pick "ru" — it goes in flight immediately…
  await lang.selectOption("ru");
  // …and while it runs the picker VISIBLY ignores input (disabled = the
  // "visibly ignored" half of the contract).
  await expect(lang).toBeDisabled();

  // But a change event already on its way when the save started (the
  // pre-disable render window) must never be SILENTLY swallowed: deliver one
  // straight to the control, exactly as a slipped event would arrive.
  await lang.evaluate((el) => {
    const sel = el as HTMLSelectElement;
    sel.value = "en";
    sel.dispatchEvent(new Event("change", { bubbles: true }));
  });

  // The slipped pick is APPLIED: saves land in pick order and the picker
  // settles on the LAST pick. (`patches` fills via the network round-trip —
  // poll it, never sample synchronously.)
  await expect
    .poll(() => patches.map((p) => (p.config as { language?: string }).language))
    .toEqual(["en", "ru", "en"]);
  await expect(lang).toHaveValue("en");
});
