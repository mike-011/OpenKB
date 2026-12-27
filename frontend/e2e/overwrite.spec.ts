import { test, expect, type Page } from "@playwright/test";
import { forceEnglish, mockApi } from "./helpers";

// #796: a deck or skill with a taken name can be replaced from the web.

const frame = (event: string, data: unknown) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;

/** A server where the name exists: 409 without `overwrite`, a result with it. */
async function takenName(page: Page, kind: "deck" | "skill") {
  const posts: Record<string, unknown>[] = [];
  await mockApi(page);
  await page.route(`**/api/v1/${kind}`, async (route) => {
    const body = route.request().postDataJSON();
    posts.push(body);
    const result = body.overwrite
      ? frame("final", { name: body.name, status: "done", path: `output/${kind}s/${body.name}` })
      : frame("error", { code: 409, message: "exists, use overwrite=true", reason_code: "exists" });
    await route.fulfill({
      contentType: "text/event-stream",
      body: frame("start", { endpoint: kind }) + result + frame("done", {}),
    });
  });
  return posts;
}

/** Give the command as a user does: "/" on the home page, the command, the text. */
async function command(page: Page, kind: "deck" | "skill") {
  await page.goto("/#/");
  const composer = page.locator("main textarea");
  await composer.fill("/");
  await page.locator("main").getByRole("button", { name: new RegExp(`/${kind}`) }).click();
  await composer.fill("my-name an intro for engineers");
  await composer.press("Enter");
}

for (const kind of ["deck", "skill"] as const) {
  test(`an existing ${kind} is replaced after a question`, async ({ page }) => {
    const posts = await takenName(page, kind);
    await forceEnglish(page);
    await command(page, kind);

    const dialog = page.getByRole("alertdialog");
    await expect(dialog).toContainText(`The ${kind} “my-name” exists already. Replace it?`);
    await expect(dialog).toContainText("The current version is saved first");
    expect(posts.map((p) => p.overwrite)).toEqual([false]);

    await dialog.getByRole("button", { name: "Replace" }).click();
    await expect(dialog).toBeHidden();
    await expect(page.getByText("my-name", { exact: true })).toBeVisible();
    await expect(page.getByText("overwrite=true")).toHaveCount(0);
    expect(posts.map((p) => p.overwrite)).toEqual([false, true]);
    expect(posts[1]).toMatchObject({ name: "my-name", intent: "an intro for engineers" });
  });
}

for (const way of ["button", "Escape"] as const) {
  test(`nothing is replaced without a yes (${way})`, async ({ page }) => {
    const posts = await takenName(page, "deck");
    await forceEnglish(page);
    await command(page, "deck");

    const dialog = page.getByRole("alertdialog");
    await expect(dialog).toBeVisible();
    if (way === "button") await dialog.getByRole("button", { name: "Cancel" }).click();
    else await page.keyboard.press("Escape");

    await expect(dialog).toBeHidden();
    await expect(page.getByText("“my-name” was not replaced.")).toBeVisible();
    expect(posts).toHaveLength(1);
  });
}

test("a server that refuses again is not asked a third time", async ({ page }) => {
  const posts = await takenName(page, "deck");
  await page.route("**/api/v1/deck", async (route) => {
    posts.push(route.request().postDataJSON());
    const error = { code: 409, message: "exists, use overwrite=true", reason_code: "exists" };
    await route.fulfill({ contentType: "text/event-stream", body: frame("error", error) + frame("done", {}) });
  });
  await forceEnglish(page);
  await command(page, "deck");

  await page.getByRole("alertdialog").getByRole("button", { name: "Replace" }).click();

  await expect(page.getByText("“my-name” was not replaced.")).toBeVisible();
  await expect(page.getByText("overwrite=true")).toHaveCount(0);
  await expect(page.getByRole("alertdialog")).toHaveCount(0);
  expect(posts.map((p) => p.overwrite)).toEqual([false, true]);
});

test("the question is there in Russian", async ({ page }) => {
  await takenName(page, "deck");
  await page.addInitScript(() => localStorage.setItem("openkb_lang", "ru"));
  await command(page, "deck");

  const dialog = page.getByRole("alertdialog");
  await expect(dialog).toContainText("Презентация «my-name» уже существует. Заменить её?");
  await expect(dialog.getByRole("button", { name: "Заменить" })).toBeVisible();
});
