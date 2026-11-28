import { describe, expect, it } from "vitest"
import { exifPlace } from "./exif"

type Rat = [number, number]

/** A minimal JPEG: SOI, APP1 with IFD0 -> GPS IFD, then SOS. */
function jpeg(
  gps: {
    latRef: string
    lat: [Rat, Rat, Rat]
    lngRef: string
    lng: [Rat, Rat, Rat]
    dir?: Rat
    acc?: Rat
  },
  le = false
) {
  const tiff: number[] = []
  const u16 = (n: number) => (le ? [n & 255, n >> 8] : [n >> 8, n & 255])
  const u32 = (n: number) =>
    le
      ? [n & 255, (n >> 8) & 255, (n >> 16) & 255, n >>> 24]
      : [n >>> 24, (n >> 16) & 255, (n >> 8) & 255, n & 255]
  // Header + IFD0 with one entry (GPS pointer) at 8.
  tiff.push(...(le ? [0x49, 0x49] : [0x4d, 0x4d]), ...u16(42), ...u32(8))
  const gpsAt = 8 + 2 + 12 + 4
  tiff.push(
    ...u16(1),
    ...u16(0x8825),
    ...u16(4),
    ...u32(1),
    ...u32(gpsAt),
    ...u32(0)
  )
  const ents: [number, number, number, number[]][] = [
    [1, 2, 2, [gps.latRef.charCodeAt(0), 0]],
    [2, 5, 3, gps.lat.flatMap(([a, b]) => [...u32(a), ...u32(b)])],
    [3, 2, 2, [gps.lngRef.charCodeAt(0), 0]],
    [4, 5, 3, gps.lng.flatMap(([a, b]) => [...u32(a), ...u32(b)])],
  ]
  if (gps.dir) ents.push([0x11, 5, 1, [...u32(gps.dir[0]), ...u32(gps.dir[1])]])
  if (gps.acc) ents.push([0x1f, 5, 1, [...u32(gps.acc[0]), ...u32(gps.acc[1])]])
  let data = gpsAt + 2 + ents.length * 12 + 4
  const tail: number[] = []
  tiff.push(...u16(ents.length))
  for (const [tag, type, count, bytes] of ents) {
    tiff.push(...u16(tag), ...u16(type), ...u32(count))
    if (bytes.length <= 4) {
      tiff.push(...bytes, ...Array(4 - bytes.length).fill(0))
    } else {
      tiff.push(...u32(data))
      tail.push(...bytes)
      data += bytes.length
    }
  }
  tiff.push(...u32(0), ...tail)
  const app1 = [0x45, 0x78, 0x69, 0x66, 0, 0, ...tiff]
  const len = app1.length + 2
  const bytes = [
    0xff,
    0xd8,
    0xff,
    0xe1,
    len >> 8,
    len & 255,
    ...app1,
    0xff,
    0xda,
    0,
    2,
  ]
  return new DataView(new Uint8Array(bytes).buffer)
}

describe("exifPlace", () => {
  it("reads a big-endian GPS block with heading and accuracy", () => {
    const p = exifPlace(
      jpeg({
        latRef: "N",
        lat: [
          [52, 1],
          [22, 1],
          [1234, 100],
        ],
        lngRef: "E",
        lng: [
          [4, 1],
          [53, 1],
          [3000, 100],
        ],
        dir: [27050, 100],
        acc: [5, 1],
      })
    )
    expect(p?.lat).toBeCloseTo(52 + 22 / 60 + 12.34 / 3600, 6)
    expect(p?.lng).toBeCloseTo(4 + 53 / 60 + 30 / 3600, 6)
    expect(p?.heading).toBeCloseTo(270.5)
    expect(p?.accuracy).toBe(5)
  })

  it("reads little-endian and applies S/W", () => {
    const p = exifPlace(
      jpeg(
        {
          latRef: "S",
          lat: [
            [33, 1],
            [52, 1],
            [0, 1],
          ],
          lngRef: "W",
          lng: [
            [70, 1],
            [30, 1],
            [0, 1],
          ],
        },
        true
      )
    )
    expect(p?.lat).toBeCloseTo(-(33 + 52 / 60), 6)
    expect(p?.lng).toBeCloseTo(-70.5, 6)
    expect(p?.heading).toBeUndefined()
  })

  it("ignores a zero fix and non-JPEG data", () => {
    const zero: [Rat, Rat, Rat] = [
      [0, 1],
      [0, 1],
      [0, 1],
    ]
    expect(
      exifPlace(jpeg({ latRef: "N", lat: zero, lngRef: "E", lng: zero }))
    ).toBeNull()
    expect(
      exifPlace(new DataView(new Uint8Array([0x89, 0x50, 0x4e, 0x47]).buffer))
    ).toBeNull()
  })
})
