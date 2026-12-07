import { expect, test } from "@playwright/test";

// UI-locale spring (Russian interface): the chrome switcher must reach Russian
// in one step from English (cycle order en → ru), render translated labels and leak neither raw i18n keys
// (`common.save`-style) nor Chinese fallback text (fallback = en, so a skipped
// key shows English — never hieroglyphs — on a non-Chinese UI).
// The UI language is a client-side choice (localStorage `openkb_lang`), so no
// config API mocking is needed; the seeded value pins a deterministic start.
const RAW_KEY = /\b(?:common|home|kbList|kb|kbSettings|settings|chat|artifacts)\.[A-Za-z]/;
const CJK = /[\u4e00-\u9fff]/;

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("openkb_lang", "en"));
});

test("switching to Russian translates the UI and leaks no raw keys or Chinese (AC1, AC4)", async ({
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
  expect(body, "fallback is English — no Chinese on a non-Chinese UI").not.toMatch(CJK);
});
