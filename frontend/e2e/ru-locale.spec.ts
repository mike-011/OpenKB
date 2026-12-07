import { expect, test } from "@playwright/test";

// UI-locale spring (Russian interface): exactly two UI locales ship (en + ru),
// so the chrome switcher must reach Russian in one step from English and back
// to English in the next (cycle order en → ru), render translated labels and
// leak neither raw i18n keys (`common.save`-style) nor CJK fallback text
// (fallback = en, so a skipped key shows English, never CJK, on any UI).
// The UI language is a client-side choice (localStorage `openkb_lang`), so no
// config API mocking is needed; the seeded value pins a deterministic start.
const RAW_KEY = /\b(?:common|home|kbList|kb|kbSettings|settings|chat|artifacts)\.[A-Za-z]/;
const CJK = /[\u4e00-\u9fff]/;

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("openkb_lang", "en"));
});

test("switching to Russian translates the UI and leaks no raw keys or CJK text (AC1, AC4)", async ({
  page,
}) => {
  await page.goto("/");
  await expect(page.getByText("Knowledge bases", { exact: true }).first()).toBeVisible();

  // en → ru is one step along the switcher's cycle order.
  await page.getByRole("button", { name: /^(Language: |Язык: )/ }).click();

  await expect(page.getByText("О чём вы хотите спросить?", { exact: true })).toBeVisible();
  await expect(page.getByText("Главная", { exact: true }).first()).toBeVisible();
  await expect(page.getByText("Базы знаний", { exact: true }).first()).toBeVisible();
  await expect(page.getByText("Настройки", { exact: true }).first()).toBeVisible();

  const body = await page.locator("body").innerText();
  expect(body, "raw i18n keys must never render").not.toMatch(RAW_KEY);
  expect(body, "fallback is English — no CJK text on the UI").not.toMatch(CJK);
});

test("the language switcher cycles en → ru → en and reaches no third language (AC3)", async ({ page }) => {
  await page.goto("/");
  const toggle = page.getByRole("button", { name: /^(Language: |Язык: )/ });
  await expect(toggle).toHaveAccessibleName("Language: English");
  await toggle.click();
  await expect(toggle).toHaveAccessibleName("Язык: Русский");
  await toggle.click();
  await expect(toggle).toHaveAccessibleName("Language: English");
});

// The UI-language contract (frontend/src/lib/language.tsx): a stored value
// outside SUPPORTED_LANGUAGES falls through to browser detection, never breaks
// the chrome. Detection is pinned to en-US so the expectation is deterministic.
test.describe("a stored language outside the supported set", () => {
  test.use({ locale: "en-US" });

  test("falls back to browser detection (en)", async ({ page }) => {
    // A stale stored value (e.g. left behind by a removed locale) must be ignored.
    await page.addInitScript(() => localStorage.setItem("openkb_lang", "xx"));
    await page.goto("/");
    const toggle = page.getByRole("button", { name: /^(Language: |Язык: )/ });
    await expect(toggle).toHaveAccessibleName("Language: English");
  });
});
