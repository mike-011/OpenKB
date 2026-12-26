import { test, expect } from "@playwright/test";
import { KB_ALPHA, mockApi } from "./helpers";

// #805, #811: the counters and events of the file watcher are named in the language of the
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

const EVENTS = ["file_start", "file_done", "error", "watcher_draining", "watcher_stopped", "new_event"];
const EVENT_LABELS = {
  en: ["Adding", "Finished", "Error", "Finishing the last files", "Watching stopped", "Unknown event"],
  ru: [
    "Добавляется",
    "Обработано",
    "Ошибка",
    "Завершаются последние файлы",
    "Отслеживание остановлено",
    "Неизвестное событие",
  ],
};

for (const lang of ["en", "ru"] as const) {
  test(`the watcher events have labels: ${lang}`, async ({ page }) => {
    let shown: string[] = [];
    await mockApi(page);
    await page.addInitScript((l) => window.localStorage.setItem("openkb_lang", l), lang);
    await page.route("**/api/v1/watch/status", (route) =>
      route.fulfill({
        json: {
          kb: KB_ALPHA,
          active: true,
          raw_dir: "",
          counters: {},
          recent_events: shown.map((event, i) => ({ ts: i, event, data: { original_name: `${i}.md` } })),
        },
      }),
    );
    // The page shows the last five events.
    for (const start of [0, 1]) {
      shown = EVENTS.slice(start, start + 5);
      await page.goto("about:blank");
      await page.goto(`/#/kb/${KB_ALPHA}`);
      await page.getByRole("button", { name: SETTINGS[lang] }).click();
      for (const [i, label] of EVENT_LABELS[lang].slice(start, start + 5).entries()) {
        const row = page.getByText(`${i}.md`, { exact: true }).locator("..");
        await expect(row).toHaveText(`${label}${i}.md`);
      }
    }
  });
}
