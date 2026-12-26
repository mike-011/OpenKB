const PAGE_SIZE = 50

/** One page of a long list, the last one when `page` is past the end. */
export function pageOf<T>(items: T[], page: number) {
  const count = Math.max(1, Math.ceil(items.length / PAGE_SIZE))
  const current = Math.min(page, count - 1)
  return { slice: items.slice(current * PAGE_SIZE, (current + 1) * PAGE_SIZE), page: current, count }
}
