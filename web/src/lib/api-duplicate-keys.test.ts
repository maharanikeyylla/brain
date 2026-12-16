import { afterEach, describe, expect, it, vi } from 'vitest'
import { readApi } from './api'

describe('an API answer that names a key twice is unavailable', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    delete process.env.MIND_API_URL
  })

  it('reads a clean answer and refuses a duplicated field', async () => {
    process.env.MIND_API_URL = 'https://example.test'
    const answering = (text: string) =>
      vi.stubGlobal('fetch', async () => new Response(text, { headers: { 'content-type': 'application/json' } }))
    answering('{"count":3}')
    await expect(readApi('/mind')).resolves.toEqual({ count: 3 })
    answering('{"count":3,"count":99}')
    await expect(readApi('/mind')).resolves.toBeUndefined()
  })
})
