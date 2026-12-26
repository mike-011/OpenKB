import { test, expect } from "@playwright/test";
import { forceEnglish, mockApi } from "./helpers";

test("creating a knowledge base says which files were kept (#568)", async ({ page }) => {
  await mockApi(page);
  await page.route("**/api/v1/init", (route) =>
    route.fulfill({
      json: {
        kb: "notes",
        created: true,
        env_written: { api_key: false, openai_api_base: false },
        kept: ["wiki/index.md", "wiki/log.md"],
        message: "Knowledge base initialized.",
      },
    }),
  );
  await forceEnglish(page);
  await page.goto("/#/kb");
  await page.locator("main").getByRole("button", { name: "New knowledge base" }).click();
  await page.getByPlaceholder("e.g. my-kb").fill("notes");
  await page.getByRole("button", { name: "Create", exact: true }).click();
  await expect(
    page.getByText("Already in the folder and kept as they are: wiki/index.md, wiki/log.md"),
  ).toBeVisible();
});
