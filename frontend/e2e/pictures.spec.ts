import { test, expect, type Page } from "@playwright/test";
import {
  FIXTURE_PAGES,
  FIXTURE_SESSION_LOAD,
  KB_ALPHA,
  RESTORE_SESSION_ID,
  forceEnglish,
  mockApi,
} from "./helpers";

// Pictures of documents in the document reader, on wiki pages and in the chat (#583).

const PNG = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==",
  "base64",
);
const TOKEN = "fake-token";

interface Asked {
  /** `path` of every picture request that carried the token. */
  paths: string[];
  /** Requests to other hosts. */
  foreign: string[];
}

async function open(page: Page): Promise<Asked> {
  const asked: Asked = { paths: [], foreign: [] };
  await mockApi(page);
  await forceEnglish(page);
  await page.addInitScript((t) => localStorage.setItem("openkb_token", t), TOKEN);
  await page.route("**/api/v1/document/image?**", (route) => {
    const query = new URL(route.request().url()).searchParams;
    if (route.request().headers()["authorization"] !== `Bearer ${TOKEN}`) {
      return route.fulfill({ status: 401, json: { detail: "no token" } });
    }
    expect(query.get("kb")).toBe(KB_ALPHA);
    asked.paths.push(query.get("path") ?? "");
    if (query.get("path")?.includes("missing")) {
      return route.fulfill({ status: 404, json: { detail: "Picture not found." } });
    }
    return route.fulfill({ contentType: "image/png", body: PNG });
  });
  await page.route("https://noname099.xyz/**", (route) => {
    asked.foreign.push(route.request().url());
    return route.fulfill({ contentType: "image/png", body: PNG });
  });
  return asked;
}

async function expectLoaded(page: Page, alt: string) {
  const picture = page.locator(`img[alt="${alt}"]`);
  await expect(picture).toBeVisible();
  await expect
    .poll(() => picture.evaluate((img: HTMLImageElement) => img.naturalWidth))
    .toBeGreaterThan(0);
}

/** Show `markdown` as the start page of the wiki. */
async function showPage(page: Page, markdown: string) {
  FIXTURE_PAGES["index.md"] = markdown;
  const asked = await open(page);
  await page.goto(`/#/kb/${KB_ALPHA}`);
  return { asked, main: page.locator("main") };
}

const index = FIXTURE_PAGES["index.md"];
test.afterEach(() => {
  FIXTURE_PAGES["index.md"] = index;
});

test("the document reader shows the pictures of short and long documents", async ({ page }) => {
  const asked = await open(page);
  await page.route("**/api/v1/document/source", (route) =>
    route.fulfill({
      json: {
        hash: "0a1b2c3d4e5f60718293a4b5",
        name: "notes.pdf",
        doc_name: "notes",
        type: "pdf",
        format: "markdown",
        content:
          "![short](images/Схема-їжака/p1.png)\n\ntext\n\n![long](sources/images/notes/p2.png)",
        pages: null,
      },
    }),
  );
  await page.goto(`/#/kb/${KB_ALPHA}`);
  await page.getByRole("button", { name: /Documents/ }).first().click();
  await page.getByRole("button", { name: /harry-kane-retrieval-notes\.pdf/ }).first().click();
  await expectLoaded(page, "short");
  await expectLoaded(page, "long");
  expect([...new Set(asked.paths)].sort()).toEqual([
    "sources/images/notes/p2.png",
    "sources/images/Схема-їжака/p1.png",
  ]);
});

test("a wiki page shows pictures in all forms of the address", async ({ page }) => {
  const forms: Record<string, string> = {
    plain: "images/doc/a.png",
    title: 'images/doc/b.png "Рисунок (1)"',
    angle: "<images/doc/c d.png>",
    encoded: "sources/images/doc/%D1%97.png",
    percent: "images/doc/50% done.png",
    parentheses: "images/doc/e (2).png",
    root: "/sources/images/doc/f.png",
    escaped: "images/doc/g\\_h.png",
    "Графік [2], їжак": "images/doc/i.png",
  };
  const { asked } = await showPage(
    page,
    Object.entries(forms).map(([alt, src]) => `* Text ![${alt}](${src}) text`).join("\n"),
  );
  for (const alt of Object.keys(forms)) {
    // The placeholder is replaced by the picture as soon as it comes into view.
    await expect(() =>
      page.getByRole("img", { name: alt, exact: true }).scrollIntoViewIfNeeded({ timeout: 1000 }),
    ).toPass();
    await expectLoaded(page, alt);
  }
  expect([...new Set(asked.paths)].sort()).toEqual(
    ["a", "b", "c d", "50% done", "e (2)", "f", "g_h", "i", "ї"]
      .map((name) => `sources/images/doc/${name}.png`)
      .sort(),
  );
});

test("a picture address is read from the folder of the page", async ({ page }) => {
  const key = "concepts/vectorless-retrieval-algorithm-notes";
  const concept = FIXTURE_PAGES[key];
  FIXTURE_PAGES[key] = "# Concept\n\n![near](../sources/images/doc/a.png)";
  try {
    const { asked, main } = await showPage(page, `[[${key}|go]]`);
    await main.getByRole("button", { name: "go", exact: true }).click();
    await expectLoaded(page, "near");
    expect(new Set(asked.paths)).toEqual(new Set(["sources/images/doc/a.png"]));
  } finally {
    FIXTURE_PAGES[key] = concept;
  }
});

test("a foreign picture is a link and is not loaded", async ({ page }) => {
  const { asked, main } = await showPage(
    page,
    "![web](https://noname099.xyz/a.png)\n\n![](//noname099.xyz/b.png)\n\n" +
      "[![badge](https://noname099.xyz/c.png)](https://noname099.xyz/page)\n\nThe end.",
  );
  await expect(main.getByText("The end.")).toBeVisible();
  await expect(main.getByRole("link", { name: "web" })).toHaveAttribute(
    "href",
    "https://noname099.xyz/a.png",
  );
  await expect(main.getByRole("link", { name: "b.png" })).toBeVisible();
  await expect(main.getByRole("link", { name: "badge" })).toHaveAttribute(
    "href",
    "https://noname099.xyz/page",
  );
  await expect(main.locator("img")).toHaveCount(0);
  await page.waitForLoadState("networkidle");
  expect(asked.foreign).toEqual([]);
});

test("a picture that cannot be shown leaves its text", async ({ page }) => {
  const { asked, main } = await showPage(
    page,
    [
      "![gone](images/doc/missing.png)",
      "![elsewhere](../../raw/a.png)",
      "![script](javascript:alert(1))",
      "![embedded](data:image/svg+xml;base64,AAAA)",
      "![](raw/unnamed.png)",
    ].join("\n\n"),
  );
  for (const text of ["gone", "elsewhere", "script", "embedded", "unnamed.png"]) {
    await expect(main.getByText(text, { exact: true })).toBeVisible();
  }
  await expect(main.locator("img")).toHaveCount(0);
  expect(new Set(asked.paths)).toEqual(new Set(["sources/images/doc/missing.png"]));
});

test("a picture inside a link and next to brackets", async ({ page }) => {
  const { main } = await showPage(
    page,
    "[![linked](images/doc/a.png)](https://noname099.xyz/x)\n\n" +
      "[Fig. 1 ![local](images/doc/d.png)](raw/a.pdf) [Figure: ![framed](images/doc/b.png)] and `![code](images/doc/c.png)`",
  );
  await expectLoaded(page, "linked");
  await expect(main.locator('a[href="https://noname099.xyz/x"] img')).toHaveCount(1);
  await expectLoaded(page, "local");
  await expectLoaded(page, "framed");
  await expect(main.locator("code")).toHaveText("![code](images/doc/c.png)");
});

test("pictures far below are fetched when they come into view", async ({ page }) => {
  const { asked } = await showPage(
    page,
    `![top](images/doc/a.png)\n\n${"line\n\n".repeat(200)}![bottom](images/doc/z.png)`,
  );
  await expectLoaded(page, "top");
  expect(asked.paths).not.toContain("sources/images/doc/z.png");
  await page.getByRole("img", { name: "bottom" }).scrollIntoViewIfNeeded();
  await expectLoaded(page, "bottom");
});

test("chat answers and the page opened from the chat show pictures", async ({ page }) => {
  const key = "concepts/vectorless-retrieval-algorithm-notes";
  const concept = FIXTURE_PAGES[key];
  FIXTURE_PAGES[key] = "![panel](../sources/images/doc/b.png)";
  try {
    await open(page);
    const [trace] = FIXTURE_SESSION_LOAD.assistant_traces;
    await page.route("**/api/v1/chat/sessions/load", (route) =>
      route.fulfill({
        json: {
          ...FIXTURE_SESSION_LOAD,
          assistant_traces: [
            [...trace.slice(0, 2), { kind: "text", text: "See ![answer](images/doc/a.png)" }],
          ],
        },
      }),
    );
    await page.goto(`/#/chat/${RESTORE_SESSION_ID}`);
    await expectLoaded(page, "answer");
    await page.getByRole("button", { name: new RegExp(key) }).click();
    await expectLoaded(page, "panel");
  } finally {
    FIXTURE_PAGES[key] = concept;
  }
});
