import { test, expect } from "@playwright/test";
import { KB_ALPHA, mockApi } from "./helpers";

// #793: the server answers a saved cloud source with a message that can carry
// a warning (plain http, #745). It is shown as it is and stays until closed.
const ENDPOINT = "http://s3.noname099.xyz";
const SAVED = `Binding \`papers\` saved (s3://docs/ at ${ENDPOINT}).`;
const WARNING = `Warning: ${ENDPOINT} uses plain http, so the documents are not encrypted on the way.`;
const TEXTS = {
  en: { name: "Name", save: "Save binding", frame: "Answer of the server", sync: "Sync", close: "Close" },
  ru: {
    name: "Название",
    save: "Сохранить привязку",
    frame: "Ответ сервера",
    sync: "Синхронизировать",
    close: "Закрыть",
  },
};

for (const [lang, text] of Object.entries(TEXTS)) {
  test(`the answer to a saved source stays until closed (${lang})`, async ({ page }) => {
    await mockApi(page);
    await page.addInitScript((l) => localStorage.setItem("openkb_lang", l), lang);
    const row = { name: "papers", provider: "s3", description: "s3://docs/", stale: true, error: null };
    let bound = false;
    await page.route("**/api/v1/connectors?*", (route) =>
      route.fulfill({ json: { connectors: bound ? [row] : [] } }),
    );
    await page.route("**/api/v1/connectors", (route) => {
      bound = true;
      return route.fulfill({ json: { message: `${SAVED}\n${WARNING}` } });
    });
    await page.route("**/api/v1/connectors/sync", (route) =>
      route.fulfill({ json: { exit_code: 0, results: [{ name: "papers", not_processed: [] }] } }),
    );
    await page.goto(`/#/kb/${KB_ALPHA}`);
    await page.getByRole("button", { name: /Documents|Документы/ }).first().click();
    // The S3 form is the only one with an endpoint field.
    const form = page.locator("form").filter({ hasText: "Cloudflare R2" });
    await form.getByLabel(text.name, { exact: true }).fill("papers");
    await form.getByRole("button", { name: text.save }).click();

    const answer = page.getByRole("status").filter({ hasText: text.frame });
    await expect(answer).toContainText(SAVED);
    await expect(answer).toContainText(WARNING);
    // A sync does not take it away.
    await page.getByRole("button", { name: text.sync, exact: true }).click();
    await expect(page.getByRole("button", { name: text.sync, exact: true })).toBeEnabled();
    await expect(answer).toBeVisible();

    await answer.getByRole("button", { name: text.close, exact: true }).click();
    await expect(answer).toHaveCount(0);
  });
}
