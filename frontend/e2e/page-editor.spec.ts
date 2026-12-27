import { test, expect, type Page } from "@playwright/test";
import { CONCEPT_1, CONCEPT_2, KB_ALPHA, KB_BRAVO, forceEnglish, mockApi } from "./helpers";

// The page editor must not lose text: not the user's (#580), and not a newer
// version of the page (#579).

const editor = (page: Page) => page.getByLabel("Page source (Markdown)");
const listed = (page: Page, name: string) => page.locator("main").getByRole("button", { name, exact: true });

/** Open the first concept page. `server` is what the server holds; a save is
 *  refused like on the real one when it started from another version. */
async function openConcept(page: Page) {
  const server = { content: "# One\n\nold text", version: "v1" };
  await mockApi(page);
  await page.route("**/api/v1/page", (route) => {
    const body = route.request().postDataJSON();
    if (route.request().method() === "PUT") {
      if (body.version !== server.version) {
        return route.fulfill({ status: 409, json: { detail: "The page has changed since it was opened." } });
      }
      server.content = body.content;
      return route.fulfill({ json: { status: "saved", target: body.path, ghosts_stripped: [], content: body.content } });
    }
    return body.path === `concepts/${CONCEPT_1}` ? route.fulfill({ json: { path: body.path, ...server } }) : route.fallback();
  });
  await forceEnglish(page);
  await page.goto("/#/kb");
  await page.locator("aside").getByText(KB_ALPHA).first().click();
  await page.locator("main").getByRole("button", { name: /Concepts/ }).click();
  await expect(page.getByText("old text")).toBeVisible();
  return server;
}

async function type(page: Page, text: string) {
  await page.getByRole("button", { name: "Edit", exact: true }).click();
  await editor(page).fill(text);
}

const EXITS: Record<string, (page: Page) => Promise<unknown>> = {
  "another page": (page) => listed(page, CONCEPT_2).click(),
  "a card": (page) => page.locator("main").getByRole("button", { name: /Documents/ }).first().click(),
  "another knowledge base": (page) => page.locator("aside").getByText(KB_BRAVO).first().click(),
  "Back": (page) => page.evaluate(() => history.back()),
  "Cancel": (page) => page.getByRole("button", { name: "Cancel", exact: true }).click(),
};

for (const [name, leave] of Object.entries(EXITS)) {
  test(`asks before typed text is lost: ${name}`, async ({ page }) => {
    await openConcept(page);
    await type(page, "my text");
    const asked: string[] = [];
    let answer = false;
    page.on("dialog", (d) => {
      asked.push(d.message());
      return answer ? d.accept() : d.dismiss();
    });

    await leave(page);
    await expect.poll(() => asked).toEqual(["This page has text that is not saved. Leave without saving?"]);
    await expect(editor(page)).toHaveValue("my text");
    await expect(page).toHaveURL(new RegExp(`${KB_ALPHA}\\?page=concepts%2F${CONCEPT_1}$`));

    answer = true;
    await leave(page);
    await expect(editor(page)).toHaveCount(0);
    expect(asked).toHaveLength(2);
  });
}

test("asks before the tab is reloaded", async ({ page }) => {
  await openConcept(page);
  await type(page, "my text");
  const dialog = page.waitForEvent("dialog");
  void page.reload().catch(() => {});
  expect((await dialog).type()).toBe("beforeunload");
  await (await dialog).accept();
});

test("closes without a question when nothing was typed or all is saved", async ({ page }) => {
  await openConcept(page);
  page.on("dialog", () => {
    throw new Error("no question expected");
  });
  await page.getByRole("button", { name: "Edit", exact: true }).click();
  await listed(page, CONCEPT_2).click();
  await expect(editor(page)).toHaveCount(0);
  await listed(page, CONCEPT_1).click();
  await type(page, "saved text");
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.locator("main").getByText("saved text")).toBeVisible();
  await listed(page, CONCEPT_2).click();
  await expect(page.getByRole("heading", { name: CONCEPT_2 })).toBeVisible();
});

test("edits the current text and never overwrites a newer version", async ({ page }) => {
  const server = await openConcept(page);
  Object.assign(server, { content: "newer text", version: "v2" });
  await page.getByRole("button", { name: "Edit", exact: true }).click();
  await expect(editor(page)).toHaveValue("newer text");

  await editor(page).fill("my text");
  Object.assign(server, { content: "newest text", version: "v3" });
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByText(/Not saved: the page has changed/)).toBeVisible();
  await expect(editor(page)).toHaveValue("my text");
  expect(server.content).toBe("newest text");
});

test("loads the open page again when the documents are refreshed", async ({ page }) => {
  const server = await openConcept(page);
  server.content = "newer text";
  await EXITS["a card"](page);
  await page.getByRole("button", { name: "Refresh" }).click();
  await page.locator("main").getByRole("button", { name: /Concepts/ }).click();
  await expect(page.getByText("newer text")).toBeVisible();
});
