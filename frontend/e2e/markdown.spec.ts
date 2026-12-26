import { test, expect, type Page } from "@playwright/test";
import { FIXTURE_PAGES, KB_ALPHA, forceEnglish, mockApi } from "./helpers";

// The Markdown view is written by hand: one test per form it has to draw (#584).

async function show(page: Page, markdown: string) {
  FIXTURE_PAGES["index.md"] = markdown;
  await mockApi(page);
  await forceEnglish(page);
  await page.goto(`/#/kb/${KB_ALPHA}`);
  return page.locator("main");
}

const original = FIXTURE_PAGES["index.md"];
test.afterEach(() => {
  FIXTURE_PAGES["index.md"] = original;
});

for (const [open, body, close, lang] of [
  ["```c++", "int x = 1;", "```", "c++"],
  ["```objective-c", "int x = 1;", "```", "objective-c"],
  ['```python title="a.py"', "int x = 1;", "```", "python"],
  ["~~~", "int x = 1;\n```", "~~~", ""],
  ["````md", "int x = 1;\n```", "````", "md"],
]) {
  test(`code block opened by ${open} ends at its fence`, async ({ page }) => {
    const main = await show(page, `${open}\n${body}\n${close}\n\n## After the code`);
    await expect(main.getByRole("heading", { name: "After the code" })).toBeVisible();
    await expect(main.locator("pre")).toHaveCount(1);
    await expect(main.locator("pre")).toHaveText(body);
    if (lang) await expect(main.getByText(lang, { exact: true })).toBeVisible();
  });
}

test("nested lists and the markers *, +, 1) are lists", async ({ page }) => {
  const main = await show(
    page,
    "* star\n  * child\n    - grandchild\n+ plus\n\n1) first\n   1. inner\n2) second",
  );
  await expect(main.locator("ul > li ul > li ul > li")).toHaveText("grandchild");
  await expect(main.locator("ol > li ol > li")).toHaveText("inner");
  await expect(main.locator("li").filter({ hasText: /^plus$/ })).toHaveCount(1);
  await expect(main.locator("ol > li").filter({ hasText: "second" })).toHaveCount(1);
  await expect(main.getByText("1)")).toHaveCount(0);
});

test("headings from the fourth level are headings", async ({ page }) => {
  const main = await show(page, "#### Four\n\n##### Five\n\n###### Six");
  await expect(main.locator("h4")).toHaveText("Four");
  await expect(main.locator("h5")).toHaveText("Five");
  await expect(main.locator("h6")).toHaveText("Six");
});

test("dollar formulas are drawn, amounts of money are not", async ({ page }) => {
  const main = await show(
    page,
    "Inline $a^2$ here.\n\n$$\\sum_i x_i$$\n\n$$\nE = mc^2\n$$\n\nIt costs $5 and $10, see $HOME/$USER.",
  );
  await expect(main.locator(".katex")).toHaveCount(3);
  await expect(main.locator(".katex-display")).toHaveCount(2);
  await expect(main.getByText("It costs $5 and $10, see $HOME/$USER.")).toBeVisible();
});

test("__bold__ and escaped characters", async ({ page }) => {
  const main = await show(page, "__heavy__ and \\*not italic\\* and a\\_b and snake__case__name");
  await expect(main.locator("strong")).toHaveText("heavy");
  await expect(main.locator("em")).toHaveCount(0);
  await expect(main.getByText("and *not italic* and a_b and snake__case__name")).toBeVisible();
});

test("a link to another wiki file opens that page", async ({ page }) => {
  const main = await show(page, "See [other](concepts/vectorless-retrieval-algorithm-notes.md).");
  await main.getByRole("button", { name: "other", exact: true }).click();
  await expect(
    main.getByRole("heading", { name: "Vectorless retrieval algorithm notes" }),
  ).toBeVisible();
});

test("a link is resolved from the folder of the page", async ({ page }) => {
  const key = "concepts/vectorless-retrieval-algorithm-notes";
  const concept = FIXTURE_PAGES[key];
  FIXTURE_PAGES[key] = "# Start page\n\n[back](../index.md)";
  try {
    const main = await show(page, `[go](${key}.md)`);
    await main.getByRole("button", { name: "go", exact: true }).click();
    await main.getByRole("button", { name: "back", exact: true }).click();
    await expect(main.getByRole("button", { name: "go", exact: true })).toBeVisible();
  } finally {
    FIXTURE_PAGES[key] = concept;
  }
});

test("dangerous links and other relative links are not anchors", async ({ page }) => {
  const main = await show(
    page,
    "[a](javascript:alert(1)) [b](data:text/html,x) [c](java\\script:x) [d](raw/file.pdf) [e](#part) [f](../../secret.md) [ok](https://noname099.xyz/x.md)",
  );
  await expect(main.locator("a")).toHaveCount(1);
  await expect(main.locator("a")).toHaveAttribute("href", "https://noname099.xyz/x.md");
  await expect(main.getByRole("button", { name: /^[a-f]$/ })).toHaveCount(0);
});

test("one page with all forms", async ({ page }) => {
  const main = await show(
    page,
    [
      "# All forms",
      "#### Small heading",
      "__bold__, **bold too**, *italic*, ~~gone~~, `a_b`, \\# not a heading",
      "* star\n  + nested\n1) one",
      "* * *",
      "Math $x_1$ and \\(y\\)",
      "$$\nz\n$$",
      "| a | b |\n|---|---|\n| 1 | 2 |",
      "> quoted",
      "```c++\nstd::cout;\n```",
      "~~~text\n```\n~~~",
      "[[concepts/x|wiki]] [file](summaries/y.md) [web](https://noname099.xyz)",
      "The last line.",
    ].join("\n\n"),
  );
  await expect(main.getByText("The last line.")).toBeVisible();
  await expect(main.locator("pre")).toHaveCount(2);
  await expect(main.locator("h4")).toHaveText("Small heading");
  await expect(main.locator("strong")).toHaveCount(2);
  await expect(main.locator(".katex")).toHaveCount(3);
  await expect(main.locator("hr")).toHaveCount(1);
  await expect(main.locator("ul ul li")).toHaveText("nested");
  await expect(main.locator("table td")).toHaveCount(2);
  await expect(main.getByRole("button", { name: "file", exact: true })).toBeVisible();
});
