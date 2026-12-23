/** Each item with a key for React made from what it is, not from where it is in the
 * list, so that a row that moves up when the one above goes keeps its own open tooltip,
 * not that one's. Two items that are the same in all that `what` says (two alarms with no
 * name, set for one time on one bindle) are told apart by which of them they are, which
 * makes no difference, as they are shown alike: they had one key, and React showed one
 * row twice, or dropped one. */
export function keyed<T>(items: T[], what: (item: T) => unknown[]) {
  const seen = new Map<string, number>()
  return items.map((item) => {
    const said = JSON.stringify(what(item))
    const times = seen.get(said) ?? 0
    seen.set(said, times + 1)
    return { key: `${said} ${times}`, item }
  })
}
