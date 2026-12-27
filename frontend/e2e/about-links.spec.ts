import { expect, test } from "@playwright/test";

const REPO = "https://github.com/mike-011/OpenKB";
const UPSTREAM = "https://github.com/VectifyAI/OpenKB";

test("the About page links to OpenKB CE and thanks the upstream project", async ({ page }) => {
  await page.goto("/#/settings");
  await page.getByText("About", { exact: true }).click();

  await expect(page.getByRole("link", { name: "GitHub repo" })).toHaveAttribute("href", REPO);
  await expect(page.getByRole("link", { name: "See the latest release" })).toHaveAttribute(
    "href",
    `${REPO}/releases`,
  );
  await expect(page.getByText(/with thanks to its authors/)).toBeVisible();
  await expect(page.getByRole("link", { name: "VectifyAI/OpenKB", exact: true })).toHaveAttribute(
    "href",
    UPSTREAM,
  );
  // The credit is the only way from this page to the upstream repository.
  await expect(page.locator(`a[href^="${UPSTREAM}"]`)).toHaveCount(1);
});
