import { test, expect } from "@playwright/test";
import { forceEnglish, mockApi } from "./helpers";

// #770: a type is cleaned when it is added, as the server cleans it, so no type
// changes or disappears only on save.
test("entity types take every alphabet and say when characters are left out", async ({ page }) => {
  const state = await mockApi(page);
  await forceEnglish(page);
  await page.goto("/#/settings");
  const main = page.locator("main");
  await main.getByRole("button", { name: "General" }).click();
  const field = main.getByRole("textbox", { name: "Add a type, press Enter" });
  const note = main.getByText("Some characters were left out.");

  await field.fill("Проект, пам\u2019ятка");
  await field.press("Enter");
  await expect(main.getByText("проект", { exact: true })).toBeVisible();
  await expect(main.getByText("пам'ятка", { exact: true })).toBeVisible();
  await expect(note).toHaveCount(0);

  // The same word with other signs for the apostrophe is the same type.
  await field.fill("Пам\u02bcятка, пам`ятка, пам'ятка");
  await field.press("Enter");
  await expect(field).toHaveValue("");
  await expect(main.getByText("пам'ятка", { exact: true })).toHaveCount(1);
  await expect(main.getByText("памятка", { exact: true })).toHaveCount(0);
  await expect(note).toHaveCount(0);

  await field.fill("R&D, {}");
  await field.press("Enter");
  await expect(main.getByText("rd", { exact: true })).toBeVisible();
  await expect(note).toBeVisible();

  await main.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByText("Global defaults saved")).toBeVisible();
  expect(state.globalPatches).toEqual([
    { config: { entity_types: ["person", "organization", "other", "проект", "пам'ятка", "rd"] } },
  ]);
});
