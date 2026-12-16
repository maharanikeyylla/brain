function normalizeBase(raw: string, stripMind: boolean): string | undefined {
  let parsed: URL
  try {
    parsed = new URL(raw)
  } catch {
    return undefined
  }
  if (
    (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') ||
    parsed.username ||
    parsed.password ||
    parsed.search ||
    parsed.hash ||
    raw.includes('?') ||
    raw.includes('#')
  ) {
    return undefined
  }
  let pathname = parsed.pathname.replace(/\/+$/, '')
  if (stripMind) pathname = pathname.replace(/\/+mind$/, '')
  return `${parsed.origin}${pathname}`
}

/**
 * Where the page reads the journal and the inference ledger from.
 * `MIND_API_URL` is the base of an API that serves them at /mind and /ledger
 * (Teeny's previous runtime did; the current spine serves neither, so it is
 * normally unset and the counter and journal are left out). The older
 * `MIND_FEED_URL` pointed straight at /mind and is still honoured, with the
 * path taken off.
 */
export function apiUrl(path: string): string | undefined {
  const apiRaw = process.env.MIND_API_URL?.trim()
  if (apiRaw) {
    const base = normalizeBase(apiRaw, false)
    return base ? `${base}${path}` : undefined
  }
  const feedRaw = process.env.MIND_FEED_URL?.trim()
  if (feedRaw) {
    const base = normalizeBase(feedRaw, true)
    return base ? `${base}${path}` : undefined
  }
  return undefined
}

/**
 * One fetch against the bot: a short timeout and no throwing, because
 * anything short of a good answer reads as unavailable, which the page
 * says plainly, so a bot that is down never takes the page with it.
 */

/** True when any object in TEXT names a key twice (an escaped spelling counts). JSON.parse alone keeps the last value, so a document that names a field twice is ambiguous about which value was meant. */
function hasDuplicateKeys(text: string): boolean {
  const stack: Array<Set<string> | null> = []
  let i = 0
  while (i < text.length) {
    const ch = text[i] as string
    if (ch === '"') {
      let j = i + 1
      while (j < text.length && text[j] !== '"') j += text[j] === "\\" ? 2 : 1
      const token = text.slice(i, j + 1)
      let k = j + 1
      while (k < text.length && /\s/.test(text[k] as string)) k += 1
      const top = stack[stack.length - 1]
      if (top && text[k] === ":") {
        let key: string
        try { key = JSON.parse(token) as string } catch { return true }
        if (top.has(key)) return true
        top.add(key)
      }
      i = j + 1
    } else if (ch === "{") {
      stack.push(new Set())
      i += 1
    }
    else if (ch === "[") {
      stack.push(null)
      i += 1
    }
    else if (ch === "}" || ch === "]") {
      stack.pop()
      i += 1
    }
    else i += 1
  }
  return false
}

export async function readApi<T>(
  path: string,
  options: { revalidate?: number; check?: (body: unknown) => boolean } = {},
): Promise<T | undefined> {
  const url = apiUrl(path)
  if (!url) return undefined
  try {
    const response = await fetch(url, {
      ...(options.revalidate === 0
        ? { cache: 'no-store' as const }
        : { next: { revalidate: options.revalidate ?? 60 } }),
      signal: AbortSignal.timeout(5_000),
    })
    if (!response.ok) return undefined
    const text = await response.text()
    if (hasDuplicateKeys(text)) return undefined
    const body = JSON.parse(text) as unknown
    if (options.check && !options.check(body)) return undefined
    return body as T
  } catch {
    return undefined
  }
}
