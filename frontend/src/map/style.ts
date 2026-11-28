import type { ExpressionSpecification, Map as MapLibreMap } from "maplibre-gl"
import type { Viewport } from "../lib/viewport"

// Kept apart from the map components so pages can import these without
// pulling MapLibre into their own chunk. Liberty has the richest layer set
// (road casings, rail, footpaths); `restyle` re-inks it to match the site.
export const STYLE_URL = "https://tiles.openfreemap.org/styles/liberty"
export const START_VIEW: Viewport = { lat: 52.3715, lng: 4.893, z: 12.6 }

export interface MapView {
  bounds: [number, number, number, number]
  center: [number, number]
  zoom: number
}

const PAPER = "#f5eedf"
const INK = "#5a5143"
const WATER = "#9fc9de"
const WATER_EDGE = "#7eaecb"
const WATER_INK = "#4a7c99"
const PARK = "#dbe3bd"
const WOOD = "#cfd9ad"
const BUILDING = "#ebe2d0"
const BUILDING_EDGE = "#d3c4a8"
const BUILDING_SHADOW = "#ddd1ba"
const CASING = "#ddd0b6"
const RAIL = "#bdb19b"
const PATH = "#e3d6bd"
const ROAD_MAJOR = "#fbe6bf"
const ROAD_MID = "#fff6e4"
const ROAD = "#fffcf5"
const CIVIC = "#efe5d1"

// Clutter that competes with the bench markers, or 3D/raster we do not want.
const HIDDEN =
  /^poi_|^park_outline$|one_way|road_area_pattern|highway-shield|road_shield|^natural_earth$|^building-3d$|^landuse_residential$/

const NOT_PROTECTED: ExpressionSpecification = [
  "!",
  [
    "in",
    ["get", "class"],
    ["literal", ["protected_area", "nature_reserve", "national_park"]],
  ],
]

/**
 * The basemap as a printed city atlas on warm card stock: paper ground,
 * buildings drawn with a hairline and a faint offset shadow, canals with an
 * inked edge, white streets, and only real parks in green.
 */
export function restyle(map: MapLibreMap) {
  // Set a paint property only where it belongs to the layer's type.
  type Paint = Parameters<MapLibreMap["setPaintProperty"]>
  const set = (id: string, k: string, v: Paint[2]) => {
    const t = map.getLayer(id)?.type
    const want = k.startsWith("text-") ? "symbol" : k.split("-")[0]
    if (t === want) {
      map.setPaintProperty(id, k as Paint[1], v)
    }
  }
  for (const l of map.getStyle().layers) {
    const id = l.id
    if (l.type === "background") set(id, "background-color", PAPER)
    else if (HIDDEN.test(id)) map.setLayoutProperty(id, "visibility", "none")
    else if (id === "park") {
      // The whole canal ring is a protected area: keep that paper, not park.
      map.setFilter(id, [
        "all",
        ["match", ["geometry-type"], ["MultiPolygon", "Polygon"], true, false],
        NOT_PROTECTED,
      ])
      set(id, "fill-color", PARK)
      set(id, "fill-opacity", 1)
      set(id, "fill-outline-color", PARK)
    } else if (id === "landcover_grass") {
      set(id, "fill-color", PARK)
      set(id, "fill-opacity", 1)
    } else if (id === "landcover_wood") {
      set(id, "fill-color", WOOD)
      set(id, "fill-opacity", 1)
    } else if (id === "landuse_cemetery") set(id, "fill-color", "#dde0c2")
    else if (/landuse_(school|hospital|pitch|track)|aeroway_fill/.test(id))
      set(id, "fill-color", CIVIC)
    else if (id === "water") set(id, "fill-color", WATER)
    else if (/^waterway/.test(id)) set(id, "line-color", WATER)
    else if (id === "building") {
      set(id, "fill-color", BUILDING)
      set(id, "fill-outline-color", [
        "interpolate",
        ["linear"],
        ["zoom"],
        13,
        BUILDING,
        15,
        BUILDING_EDGE,
      ])
      set(id, "fill-opacity", 1)
      // Liberty hands buildings to its 3D layer past z14; keep them flat.
      map.setLayerZoomRange(id, 13, 24)
    } else if (l.type === "line" && /casing/.test(id))
      set(id, "line-color", CASING)
    else if (l.type === "line" && /rail/.test(id)) set(id, "line-color", RAIL)
    else if (l.type === "line" && /path_pedestrian/.test(id))
      set(id, "line-color", PATH)
    else if (l.type === "line" && /^(road|bridge|tunnel)_/.test(id)) {
      set(
        id,
        "line-color",
        /trunk_primary|motorway/.test(id)
          ? ROAD_MAJOR
          : /secondary_tertiary/.test(id)
            ? ROAD_MID
            : ROAD
      )
    } else if (l.type === "symbol" && l.layout?.["text-field"]) {
      const water = /water/.test(id)
      set(
        id,
        "text-color",
        water ? WATER_INK : /highway-name/.test(id) ? "#857862" : INK
      )
      set(id, "text-halo-color", water ? WATER : PAPER)
      set(id, "text-halo-width", 1.4)
    }
  }
  if (map.getLayer("water-edge")) return
  map.addLayer(
    {
      id: "water-edge",
      type: "line",
      source: "openmaptiles",
      "source-layer": "water",
      minzoom: 13,
      paint: {
        "line-color": WATER_EDGE,
        "line-width": ["interpolate", ["linear"], ["zoom"], 13, 0.4, 17, 1.2],
      },
    },
    "aeroway_fill"
  )
  map.addLayer(
    {
      id: "building-shadow",
      type: "fill",
      source: "openmaptiles",
      "source-layer": "building",
      minzoom: 14,
      paint: {
        "fill-color": BUILDING_SHADOW,
        "fill-translate": [
          "interpolate",
          ["linear"],
          ["zoom"],
          14,
          ["literal", [0.6, 0.6]],
          18,
          ["literal", [2.5, 2.5]],
        ],
      },
    },
    "building"
  )
}
