import { useMemo, useState } from 'react'
import { MapContainer, Rectangle, TileLayer, Tooltip } from 'react-leaflet'
import 'leaflet/dist/leaflet.css'
import { coverageBounds, coverageFromProfile } from '../utils/spatialCoverage'

const COLOR = '#64518c'

/**
 * Map of where a dataset's data is, from the profiler's spatial coverage:
 * shaded cells show how many rows fall in each area (all rows for a
 * full-dataset profile, else the sampled ones), and outlined boxes show the
 * main clusters.
 */
export default function SpatialCoverageMap({ profile }) {
  const full = profile?.profile_mode === 'full'
  const coverages = useMemo(() => coverageFromProfile(profile), [profile])
  const [selected, setSelected] = useState(0)

  if (coverages.length === 0) {
    return (
      <p className="mt-2 text-sm text-slate-500">
        No location columns were found in this dataset{full ? '' : <>&apos;s sample</>}.
      </p>
    )
  }

  const coverage = coverages[Math.min(selected, coverages.length - 1)]
  const bounds = coverageBounds(coverage)

  return (
    <div className="mt-3 space-y-2">
      {coverages.length > 1 && (
        <label className="flex items-center gap-2 text-xs text-slate-600">
          Columns
          <select
            value={selected}
            onChange={(e) => setSelected(Number(e.target.value))}
            className="rounded border border-slate-200 px-2 py-1 text-xs"
          >
            {coverages.map((c, i) => (
              <option key={i} value={i}>{c.columns.join(', ') || `Coverage ${i + 1}`}</option>
            ))}
          </select>
        </label>
      )}

      <div className="h-64 w-full overflow-hidden rounded-lg border border-slate-200">
        <MapContainer
          // Remount when the dataset or column set changes, so the view refits.
          key={`${profile?.id}-${selected}`}
          bounds={bounds}
          boundsOptions={{ padding: [16, 16] }}
          scrollWheelZoom={false}
          className="h-full w-full"
        >
          <TileLayer
            attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
            url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
          />
          {coverage.cells.map((cell) => (
            <Rectangle
              key={cell.hash}
              bounds={cell.bounds}
              pathOptions={{
                stroke: false,
                fillColor: COLOR,
                fillOpacity: 0.2 + 0.6 * (cell.count / coverage.maxCount),
              }}
            >
              <Tooltip sticky>{cell.count} {cell.count === 1 ? 'row' : 'rows'}</Tooltip>
            </Rectangle>
          ))}
          {coverage.ranges.map((range, i) => (
            <Rectangle
              key={`range-${i}`}
              bounds={range}
              pathOptions={{ color: COLOR, weight: 2, fill: false, dashArray: '4 4' }}
            />
          ))}
        </MapContainer>
      </div>

      <p className="text-xs text-slate-500">
        {coverage.columns.length > 0 && <>From {coverage.columns.join(', ')}. </>}
        Shaded areas show where the {coverage.rows.toLocaleString()} {full ? 'rows' : 'sampled rows'} are (darker = more rows);
        dashed boxes outline the main clusters.
      </p>
    </div>
  )
}
