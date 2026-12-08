#!/usr/bin/env node
// i18n guard — fails the build on any of five regressions:
//   (1) a CJK literal in `src/**/*.{ts,tsx}` that is NOT a comment
//       and NOT a locale JSON — i.e. a hardcoded UI string that skipped t().
//   (2) key drift between `src/locales/en/<ns>.json` and ANY other locale
//       (e.g. ru) — a missing key silently falls back, so every direction
//       matters. Plural-aware: plain keys must match byte-for-byte, while a
//       plural group (`docs.pages_one` & friends) compares its BASE key across
//       locales and must carry EXACTLY the suffix categories the language
//       needs (`Intl.PluralRules`; i18next v26 selects the same suffixes):
//       en one/other, ru one/few/many/other. A missing form silently
//       falls back to English (the `2 pages` defect); an extra form is dead
//       weight that only byte-identical key sets used to justify.
//   (3) broken supported-locale wiring in `src/lib/i18n.ts`: every
//       SUPPORTED_LANGUAGES code must ship a locale dir, every locale dir
//       must be a SUPPORTED_LANGUAGES code (a stray dir fails the build), and
//       `fallbackLng` must stay `"en"` — a skipped key then shows English.
//       A runtime probe re-resolves a deliberately removed ru key through the
//       real i18next + real locale JSONs to prove the fallback at run time.
//   (4) English leaking into the ru UI at any plural count: a runtime i18next
//       probe renders every plural group at counts 1/2/5 (one/few/many) in ru
//       and en and fails when ru ever equals the en string.
//   (5) the transposed brand `IndexPage` in any locale value (every leaf
//       string in `src/locales/*/*.json`, all locales, en included) — the
//       product is PageIndex; the transposed form appeared in
//       `ru/common.json:16` (PR #111) and must never ship again. Pinned to
//       this one literal — no wording pins.
//
// Comment-aware: strips `//`, `/* */`, JSDoc `* ` (inside a block), and JSX
// `{/* */}` (the `/* */` inside the braces) before scanning, while KEEPING
// string-literal and JSX-text content — so a CJK string literal or a raw
// CJK JSX text node is still caught. ESM; run from `frontend/`; the only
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

// ---- Check 2: key parity — plain keys identical to en, per namespace, and
// plural groups carrying exactly the categories each locale needs -----------
function flatten(obj, prefix = "", keys = new Set()) {
  for (const [k, v] of Object.entries(obj)) {
    const p = prefix ? `${prefix}.${k}` : k
    if (v && typeof v === "object" && !Array.isArray(v)) flatten(v, p, keys)
    else keys.add(p)
  }
  return keys
}

const CLDR_CATEGORIES = ["zero", "one", "two", "few", "many", "other"]
const CAT_SUFFIX = new RegExp(`_(${CLDR_CATEGORIES.join("|")})$`)

/** "docs.pages_few" -> ["docs.pages", "few"]; plain keys -> [key, null]. */
function splitPlural(key) {
  const m = CAT_SUFFIX.exec(key)
  return m ? [key.slice(0, key.length - m[0].length), m[1]] : [key, null]
}

const parityErrors = []
const pluralErrors = []
const enDir = join(LOCALES, "en")
const otherLocales = readdirSync(LOCALES).filter(
  (d) => d !== "en" && statSync(join(LOCALES, d)).isDirectory(),
)
// Every plural group found: ["<ns>", "<base key>"] — consumed by the probe (4).
const pluralGroups = []
for (const f of readdirSync(enDir).filter((f) => f.endsWith(".json"))) {
  const ns = f.slice(0, -5)
  const localeKeys = {}
  for (const lng of ["en", ...otherLocales]) {
    const p = join(LOCALES, lng, f)
    localeKeys[lng] = existsSync(p) ? flatten(JSON.parse(readFileSync(p, "utf8"))) : null
    if (!localeKeys[lng] && lng !== "en") {
      parityErrors.push(`${lng}/${f}: namespace file missing`)
    }
  }
  const en = localeKeys["en"]

  // Classify every leaf key across all locales: plural variants vs plain keys.
  const variants = new Map() // base -> Map<category -> Set<lng>>
  for (const [lng, keys] of Object.entries(localeKeys)) {
    if (!keys) continue
    for (const k of keys) {
      const [base, cat] = splitPlural(k)
      if (!cat) continue
      let byCat = variants.get(base)
      if (!byCat) variants.set(base, (byCat = new Map()))
      let lngs = byCat.get(cat)
      if (!lngs) byCat.set(cat, (lngs = new Set()))
      lngs.add(lng)
    }
  }
  // A base is a plural group when at least two category variants exist for it
  // anywhere; a lone `foo_other` stays a plain key (no false positives on names
  // like `wizard_step_one` that have no plural sibling).
  const pluralBases = new Set(
    [...variants.entries()].filter(([, byCat]) => byCat.size >= 2).map(([base]) => base),
  )
  const isPlain = (k) => {
    const [base, cat] = splitPlural(k)
    return !cat || !pluralBases.has(base)
  }

  for (const lng of otherLocales) {
    const loc = localeKeys[lng]
    if (!loc) continue
    const onlyEn = [...en].filter((k) => isPlain(k) && !loc.has(k))
    const onlyLoc = [...loc].filter((k) => isPlain(k) && !en.has(k))
    if (onlyEn.length) parityErrors.push(`${ns}: keys only in en (missing in ${lng}) → ${onlyEn.join(", ")}`)
    if (onlyLoc.length) parityErrors.push(`${ns}: keys only in ${lng} (missing in en) → ${onlyLoc.join(", ")}`)
  }

  // Category coverage: each locale carries EXACTLY the plural categories its
  // language needs — a missing one silently falls back to English, an extra one
  // is unreachable dead weight (the old byte-identical key-set rule kept it).
  for (const base of pluralBases) {
    pluralGroups.push([ns, base])
    const byCat = variants.get(base)
    for (const lng of ["en", ...otherLocales]) {
      const required = new Set(new Intl.PluralRules(lng).resolvedOptions().pluralCategories)
      const present = new Set([...byCat.keys()].filter((cat) => byCat.get(cat).has(lng)))
      const neededList = [...required].map((c) => `_${c}`).join(", ")
      const missing = [...required].filter((c) => !present.has(c)).map((c) => `_${c}`)
      const extra = [...present].filter((c) => !required.has(c)).map((c) => `_${c}`)
      if (missing.length) {
        pluralErrors.push(
          `${ns}: plural group "${base}" in ${lng} is missing ${missing.join(", ")} — ` +
            `Intl.PluralRules("${lng}") selects only ${neededList}; the missing form silently falls back to English`,
        )
      }
      if (extra.length) {
        pluralErrors.push(
          `${ns}: plural group "${base}" in ${lng} carries extra ${extra.join(", ")} — ` +
            `Intl.PluralRules("${lng}") selects only ${neededList}; the extra form is unreachable dead weight`,
        )
      }
    }
  }
}

// ---- Check 3: supported UI locales + English fallback (pin + probe) ---------
// The switcher's languages live in `SUPPORTED_LANGUAGES` (src/lib/i18n.ts) and
// each must ship a full locale dir; the reverse must hold too — every dir
// under `src/locales/` must be a supported language, so a removed locale's
// leftovers can never sneak back into the build. `fallbackLng` must stay
// "en": a skipped key then shows English (the fallback contract). The probe
// proves it at run time through the real i18next resolver with the real
// locale JSONs.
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
for (const d of readdirSync(LOCALES)) {
  if (!statSync(join(LOCALES, d), { throwIfNoEntry: false })?.isDirectory()) continue
  if (!codes.includes(d)) {
    wiringErrors.push(
      `src/locales/${d}: stray locale dir — not in SUPPORTED_LANGUAGES [${codes.join(", ")}]; ` +
        "every locale dir must be a supported language (remove it or wire it up)",
    )
  }
}
const fb = i18nSrc.match(/fallbackLng:\s*"([a-z-]+)"/)
const fbLng = fb ? fb[1] : null
if (fbLng !== "en") {
  wiringErrors.push(
    `src/lib/i18n.ts: fallbackLng must be "en" (got ${fbLng ? `"${fbLng}"` : "none"}) — a skipped key must fall back to English`,
  )
}
// Runtime probe: remove a key from the ACTIVE locale and re-resolve it — the
// answer must be the English value (fallback = en), never a raw key.
if (fbLng && existsSync(join(LOCALES, "ru", "common.json"))) {
  const { createInstance } = await import("i18next")
  const enCommon = JSON.parse(readFileSync(join(LOCALES, "en", "common.json"), "utf8"))
  const ruCommon = JSON.parse(readFileSync(join(LOCALES, "ru", "common.json"), "utf8"))
  if (ruCommon.nav && typeof ruCommon.nav === "object") {
    delete ruCommon.nav.kbs // simulate a key skipped in the active locale
  }
  const probe = createInstance()
  await probe.init({
    lng: "ru",
    fallbackLng: fbLng,
    supportedLngs: ["en", "ru"],
    ns: ["common"],
    defaultNS: "common",
    resources: { en: { common: enCommon }, ru: { common: ruCommon } },
    interpolation: { escapeValue: false },
  })
  const got = probe.t("nav.kbs")
  if (got !== enCommon.nav.kbs) {
    wiringErrors.push(
      `fallback probe: a key skipped in ru resolved to ${JSON.stringify(got)}, expected the English value ${JSON.stringify(enCommon.nav.kbs)}`,
    )
  }
  if (CJK.test(got)) {
    wiringErrors.push(`fallback probe: CJK text leaked into the UI: ${JSON.stringify(got)}`)
  }
}

// ---- Check 4: ru never renders English at any plural count -----------------
// Counts 1/2/5 hit ru's one/few/many forms. If a plural group lacks a form,
// i18next falls through to `fallbackLng` and the ru UI shows the ENGLISH
// string — the probe compares ru vs en through the real resolver and the real
// locale JSONs and fails on any match.
const pluralProbeErrors = []
if (pluralGroups.length && existsSync(join(LOCALES, "ru"))) {
  const { createInstance } = await import("i18next")
  const nss = [...new Set(pluralGroups.map(([ns]) => ns))]
  const resources = {}
  for (const lng of ["en", "ru"]) {
    resources[lng] = {}
    for (const ns of nss) {
      const p = join(LOCALES, lng, `${ns}.json`)
      if (existsSync(p)) resources[lng][ns] = JSON.parse(readFileSync(p, "utf8"))
    }
  }
  const probe = createInstance()
  await probe.init({
    lng: "ru",
    fallbackLng: "en",
    supportedLngs: ["en", "ru"],
    ns: nss,
    defaultNS: nss[0],
    resources,
    interpolation: { escapeValue: false },
  })
  for (const [ns, base] of pluralGroups) {
    for (const n of [1, 2, 5]) {
      const vars = { count: n, edges: 3, types: 2 }
      const ru = probe.t(`${ns}:${base}`, vars)
      const en = probe.t(`${ns}:${base}`, { ...vars, lng: "en" })
      if (ru === en) {
        pluralProbeErrors.push(
          `${ns}: ${base} at count ${n} renders the English string in ru: ${JSON.stringify(ru)}`,
        )
      }
    }
  }
}

// ---- Check 5: brand spelling — PageIndex, never the transposition ----------
// The product is PageIndex; the transposed form `IndexPage` appeared in
// ru/common.json:16 (PR #111) and must never ship again. Every leaf string
// value in every locale (en included) is checked against this one literal.
const brandErrors = []
const localeDirs = readdirSync(LOCALES).filter((d) =>
  statSync(join(LOCALES, d), { throwIfNoEntry: false })?.isDirectory(),
)
for (const lng of localeDirs) {
  for (const f of readdirSync(join(LOCALES, lng)).filter((f) => f.endsWith(".json"))) {
    const ns = f.slice(0, -5)
    const scanBrand = (v, path) => {
      if (typeof v === "string") {
        if (v.includes("IndexPage")) brandErrors.push(`${lng}/${f}: ${ns}.${path}`)
      } else if (Array.isArray(v)) {
        v.forEach((item, i) => scanBrand(item, `${path}[${i}]`))
      } else if (v && typeof v === "object") {
        for (const [k, child] of Object.entries(v)) scanBrand(child, path ? `${path}.${k}` : k)
      }
    }
    scanBrand(JSON.parse(readFileSync(join(LOCALES, lng, f), "utf8")), "")
  }
}

// ---- Report ----------------------------------------------------------------
let failed = false
if (leftovers.length) {
  failed = true
  console.error("i18n guard: hardcoded CJK UI literal(s) found outside locale files.")
  console.error("Move the string into src/locales/{en,ru}/<ns>.json and wrap it with t().\n")
  for (const l of leftovers) console.error("  " + l)
  console.error("")
}
if (parityErrors.length) {
  failed = true
  console.error("i18n guard: locale key-set drift against en (a missing key silently falls back).\n")
  for (const e of parityErrors) console.error("  " + e)
  console.error("")
}
if (pluralErrors.length) {
  failed = true
  console.error("i18n guard: plural-category drift (a missing plural form silently falls back to English).\n")
  for (const e of pluralErrors) console.error("  " + e)
  console.error("")
}
if (wiringErrors.length) {
  failed = true
  console.error("i18n guard: supported-locale wiring / fallback problem.\n")
  for (const e of wiringErrors) console.error("  " + e)
  console.error("")
}
if (pluralProbeErrors.length) {
  failed = true
  console.error("i18n guard: English plural text leaked into the ru UI.\n")
  for (const e of pluralProbeErrors) console.error("  " + e)
  console.error("")
}

if (brandErrors.length) {
  failed = true
  console.error('i18n guard: transposed brand "IndexPage" in locale value(s) — the product is PageIndex.\n')
  for (const e of brandErrors) console.error("  " + e)
  console.error("")
}

if (failed) process.exit(1)
console.log(
  `i18n guard: OK (locales: ${codes.join(", ")} — no stray locale dir outside SUPPORTED_LANGUAGES; ` +
    `no leftover UI CJK; base keys identical to en for ${otherLocales.join(", ")}; ` +
    "plural groups carry exactly the categories each locale needs; ru plurals ≠ en at counts 1/2/5; " +
    "no transposed brand (PageIndex) in any locale value; fallback = en).",
)
