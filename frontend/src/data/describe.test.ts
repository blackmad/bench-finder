import { describe, expect, it } from "vitest"
import { lede, seatText } from "./describe"
import type { BenchDetail } from "./types"

const bench = (extra: Partial<BenchDetail>): BenchDetail =>
  ({
    id: 1,
    tags: { material: "wood", backrest: "yes", seats: "3" },
    backrest: true,
    gallery: [],
    hero_urls: null,
    ...extra,
  }) as unknown as BenchDetail

describe("lede", () => {
  it("says where the facts come from when there is no photo", () => {
    expect(lede(bench({}))).toBe(
      "A wooden bench with a backrest, seats three. As mapped on OpenStreetMap."
    )
  })

  it("credits the city for its own records", () => {
    expect(lede(bench({ tags: { source: "BGT Amsterdam" } }))).toMatch(
      /As recorded by the City of Amsterdam\.$/
    )
  })

  it("keeps OSM's own source tags with OpenStreetMap", () => {
    expect(lede(bench({ tags: { source: "survey" } }))).toMatch(
      /As mapped on OpenStreetMap\.$/
    )
  })

  it("says whose a doorstep bench is", () => {
    expect(lede(bench({ tags: { gevelbank: "resident" } }))).toContain(
      "A resident's bench by their front door: on the street, but theirs."
    )
    expect(lede(bench({ tags: { gevelbank: "business" } }))).toContain(
      "by its door: on the street, but theirs."
    )
    expect(lede(bench({}))).not.toContain("theirs")
  })

  it("calls a picnic table a picnic table", () => {
    const text = lede(
      bench({ bench_type: "picnic", backrest: false, material: "wood" })
    )
    expect(text).toMatch(/^A wooden picnic table, seats three\./)
    expect(text).not.toContain("backrest")
  })

  it("credits the panorama sweep", () => {
    expect(lede(bench({ tags: { source: "panorama sweep" } }))).toMatch(
      /Spotted in the City of Amsterdam's street panoramas\.$/
    )
  })
})

describe("seatText", () => {
  it("names the seat", () => {
    expect(seatText({ bench_type: "picnic", backrest: false })).toBe(
      "Picnic table"
    )
    expect(seatText({ bench_type: "backless", backrest: false })).toBe(
      "No backrest"
    )
    expect(seatText({ bench_type: null, backrest: null })).toBeNull()
  })
})
