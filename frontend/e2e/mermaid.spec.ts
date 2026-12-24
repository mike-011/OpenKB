import { test, expect } from "@playwright/test";
import { FIXTURE_PAGES, KB_ALPHA, forceEnglish, mockApi } from "./helpers";

// A ```mermaid block is drawn as SVG; one that cannot be parsed stays readable
// as source. Guards mermaid upgrades, which the build alone does not exercise.
const DIAGRAMS = [
  "flowchart LR\n  A[Raw docs] --> B{Compile} --> C[Wiki]",
  "sequenceDiagram\n  User->>API: query\n  API-->>User: answer",
  "classDiagram\n  class Page\n  Page : +String title",
  "stateDiagram-v2\n  [*] --> Indexed",
  "erDiagram\n  KB ||--o{ PAGE : holds",
  "gantt\n  title Plan\n  dateFormat YYYY-MM-DD\n  section A\n  Task :2026-01-01, 3d",
  "pie title Pages\n  \"concepts\" : 3\n  \"entities\" : 1",
  "mindmap\n  root((wiki))\n    concepts\n    entities",
];

const fence = (code: string) => "```mermaid\n" + code + "\n```";

test("mermaid blocks render as diagrams, a broken one stays as source", async ({ page }) => {
  const original = FIXTURE_PAGES["index.md"];
  FIXTURE_PAGES["index.md"] =
    "# Diagrams\n\n" + [...DIAGRAMS, "flowchart LR\n  A -->"].map(fence).join("\n\n");
  try {
    await mockApi(page);
    await forceEnglish(page);
    await page.goto(`/#/kb/${KB_ALPHA}`);
    const main = page.locator("main");
    await expect(main.locator('svg[id^="mmd-"]')).toHaveCount(DIAGRAMS.length);
    await expect(main.locator("pre").filter({ hasText: "A -->" })).toBeVisible();
    await expect(main.getByText("Raw docs")).toBeVisible();
  } finally {
    FIXTURE_PAGES["index.md"] = original;
  }
});
