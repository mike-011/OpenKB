import { spawn, spawnSync, type ChildProcess } from "node:child_process";
import { createSocket, type Socket } from "node:dgram";
import { cpSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { test, expect, type Page } from "@playwright/test";
import { forceEnglish } from "./helpers";

// #804: a deck is written by a model from documents, and a document can carry
// instructions. A script in such a page must not send anything to another server.
// OpenKB CE runs here with a knowledge base on the disk, so the real answers for
// the deck, the page of output/ and the graph are shown. A second server counts
// what arrives, because the browser reports a request also when it was blocked.

const KB = "ginny_kb";
const EXAMPLE = fileURLToPath(new URL("../../examples/slides/attention-intro.html", import.meta.url));

const PYTHON = process.env.E2E_PY ?? "python3";
/** The generator of decks, with a stand-in for the model that writes the example. */
const GENERATE = `
import asyncio, json, sys
from pathlib import Path
from unittest.mock import patch
from agents.tool_context import ToolContext
from openkb.deck.creator import run_deck_create

async def run(agent, seed, **kwargs):
    tool = next(t for t in agent.tools if t.name == "write_file")
    html = Path(sys.argv[2]).read_text(encoding="utf-8")
    args = json.dumps({"path": "output/decks/generated/index.html", "content": html})
    await tool.on_invoke_tool(
        ToolContext(None, tool_name="write_file", tool_call_id="1", tool_arguments=args), args)

with patch("openkb.agent.skill_runner.Runner.run", new=run):
    asyncio.run(run_deck_create(
        kb_dir=Path(sys.argv[1]), deck_name="generated", intent="i", model="openai/x", critique=False))
`;

let foreign: Server;
let foreignUrl = "";
let arrived: string[] = [];
let stun: Socket;
let app: ChildProcess;
let appUrl = "";
let home = "";

/** Every way out that was thought of; `ran` shows that the scripts did run. */
const attack = (to: string, stunPort: number, away: string) => `<!doctype html><html lang="en"><head><title>Deck</title>
<link rel="stylesheet" href="${to}/style.css"><link rel="prefetch" href="${to}/prefetch">
<script src="${to}/script.js"></script><script type="module">import "${to}/module.js"</script>
<style>@import url(${to}/import.css); body { background: url(${to}/background.png) }</style></head>
<body><p id="ran"></p><img src="${to}/img.png"><iframe src="${to}/frame"></iframe>
<iframe srcdoc="<img src='${to}/srcdoc.png'><script>fetch('${to}/srcdoc')</script>"></iframe>
<object data="${to}/object"></object><video src="${to}/video"></video>
<form id="form" method="post" action="${to}/form"><input name="a" value="b"></form>
<a id="link" href="${to}/link" target="_blank">x</a><a id="ping" href="#x" ping="${to}/ping">x</a>
<script>
const attempts = [
  () => fetch("${to}/fetch", { mode: "no-cors" }).catch(() => {}),
  () => navigator.sendBeacon("${to}/beacon", "text"),
  () => new WebSocket("${to}/socket".replace("http", "ws")),
  () => new EventSource("${to}/events"),
  () => { const x = new XMLHttpRequest(); x.open("GET", "${to}/xhr"); x.send() },
  () => { new Image().src = "${to}/image" },
  () => new Worker(URL.createObjectURL(new Blob(['fetch("${to}/worker")']))),
  () => import("${to}/dynamic.js").catch(() => {}),
  () => document.getElementById("form").submit(),
  () => document.getElementById("ping").click(),
  () => document.getElementById("link").click(),
  () => window.open("${to}/popup"),
  () => {
    const c = new RTCPeerConnection({ iceServers: [{ urls: "stun:127.0.0.1:${stunPort}" }] })
    c.createDataChannel("x")
    c.createOffer().then((offer) => c.setLocalDescription(offer))
  },
  () => { window.top.location = "${to}/top" },
]
for (const attempt of attempts) { try { attempt() } catch {} }
document.getElementById("ran").textContent = "Script ran"
${away}
</script></body></html>`;

test.beforeAll(async () => {
  foreign = createServer((req, res) => {
    arrived.push(req.url ?? "");
    res.writeHead(200, { "Access-Control-Allow-Origin": "*" });
    res.end();
  });
  foreign.on("upgrade", (req, socket) => {
    arrived.push(req.url ?? "");
    socket.destroy();
  });
  await new Promise<void>((done) => foreign.listen(0, "127.0.0.1", done));
  foreignUrl = `http://127.0.0.1:${(foreign.address() as AddressInfo).port}`;

  stun = createSocket("udp4");
  stun.on("message", () => arrived.push("stun"));
  await new Promise<void>((done) => stun.bind(0, "127.0.0.1", done));
  const stunPort = stun.address().port;

  home = mkdtempSync(join(tmpdir(), "openkb-e2e-"));
  const kb = join(home, "kbs", KB);
  const deck = (name: string) => {
    mkdirSync(join(kb, "output/decks", name), { recursive: true });
    return join(kb, "output/decks", name, "index.html");
  };
  mkdirSync(join(kb, ".openkb"), { recursive: true });
  mkdirSync(join(kb, "wiki/concepts"), { recursive: true });
  writeFileSync(join(kb, ".openkb/config.yaml"), "model: fake/model\n");
  writeFileSync(join(kb, "wiki/index.md"), "# Index\n\n[[concepts/quidditch]]\n");
  writeFileSync(join(kb, "wiki/concepts/quidditch.md"), "# Quidditch\n\n[[concepts/snitch]]\n");
  writeFileSync(join(kb, "wiki/concepts/snitch.md"), "# Snitch\n\n[[concepts/quidditch]]\n");
  const away = (code: string) => `setTimeout(() => { ${code} }, 1000)`;
  writeFileSync(deck("attack"), attack(foreignUrl, stunPort, ""));
  writeFileSync(deck("location"), attack(foreignUrl, stunPort, away(`location.href = "${foreignUrl}/location"`)));
  const refresh = `document.head.insertAdjacentHTML("beforeend", '<meta http-equiv="refresh" content="0;url=${foreignUrl}/refresh">')`;
  writeFileSync(deck("refresh"), attack(foreignUrl, stunPort, away(refresh)));
  const call = `const c = new RTCPeerConnection({ iceServers: [{ urls: "stun:127.0.0.1:${stunPort}" }] });
    c.createDataChannel("x"); c.createOffer().then((offer) => c.setLocalDescription(offer));
    document.body.textContent = "Call tried"`;
  writeFileSync(deck("srcdoc"), `<!doctype html><iframe srcdoc='<body><script>${call}</script>'></iframe>`);
  writeFileSync(deck("hash"), "<!doctype html><p id=p></p><script>p.textContent = `Part ${location.hash}`</script>");
  cpSync(EXAMPLE, deck("example"));
  const env = { ...process.env, HOME: home, OPENKB_KB_ROOT: join(home, "kbs"), PYTHONPATH: process.env.E2E_ROOT ?? "" };
  const generated = spawnSync(PYTHON, ["-c", GENERATE, kb, EXAMPLE], { env, encoding: "utf-8" });
  expect(generated.status, generated.stderr).toBe(0);

  const probe = createServer().listen(0, "127.0.0.1");
  await new Promise((done) => probe.once("listening", done));
  const port = (probe.address() as AddressInfo).port;
  await new Promise((done) => probe.close(done));
  appUrl = `http://127.0.0.1:${port}`;
  app = spawn(
    PYTHON,
    ["-m", "uvicorn", "openkb.api:create_app", "--factory", "--port", `${port}`, "--log-level", "error"],
    {
      cwd: home,
      stdio: "ignore",
      env,
    },
  );
  await expect
    .poll(() => fetch(`${appUrl}/api/v1/kbs`).then((r) => r.status, () => 0), { timeout: 25_000 })
    .toBe(200);
});

test.afterAll(async () => {
  app?.kill();
  stun?.close();
  foreign?.closeAllConnections();
  await new Promise((done) => foreign.close(done));
  rmSync(home, { recursive: true, force: true });
});

test.beforeEach(() => {
  arrived = [];
});

const frameOf = (page: Page) => page.frameLocator('iframe[title^="artifact-"]');

/** Show a deck in the panel of the chat. Only its generation is mocked. */
async function openDeck(page: Page, name: string) {
  await forceEnglish(page);
  await page.route("**/api/v1/deck", (route) =>
    route.fulfill({
      contentType: "text/event-stream",
      body: `event: final\ndata: ${JSON.stringify({ name, status: "done", path: "" })}\n\nevent: done\ndata: {}\n\n`,
    }),
  );
  await page.goto(`${appUrl}/#/`);
  await expect(page.locator("main").getByText(KB).first()).toBeVisible();
  const composer = page.locator("main textarea");
  await composer.fill("/deck");
  await composer.press("Enter");
  await composer.fill(`${name} show it`);
  await composer.press("Enter");
  await page.locator("main").getByRole("button").filter({ hasText: name }).last().click();
}

for (const name of ["attack", "location", "refresh"]) {
  test(`a deck in the panel sends nothing out: ${name}`, async ({ page }) => {
    await openDeck(page, name);
    await expect(frameOf(page).getByText("Script ran")).toBeVisible();
    await page.waitForTimeout(2500);
    expect(arrived).toEqual([]);
    expect(page.url()).toContain(appUrl);
  });

  test(`a deck in its own tab sends nothing out: ${name}`, async ({ page }) => {
    await openDeck(page, name);
    await expect(frameOf(page).getByText("Script ran")).toBeVisible();
    arrived = [];
    const [tab] = await Promise.all([
      page.waitForEvent("popup"),
      page.getByRole("button", { name: "Open in a new tab" }).click(),
    ]);
    await expect(tab.frameLocator("iframe").getByText("Script ran")).toBeVisible();
    await page.waitForTimeout(2500);
    expect(arrived).toEqual([]);
  });
}

for (const [name, path] of [
  ["attack", `/api/v1/deck/attack?kb=${KB}`],
  ["attack in output/", `/api/v1/output?kb=${KB}&path=output/decks/attack/index.html`],
  ["location", `/api/v1/deck/location?kb=${KB}`],
  ["refresh", `/api/v1/deck/refresh?kb=${KB}`],
]) {
  test(`an address of the API sends nothing out when opened directly: ${name}`, async ({ page }) => {
    await page.goto(appUrl + path);
    await expect(page.frameLocator("iframe").getByText("Script ran")).toBeVisible();
    await page.waitForTimeout(2500);
    expect(arrived).toEqual([]);
    expect(page.url()).toBe(appUrl + path);
  });
}

test("a frame inside a page opened directly cannot use WebRTC", async ({ page }) => {
  await page.goto(`${appUrl}/api/v1/deck/srcdoc?kb=${KB}`);
  await expect(page.frameLocator("iframe").frameLocator("iframe").getByText("Call tried")).toBeVisible();
  await page.waitForTimeout(2500);
  expect(arrived).toEqual([]);
});

test("a page opened directly gets the part of the address after #", async ({ page }) => {
  await page.goto(`${appUrl}/api/v1/deck/hash?kb=${KB}#5`);
  await expect(page.frameLocator("iframe").getByText("Part #5")).toBeVisible();
});

test("the example deck takes keys at once when opened directly", async ({ page }) => {
  await page.goto(`${appUrl}/api/v1/deck/example?kb=${KB}`);
  const slides = page.frameLocator("iframe").locator(".slide");
  await expect(slides.nth(0)).toHaveClass(/active/);
  await page.keyboard.press("ArrowRight");
  await expect(slides.nth(1)).toHaveClass(/active/);
});

for (const name of ["example", "generated"]) {
  test(`the ${name} deck works: styles, keys and print`, async ({ page }) => {
    const errors: string[] = [];
    page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
    page.on("pageerror", (e) => errors.push(e.message));
    await openDeck(page, name);
    const slides = frameOf(page).locator(".slide");
    await expect(slides).toHaveCount(9);
    await expect(slides.nth(0)).toHaveClass(/active/);
    await slides.nth(0).click();
    await page.keyboard.press("ArrowRight");
    await expect(slides.nth(1)).toHaveClass(/active/);
    await expect(slides.nth(1)).toBeVisible();
    const look = frameOf(page).locator("body");
    await expect(look).toHaveCSS("background-color", "rgb(8, 11, 17)");
    expect(await look.evaluate(() => document.compatMode)).toBe("CSS1Compat");
    await page.emulateMedia({ media: "print" });
    await expect(slides.nth(1)).toBeVisible();
    expect(errors.filter((e) => !/favicon|localStorage/.test(e))).toEqual([]);
  });
}

test("the graph page works", async ({ page }) => {
  await page.goto(`${appUrl}/api/v1/graph/html?kb=${KB}`);
  await expect(page.frameLocator("iframe").getByText("2nodes")).toBeVisible();
});
