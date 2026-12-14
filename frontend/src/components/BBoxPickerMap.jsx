import { useEffect, useRef, useState } from 'react'
import { MapContainer, Rectangle, TileLayer, useMap, useMapEvents } from 'react-leaflet'
import { Search, X } from 'lucide-react'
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

const MIN_QUERY_LENGTH = 3
const TYPING_PAUSE_MS = 300

/**
 * Find a place by name: suggestions appear as the user types (after
 * MIN_QUERY_LENGTH letters and a short pause), from the backend's
 * /api/v1/places (OpenStreetMap data via Photon). Arrow keys move through the
 * suggestions, Enter picks the highlighted one, Escape closes the list.
 */
function PlaceSearch({ onPick }) {
  const [query, setQuery] = useState('')
  // The last answer, with the query it answers: { q, places } or { q, error }.
  const [result, setResult] = useState(null)
  const [active, setActive] = useState(0)
  const [open, setOpen] = useState(false)

  const q = query.trim()
  const current = result && result.q === q ? result : null
  const places = current?.places || null
  const error = current?.error || null
  const loading = q.length >= MIN_QUERY_LENGTH && !current

  useEffect(() => {
    if (q.length < MIN_QUERY_LENGTH) return undefined
    const controller = new AbortController()
    const timer = setTimeout(async () => {
      try {
        const response = await fetch(`${API_BASE_URL}/api/v1/places?${new URLSearchParams({ q })}`, {
          signal: controller.signal,
        })
        if (!response.ok) throw new Error(`status ${response.status}`)
        const payload = await response.json()
        setResult({ q, places: Array.isArray(payload?.places) ? payload.places : [] })
        setActive(0)
      } catch (err) {
        if (err.name === 'AbortError') return
        setResult({ q, error: 'Place search is unavailable right now. You can still draw an area on the map.' })
      }
    }, TYPING_PAUSE_MS)
    // A newer query cancels the pending or running lookup.
    return () => {
      clearTimeout(timer)
      controller.abort()
    }
  }, [q])

  const pick = (place) => {
    onPick(place)
    setQuery(place.name)
    setOpen(false)
  }

  const showList = open && q.length >= MIN_QUERY_LENGTH

  return (
    <div className="relative flex flex-col gap-1">
      <div className="flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2 focus-within:border-[#64518c] focus-within:ring-2 focus-within:ring-[#64518c]/20">
        <Search className="h-4 w-4 shrink-0 text-slate-400" aria-hidden="true" />
        <input
          type="text"
          value={query}
          onChange={(e) => {
            setQuery(e.target.value)
            setOpen(true)
          }}
          onFocus={() => setOpen(true)}
          onBlur={() => setOpen(false)}
          onKeyDown={(e) => {
            const count = places?.length || 0
            if (e.key === 'ArrowDown' && count) {
              e.preventDefault()
              setOpen(true)
              setActive((i) => (i + 1) % count)
            } else if (e.key === 'ArrowUp' && count) {
              e.preventDefault()
              setActive((i) => (i - 1 + count) % count)
            } else if (e.key === 'Enter') {
              // Don't submit the surrounding search form.
              e.preventDefault()
              e.stopPropagation()
              if (showList && count) pick(places[Math.min(active, count - 1)])
            } else if (e.key === 'Escape' && showList) {
              e.stopPropagation()
              setOpen(false)
            }
          }}
          placeholder="Find a place, e.g. New York"
          aria-label="Find a place"
          role="combobox"
          aria-expanded={showList && Boolean(places?.length)}
          aria-controls="place-suggestions"
          aria-autocomplete="list"
          aria-activedescendant={showList && places?.length ? `place-option-${active}` : undefined}
          className="min-w-0 flex-1 bg-transparent py-1.5 text-sm text-slate-900 placeholder:text-slate-400 focus:outline-none"
        />
        {query && (
          <button
            type="button"
            onClick={() => setQuery('')}
            aria-label="Clear place search"
            className="rounded p-0.5 text-slate-400 hover:text-slate-700"
          >
            <X className="h-3.5 w-3.5" aria-hidden="true" />
          </button>
        )}
      </div>

      {error && <p className="px-1 text-xs text-amber-700">{error}</p>}
      {showList && (loading || places) && (
        <div className="absolute left-0 right-0 top-full z-[1000] mt-1 rounded-md border border-slate-200 bg-white text-sm shadow-lg">
          {loading && !places?.length && <p className="px-2 py-1.5 text-xs text-slate-500">Searching...</p>}
          {!loading && places && places.length === 0 && (
            <p className="px-2 py-1.5 text-xs text-slate-500">No places found for &quot;{q}&quot;.</p>
          )}
          {places && places.length > 0 && (
            <ul id="place-suggestions" role="listbox" aria-label="Places" className="max-h-56 overflow-y-auto py-1">
              {places.map((place, i) => (
                <li
                  key={`${place.label}-${i}`}
                  id={`place-option-${i}`}
                  role="option"
                  aria-selected={i === active}
                  // mousedown, not click: picking must happen before the input's blur closes the list.
                  onMouseDown={(e) => {
                    e.preventDefault()
                    pick(place)
                  }}
                  onMouseEnter={() => setActive(i)}
                  className={`cursor-pointer px-2 py-1.5 ${i === active ? 'bg-[#f7f3fb]' : ''}`}
                >
                  <span className="font-medium text-slate-800">{place.name}</span>
                  {place.type && <span className="ml-1 text-xs text-slate-500">({place.type})</span>}
                  <span className="block truncate text-xs text-slate-500" title={place.label}>{place.label}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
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
      {/* isolate: keep Leaflet's z-indexes (controls use 1000) inside the map, below the place suggestions. */}
      <div className={`isolate ${mapClassName}`}>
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
