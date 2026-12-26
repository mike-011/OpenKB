import { test, expect } from "@playwright/test";
import { forceEnglish, mockApi } from "./helpers";

// #236: artifact HTML is model output. "Open in new tab" must keep it away
// from the app origin, where the API token lives in localStorage.
const TOKEN = "fake-token-000000000000";
const HOSTILE = `<!doctype html><body><script>
let seen;
try { seen = String(localStorage.getItem("openkb_token")); } catch (e) { seen = "blocked"; }
document.body.textContent = "token:" + seen;
</script></body>`;

test("an artifact opened in a new tab cannot read the API token", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await page.addInitScript((t) => window.localStorage.setItem("openkb_token", t), TOKEN);
  await page.route("**/api/v1/graph", (route) => route.fulfill({ json: { nodes: [], edges: [] } }));
  await page.route("**/api/v1/graph/html*", (route) =>
    route.fulfill({ contentType: "text/html", body: HOSTILE }),
  );

  await page.goto("/#/");
  await page.getByRole("button").filter({ hasText: "Ronald Weasley entity extraction" }).click();
  // Wait for the saved session to load: a command sent before that is lost.
  await expect(page.getByText("It runs on structure, not embeddings.")).toBeVisible();
  const composer = page.locator("main textarea").last();
  await composer.fill("/visualize");
  await composer.press("Enter");
  await composer.press("Enter");

  await page.locator("main").getByRole("button", { name: /^Knowledge graph/ }).click();
  const open = page.getByRole("button", { name: "Open in a new tab" });
  const popupPromise = page.waitForEvent("popup");
  await open.click();
  const popup = await popupPromise;

  await expect
    .poll(async () => {
      const texts = await Promise.all(
        popup.frames().map((f) => f.evaluate(() => document.body?.textContent ?? "").catch(() => "")),
      );
      return texts.filter((x) => x.startsWith("token:")).join("|");
    })
    .toBe("token:blocked");
});
