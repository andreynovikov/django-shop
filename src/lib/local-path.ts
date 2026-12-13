// A path on this site to send the browser to, taken from a callback URL, a search service's link or the like: the
// path, query and fragment of value when it resolves to origin, otherwise null. Resolving it first reads it as the
// browser would, which drops tabs and newlines and takes \ for /: '/\t/example.com' and '/\example.com' are both
// //example.com. A path that starts with // is refused too, as router.push and a Location header take it for another
// host. The result is percent-encoded, so it also fits a header.
export function localPath(value: unknown, origin: string): string | null {
  if (typeof value !== 'string')
    return null
  let url: URL
  try {
    url = new URL(value, origin)
  } catch {
    return null
  }
  if (url.origin !== origin || url.pathname.startsWith('//'))
    return null
  return url.pathname + url.search + url.hash
}
