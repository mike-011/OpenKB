import { expect, test, type Page } from "@playwright/test";
import { KB_ALPHA, forceEnglish, mockApi } from "./helpers";

// The interface must not contact any host but its own server (#695): the
// fonts are part of the build. Requests to other hosts are recorded and
// aborted, so the test itself never leaves the machine.

async function watchForeignRequests(page: Page, baseURL: string): Promise<string[]> {
  const own = new URL(baseURL).origin;
  const foreign: string[] = [];
  await page.context().route(
    (url) => url.protocol.startsWith("http") && url.origin !== own,
    (route) => {
      foreign.push(route.request().url());
      return route.abort();
    },
  );
  return foreign;
}

test("no page requests another host", async ({ page, baseURL }) => {
  const foreign = await watchForeignRequests(page, baseURL!);
  await mockApi(page);
  await forceEnglish(page);

  for (const path of ["/#/", "/#/kb", `/#/kb/${KB_ALPHA}`, "/#/settings"]) {
    await page.goto(path);
    await expect(page.locator("main")).not.toBeEmpty();
    await page.waitForLoadState("networkidle");
  }
  await page.goto("/#/");
  await page.getByRole("button").filter({ hasText: "Ronald Weasley entity extraction" }).click();
  await page.waitForLoadState("networkidle");

  expect(foreign).toEqual([]);
});

test("the server serves every font of the interface", async ({ page, baseURL }) => {
  await watchForeignRequests(page, baseURL!);
  await mockApi(page);
  await page.goto("/");

  const faces = await page.evaluate(async () => {
    // KaTeX declares its own fonts; they come from its package.
    const declared = Array.from(document.fonts).filter((face) => !face.family.includes("KaTeX"));
    await Promise.allSettled(declared.map((face) => face.load()));
    return declared.map((face) => `${face.family.replace(/["']/g, "")} ${face.weight} ${face.status}`);
  });

  // latin, latin-ext, cyrillic and cyrillic-ext of each family.
  expect(faces.sort()).toEqual([
    ...Array(4).fill("Inter 400 800 loaded"),
    ...Array(4).fill("JetBrains Mono 400 500 loaded"),
  ]);
});

test("the Ukrainian letters come from the bundled fonts", async ({ page, baseURL }) => {
  await watchForeignRequests(page, baseURL!);
  await mockApi(page);
  await page.goto("/");

  const loaded = await page.evaluate(async () => {
    const found: Record<string, boolean> = {};
    for (const family of ["Inter", "JetBrains Mono"]) {
      const faces = await document.fonts.load(`500 16px "${family}"`, "іїєґІЇЄҐ");
      // U+0490-0491 is Ґ ґ: only the Cyrillic file of a family covers it.
      found[family] = faces.some(
        (face) => /U\+0?490-0?491/i.test(face.unicodeRange) && face.status === "loaded",
      );
    }
    return found;
  });

  expect(loaded).toEqual({ Inter: true, "JetBrains Mono": true });
});
