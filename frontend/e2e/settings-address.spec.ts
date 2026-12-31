import { test, expect } from "@playwright/test";
import { FIXTURE_KB_CONFIG, forceEnglish, KB_ALPHA, mockApi } from "./helpers";

for (const typed of [false, true]) {
  test(typed
    ? "changing the model keeps an address typed into the settings"
    : "changing the model replaces the address of a block that is no longer used", async ({ page }) => {
    await mockApi(page);
    await forceEnglish(page);
    const locked = {
      ...FIXTURE_KB_CONFIG,
      model: "openai/x",
      openai_api_base: "http://block.example.com/v1",
      api_base_setting: "litellm: api_base",
      api_base_block_ignored: false,
      sources: { ...FIXTURE_KB_CONFIG.sources, model: "kb" },
    };
    const unlocked = {
      ...locked,
      model: "replicate/x",
      openai_api_base: null,
      api_base_setting: null,
      api_base_block_ignored: true,
    };
    let current: Record<string, unknown> = typed ? { ...unlocked } : { ...locked };
    const patches: Record<string, unknown>[] = [];
    await page.route("**/api/v1/kb/config*", async (route) => {
      const request = route.request();
      if (request.method() === "PATCH") {
        const body = request.postDataJSON();
        patches.push(body);
        if (body.config?.model) {
          current = body.config.model === "openai/x" ? { ...locked }
            : body.config.model === "replicate/x" ? { ...unlocked }
            : { ...unlocked, model: body.config.model, openai_api_base: "http://other.example.com/v1" };
        }
      }
      return route.fulfill({ json: current });
    });

    await page.goto(`/#/kb/${KB_ALPHA}`);
    await page.getByRole("button", { name: "Knowledge base settings" }).click();
    const sheet = page.getByRole("dialog");
    const address = sheet.getByRole("textbox", { name: "API Base URL (optional)" });
    const model = sheet.getByRole("textbox").first();

    if (typed) {
      await address.fill("http://typed.example.com/v1");
      await model.fill("replicate/y");
      await model.blur();
      await expect(model).toHaveValue("replicate/y");
      await expect(model).toBeEnabled();
      await expect(address).toHaveValue("http://typed.example.com/v1");
    } else {
      await expect(address).toBeDisabled();
      await expect(address).toHaveValue("http://block.example.com/v1");
      await model.fill("replicate/x");
      await model.blur();
      await expect(address).toBeEnabled();
      await expect(address).toHaveValue("");
      await sheet.locator('input[type="password"]').fill("fake-key");
      await sheet.getByRole("button", { name: "Save credentials" }).click();
      await expect.poll(() => patches.filter((p) => !("config" in p)).length).toBe(1);
      expect(patches[patches.length - 1]).toMatchObject({ api_key: "fake-key" });
      expect(patches[patches.length - 1]).not.toHaveProperty("openai_api_base");
    }
  });
}
