import { test, expect, type Page } from "@playwright/test";
import { forceEnglish, KB_ALPHA, mockApi } from "./helpers";

const DETAIL = "Cannot use config.yaml: 'model' must be text such as 'openai/gpt-5.4'.";

/** The settings answer 409 until a PATCH has set a model. */
async function damaged(page: Page, path: string): Promise<unknown[]> {
  const patches: unknown[] = [];
  await page.route(`**${path}*`, async (route) => {
    const request = route.request();
    if (request.method() === "PATCH") patches.push(request.postDataJSON());
    if (patches.length > 0) return route.fallback();
    return route.fulfill({ status: 409, json: { detail: DETAIL } });
  });
  return patches;
}

test("a damaged global model can be replaced on the settings page", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  const patches = await damaged(page, "/api/v1/config");
  await page.goto("/#/settings");
  await expect(page.getByText(DETAIL)).toBeVisible();

  const form = page.locator("form").filter({ has: page.getByLabel("Model") });
  await expect(form.getByRole("button", { name: "Save changes" })).toBeDisabled();
  await form.getByLabel("Model").fill(" openai/new ");
  await form.getByRole("button", { name: "Save changes" }).click();

  await expect(page.getByText("Global defaults saved")).toBeVisible();
  await expect(page.getByText(DETAIL)).toHaveCount(0);
  await expect(page.locator("main input").first()).toBeEnabled();
  expect(patches).toEqual([{ config: { model: "openai/new" } }]);
});

test("a damaged model of a knowledge base can be replaced in its settings", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  const patches = await damaged(page, "/api/v1/kb/config");
  await page.goto(`/#/kb/${KB_ALPHA}`);
  await page.getByRole("button", { name: "Knowledge base settings" }).click();
  const sheet = page.getByRole("dialog");
  await expect(sheet.getByText(DETAIL)).toBeVisible();

  await sheet.getByLabel("Model").fill("openai/new");
  await sheet.getByLabel("Model").press("Enter");
  await expect(sheet.getByText(DETAIL)).toHaveCount(0);
  await expect(sheet.getByText("API Key")).toBeVisible();
  expect(patches).toMatchObject([{ config: { model: "openai/new" } }]);
});

test("another error of the settings offers no new model", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await page.route("**/api/v1/config", (route) =>
    route.fulfill({ status: 500, json: { detail: "Cannot read global.yaml: line 3" } }),
  );
  await page.goto("/#/settings");
  await expect(page.getByText("Cannot read global.yaml: line 3")).toBeVisible();
  await expect(page.locator("form")).toHaveCount(0);
});
