import { test, expect, type Page } from "@playwright/test";
import { KB_ALPHA, forceEnglish, mockApi } from "./helpers";

// #751: a section of the knowledge base page fades in when it is chosen, but not
// in a fast run through the cards. StrictMode renders twice in a development
// build only, so to repeat the fault of #751 build with
// `NODE_ENV=development npx vite build --mode development`.

const card = (page: Page, text: string) =>
  page.locator("main").getByRole("button").filter({ hasText: text });

/** Click the cards one after the other; how transparent the last section was. */
const lowestOpacity = (page: Page, texts: string[]) =>
  page.evaluate(async (wanted) => {
    const frame = () => new Promise((r) => requestAnimationFrame(r));
    for (const text of wanted) {
      const button = [...document.querySelectorAll<HTMLElement>("main button")].find((b) =>
        b.textContent?.includes(text),
      );
      button!.click();
      await frame();
    }
    let lowest = 1;
    for (let i = 0; i < 10; i++) {
      const section = document.querySelector("main section")!;
      lowest = Math.min(lowest, Number(getComputedStyle(section).opacity));
      await frame();
    }
    return lowest;
  }, texts);

test("a chosen section fades in, a fast run through the cards does not", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await page.goto(`/#/kb/${KB_ALPHA}`);
  await expect(card(page, "cross-linked")).toBeVisible();

  expect(await lowestOpacity(page, ["cross-linked"])).toBeLessThan(1);
  await page.waitForTimeout(600);
  expect(await lowestOpacity(page, ["compiled docs"])).toBeLessThan(1);
  await page.waitForTimeout(600);
  expect(await lowestOpacity(page, ["cross-linked", "compiled docs"])).toBe(1);
});
