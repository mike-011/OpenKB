#!/usr/bin/env node
// i18n guard — fails the build on any of three regressions:
//   (1) a Chinese (CJK) literal in `src/**/*.{ts,tsx}` that is NOT a comment
//       and NOT a locale JSON — i.e. a hardcoded UI string that skipped t().
//   (2) key-set drift between `src/locales/en/<ns>.json` and ANY other locale
//       (e.g. zh, ru) — a missing key silently falls back, so every direction
//       matters.
//   (3) broken supported-locale wiring in `src/lib/i18n.ts`: every
//       SUPPORTED_LANGUAGES code must ship a locale dir, and `fallbackLng`
//       must stay `"en"` — a skipped key then shows English, never Chinese.
//       A runtime probe re-resolves a deliberately removed ru key through the
//       real i18next + real locale JSONs to prove the fallback at run time.
//
// Comment-aware: strips `//`, `/* */`, JSDoc `* ` (inside a block), and JSX
// `{/* */}` (the `/* */` inside the braces) before scanning, while KEEPING
// string-literal and JSX-text content — so a Chinese string literal or a raw
// Chinese JSX text node is still caught. ESM; run from `frontend/`; the only
// extra import is `i18next` itself (already a runtime dependency).

import { existsSync, readFileSync, readdirSync, statSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { dirname, join, relative } from "node:path"

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..")
const SRC = join(ROOT, "src")
const LOCALES = join(SRC, "locales")
const CJK = /[一-鿿]/

/** Replace comments with spaces (newlines preserved), keeping string/template
 * literal contents and JSX text intact. A tiny state machine over the source. */
function stripComments(src) {
  let out = ""
  let state = "normal" // normal | line | block | sq | dq | tpl
  for (let i = 0; i < src.length; i++) {
    const c = src[i]
    const n = src[i + 1] ?? ""
    if (state === "normal") {
      if (c === "/" && n === "/") { state = "line"; out += "  "; i++; continue }
      if (c === "/" && n === "*") { state = "block"; out += "  "; i++; continue }
      if (c === "'") { state = "sq"; out += c; continue }
      if (c === '"') { state = "dq"; out += c; continue }
      if (c === "`") { state = "tpl"; out += c; continue }
      out += c; continue
    }
    if (state === "line") {
      if (c === "\n") { state = "normal"; out += c } else { out += " " }
      continue
    }
    if (state === "block") {
      if (c === "*" && n === "/") { state = "normal"; out += "  "; i++; continue }
      out += c === "\n" ? "\n" : " "; continue
    }
    // string / template literal: preserve contents, honor escapes
    const quote = state === "sq" ? "'" : state === "dq" ? '"' : "`"
    if (c === "\\") { out += c + (src[i + 1] ?? ""); i++; continue }
    if (c === quote) { state = "normal"; out += c; continue }
    out += c
  }
  return out
}

function walk(dir, acc = []) {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name)
    const st = statSync(p)
    if (st.isDirectory()) {
      if (p === LOCALES) continue // locale JSON is the source of truth, skip
      walk(p, acc)
    } else if (/\.tsx?$/.test(p)) {
      acc.push(p)
    }
  }
  return acc
}

// ---- Check 1: no leftover UI CJK outside comments/locales ------------------
const leftovers = []
for (const file of walk(SRC)) {
  const stripped = stripComments(readFileSync(file, "utf8"))
  stripped.split("\n").forEach((line, idx) => {
    if (CJK.test(line)) {
      leftovers.push(`${relative(ROOT, file)}:${idx + 1}: ${line.trim()}`)
    }
  })
}

// ---- Check 2: key-set parity — every locale == en, per namespace ------------
function flatten(obj, prefix = "", keys = new Set()) {
  for (const [k, v] of Object.entries(obj)) {
    const p = prefix ? `${prefix}.${k}` : k
    if (v && typeof v === "object" && !Array.isArray(v)) flatten(v, p, keys)
    else keys.add(p)
  }
  return keys
}

const parityErrors = []
const enDir = join(LOCALES, "en")
const otherLocales = readdirSync(LOCALES).filter(
  (d) => d !== "en" && statSync(join(LOCALES, d)).isDirectory(),
)
for (const f of readdirSync(enDir).filter((f) => f.endsWith(".json"))) {
  const ns = f.slice(0, -5)
  const en = flatten(JSON.parse(readFileSync(join(enDir, f), "utf8")))
  for (const lng of otherLocales) {
    const p = join(LOCALES, lng, f)
    if (!existsSync(p)) {
      parityErrors.push(`${lng}/${f}: namespace file missing`)
      continue
    }
    const loc = flatten(JSON.parse(readFileSync(p, "utf8")))
    const onlyEn = [...en].filter((k) => !loc.has(k))
    const onlyLoc = [...loc].filter((k) => !en.has(k))
    if (onlyEn.length) parityErrors.push(`${ns}: keys only in en (missing in ${lng}) → ${onlyEn.join(", ")}`)
    if (onlyLoc.length) parityErrors.push(`${ns}: keys only in ${lng} (missing in en) → ${onlyLoc.join(", ")}`)
  }
}

// ---- Check 3: supported UI locales + English fallback (pin + probe) ---------
// The switcher's languages live in `SUPPORTED_LANGUAGES` (src/lib/i18n.ts) and
// each must ship a full locale dir. `fallbackLng` must stay "en": a skipped key
// then shows English, never Chinese (the old zh fallback leaked hieroglyphs
// into non-Chinese UIs). The probe proves it at run time through the real
// i18next resolver with the real locale JSONs.
const wiringErrors = []
const i18nSrc = readFileSync(join(SRC, "lib", "i18n.ts"), "utf8")
const sup = i18nSrc.match(/SUPPORTED_LANGUAGES = \[([^\]]*)\]/)
const codes = sup ? [...sup[1].matchAll(/"([a-z-]+)"/g)].map((m) => m[1]) : []
if (!codes.length) wiringErrors.push("src/lib/i18n.ts: SUPPORTED_LANGUAGES not found")
for (const c of codes) {
  if (!statSync(join(LOCALES, c), { throwIfNoEntry: false })?.isDirectory()) {
    wiringErrors.push(`src/locales/${c}: locale dir missing for supported language "${c}"`)
  }
}
const fb = i18nSrc.match(/fallbackLng:\s*"([a-z-]+)"/)
const fbLng = fb ? fb[1] : null
if (fbLng !== "en") {
  wiringErrors.push(
    `src/lib/i18n.ts: fallbackLng must be "en" (got ${fbLng ? `"${fbLng}"` : "none"}) — a skipped key must fall back to English, never Chinese`,
  )
}
// Runtime probe: remove a key from the ACTIVE locale and re-resolve it — the
// answer must be the English value (fallback = en), never the Chinese one.
if (fbLng && existsSync(join(LOCALES, "ru", "common.json"))) {
  const { createInstance } = await import("i18next")
  const enCommon = JSON.parse(readFileSync(join(LOCALES, "en", "common.json"), "utf8"))
  const zhCommon = JSON.parse(readFileSync(join(LOCALES, "zh", "common.json"), "utf8"))
  const ruCommon = JSON.parse(readFileSync(join(LOCALES, "ru", "common.json"), "utf8"))
  if (ruCommon.nav && typeof ruCommon.nav === "object") {
    delete ruCommon.nav.kbs // simulate a key skipped in the active locale
  }
  const probe = createInstance()
  await probe.init({
    lng: "ru",
    fallbackLng: fbLng,
    supportedLngs: ["en", "ru", "zh"],
    ns: ["common"],
    defaultNS: "common",
    resources: { en: { common: enCommon }, ru: { common: ruCommon }, zh: { common: zhCommon } },
    interpolation: { escapeValue: false },
  })
  const got = probe.t("nav.kbs")
  if (got !== enCommon.nav.kbs) {
    wiringErrors.push(
      `fallback probe: a key skipped in ru resolved to ${JSON.stringify(got)}, expected the English value ${JSON.stringify(enCommon.nav.kbs)}`,
    )
  }
  if (CJK.test(got)) {
    wiringErrors.push(`fallback probe: Chinese text leaked into a non-Chinese UI: ${JSON.stringify(got)}`)
  }
}

// ---- Report ----------------------------------------------------------------
let failed = false
if (leftovers.length) {
  failed = true
  console.error("i18n guard: hardcoded Chinese UI literal(s) found outside locale files.")
  console.error("Move the string into src/locales/{zh,en}/<ns>.json and wrap it with t().\n")
  for (const l of leftovers) console.error("  " + l)
  console.error("")
}
if (parityErrors.length) {
  failed = true
  console.error("i18n guard: locale key-set drift against en (a missing key silently falls back).\n")
  for (const e of parityErrors) console.error("  " + e)
  console.error("")
}
if (wiringErrors.length) {
  failed = true
  console.error("i18n guard: supported-locale wiring / fallback problem.\n")
  for (const e of wiringErrors) console.error("  " + e)
  console.error("")
}

if (failed) process.exit(1)
console.log(
  `i18n guard: OK (no leftover UI CJK; key sets identical to en for ${otherLocales.join(", ")}; fallback = en).`,
)
