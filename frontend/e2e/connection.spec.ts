import { test, expect, type Page } from "@playwright/test";
import { KB_ALPHA, FIXTURE_KBS, KB_ROOT, forceEnglish, mockApi } from "./helpers";

// #765: a wrong API address or token must never lock the interface.

const TOKEN = "right-token";

/** The server answers only with the right token, as with OPENKB_API_TOKEN. */
async function askForToken(page: Page) {
  await page.route("**/api/v1/**", async (route) => {
    const sent = route.request().headers()["authorization"];
    if (sent === `Bearer ${TOKEN}`) return route.fallback();
    return route.fulfill({ status: 401, json: { detail: "Invalid bearer token." } });
  });
}

/** An address without a scheme is a path of this server, which answers any path
 *  with its page and 200. */
async function wrongPathsGetThePage(page: Page) {
  await page.route(
    (url) => url.pathname.startsWith("/127.0.0.1"),
    (route) => route.fulfill({ contentType: "text/html", body: "<!doctype html><div id=root></div>" }),
  );
}

const store = (page: Page, base: string, token: string) =>
  page.addInitScript(
    ([b, t]) => {
      if (window.sessionStorage.getItem("stored")) return;
      window.sessionStorage.setItem("stored", "1");
      window.localStorage.setItem("openkb_api_base", b);
      window.localStorage.setItem("openkb_token", t);
    },
    [base, token],
  );
const stored = (page: Page) =>
  page.evaluate(() => [localStorage.getItem("openkb_api_base"), localStorage.getItem("openkb_token")]);

test("the dialog tries a connection and saves only one that works", async ({ page }) => {
  await mockApi(page);
  await wrongPathsGetThePage(page);
  await askForToken(page);
  await page.route("http://127.0.0.1:9/**", (route) => route.abort());
  await forceEnglish(page);
  await page.goto("/#/");

  const dialog = page.getByRole("dialog", { name: "Access token required" });
  const token = dialog.getByLabel("Access token");
  const address = dialog.getByLabel(/^API address/);
  const connect = dialog.getByRole("button", { name: "Connect" });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByRole("alert")).toHaveCount(0);

  for (const [t, a, problem] of [
    ["", "", "The server asks for an access token."],
    ["wrong", "", "The server refused this token."],
    ["ключ", "", "The token has characters that cannot be sent."],
    [TOKEN, "127.0.0.1:8271", "The address must start with http:// or https://."],
    [TOKEN, "localhost:8271", "The address must start with http:// or https://."],
    [TOKEN, "//localhost:8271", "The address must start with http:// or https://."],
    [TOKEN, "/127.0.0.1", "was not found at this address"],
    [TOKEN, "http://127.0.0.1:9", "No answer from this address."],
  ]) {
    await token.fill(t);
    await address.fill(a);
    await connect.click();
    await expect(dialog.getByRole("alert")).toContainText(problem);
    expect(await stored(page)).toEqual([null, null]);
  }

  await token.fill(TOKEN);
  await address.fill("");
  await connect.click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator("aside").getByText(KB_ALPHA)).toBeVisible();
  expect(await stored(page)).toEqual(["", TOKEN]);
});

for (const [name, base, token, problem] of [
  ["an address without a scheme", "127.0.0.1:8271", TOKEN, "The address must start with"],
  ["a server that does not answer", "http://127.0.0.1:9", TOKEN, "No answer from this address."],
  ["a token in another keyboard layout", "", "ключ", "The token has characters"],
  ["an old token", "", "old", "The server refused this token."],
]) {
  test(`a stored connection that does not work is asked for again: ${name}`, async ({ page }) => {
    await mockApi(page);
    await wrongPathsGetThePage(page);
    await askForToken(page);
    await page.route("http://127.0.0.1:9/**", (route) => route.abort());
    await forceEnglish(page);
    await store(page, base, token);
    await page.goto("/#/");

    const dialog = page.getByRole("dialog", { name: "Connection to the server" });
    await expect(dialog.getByRole("alert")).toContainText(problem);
    await dialog.getByLabel("Access token").fill(TOKEN);
    await dialog.getByLabel(/^API address/).fill("");
    await dialog.getByRole("button", { name: "Connect" }).click();
    await expect(page.locator("aside").getByText(KB_ALPHA)).toBeVisible();
    await expect(dialog).toHaveCount(0);
  });
}

test("the connection can be changed from the settings, also when nothing loads", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await page.route("**/api/v1/config", (route) =>
    route.fulfill({ contentType: "text/html", body: "<!doctype html><p>Sign in to the proxy</p>" }),
  );
  await page.goto("/#/settings");
  const main = page.locator("main");
  await expect(main.getByText("The answer did not come from the API of OpenKB CE.")).toBeVisible();
  await main.getByRole("button", { name: "Change connection" }).click();
  const dialog = page.getByRole("dialog", { name: "Connection to the server" });
  await expect(dialog).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);

  // The fields start from the stored values every time.
  await main.getByRole("button", { name: "General" }).click();
  await expect(main.getByText("This page uses the server it came from.")).toBeVisible();
  await main.getByRole("button", { name: "Change connection" }).last().click();
  await dialog.getByLabel(/^API address/).fill("typed");
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await main.getByRole("button", { name: "Change connection" }).last().click();
  await expect(dialog.getByLabel(/^API address/)).toHaveValue("");
});

test("an error while drawing shows a message, not an empty page", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  let broken = true;
  await page.route("**/api/v1/kbs", (route) =>
    route.fulfill({ json: broken ? { root: KB_ROOT } : { root: KB_ROOT, knowledge_bases: FIXTURE_KBS } }),
  );
  await page.goto("/#/kb");
  await expect(page.getByRole("heading", { name: "This page could not be shown" })).toBeVisible();
  await page.getByRole("button", { name: "Connection to the server" }).click();
  await expect(page.getByRole("dialog", { name: "Connection to the server" })).toBeVisible();
  await page.keyboard.press("Escape");
  broken = false;
  await page.getByRole("button", { name: "To the home page" }).click();
  await expect(page.locator("aside").getByText(KB_ALPHA)).toBeVisible();
});

test("an upload with an old token asks for the token", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await page.route("**/api/v1/add", (route) =>
    route.fulfill({ status: 401, json: { detail: "Invalid bearer token." } }),
  );
  await page.goto(`/#/kb/${KB_ALPHA}`);
  await page.locator("main").getByRole("button").filter({ hasText: "compiled docs" }).click();
  await page.locator('input[type="file"]').setInputFiles({
    name: "ginny-modric.md",
    mimeType: "text/markdown",
    buffer: Buffer.from("# text"),
  });
  await expect(page.getByRole("dialog", { name: "Access token required" })).toBeVisible();
});
