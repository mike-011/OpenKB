import { test, expect, type Page } from "@playwright/test";
import {
  KB_ALPHA,
  RESTORE_SESSION_ID,
  forceEnglish,
  mockApi,
} from "./helpers";

// Responsive-testing leg (#97): for EVERY page — and both dialogs
// (CreateKbDialog, KbSettingsSheet) — run the layout measurement at 1920 /
// 1280 / 820 / 390 via viewport emulation. Four metrics per width:
//
//   M1  LEAF FIT — no leaf text node wider than its box: a leaf element with a
//       layout box and overflow-x VISIBLE must contain its own text. Boxes
//       that clip on purpose (truncate / line-clamp / scroll containers) are
//       DESIGNED to hold more text than they show and are exempt — the bug is
//       text that VISUALLY escapes its box, not text that is clipped into an
//       ellipsis. Inline leaves have no own box (rect == text rect) and are
//       covered by M2 where it matters.
//   M2  CARD RECT — text must not visually escape its CARD: the known bug is a
//       flex item that grows its own box and spills over the NEIGHBOUR card,
//       which leaf metrics (M1) always pass. Every text leaf inside a card
//       (button / article / rounded container) must lie inside the card's
//       own rectangle (±2px), exactly the #93 contract spring.
//   M3  DOCUMENT SCROLL — no horizontal document scroll: the document must
//       never be wider than the visible viewport (html and body).
//   M4  CONTROLS REACHABLE — no button, field or link is cut off at the side of
//       the window. The app root hides what is too wide, so M3 cannot see it.
//
// All API traffic is mocked with LONG fake-id fixtures (helpers.ts) so the
// widgets render in production shapes — a fresh empty app has no cards to
// measure (the known e2e pitfall). Fixture values are fake (data-hygiene).

const WIDTHS = [1920, 1280, 820, 390];
const TOL = 2;

interface LayoutReport {
  leafSpills: string[];
  cardSpills: string[];
  docOverflowPx: number;
  cutControls: string[];
}

async function measure(page: Page): Promise<LayoutReport> {
  return page.evaluate((tol) => {
    const leafSpills: string[] = [];
    const cardSpills: string[] = [];

    // M1 — leaf fit (horizontal).
    for (const el of Array.from(document.querySelectorAll<HTMLElement>("*"))) {
      if (el.children.length !== 0) continue; // leaves only
      const text = (el.textContent || "").trim();
      if (!text) continue;
      const cs = getComputedStyle(el);
      if (cs.display === "none" || cs.visibility === "hidden") continue;
      const r = el.getBoundingClientRect();
      if (r.width <= 0 || el.clientWidth <= 0) continue; // no layout box (inline)
      if (cs.overflowX === "visible" && el.scrollWidth > el.clientWidth + tol) {
        leafSpills.push(
          `"${text.slice(0, 40)}" wider than its box (${el.scrollWidth}>${el.clientWidth})`,
        );
      }
    }

    // M2 — card-rect geometry (left/right): text leaves stay inside their card.
    const cards = document.querySelectorAll<HTMLElement>(
      "button, article, [class*='rounded-2xl'], [class*='apple-md'], [class*='apple-lg']",
    );
    for (const card of Array.from(cards)) {
      const cs = getComputedStyle(card);
      if (cs.display === "none" || cs.visibility === "hidden") continue;
      const cr = card.getBoundingClientRect();
      if (cr.width < 40 || cr.height < 20) continue;
      for (const e of Array.from(card.querySelectorAll<HTMLElement>("*"))) {
        if (e.children.length !== 0) continue;
        const text = (e.textContent || "").trim();
        if (!text) continue;
        const r = e.getBoundingClientRect();
        if (r.width === 0) continue;
        if (r.right > cr.right + tol || r.left < cr.left - tol) {
          cardSpills.push(
            `"${text.slice(0, 30)}" crosses its card at x=${Math.round(r.right)} vs ${Math.round(cr.right)}`,
          );
        }
      }
    }

    // M3 — no horizontal document scroll.
    const de = document.documentElement;
    const docScroll = Math.max(
      de.scrollWidth,
      document.body ? document.body.scrollWidth : 0,
    );
    const docOverflowPx = docScroll - de.clientWidth;

    // M4 — controls inside the window (left/right).
    const cutControls: string[] = [];
    for (const el of Array.from(
      document.querySelectorAll<HTMLElement>("button, input, select, textarea, a"),
    )) {
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) continue;
      if (r.left < -tol || r.right > de.clientWidth + tol) {
        const name = el.getAttribute("aria-label") || el.textContent || el.tagName;
        cutControls.push(`"${name.trim().slice(0, 40)}" from ${Math.round(r.left)} to ${Math.round(r.right)}`);
      }
    }

    return { leafSpills, cardSpills, docOverflowPx, cutControls };
  }, TOL);
}

async function checkAllWidths(
  page: Page,
  label: string,
  prepare: (page: Page) => Promise<void>,
): Promise<void> {
  for (const w of WIDTHS) {
    await page.setViewportSize({ width: w, height: 900 });
    await prepare(page);
    // Let entrance springs settle — measuring mid-animation measures nothing.
    await page.waitForTimeout(600);
    const m = await measure(page);
    expect(m.leafSpills, `${label} @ ${w}px: leaf text escapes its box: ${JSON.stringify(m.leafSpills)}`).toEqual([]);
    expect(m.cardSpills, `${label} @ ${w}px: text escapes its card: ${JSON.stringify(m.cardSpills)}`).toEqual([]);
    expect(
      m.docOverflowPx,
      `${label} @ ${w}px: horizontal document scroll (${m.docOverflowPx}px overflow)`,
    ).toBeLessThanOrEqual(1);
    expect(m.cutControls, `${label} @ ${w}px: controls cut off: ${JSON.stringify(m.cutControls)}`).toEqual([]);
  }
}

async function load(page: Page, url: string): Promise<void> {
  await page.goto(url);
  // Hash-route URLs can make `goto` a same-document navigation — a RELOAD
  // guarantees fresh state per width (a dialog left open would otherwise
  // toggle shut on the next iteration's trigger click).
  await page.reload();
  await page.waitForLoadState("networkidle");
}

async function openApp(page: Page, url: string): Promise<void> {
  await mockApi(page);
  await forceEnglish(page);
  await load(page, url);
}

const goto = (url: string) => async (page: Page) => {
  await load(page, url);
};

// ---------------------------------------------------------------------------
// Pages
// ---------------------------------------------------------------------------

test.describe("Responsive pages (1920/1280/820/390)", () => {
  test("Home fits at every width", async ({ page }) => {
    await openApp(page, "/#/");
    await checkAllWidths(page, "home", goto("/#/"));
  });

  test("ChatSession fits at every width", async ({ page }) => {
    await openApp(page, `/#/chat/${RESTORE_SESSION_ID}`);
    await checkAllWidths(page, "chat", goto(`/#/chat/${RESTORE_SESSION_ID}`));
  });

  test("KbList cards fit at every width", async ({ page }) => {
    await openApp(page, "/#/kb");
    await checkAllWidths(page, "kb-list", goto("/#/kb"));
  });

  test("KbDetail fits at every width", async ({ page }) => {
    await openApp(page, `/#/kb/${KB_ALPHA}`);
    await checkAllWidths(page, "kb-detail", goto(`/#/kb/${KB_ALPHA}`));
  });

  test("KbDetail pages-list section fits at every width", async ({ page }) => {
    await openApp(page, `/#/kb/${KB_ALPHA}`);
    await checkAllWidths(page, "kb-detail/concepts", async (p) => {
      await load(p, `/#/kb/${KB_ALPHA}`);
      await p
        .locator("main")
        .getByRole("button")
        .filter({ hasText: "cross-linked" })
        .click();
    });
  });

  test("Settings Model tab fits at every width", async ({ page }) => {
    await openApp(page, "/#/settings");
    await checkAllWidths(page, "settings/model", goto("/#/settings"));
  });

  test("Settings General tab fits at every width", async ({ page }) => {
    await openApp(page, "/#/settings");
    await checkAllWidths(page, "settings/general", async (p) => {
      await load(p, "/#/settings");
      await p.getByRole("button", { name: "General" }).click();
    });
  });

  test("Settings Data sources tab fits at every width", async ({ page }) => {
    await openApp(page, "/#/settings");
    await checkAllWidths(page, "settings/data-sources", async (p) => {
      await load(p, "/#/settings");
      await p.getByRole("button", { name: "Data sources" }).click();
    });
  });

  test("Settings About tab fits at every width", async ({ page }) => {
    await openApp(page, "/#/settings");
    await checkAllWidths(page, "settings/about", async (p) => {
      await load(p, "/#/settings");
      await p.getByRole("button", { name: "About" }).click();
    });
  });
});

// ---------------------------------------------------------------------------
// Dialogs
// ---------------------------------------------------------------------------

test.describe("Responsive dialogs (1920/1280/820/390)", () => {
  test("CreateKbDialog fits at every width", async ({ page }) => {
    await openApp(page, "/#/kb");
    await checkAllWidths(page, "dialog/create-kb", async (p) => {
      await load(p, "/#/kb");
      await p
        .locator("main")
        .getByRole("button", { name: "New knowledge base" })
        .click();
      // Name + revealed custom path stress the panel's widest content.
      const dialog = p.getByRole("dialog");
      await dialog
        .getByLabel("Name", { exact: true })
        .fill("echo_kb_00000000000000000005");
      await dialog.getByRole("button", { name: "Custom path" }).click();
      await dialog
        .getByLabel("Custom path", { exact: true })
        .fill("/data/scattered/echo_kb_00000000000000000005");
    });
  });

  test("KbSettingsSheet fits at every width", async ({ page }) => {
    await openApp(page, `/#/kb/${KB_ALPHA}`);
    await checkAllWidths(page, "dialog/kb-settings", async (p) => {
      await load(p, `/#/kb/${KB_ALPHA}`);
      await p.getByRole("button", { name: "Knowledge base settings" }).click();
    });
  });
});
