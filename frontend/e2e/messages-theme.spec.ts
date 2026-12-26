import { test, expect, type Page } from "@playwright/test";
import { forceEnglish, mockApi } from "./helpers";

// #769: the text of the page showed through the messages in the corner, and
// they followed the theme of the system, not the chosen one.

async function showMessage(page: Page, theme: "light" | "dark") {
  await mockApi(page);
  await forceEnglish(page);
  await page.addInitScript((t) => window.localStorage.setItem("openkb_theme", t), theme);
  await page.goto("/#/settings");
  await page.locator("main input").first().fill("fake/other-model");
  await page.getByRole("button", { name: "Save changes" }).click();
  const message = page.locator("[data-sonner-toast]");
  await expect(message).toBeVisible();
  return message.evaluate((el) => {
    const own = getComputedStyle(el);
    const probe = document.createElement("div");
    probe.style.cssText =
      "background: hsl(var(--popover)); color: hsl(var(--popover-foreground)); border: 1px solid hsl(var(--border))";
    document.body.append(probe);
    const wanted = getComputedStyle(probe);
    const pick = (s: CSSStyleDeclaration) => [s.backgroundColor, s.color, s.borderTopColor];
    return {
      own: pick(own),
      wanted: pick(wanted),
      theme: el.closest("[data-sonner-toaster]")?.getAttribute("data-sonner-theme"),
    };
  });
}

for (const theme of ["light", "dark"] as const) {
  // The system has the other theme: the choice of the user counts.
  test(`messages have the colours of the chosen ${theme} theme`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: theme === "light" ? "dark" : "light" });
    const seen = await showMessage(page, theme);
    expect(seen.own).toEqual(seen.wanted);
    expect(seen.own[0]).not.toBe("rgba(0, 0, 0, 0)");
    expect(seen.theme).toBe(theme);
  });
}
