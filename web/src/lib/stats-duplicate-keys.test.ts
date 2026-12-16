import { describe, expect, it } from "vitest"
import { parseStats } from "./stats"

describe("a stats snapshot that names a key twice is unreadable", () => {
  it("reads an ordinary snapshot and refuses a repeated metric, source or date", () => {
    expect(parseStats('{"date":"2026-11-12","x":{"followers":120}}')?.stats).toEqual([
      { source: "x", metric: "followers", value: 120 },
    ])
    for (const bad of [
      '{"date":"2026-11-12","x":{"followers":1,"followers":999999}}',
      '{"date":"2026-11-12","x":{"followers":1},"x":{"followers":999999}}',
      '{"date":"2026-11-12","\\u0064ate":"2026-11-12","x":{"followers":120}}',
    ]) {
      expect(parseStats(bad), bad).toBeUndefined()
    }
  })
})
