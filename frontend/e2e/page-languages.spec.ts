import { test, expect, type Page } from "@playwright/test";
import { CONCEPT_1, CONCEPT_2, FIXTURE_KB_CONFIG, KB_ALPHA, forceEnglish, mockApi } from "./helpers";

// A page can be read in another language than the one of the wiki (#1054).

const TEXT: Record<string, string> = { en: "warm text", ru: "тёплый текст" };

async function open(page: Page, languages = ["en", "ru"]) {
  const asked: (string | undefined)[] = [];
  const server = { languages, fail: 0, gate: Promise.resolve() };
  await mockApi(page);
  await page.route("**/api/v1/page", async (route) => {
    const { path, lang } = route.request().postDataJSON();
    if (!path.startsWith("concepts/")) return route.fallback();
    asked.push(lang);
    if (lang) await server.gate;
    if (lang && server.fail) return route.fulfill({ status: server.fail, json: { detail: "The model lost links." } });
    const language = lang ?? server.languages[0];
    const content = `# ${path}\n\n${TEXT[language]}`;
    return route.fulfill({ json: { path, content, version: "v1", language, languages: server.languages } });
  });
  await forceEnglish(page);
  await page.goto(`/#/kb/${KB_ALPHA}?page=concepts/${CONCEPT_1}`);
  await expect(page.getByText(TEXT.en)).toBeVisible();
  return { asked, server };
}

const language = (page: Page) => page.getByRole("group", { name: "Language of the page" });
const pick = (page: Page, name: string) => language(page).getByRole("button", { name }).click();
const edit = (page: Page) => page.getByRole("button", { name: "Edit", exact: true });

test("the reader switches the language and keeps it on the next page", async ({ page }) => {
  const { asked, server } = await open(page);
  let answer = () => {};
  server.gate = new Promise<void>((resolve) => (answer = resolve));
  await pick(page, "Русский");
  await expect(page.getByText(/Translating the page/)).toBeVisible();
  await expect(page.getByText(TEXT.en)).toHaveCount(0);
  answer();
  await expect(page.getByText(TEXT.ru)).toBeVisible();
  await expect(language(page).getByRole("button", { name: "Русский" })).toHaveAttribute("aria-pressed", "true");
  await expect(edit(page)).toHaveCount(0);

  await page.locator("main").getByRole("button", { name: CONCEPT_2, exact: true }).click();
  await expect(page.getByText(`concepts/${CONCEPT_2}`, { exact: true })).toBeVisible();
  await expect(page.getByText(TEXT.ru)).toBeVisible();
  await pick(page, "English");
  await expect(page.getByText(TEXT.en)).toBeVisible();
  await expect(edit(page)).toBeVisible();
  expect(asked.at(-1)).toBeUndefined();
});

test("a translation that fails leaves the way back", async ({ page }) => {
  const { server } = await open(page);
  server.fail = 502;
  await pick(page, "Русский");
  await expect(page.getByText(/The model lost links/)).toBeVisible();
  await pick(page, "English");
  await expect(page.getByText(TEXT.en)).toBeVisible();
});

test("a language that was taken away leads back to the original", async ({ page }) => {
  const { server } = await open(page);
  server.fail = 400;
  server.languages = ["en"];
  await pick(page, "Русский");
  await expect(page.getByText(TEXT.en)).toBeVisible();
  await expect(language(page)).toHaveCount(0);
});

test("with one language there is no switch", async ({ page }) => {
  await open(page, ["en"]);
  await expect(edit(page)).toBeVisible();
  await expect(language(page)).toHaveCount(0);
});

test("the settings offer the other languages and store the list", async ({ page }) => {
  const { server } = await open(page, ["en"]);
  const sent: unknown[] = [];
  await page.route("**/api/v1/kb/config*", (route) => {
    if (route.request().method() === "PATCH") {
      const { config } = route.request().postDataJSON();
      sent.push(config);
      server.languages = config.languages ?? ["en"];
    }
    return route.fulfill({ json: { ...FIXTURE_KB_CONFIG, languages: server.languages } });
  });
  await page.getByRole("button", { name: "Knowledge base settings" }).click();
  const russian = page.getByRole("checkbox", { name: "Русский" });
  await expect(page.getByRole("checkbox", { name: "English" })).toHaveCount(0);
  await russian.click();
  await expect(russian).toBeChecked();
  await page.keyboard.press("Escape");
  await expect(language(page)).toBeVisible();
  await page.getByRole("button", { name: "Knowledge base settings" }).click();
  await russian.click();
  await expect(russian).not.toBeChecked();
  expect(sent).toEqual([{ languages: ["en", "ru"] }, { languages: null }]);
});

test("the way back stays after leaving the knowledge base", async ({ page }) => {
  const { server } = await open(page);
  server.fail = 502;
  await pick(page, "Русский");
  await expect(page.getByText(/The model lost links/)).toBeVisible();
  await page.evaluate(() => (location.hash = "#/"));
  await expect(language(page)).toHaveCount(0);
  await page.evaluate((hash) => (location.hash = hash), `#/kb/${KB_ALPHA}?page=concepts/${CONCEPT_1}`);
  await pick(page, "English");
  await expect(page.getByText(TEXT.en)).toBeVisible();
});

test("a language that becomes the one of the wiki can be edited", async ({ page }) => {
  const { server } = await open(page);
  await pick(page, "Русский");
  await expect(page.getByText(TEXT.ru)).toBeVisible();
  server.languages = ["ru", "en"];
  await page.locator("main").getByRole("button", { name: CONCEPT_2, exact: true }).click();
  await expect(page.getByText(`concepts/${CONCEPT_2}`, { exact: true })).toBeVisible();
  await expect(edit(page)).toBeVisible();
});
