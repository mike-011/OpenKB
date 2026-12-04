import { expect, test } from "@playwright/test";

// ru plural spring (the `2 pages` defect): counts outside 1 used to fall back
// to the English string because the ru bundle carried only `_one`/`_other`
// while i18next asks ru for `_few` (2–4, 22, …) and `_many` (0, 5–20, 25, …).
// `kb:docs.pages` is user-visible in the uploaded-documents list — with a
// mocked inventory carrying documents of more than one page the ru UI must
// decline Russian (2 страницы / 5 страниц / 22 страницы) and never show the
// English `pages` for any count.
test("ru docs list declines page counts in Russian, never English", async ({ page }) => {
  // The spec file's beforeEach pins en; this run needs the ru UI.
  await page.addInitScript(() => localStorage.setItem("openkb_lang", "ru"));
  await page.route("**/api/v1/list", (route) =>
    route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({
        documents: [
          { hash: "a1000001", name: "alpha.pdf", type: "pdf", display_type: "PDF", pages: 2 },
          { hash: "b2000002", name: "beta.pdf", type: "pdf", display_type: "PDF", pages: 5 },
          { hash: "c3000003", name: "gamma.pdf", type: "pdf", display_type: "PDF", pages: 22 },
        ],
        document_count: 3,
        summaries: [],
        concepts: [],
        entities: [],
        reports: [],
      }),
    }),
  );
  await page.route("**/api/v1/page", (route) =>
    route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({ path: "index.md", content: "# Тестовая вики" }),
    }),
  );

  await page.goto("/#/kb/test-kb");
  await page.getByRole("button", { name: /Документы/ }).click();

  // _few (2, 22) and _many (5) — each row is "<display_type> · <pages>".
  await expect(page.getByText(/· 2 страницы$/)).toBeVisible();
  await expect(page.getByText(/· 5 страниц$/)).toBeVisible();
  await expect(page.getByText(/· 22 страницы$/)).toBeVisible();

  const body = await page.locator("body").innerText();
  expect(body, "the ru documents list must never show the English count").not.toMatch(/\bpages\b/);
  expect(body, "no raw i18n keys in the ru list").not.toMatch(/\bkb\.docs\./);
});
