import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { test, expect, type Page } from "@playwright/test";
import { FIXTURE_PAGES, KB_ALPHA, forceEnglish, mockApi } from "./helpers";

// #766: pages, documents, answers and decks can hold text somebody else wrote.
// Showing them must not contact another server: it would learn the address of the
// reader and the time. A real server on another port counts what arrives, because
// the browser reports a request also when it was blocked before it left.

let foreign: Server;
let base = "";
let arrived: string[] = [];

test.beforeEach(async () => {
  arrived = [];
  foreign = createServer((req, res) => {
    arrived.push(req.url ?? "");
    res.writeHead(200, { "Access-Control-Allow-Origin": "*", "Content-Type": "image/svg+xml" });
    res.end('<svg xmlns="http://www.w3.org/2000/svg" width="9" height="9"/>');
  });
  await new Promise<void>((done) => foreign.listen(0, "127.0.0.1", done));
  base = `http://127.0.0.1:${(foreign.address() as AddressInfo).port}`;
});

test.afterEach(async () => {
  foreign.closeAllConnections();
  await new Promise((done) => foreign.close(done));
});

async function openIndex(page: Page, content: string) {
  const original = FIXTURE_PAGES["index.md"];
  FIXTURE_PAGES["index.md"] = content;
  try {
    await mockApi(page);
    await forceEnglish(page);
    await page.goto(`/#/kb/${KB_ALPHA}`);
    await expect(page.locator("main").getByText("End of page")).toBeVisible();
  } finally {
    FIXTURE_PAGES["index.md"] = original;
  }
}

const diagram = (code: string) => "```mermaid\n" + code + "\n```\n";
const init = (config: object) => `%%{init: ${JSON.stringify(config)}}%%\n`;

test("a diagram loads nothing from another server", async ({ page }) => {
  const html = `<img src='${base}/label.png'><video src='${base}/v.mp4' poster='${base}/p.png'></video><iframe src='${base}/frame'></iframe><style>@import url(${base}/style.css)</style>`;
  const diagrams = [
    `flowchart LR\n  A@{ img: "${base}/node.png?d=1", label: "Picture node", pos: "t", w: 60, h: 60, constraint: "off" }\n  A --> B`,
    // The diagram asks for a weaker setting than the one of the interface.
    `${init({ securityLevel: "loose", flowchart: { htmlLabels: true } })}flowchart LR\n  A["${html}"] --> B`,
    `---\nconfig:\n  securityLevel: loose\n---\nflowchart LR\n  A["${html}"] --> B`,
    `${init({ themeCSS: `@import url(${base}/theme.css); .node{background-image:url(${base}/theme.png)} @font-face{font-family:q;src:url(${base}/theme.woff)} *{font-family:q}` })}flowchart LR\n  A --> B`,
    `${init({ theme: "base", themeVariables: { primaryColor: `url(${base}/var.png)`, fontFamily: `x;} *{background:url(${base}/var2.png)}` } })}flowchart LR\n  A --> B`,
    `sequenceDiagram\n  participant A\n  link A: Docs @ ${base}/link\n  A->>A: ${html}`,
    `flowchart LR\n  A --> B\n  click A href "${base}/click" "tip" _self`,
  ];
  await openIndex(page, `${diagrams.map(diagram).join("\n")}\nEnd of page`);
  const main = page.locator("main");
  await expect(main.locator('svg[id^="mmd-"]')).toHaveCount(diagrams.length);
  await expect(main.getByText("Picture node")).toBeVisible();
  await page.waitForTimeout(500);
  expect(arrived).toEqual([]);
});

test("Markdown and formulas load nothing from another server", async ({ page }) => {
  await openIndex(
    page,
    [
      `![one](${base}/1.png) [![two](${base}/2.png)](${base}/x) ![three](${base.slice(5)}/3.png)`,
      `<img src="${base}/raw.png">`,
      `$\\includegraphics{${base}/tex.png}$ $\\htmlStyle{background:url(${base}/tex2.png)}{x}$`,
      "End of page",
    ].join("\n\n"),
  );
  await page.waitForTimeout(500);
  expect(arrived).toEqual([]);
});

test("a graph or deck frame loads no pictures, styles, fonts or pages from another server", async ({ page }) => {
  await mockApi(page);
  await forceEnglish(page);
  await page.route("**/api/v1/graph", (route) => route.fulfill({ json: { nodes: [], edges: [] } }));
  await page.route("**/api/v1/graph/html*", (route) =>
    route.fulfill({
      contentType: "text/html",
      body: `<!doctype html><link rel="stylesheet" href="${base}/deck.css">
<style>@font-face{font-family:q;src:url(${base}/deck.woff)} body{font-family:q;background:url(${base}/deck.png)}</style>
<body><p>Slide</p><img src="${base}/img.png"><video src="${base}/v.mp4"></video><iframe src="${base}/frame"></iframe>
<p id="late"></p><script>document.getElementById("late").textContent="Script ran"; setTimeout(() => { location.href = "${base}/away" }, 1500)</script></body>`,
    }),
  );
  await page.goto("/#/");
  await page.getByRole("button").filter({ hasText: "Ronald Weasley entity extraction" }).click();
  await expect(page.getByText("It runs on structure, not embeddings.")).toBeVisible();
  const composer = page.locator("main textarea").last();
  await composer.fill("/visualize");
  await composer.press("Enter");
  await composer.press("Enter");
  await page.locator("main").getByRole("button", { name: /^Knowledge graph/ }).click();
  // The page of the frame itself still works, with its own script.
  await expect(page.frameLocator('iframe[title^="artifact-"]').getByText("Script ran")).toBeVisible();
  await page.waitForTimeout(2500);
  expect(arrived).toEqual([]);
});
