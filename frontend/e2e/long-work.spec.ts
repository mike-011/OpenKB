import { test, expect, type Page } from "@playwright/test";
import { FIXTURE_INVENTORY, KB_ALPHA, forceEnglish, mockApi } from "./helpers";

// #585: "Recompile all" and an upload run for hours. Closing the settings panel
// or opening another page must not cancel them, and their progress must still
// be there afterwards.

type Kind = "recompile" | "add";

interface FakeStream {
  aborted: boolean;
  /** `on_conflict` of an upload form. */
  onConflict: FormDataEntryValue | null;
  send: (event: string, data: unknown) => void;
  close: () => void;
}

type Streams = { __streams: Record<"recompile" | "add", FakeStream[]> };

/** Answer the two long POSTs with streams the test feeds by hand. Like a real
 *  fetch, a stream breaks when the page aborts its signal. */
async function installStreams(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const streams: Record<string, unknown[]> = { recompile: [], add: [] };
    (window as unknown as { __streams: typeof streams }).__streams = streams;
    const orig = window.fetch.bind(window);
    window.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
      const kind = /\/api\/v1\/(recompile|add)$/.exec(String(input))?.[1];
      if (!kind) return orig(input, init);
      const enc = new TextEncoder();
      let ctl!: ReadableStreamDefaultController<Uint8Array>;
      const body = new ReadableStream<Uint8Array>({
        start(c) {
          ctl = c;
        },
      });
      const stream = {
        aborted: false,
        onConflict: init?.body instanceof FormData ? init.body.get("on_conflict") : null,
        send: (event: string, data: unknown) =>
          ctl.enqueue(enc.encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`)),
        close: () => ctl.close(),
      };
      init?.signal?.addEventListener("abort", () => {
        stream.aborted = true;
        ctl.error(new DOMException("Aborted", "AbortError"));
      });
      streams[kind].push(stream);
      return Promise.resolve(
        new Response(body, { headers: { "Content-Type": "text/event-stream" } }),
      );
    }) as typeof window.fetch;
  });
}

const count = (page: Page, kind: Kind) =>
  page.evaluate((k) => (window as unknown as Streams).__streams[k].length, kind);

const aborted = (page: Page, kind: Kind) =>
  page.evaluate((k) => (window as unknown as Streams).__streams[k][0].aborted, kind);

const feed = (page: Page, kind: Kind, event: string, data: unknown) =>
  page.evaluate(
    ([k, e, d]) => (window as unknown as Streams).__streams[k as Kind][0].send(e as string, d),
    [kind, event, data],
  );

const finish = (page: Page, kind: Kind) =>
  page.evaluate((k) => (window as unknown as Streams).__streams[k][0].close(), kind);

const asksBeforeLeaving = (page: Page) =>
  page.evaluate(() => {
    const event = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(event);
    return event.defaultPrevented;
  });

const openKb = (page: Page) => page.goto(`/#/kb/${KB_ALPHA}`);
const openSettings = (page: Page) => page.getByRole("button", { name: "Knowledge base settings" }).click();
const recompileButton = (page: Page) => page.getByRole("button", { name: "Recompile all" });
const confirmButton = (page: Page) => page.getByRole("button", { name: "Recompile", exact: true });

/** Go to another page of the app and back, without a reload. */
async function leaveAndReturn(page: Page): Promise<void> {
  await page.evaluate(() => (location.hash = "#/settings"));
  await expect(page.getByRole("button", { name: "Knowledge base settings" })).toHaveCount(0);
  await page.evaluate((kb) => (location.hash = `#/kb/${kb}`), KB_ALPHA);
}

async function startRecompile(page: Page): Promise<void> {
  await openKb(page);
  await openSettings(page);
  await recompileButton(page).click();
  await confirmButton(page).click();
  await expect.poll(() => count(page, "recompile")).toBe(1);
  await feed(page, "recompile", "start", { endpoint: "recompile" });
  await feed(page, "recompile", "doc", { name: "first-fake-doc", status: "ok" });
  await expect(page.getByText("first-fake-doc")).toBeVisible();
}

test.beforeEach(async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await installStreams(page);
});

test("Recompile all asks first and names the number of documents", async ({ page }) => {
  await openKb(page);
  await openSettings(page);
  await recompileButton(page).click();
  await expect(
    page.getByText(`Recompile all ${FIXTURE_INVENTORY.document_count} documents?`),
  ).toBeVisible();
  await page.getByRole("button", { name: "Cancel" }).click();
  await expect(confirmButton(page)).toHaveCount(0);
  expect(await count(page, "recompile")).toBe(0);
});

test("closing the settings panel does not stop a recompile", async ({ page }) => {
  await startRecompile(page);
  await page.keyboard.press("Escape");
  await expect(recompileButton(page)).toHaveCount(0);
  expect(await aborted(page, "recompile")).toBe(false);

  await feed(page, "recompile", "doc", { name: "second-fake-doc", status: "ok" });
  await openSettings(page);
  await expect(page.getByText("first-fake-doc")).toBeVisible();
  await expect(page.getByText("second-fake-doc")).toBeVisible();
  await expect(recompileButton(page)).toBeDisabled();
});

test("leaving the page does not stop a recompile", async ({ page }) => {
  await startRecompile(page);
  await page.keyboard.press("Escape");
  await leaveAndReturn(page);
  expect(await aborted(page, "recompile")).toBe(false);
  await openSettings(page);
  await expect(page.getByText("first-fake-doc")).toBeVisible();

  // The page that is open when the run ends reloads the document list.
  const reload = page.waitForRequest("**/api/v1/list");
  await feed(page, "recompile", "final", { total: 1, recompiled: 1, skipped: 0 });
  await finish(page, "recompile");
  await reload;
  await expect(page.getByText("1 total · 1 compiled · 0 incomplete · 0 skipped")).toBeVisible();
  await expect(recompileButton(page)).toBeEnabled();
});

test("leaving the page does not stop an upload", async ({ page }) => {
  await openKb(page);
  await page.getByRole("button", { name: /^Documents/ }).click();
  await page.locator('input[type="file"]').setInputFiles({
    name: "fake-upload.md",
    mimeType: "text/markdown",
    buffer: Buffer.from("# Fake"),
  });
  await expect.poll(() => count(page, "add")).toBe(1);
  await feed(page, "add", "file_start", { index: 0, name: "fake-upload.md" });

  await leaveAndReturn(page);
  expect(await aborted(page, "add")).toBe(false);
  await page.getByRole("button", { name: /^Documents/ }).click();
  await expect(page.getByText("fake-upload.md")).toBeVisible();

  await feed(page, "add", "final", {
    kb: KB_ALPHA,
    files: [],
    added_count: 1,
    skipped_count: 0,
    failed_count: 0,
  });
  await finish(page, "add");
  await expect(page.getByText("Upload complete: 1 added")).toBeVisible();
});

// #577 with #585: the answer to "Replace / Keep both" starts an upload that must
// outlive the page like any other.
for (const [button, value] of [
  ["Replace", "replace"],
  ["Keep both", "keep_both"],
]) {
  test(`an upload answered with "${button}" survives leaving the page`, async ({ page }) => {
    const known = FIXTURE_INVENTORY.documents[2].name;
    await openKb(page);
    await page.getByRole("button", { name: /^Documents/ }).click();
    await page.locator('input[type="file"]').setInputFiles({
      name: known,
      mimeType: "text/markdown",
      buffer: Buffer.from("# Fake"),
    });
    await page.getByRole("alertdialog").getByRole("button", { name: button, exact: true }).click();
    await expect.poll(() => count(page, "add")).toBe(1);
    expect(
      await page.evaluate(() => (window as unknown as Streams).__streams.add[0].onConflict),
    ).toBe(value);
    await feed(page, "add", "file_start", { index: 0, original_name: known });

    await leaveAndReturn(page);
    expect(await aborted(page, "add")).toBe(false);
    await page.getByRole("button", { name: /^Documents/ }).click();
    await expect(page.getByText("Upload progress · 1")).toBeVisible();
    await expect(page.getByRole("alertdialog")).toHaveCount(0);

    await feed(page, "add", "final", {
      kb: KB_ALPHA,
      files: [],
      added_count: 1,
      skipped_count: 0,
      failed_count: 0,
    });
    await finish(page, "add");
    await expect(page.getByText("Upload complete: 1 added")).toBeVisible();
  });
}

test("closing the tab asks first only while work runs", async ({ page }) => {
  await openKb(page);
  expect(await asksBeforeLeaving(page)).toBe(false);
  await startRecompile(page);
  expect(await asksBeforeLeaving(page)).toBe(true);
  await finish(page, "recompile");
  await expect.poll(() => asksBeforeLeaving(page)).toBe(false);
});
