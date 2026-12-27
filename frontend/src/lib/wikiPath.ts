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

/**
 * The path below `wiki/` of a picture that OpenKB CE took out of a document, or
 * null when `src` is not in the picture folder. Source pages name it
 * `images/<doc>/<file>`, long documents `sources/images/<doc>/<file>`. Any other
 * path is read from the folder of `page`, the page that holds the picture.
 */
export function wikiPicturePath(src: string, page = ''): string | null {
  let path = src
  try {
    path = decodeURIComponent(src)
  } catch {
    // A plain `%` in a file name: the path is written as it is.
  }
  if (path.startsWith('images/')) path = `sources/${path}`
  const parts = /^\/|^sources\//.test(path) ? [] : page.split('/').slice(0, -1)
  for (const part of path.split('/')) {
    if (part === '' || part === '.') continue
    if (part !== '..') parts.push(part)
    else if (parts.pop() === undefined) return null
  }
  return parts.length > 2 && parts[0] === 'sources' && parts[1] === 'images' ? parts.join('/') : null
}
