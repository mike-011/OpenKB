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

for (const typed of [false, true]) {
  test(typed
    ? "changing the entity types keeps an address typed into the settings"
    : "changing the entity types takes an address that config.yaml got in the meantime", async ({ page }) => {
    await mockApi(page);
    await forceEnglish(page);
    const before = { ...FIXTURE_KB_CONFIG, openai_api_base: "http://old.example.com/v1" };
    const patches: Record<string, unknown>[] = [];
    await page.route("**/api/v1/kb/config*", async (route) => {
      if (route.request().method() !== "PATCH") return route.fulfill({ json: before });
      patches.push(route.request().postDataJSON());
      const after = {
        ...before,
        openai_api_base: "http://new.example.com/v1",
        sources: { ...before.sources, entity_types: "kb" },
      };
      return route.fulfill({ json: after });
    });

    await page.goto(`/#/kb/${KB_ALPHA}`);
    await page.getByRole("button", { name: "Knowledge base settings" }).click();
    const sheet = page.getByRole("dialog");
    const address = sheet.getByRole("textbox", { name: "API Base URL (optional)" });
    await expect(address).toHaveValue("http://old.example.com/v1");
    if (typed) await address.fill("http://typed.example.com/v1");
    await sheet.getByRole("switch", { name: /entity types/i }).click();
    await expect(sheet.getByRole("textbox", { name: /type/i }).first()).toBeEnabled();
    await expect(address).toHaveValue(`http://${typed ? "typed" : "new"}.example.com/v1`);

    await sheet.locator('input[type="password"]').fill("fake-key");
    await sheet.getByRole("button", { name: "Save credentials" }).click();
    await expect.poll(() => patches.length).toBe(2);
    if (typed) expect(patches[1]).toMatchObject({ openai_api_base: "http://typed.example.com/v1" });
    else expect(patches[1]).not.toHaveProperty("openai_api_base");
  });
}
