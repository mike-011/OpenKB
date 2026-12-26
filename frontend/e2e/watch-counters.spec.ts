import { test, expect } from "@playwright/test";
import { KB_ALPHA, mockApi } from "./helpers";

// #805: the counters of the file watcher are named in the language of the
// interface, never with the internal names of the server.

const COUNTERS = { added: 3, added_partial: 4, skipped: 5, failed: 6, new_status: 7 };
const LABELS = {
  en: ["Added3", "Added, incomplete4", "Skipped5", "Failed6", "Unknown result7"],
  ru: [
    "Добавлено3",
    "Добавлено не полностью4",
    "Пропущено5",
    "Ошибка6",
    "Неизвестный результат7",
  ],
};
const SETTINGS = { en: "Knowledge base settings", ru: "Настройки базы знаний" };

for (const lang of ["en", "ru"] as const) {
  test(`the watcher counters have labels: ${lang}`, async ({ page }) => {
    await mockApi(page);
    await page.addInitScript((l) => window.localStorage.setItem("openkb_lang", l), lang);
    await page.route("**/api/v1/watch/status", (route) =>
      route.fulfill({
        json: { kb: KB_ALPHA, active: true, raw_dir: "", counters: COUNTERS, recent_events: [] },
      }),
    );
    await page.goto(`/#/kb/${KB_ALPHA}`);
    await page.getByRole("button", { name: SETTINGS[lang] }).click();
    for (const label of LABELS[lang]) {
      await expect(page.getByText(label, { exact: true })).toBeVisible();
    }
    await expect(page.getByText(/added_partial|new_status/)).toHaveCount(0);
  });
}
