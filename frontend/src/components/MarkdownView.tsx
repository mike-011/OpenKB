import React, { createContext, useContext, useEffect, useId, useRef, useState } from 'react'
import { ImageOff } from 'lucide-react'
import katex from 'katex'
import 'katex/dist/katex.min.css'
import { getPictureBlobUrl } from '@/api/artifacts'
import { useTheme } from '@/lib/theme'
import { wikiLinkTarget, wikiPicturePath } from '@/lib/wikiPath'

/** Guard for [text](url) links: only render a real anchor for http(s) or
 *  scheme-less (relative) URLs. Anything with another scheme (javascript:,
 *  data:, vbscript:, …) is treated as literal text, never an anchor.
 *
 *  Browsers strip leading/embedded control chars & whitespace from a URL before
 *  resolving it, so ` javascript:x` and `java\tscript:x` both execute. We mirror
 *  that: collapse ALL whitespace/control chars, then only permit an explicit
 *  `scheme:` when it is http(s). The caller also trims the raw URL for the href. */
const isSafeUrl = (u: string) => {
  // Matching control characters is the point of this expression.
  // eslint-disable-next-line no-control-regex
  const s = u.replace(/[\u0000-\u0020\u007f-\u009f]/g, '')
  const scheme = /^[a-z][a-z0-9+.-]*:/i.exec(s)
  return scheme ? /^https?:/i.test(scheme[0]) : true
}

/** A backslash before ASCII punctuation stands for that character. */
const ESCAPED = /\\([!-/:-@[-`{-~])/g

/** `![alt](src)`. The alt text may hold one pair of brackets, the path pairs of
 *  parentheses. */
const PICTURE = /!\[(?:\\.|[^[\]\\]|\[[^[\]]*\])*\]\([^()]*(?:\([^()]*\)[^()]*)*\)/.source
/** `[text](url)`. The text may hold pictures. */
const LINK_TEXT = `(?:${PICTURE}|[^[\\]])+`

/** Knowledge base the pictures are read from. */
const PictureKb = createContext<string | undefined>(undefined)

/** The alt text and the address of a `![alt](src "title")` token. */
function pictureParts(token: string) {
  const split = token.lastIndexOf('](')
  const inner = token.slice(split + 2, -1).trim()
  const address = /^(?:<([^<>]*)>|(.*?))(?:\s+(?:"[^"]*"|'[^']*'))?$/.exec(inner)
  return {
    alt: token.slice(2, split).replace(ESCAPED, '$1'),
    src: (address?.[1] ?? address?.[2] ?? inner).replace(ESCAPED, '$1'),
  }
}

/** A picture of a document. It is fetched when it comes into view, because a
 *  long document can hold hundreds, and as a blob, because `<img src>` cannot
 *  carry the API token. */
function Picture({ path, alt }: { path: string | null; alt: string }) {
  const kb = useContext(PictureKb)
  const holder = useRef<HTMLSpanElement>(null)
  const [seen, setSeen] = useState(false)
  const [url, setUrl] = useState('')
  const [failed, setFailed] = useState(false)
  const missing = failed || !path || !kb

  useEffect(() => {
    if (!holder.current) return
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) setSeen(true)
    })
    observer.observe(holder.current)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    if (!seen || !path || !kb) return
    let cancelled = false
    let blobUrl = ''
    getPictureBlobUrl(kb, path)
      .then((u) => {
        if (cancelled) return URL.revokeObjectURL(u)
        blobUrl = u
        setUrl(u)
      })
      .catch(() => {
        if (!cancelled) setFailed(true)
      })
    return () => {
      cancelled = true
      if (blobUrl) URL.revokeObjectURL(blobUrl)
    }
  }, [seen, kb, path])

  if (missing)
    return (
      <span className="inline-flex items-center gap-1.5 rounded-lg border border-dashed border-[hsl(var(--glass-border))] px-2.5 py-1 text-[12px] text-muted-foreground">
        <ImageOff className="w-3.5 h-3.5 shrink-0" aria-hidden />
        {alt}
      </span>
    )
  if (!url) return <span ref={holder} role="img" aria-label={alt} className="my-3 block h-32 animate-pulse rounded-lg bg-muted" />
  return (
    <img
      src={url}
      alt={alt}
      onError={() => setFailed(true)}
      className="my-3 inline-block max-w-full rounded-lg border border-[hsl(var(--glass-border))]"
    />
  )
}

/** A link to a wiki page. Only clickable when a handler is wired — never imply
 *  navigation that does nothing (the previous bug: cursor-pointer with no
 *  onClick). */
function wikiButton(
  target: string,
  label: React.ReactNode,
  key: number,
  onWikiLink?: (target: string) => void,
) {
  return onWikiLink ? (
    <button
      key={key}
      type="button"
      onClick={() => onWikiLink(target)}
      className="max-w-full break-words text-left text-accent-brand bg-accent-brand/10 rounded px-1 py-px cursor-pointer hover:bg-accent-brand/20 transition-colors"
    >
      {label}
    </button>
  ) : (
    <span key={key} className="text-accent-brand bg-accent-brand/10 rounded px-1 py-px transition-colors">
      {label}
    </span>
  )
}

/** Inline formula. On a KaTeX error it falls back to a code chip. */
function mathSpan(tex: string, displayMode: boolean, key: number) {
  let html = ''
  try {
    html = katex.renderToString(tex, { displayMode, throwOnError: false })
  } catch {
    html = ''
  }
  return html ? (
    <span key={key} className="text-foreground" dangerouslySetInnerHTML={{ __html: html }} />
  ) : (
    <code key={key} className="font-mono2 text-[12px] bg-muted rounded px-1 py-px">{tex}</code>
  )
}

/**
 * Minimal inline Markdown renderer. Tokens (in match-priority order):
 *   [[wikilink|alias]] · \( math \) · \* escape · $$ math $$ · $ math $ ·
 *   **bold** · __bold__ · ~~strike~~ · `code` · ![alt](src) · [text](url) ·
 *   *italic* / _italic_.
 * ORDER IS LOAD-BEARING inside the alternation: wikilink must precede the link
 * pattern (so `[[x]]` is not parsed as a link), bold must precede italic
 * (so `**x**` is not parsed as `*`-italic-`*`), and `\(` must precede the
 * escape (so it stays a formula). The repeated parts are disjoint character
 * classes or a single non-greedy run — no nested quantifiers — so there is no
 * catastrophic backtracking. A wikilink, a link and a `\(` formula stop at the
 * next one that opens, or a line made only of openings would be searched to its
 * end from every one of them (#772). The inner text of bold/italic/strike and a link's
 * LABEL are re-run through inline() so nested markup resolves; the recursed
 * slice is always strictly shorter, which bounds the recursion (the wikilink
 * target is NOT recursed). `$`, `__` and single `*`/`_` obey a minimal
 * left/right flanking rule so intraword runs (`a_b_c`, `2*3*4`) and amounts of
 * money (`$5 and $10`) stay literal.
 */
function inline(text: string, onWikiLink?: (target: string) => void, page?: string): React.ReactNode[] {
  const parts: React.ReactNode[] = []
  // One text for neighbours: thousands of escapes must not be as many nodes.
  const literal = (s: string) => {
    const end = parts.length - 1
    if (typeof parts[end] === 'string') parts[end] += s
    else parts.push(s)
  }
  // Bold is non-greedy (`.+?`) so it tolerates an inner opposite-emphasis
  // (`**a *b* c**`).
  const rest = /\\\((?:(?!\\\()[\s\S])+?\\\)|\\[!-/:-@[-`{-~]|\$\$(?:(?!\$\$).)+\$\$|(?<![\w$])\$(?![\s$])(?:\\.|[^$\\])*?(?<!\s)\$(?![\w$])|\*\*.+?\*\*|(?<!\w)__(?![\s_]).*?(?<![\s\\])__(?!\w)|~~[^~]+~~|`[^`]+`|\*(?:\\.|[^*\\])+\*|_(?:\\.|[^_\\])+_/.source
  const re = new RegExp(`\\[\\[(?:(?!\\[\\[)[^\\]])+\\]\\]|${PICTURE}|\\[${LINK_TEXT}\\]\\((?:(?!\\]\\()[^)])+\\)|${rest}`, 'g')
  let last = 0, m: RegExpExecArray | null, k = 0
  while ((m = re.exec(text))) {
    if (m.index > last) literal(text.slice(last, m.index))
    const tok = m[0]
    if (tok.startsWith('[[')) {
      // Obsidian/wiki alias form: [[target|alias]]. Split on the FIRST `|` —
      // the part before is the nav TARGET, the part after (if any) is the
      // DISPLAY label. Multiple `|` keep the rest in the label; an empty/absent
      // alias falls back to the target so we never render a blank link.
      const inner = tok.slice(2, -2)
      const pipe = inner.indexOf('|')
      const target = (pipe === -1 ? inner : inner.slice(0, pipe)).trim()
      const display = (pipe === -1 ? '' : inner.slice(pipe + 1)).trim() || target
      parts.push(wikiButton(target, display, k++, onWikiLink))
    } else if (tok.startsWith('\\(') && tok.length > 2) {
      parts.push(mathSpan(tok.slice(2, -2), false, k++))
    } else if (tok.startsWith('\\')) {
      literal(tok.slice(1))
    } else if (tok.startsWith('$$')) {
      parts.push(mathSpan(tok.slice(2, -2), true, k++))
    } else if (tok.startsWith('$')) {
      parts.push(mathSpan(tok.slice(1, -1), false, k++))
    } else if (tok.startsWith('**') || tok.startsWith('__')) {
      // Recurse so nested markup (e.g. `**[docs](url)**`) resolves. slice is strictly shorter.
      parts.push(<strong key={k++} className="font-semibold text-foreground">{inline(tok.slice(2, -2), onWikiLink, page)}</strong>)
    } else if (tok.startsWith('~~')) {
      parts.push(<del key={k++} className="line-through">{inline(tok.slice(2, -2), onWikiLink, page)}</del>)
    } else if (tok.startsWith('`')) {
      parts.push(<code key={k++} className="font-mono2 text-[12px] bg-muted rounded px-1 py-px">{tok.slice(1, -1)}</code>)
    } else if (tok.startsWith('![')) {
      const { alt, src } = pictureParts(tok)
      const path = wikiPicturePath(src, page)
      const name = alt || (/^data:/i.test(src) ? '' : src.split('/').pop())
      parts.push(
        // A foreign picture is a link: loading it would tell that server who reads.
        /^(https?:)?\/\//i.test(src) ? (
          <a
            key={k++}
            href={src}
            target="_blank"
            rel="noopener noreferrer"
            className="text-accent-brand hover:underline"
          >
            {name || src}
          </a>
        ) : (
          <Picture key={`${k++} ${path}`} path={path} alt={name ?? ''} />
        ),
      )
    } else if (tok.startsWith('[')) {
      // Inline link [text](url). `[[…]]` was already consumed above, so any
      // `[` reaching here is a genuine link. A link to a page of the wiki opens
      // that page. Otherwise only emit an anchor for an http(s) address;
      // anything else is literal text.
      const lm = new RegExp(`^\\[(${LINK_TEXT})\\]\\(([^)]+)\\)$`).exec(tok)
      // A foreign picture would be a link inside this link: keep its alt text.
      const label = (lm ? lm[1] : tok).replace(new RegExp(PICTURE, 'g'), (p) => {
        const { alt, src } = pictureParts(p)
        return wikiPicturePath(src, page) ? p : alt || 'image'
      })
      // Trim the captured URL BEFORE the guard so ` javascript:x` can't slip
      // past the scheme test (browsers trim & would run it). Same trimmed
      // value is used for href. The label is recursed so `[**x**](url)` works.
      const url = lm ? lm[2].trim().replace(ESCAPED, '$1') : ''
      const target = wikiLinkTarget(url, page)
      if (target) {
        parts.push(wikiButton(target, inline(label, onWikiLink, page), k++, onWikiLink))
      } else if (lm && isSafeUrl(url) && /^(https?:)?\/\//i.test(url)) {
        parts.push(
          <a
            key={k++}
            href={url}
            target="_blank"
            rel="noopener noreferrer"
            className="text-accent-brand hover:underline"
          >
            {inline(label, onWikiLink, page)}
          </a>,
        )
      } else {
        parts.push(<span key={k++}>{new RegExp(PICTURE).test(tok) ? inline(label, undefined, page) : tok}</span>)
      }
    } else {
      // *italic* / _italic_ (bold `**…**` was consumed above). Enforce a
      // minimal CommonMark-ish flanking rule so intraword runs stay literal:
      // the delimiter may only OPEN when the preceding char isn't a word char
      // (and the run doesn't start with whitespace), and only CLOSE when the
      // following char isn't a word char (and the run doesn't end with
      // whitespace). This keeps `a_b_c` / `2*3*4` as plain text.
      const before = m.index > 0 ? text[m.index - 1] : ''
      const after = text[m.index + tok.length] ?? ''
      const innerEm = tok.slice(1, -1)
      const openable = !/\w/.test(before) && !/^\s/.test(innerEm)
      const closable = !/\w/.test(after) && !/\s$/.test(innerEm)
      if (!openable || !closable) {
        // Not a real emphasis run: emit the opening delimiter literally and
        // resume scanning right after it (inner text may still hold tokens).
        literal(tok[0])
        last = m.index + 1
        re.lastIndex = m.index + 1
        continue
      }
      parts.push(<em key={k++} className="italic">{inline(innerEm, onWikiLink, page)}</em>)
    }
    last = m.index + tok.length
  }
  if (last < text.length) literal(text.slice(last))
  return parts
}

/** A fenced code block (non-mermaid): tokenized, horizontally scrollable. */
function CodeBox({ code, lang }: { code: string; lang?: string }) {
  return (
    <div className="my-3 overflow-hidden rounded-apple-md border border-[hsl(var(--glass-border))] bg-muted/50">
      {lang && (
        <div className="px-3.5 pt-2 text-[10.5px] uppercase tracking-wide text-muted-foreground">{lang}</div>
      )}
      <pre className="overflow-x-auto px-3.5 py-3 text-[12.5px] leading-relaxed">
        <code className="font-mono2 whitespace-pre text-foreground">{code}</code>
      </pre>
    </div>
  )
}

interface ListItem {
  indent: number
  ordered: boolean
  /** Source number of an ordered item. */
  num: number
  text: string
}

const LIST_ITEM = /^([ \t]*)(?:[-*+]|(\d{1,9})[.)])[ \t]+(.*)$/

/** Draw list items as nested lists. An item indented by two or more columns
 *  than the one above belongs to it. A change between `ul` and `ol` on one level
 *  starts a new list. An `ol` keeps the number it starts at. */
function renderList(items: ListItem[], text: (s: string) => React.ReactNode): React.ReactNode[] {
  const lists: React.ReactNode[] = []
  let i = 0
  while (i < items.length) {
    const first = items[i]
    const rows: React.ReactNode[] = []
    while (i < items.length && items[i].ordered === first.ordered) {
      const item = items[i]
      let end = i + 1
      while (end < items.length && items[end].indent >= item.indent + 2) end++
      const children = renderList(items.slice(i + 1, end), text)
      rows.push(
        first.ordered ? (
          <li key={i} className="pl-1 text-[14px] leading-relaxed text-muted-foreground marker:text-muted-foreground">
            <span>{text(item.text)}</span>
            {children}
          </li>
        ) : (
          <li key={i} className="flex gap-2 text-[14px] leading-relaxed text-muted-foreground">
            <span className="mt-[9px] w-1 h-1 rounded-full bg-muted-foreground shrink-0" />
            <div className="min-w-0">
              <span>{text(item.text)}</span>
              {children}
            </div>
          </li>
        ),
      )
      i = end
    }
    lists.push(
      first.ordered ? (
        <ol key={lists.length} start={first.num} className="my-2.5 space-y-1.5 pl-6 list-decimal">
          {rows}
        </ol>
      ) : (
        <ul key={lists.length} className="my-2.5 space-y-1.5 pl-1">
          {rows}
        </ul>
      ),
    )
  }
  return lists
}

/** Display (block) math via KaTeX. On a KaTeX error, falls back to the raw TeX
 *  in a code box so a malformed formula never crashes the message. */
function MathBlock({ tex }: { tex: string }) {
  let html = ''
  try {
    html = katex.renderToString(tex, { displayMode: true, throwOnError: false })
  } catch {
    return <CodeBox code={tex} />
  }
  return (
    <div
      className="my-3 overflow-x-auto text-center text-foreground"
      dangerouslySetInnerHTML={{ __html: html }}
    />
  )
}

/**
 * Render a ```mermaid block as an SVG diagram. Mermaid is lazily imported (its
 * own bundle chunk, loaded only when a diagram appears). Theme-aware; on any
 * import/parse/render error, falls back to the raw source in a code box so a
 * malformed diagram never crashes the message.
 */
function MermaidBlock({ code }: { code: string }) {
  const { resolved } = useTheme()
  const ref = useRef<HTMLDivElement>(null)
  const [error, setError] = useState(false)
  const id = 'mmd-' + useId().replace(/[^a-zA-Z0-9]/g, '')

  // A new diagram or theme is tried again: draw the box for it, not the error.
  const drawing = `${resolved}\n${code}`
  const [tried, setTried] = useState(drawing)
  if (tried !== drawing) {
    setTried(drawing)
    setError(false)
  }

  useEffect(() => {
    let cancelled = false
    import('mermaid')
      .then(async ({ default: mermaid }) => {
        mermaid.initialize({
          startOnLoad: false,
          securityLevel: 'strict',
          theme: resolved === 'dark' ? 'dark' : 'default',
        })
        const { svg } = await mermaid.render(id, code)
        if (!cancelled && ref.current) ref.current.innerHTML = svg
      })
      .catch(() => {
        if (!cancelled) setError(true)
      })
    return () => {
      cancelled = true
    }
  }, [code, resolved, id])

  if (error) return <CodeBox code={code} lang="mermaid" />
  return (
    <div
      ref={ref}
      className="my-3 flex justify-center overflow-x-auto [&_svg]:h-auto [&_svg]:max-w-full"
    />
  )
}

export default function MarkdownView({
  source,
  onWikiLink,
  path,
  kb,
}: {
  source: string
  /** Knowledge base of the text, for its pictures. */
  kb?: string
  /** Wiki path of the page shown, for links relative to its folder. */
  path?: string
  /** Navigate to a `[[target]]` wikilink's page. Omit to render plain,
   *  non-interactive tokens (no `cursor-pointer` implying a dead click). */
  onWikiLink?: (target: string) => void
}) {
  const lines = source.split('\n')
  const out: React.ReactNode[] = []
  let list: ListItem[] = []
  let key = 0
  const text = (s: string) => inline(s, onWikiLink, path)

  // Block boundary: any line that is not a list item closes the pending list.
  const flushBlocks = () => {
    if (!list.length) return
    out.push(<React.Fragment key={key++}>{renderList(list, text)}</React.Fragment>)
    list = []
  }

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i].trimEnd()

    // Fenced code block: three or more ``` or ~~~, then any info string. It ends
    // at a fence of the same character that is at least as long.
    const fence = /^(\s*)(`{3,}(?=[^`]*$)|~{3,})(.*)$/.exec(line)
    if (fence) {
      flushBlocks()
      const [, indent, mark, info] = fence
      const lang = info.trim().split(/\s+/)[0]
      const closing = new RegExp(`^${mark[0]}{${mark.length},}$`)
      const body: string[] = []
      i++
      while (i < lines.length && !closing.test(lines[i].trim())) {
        // A fence inside a list is indented; its body is indented as much.
        let skip = 0
        while (skip < indent.length && /[ \t]/.test(lines[i][skip] ?? '')) skip++
        body.push(lines[i].slice(skip))
        i++
      }
      // i now sits on the closing fence (or past the end if unterminated).
      const code = body.join('\n')
      if (lang === 'mermaid') out.push(<MermaidBlock key={key++} code={code} />)
      else out.push(<CodeBox key={key++} code={code} lang={lang || undefined} />)
      continue
    }

    // Block math: LaTeX \[ … \] display delimiters. Handle a single-line form
    // and the model's usual three-line form (\[ alone, body lines, \] alone).
    const oneLineMath = /^\\\[([\s\S]*?)\\\]$/.exec(line.trim())
    if (oneLineMath) {
      flushBlocks()
      out.push(<MathBlock key={key++} tex={oneLineMath[1].trim()} />)
      continue
    }
    if (line.trim() === '\\[') {
      flushBlocks()
      const body: string[] = []
      i++
      while (i < lines.length && lines[i].trim() !== '\\]') { body.push(lines[i]); i++ }
      out.push(<MathBlock key={key++} tex={body.join('\n').trim()} />)
      continue
    }

    // Display math $$ … $$, on one line or on lines of their own. Without a
    // closing `$$` before the next blank line it is ordinary text.
    const oneLineDollars = /^\$\$((?:(?!\$\$).)+)\$\$$/.exec(line.trim())
    if (oneLineDollars) {
      flushBlocks()
      out.push(<MathBlock key={key++} tex={oneLineDollars[1].trim()} />)
      continue
    }
    const dollars = /^\$\$((?:(?!\$\$).)*)$/.exec(line.trim())
    if (dollars) {
      let end = i + 1
      while (end < lines.length && lines[end].trim() && !lines[end].includes('$$')) end++
      const last = lines[end]?.trim() ?? ''
      if (last.endsWith('$$')) {
        flushBlocks()
        const tex = [dollars[1], ...lines.slice(i + 1, end), last.slice(0, -2)]
        out.push(<MathBlock key={key++} tex={tex.join('\n').trim()} />)
        i = end
        continue
      }
    }

    // Horizontal rule / thematic break: ---, ***, ___, also with spaces
    if (/^([-*_])(\s*\1){2,}$/.test(line.trim())) {
      flushBlocks()
      out.push(<hr key={key++} className="my-4 border-0 border-t border-[hsl(var(--glass-border))]" />)
      continue
    }

    // GFM table: a header row (has a `|`) IMMEDIATELY followed by a delimiter
    // row of optional-colon dashes. ONLY this header+delimiter pair triggers a
    // table — a stray `|` in prose (no delimiter line after it) stays literal.
    const tblNext = i + 1 < lines.length ? lines[i + 1].trim() : ''
    if (
      /^\s*\|?.+\|.+/.test(line) &&
      /^\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)+\|?\s*$/.test(tblNext)
    ) {
      flushBlocks()
      // Split a row into trimmed cells on unescaped, non-code `|`. A naive
      // `split('|')` tears apart an escaped `\|` or a `|` inside an inline code
      // span; we walk the string so `` `a|b` `` and `a \| b` survive as one
      // cell. Drops the empty cell an optional leading/trailing edge pipe makes.
      const cells = (row: string) => {
        const t = row.trim()
        const c: string[] = []
        let cur = ''
        let inCode = false
        for (let j = 0; j < t.length; j++) {
          const ch = t[j]
          if (ch === '\\' && t[j + 1] === '|') { cur += '|'; j++; continue }
          if (ch === '`') { inCode = !inCode; cur += ch; continue }
          if (ch === '|' && !inCode) { c.push(cur.trim()); cur = ''; continue }
          cur += ch
        }
        c.push(cur.trim())
        if (c.length && c[0] === '') c.shift()
        if (c.length && c[c.length - 1] === '') c.pop()
        return c
      }
      const headers = cells(line)
      // Column alignment from the delimiter row: `:---`=left, `:---:`=center,
      // `---:`=right, plain `---`=unset. Applied to both header and body cells.
      const aligns = cells(tblNext).map((d) => {
        const l = d.startsWith(':'), r = d.endsWith(':')
        return l && r ? 'text-center' : r ? 'text-right' : l ? 'text-left' : ''
      })
      const alignOf = (col: number) => aligns[col] ?? ''
      // A continuation line is a body row only when it is table-SHAPED, not
      // merely a line that happens to contain a `|`. We key off the header's
      // edge-pipe style: if the header had a leading/trailing `|`, body rows
      // must match — so a trailing prose/list line with a stray `|` (and no
      // blank separator) is NOT swallowed as a phantom row.
      const hTrim = line.trim()
      const edgeLead = hTrim.startsWith('|')
      const edgeTrail = hTrim.endsWith('|')
      const isRow = (l: string) => {
        const t = l.trim()
        if (!t.includes('|')) return false
        if (edgeLead && !t.startsWith('|')) return false
        if (edgeTrail && !t.endsWith('|')) return false
        return true
      }
      // Consume header + delimiter, then all contiguous non-blank table rows.
      const body: string[][] = []
      i += 2
      while (i < lines.length && lines[i].trim() && isRow(lines[i])) {
        body.push(cells(lines[i]))
        i++
      }
      i-- // step back so the loop's i++ lands on the first post-table line (or EOF)
      out.push(
        <div key={key++} className="my-3 overflow-x-auto">
          <table className="w-full border-collapse text-[13px]">
            <thead>
              <tr>
                {headers.map((h, c) => (
                  <th
                    key={c}
                    className={`border border-[hsl(var(--glass-border))] bg-muted/50 px-3 py-1.5 font-semibold text-foreground ${alignOf(c)}`}
                  >
                    {text(h)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {body.map((r, ri) => (
                <tr key={ri}>
                  {headers.map((_, c) => (
                    <td
                      key={c}
                      className={`border border-[hsl(var(--glass-border))] px-3 py-1.5 text-muted-foreground ${alignOf(c)}`}
                    >
                      {text(r[c] ?? '')}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>,
      )
      continue
    }

    const item = LIST_ITEM.exec(line)
    if (item) {
      const [, indent, num, content] = item
      list.push({
        indent: indent.replace(/\t/g, '    ').length,
        ordered: num !== undefined,
        num: Number(num ?? 1),
        text: content,
      })
      continue
    }
    // A blank line before an indented item does not end the list it belongs to.
    if (!line && list.length && LIST_ITEM.exec(lines[i + 1] ?? '')?.[1]) continue
    flushBlocks()
    if (!line.trim()) { out.push(<div key={key++} className="h-2" />); continue }
    const heading = /^(#{1,6}) (.*)$/.exec(line)
    if (heading) {
      const level = heading[1].length
      const Tag = `h${level}` as 'h1' | 'h2' | 'h3' | 'h4' | 'h5' | 'h6'
      const style = [
        'mb-3 text-[22px] font-extrabold tracking-tight',
        'mt-5 mb-2 text-[16px] font-bold',
        'mt-4 mb-1.5 text-[14px] font-semibold',
      ][level - 1] ?? 'mt-3 mb-1 text-[13px] font-semibold'
      out.push(<Tag key={key++} className={`${style} text-foreground`}>{text(heading[2])}</Tag>)
    }
    else if (line.startsWith('> ')) out.push(<div key={key++} className="my-2.5 border-l-2 border-amber-400/70 bg-amber-400/10 rounded-r-lg px-3 py-2 text-[13px] text-muted-foreground">{text(line.slice(2))}</div>)
    else out.push(<p key={key++} className="my-1.5 text-[14px] leading-relaxed text-muted-foreground">{text(line)}</p>)
  }
  flushBlocks()
  return <PictureKb.Provider key={kb} value={kb}><div className="break-words">{out}</div></PictureKb.Provider>
}
