import { useEffect, useRef, useState } from 'react'
import { MapContainer, Rectangle, TileLayer, useMap, useMapEvents } from 'react-leaflet'
import { Search } from 'lucide-react'
import 'leaflet/dist/leaflet.css'

const API_BASE_URL = import.meta.env.VITE_API_URL || 'http://localhost:8000'

// Where the map opens when no area is selected.
const DEFAULT_CENTER = [40.7128, -74.006]
const DEFAULT_ZOOM = 10

/** [min_lon, min_lat, max_lon, max_lat] to Leaflet [[south, west], [north, east]]. */
function toLeafletBounds(bbox) {
  return [
    [bbox[1], bbox[0]],
    [bbox[3], bbox[2]],
  ]
}

function TwoClickBox({ onChange }) {
  const clicksRef = useRef([])

  useMapEvents({
    click(e) {
      clicksRef.current.push([e.latlng.lng, e.latlng.lat])
      if (clicksRef.current.length === 2) {
        const [a, b] = clicksRef.current
        onChange([
          Math.min(a[0], b[0]),
          Math.min(a[1], b[1]),
          Math.max(a[0], b[0]),
          Math.max(a[1], b[1]),
        ])
        clicksRef.current = []
      }
    },
  })

  return null
}

/** Move the map to `bounds` whenever it changes (a new array each time). */
function FitTo({ bounds }) {
  const map = useMap()
  useEffect(() => {
    if (bounds) map.fitBounds(bounds, { padding: [24, 24] })
  }, [bounds, map])
  return null
}

/**
 * Look up a place name with the backend (/api/v1/places, OpenStreetMap
 * Nominatim) and let the user pick one of the matches. The lookup runs when
 * the user presses Enter or the search button, never while typing.
 */
function PlaceSearch({ onPick }) {
  const [query, setQuery] = useState('')
  const [places, setPlaces] = useState(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(null)

  const search = async () => {
    const q = query.trim()
    if (q.length < 2) return
    setLoading(true)
    setError(null)
    try {
      const response = await fetch(`${API_BASE_URL}/api/v1/places?${new URLSearchParams({ q })}`)
      if (!response.ok) throw new Error(`status ${response.status}`)
      const payload = await response.json()
      setPlaces(Array.isArray(payload?.places) ? payload.places : [])
    } catch {
      setPlaces(null)
      setError('Place search is unavailable right now. You can still draw an area on the map.')
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="flex flex-col gap-1">
      <div className="flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2 focus-within:border-[#64518c] focus-within:ring-2 focus-within:ring-[#64518c]/20">
        <input
          type="text"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault()
              e.stopPropagation()
              search()
            }
          }}
          placeholder="Find a place, e.g. New York"
          aria-label="Find a place"
          className="min-w-0 flex-1 bg-transparent py-1.5 text-sm text-slate-900 placeholder:text-slate-400 focus:outline-none"
        />
        <button
          type="button"
          onClick={search}
          disabled={loading || query.trim().length < 2}
          aria-label="Search places"
          className="rounded p-1 text-slate-500 hover:text-[#64518c] disabled:opacity-40"
        >
          <Search className="h-4 w-4" aria-hidden="true" />
        </button>
      </div>

      {loading && <p className="px-1 text-xs text-slate-500">Searching...</p>}
      {error && <p className="px-1 text-xs text-amber-700">{error}</p>}
      {!loading && places && places.length === 0 && (
        <p className="px-1 text-xs text-slate-500">No places found for &quot;{query.trim()}&quot;.</p>
      )}
      {!loading && places && places.length > 0 && (
        <ul className="max-h-40 overflow-y-auto rounded-md border border-slate-200 bg-white text-sm">
          {places.map((place, i) => (
            <li key={`${place.label}-${i}`}>
              <button
                type="button"
                onClick={() => {
                  onPick(place)
                  setPlaces(null)
                }}
                className="w-full px-2 py-1.5 text-left hover:bg-[#f7f3fb] focus:bg-[#f7f3fb] focus:outline-none"
              >
                <span className="font-medium text-slate-800">{place.name}</span>
                {place.type && <span className="ml-1 text-xs text-slate-500">({place.type})</span>}
                <span className="block truncate text-xs text-slate-500" title={place.label}>{place.label}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

/**
 * Map for the Spatial filter: find a place by name, or click two points to
 * select an area.
 *
 * Opens on the selected area if there is one (e.g. an area chosen on the home
 * page and carried to the results page in the URL), otherwise on New York City.
 *
 * @param {number[]|null} bbox - selected area, [min_lon, min_lat, max_lon, max_lat]
 * @param {(bbox: number[]|null) => void} onChange - called with the new area, or null when cleared
 * @param {string} mapClassName - size and border of the map box
 */
export default function BBoxPickerMap({ bbox, onChange, mapClassName = 'h-56 w-full overflow-hidden rounded-xl border border-slate-200' }) {
  // Set when a place is picked, so the map moves to it.
  const [focus, setFocus] = useState(null)

  const view = bbox
    ? { bounds: toLeafletBounds(bbox), boundsOptions: { padding: [24, 24] } }
    : { center: DEFAULT_CENTER, zoom: DEFAULT_ZOOM }

  return (
    <div className="flex flex-col gap-2">
      <PlaceSearch
        onPick={(place) => {
          onChange(place.bbox)
          setFocus(toLeafletBounds(place.bbox))
        }}
      />
      <div className={mapClassName}>
        <MapContainer
          {...view}
          className="h-full w-full"
          whenReady={(mapInstance) => {
            // The map is created inside a dropdown that is still being laid out;
            // re-measure it once visible, keeping the selected area in view.
            setTimeout(() => {
              mapInstance.target.invalidateSize()
              if (bbox) mapInstance.target.fitBounds(toLeafletBounds(bbox), { padding: [24, 24] })
            }, 100)
          }}
        >
          <TileLayer
            attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
            url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
          />
          <TwoClickBox onChange={onChange} />
          <FitTo bounds={focus} />
          {bbox ? <Rectangle bounds={toLeafletBounds(bbox)} /> : null}
        </MapContainer>
      </div>
      <div className="flex items-center justify-between gap-3 px-1">
        <p className="text-xs text-slate-500">
          {bbox ? 'Find a place or click two points to change the area.' : 'Or click two points on the map to select an area.'}
        </p>
        {bbox && (
          <button
            type="button"
            onClick={() => onChange(null)}
            className="shrink-0 rounded-md px-2 py-1 text-xs font-medium text-[#64518c] hover:bg-[#f7f3fb] hover:underline focus:outline-none focus:ring-2 focus:ring-[#64518c]"
          >
            Clear area
          </button>
        )}
      </div>
    </div>
  )
}
