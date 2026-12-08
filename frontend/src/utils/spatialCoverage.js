// Spatial coverage computed by atlas-profiler, stored in each dataset's full
// profile at profiler_metadata.spatial_coverage. One entry per spatial column
// (or latitude/longitude pair):
//
//   {
//     type: "latlong" | "point" | ...,
//     column_names: ["LATITUDE", "LONGITUDE"],
//     ranges: [{ range: { type: "envelope", coordinates: [[minLon, maxLat], [maxLon, minLat]] } }],
//     geohashes4: [{ hash: "1211101330230", number: 14 }, ...],
//   }
//
// `ranges` are boxes around clusters of points. `geohashes4` are quadtree
// cells with the number of sampled rows in each. Leaflet bounds are
// [[south, west], [north, east]].

/**
 * Decode an atlas-profiler base-4 geohash into Leaflet bounds.
 * Each digit is 2 bits: the high bit splits longitude, the low bit latitude.
 */
export function decodeQuadHash(hash) {
  let lat = [-90, 90]
  let lon = [-180, 180]
  for (const char of String(hash)) {
    const digit = Number(char)
    if (!(digit >= 0 && digit <= 3)) return null
    const lonMid = (lon[0] + lon[1]) / 2
    lon = digit & 2 ? [lonMid, lon[1]] : [lon[0], lonMid]
    const latMid = (lat[0] + lat[1]) / 2
    lat = digit & 1 ? [latMid, lat[1]] : [lat[0], latMid]
  }
  return [[lat[0], lon[0]], [lat[1], lon[1]]]
}

function envelopeToBounds(envelope) {
  const coords = envelope?.coordinates
  if (!Array.isArray(coords) || coords.length !== 2) return null
  const [[lonA, latA], [lonB, latB]] = coords
  const values = [lonA, latA, lonB, latB].map(Number)
  if (values.some((v) => !Number.isFinite(v))) return null
  const [west, north, east, south] = values
  return [[Math.min(south, north), Math.min(west, east)], [Math.max(south, north), Math.max(west, east)]]
}

/**
 * The spatial coverage entries of a full profile, ready to draw. Entries with
 * the same cells (e.g. a LATITUDE/LONGITUDE pair and a LOCATION column holding
 * the same points) are merged into one.
 *
 * @returns {Array<{columns: string[], rows: number, ranges: Array, cells: Array<{bounds, count}>, maxCount: number}>}
 */
export function coverageFromProfile(profile) {
  const entries = profile?.profiler_metadata?.spatial_coverage
  if (!Array.isArray(entries)) return []

  const byCells = new Map()
  for (const entry of entries) {
    if (!entry || typeof entry !== 'object') continue
    const cells = (Array.isArray(entry.geohashes4) ? entry.geohashes4 : [])
      .map((cell) => ({ bounds: decodeQuadHash(cell?.hash), count: Number(cell?.number) || 0, hash: cell?.hash }))
      .filter((cell) => cell.bounds)
    const ranges = (Array.isArray(entry.ranges) ? entry.ranges : [])
      .map((r) => envelopeToBounds(r?.range))
      .filter(Boolean)
    if (cells.length === 0 && ranges.length === 0) continue

    const columns = Array.isArray(entry.column_names) ? entry.column_names : []
    const key = cells.map((c) => `${c.hash}:${c.count}`).sort().join(',') || JSON.stringify(ranges)
    const existing = byCells.get(key)
    if (existing) {
      existing.columns.push(...columns.filter((c) => !existing.columns.includes(c)))
      continue
    }
    byCells.set(key, {
      columns: [...columns],
      rows: Number(entry.number) || cells.reduce((sum, c) => sum + c.count, 0),
      ranges,
      cells,
      maxCount: Math.max(1, ...cells.map((c) => c.count)),
    })
  }
  return [...byCells.values()]
}

/** Bounds containing every range and cell of a coverage entry. */
export function coverageBounds(coverage) {
  const all = [...coverage.ranges, ...coverage.cells.map((c) => c.bounds)]
  if (all.length === 0) return null
  return [
    [Math.min(...all.map((b) => b[0][0])), Math.min(...all.map((b) => b[0][1]))],
    [Math.max(...all.map((b) => b[1][0])), Math.max(...all.map((b) => b[1][1]))],
  ]
}
