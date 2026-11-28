/**
 * Where a photo was taken, read from its EXIF GPS block (JPEG only: browsers
 * that can show HEIC hand it over as JPEG from the photo picker). Canvas
 * resizing drops EXIF, so this reads the original file.
 */
export interface PhotoPlace {
  lat: number
  lng: number
  /** Horizontal positioning error in metres, when the camera wrote one. */
  accuracy?: number
  /** Compass bearing the camera faced, when the camera wrote one. */
  heading?: number
}

export async function photoPlace(file: Blob): Promise<PhotoPlace | null> {
  // EXIF sits in the first APP1 segment, which is at most 64 KB.
  const buf = await file.slice(0, 256 * 1024).arrayBuffer()
  return exifPlace(new DataView(buf))
}

export function exifPlace(v: DataView): PhotoPlace | null {
  if (v.byteLength < 4 || v.getUint16(0) !== 0xffd8) return null
  let p = 2
  while (p + 4 <= v.byteLength) {
    if (v.getUint8(p) !== 0xff) return null
    const marker = v.getUint8(p + 1)
    const len = v.getUint16(p + 2)
    if (marker === 0xda || marker === 0xd9) return null // image data: no EXIF
    if (
      marker === 0xe1 &&
      p + 10 <= v.byteLength &&
      v.getUint32(p + 4) === 0x45786966 && // "Exif"
      v.getUint16(p + 8) === 0
    ) {
      return tiffPlace(v, p + 10)
    }
    p += 2 + len
  }
  return null
}

function tiffPlace(v: DataView, t: number): PhotoPlace | null {
  try {
    const order = v.getUint16(t)
    if (order !== 0x4949 && order !== 0x4d4d) return null
    const le = order === 0x4949
    const u16 = (o: number) => v.getUint16(t + o, le)
    const u32 = (o: number) => v.getUint32(t + o, le)
    if (u16(2) !== 42) return null

    const entries = (ifd: number) => {
      const out = new Map<number, { type: number; count: number; at: number }>()
      const n = u16(ifd)
      for (let i = 0; i < n; i++) {
        const e = ifd + 2 + i * 12
        const type = u16(e + 2)
        const count = u32(e + 4)
        const size = ({ 1: 1, 2: 1, 3: 2, 4: 4, 5: 8 } as const)[
          type as 1 | 2 | 3 | 4 | 5
        ]
        if (!size) continue
        // Values of four bytes or fewer sit in the entry itself.
        const at = size * count <= 4 ? e + 8 : u32(e + 8)
        out.set(u16(e), { type, count, at })
      }
      return out
    }

    const ifd0 = entries(u32(4))
    const gpsPtr = ifd0.get(0x8825)
    if (!gpsPtr) return null
    const gps = entries(u32(gpsPtr.at))

    const rational = (at: number) => {
      const d = u32(at + 4)
      return d ? u32(at) / d : Number.NaN
    }
    const ascii = (tag: number) => {
      const e = gps.get(tag)
      return e ? String.fromCharCode(v.getUint8(t + e.at)) : ""
    }
    const dms = (tag: number) => {
      const e = gps.get(tag)
      if (!e || e.type !== 5 || e.count < 3) return Number.NaN
      return (
        rational(e.at) + rational(e.at + 8) / 60 + rational(e.at + 16) / 3600
      )
    }
    const one = (tag: number) => {
      const e = gps.get(tag)
      return e && e.type === 5 ? rational(e.at) : undefined
    }

    let lat = dms(2)
    let lng = dms(4)
    if (!Number.isFinite(lat) || !Number.isFinite(lng)) return null
    if (ascii(1) === "S") lat = -lat
    if (ascii(3) === "W") lng = -lng
    // Cameras without a fix sometimes write zeros.
    if (lat === 0 && lng === 0) return null
    if (Math.abs(lat) > 90 || Math.abs(lng) > 180) return null

    const place: PhotoPlace = { lat, lng }
    const acc = one(0x1f)
    if (acc !== undefined && Number.isFinite(acc)) place.accuracy = acc
    const dir = one(0x11)
    if (dir !== undefined && Number.isFinite(dir)) place.heading = dir % 360
    return place
  } catch {
    // A truncated or malformed block reads past the buffer: no place.
    return null
  }
}
