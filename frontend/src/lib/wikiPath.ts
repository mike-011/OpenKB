const WIKI_FOLDERS = ['concepts', 'entities', 'summaries', 'reports', 'explorations', 'sources']

/**
 * The wiki page a relative Markdown link such as `concepts/x.md` or `../index.md`
 * points to, or null when it is not a link to a page of the wiki.
 *
 * A path that starts with a wiki folder is read from the wiki root, the way
 * wikilinks are. Any other path is read from the folder of `page`, the page
 * that holds the link. The result has the form a wikilink target has: without
 * `.md`, except for reports and the files in the root.
 */
export function wikiLinkTarget(url: string, page = ''): string | null {
  if (/^[a-z][a-z0-9+.-]*:|^\/\/|^#/i.test(url)) return null
  let path = url.split(/[?#]/)[0]
  try {
    path = decodeURIComponent(path)
  } catch {
    return null
  }
  if (!path.endsWith('.md')) return null
  const fromRoot = path.startsWith('/') || path === 'index.md' || WIKI_FOLDERS.includes(path.split('/')[0])
  const parts = fromRoot ? [] : page.split('/').slice(0, -1)
  for (const part of path.split('/')) {
    if (part === '' || part === '.') continue
    if (part !== '..') parts.push(part)
    else if (parts.pop() === undefined) return null
  }
  const target = parts.join('/')
  return parts.length > 1 && parts[0] !== 'reports' ? target.slice(0, -3) : target
}
