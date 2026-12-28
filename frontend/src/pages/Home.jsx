import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import SearchBar from '../components/ui/SearchBar'
import FilterDropdown from '../components/ui/FilterDropdown'
import BBoxPickerMap from '../components/BBoxPickerMap'
import { usePageTitle } from '../hooks/usePageTitle'
import { usePortals } from '../hooks/usePortals'
import SourceFilter from '../components/SourceFilter'
import HeaderMenu, { CORNER_CLASSES } from '../components/ui/HeaderMenu'

const FILTER_CATEGORIES = [
  { id: 'source', label: 'Source' },
  { id: 'dataType', label: 'Data Types' },
  { id: 'date', label: 'Temporal' },
  { id: 'location', label: 'Spatial' },
]

const TYPE_OPTIONS = ['spatial', 'numerical', 'temporal', 'categorical']

// Questions that show a topic, a place and dates being understood.
const EXAMPLES = [
  'squirrels in Central Park',
  'rat sightings in Queens since 2020',
  'taxi trips in 2023',
  'popular baby names',
  'restaurant inspections in Brooklyn',
]

function Home() {
  const navigate = useNavigate()
  usePageTitle()

  const [stagedFilters, setStagedFilters] = useState({
    keywords: '',
    source: [],
    types: [],
    temporal_start: '',
    temporal_end: '',
    bbox: null,
  })
  const portalOptions = usePortals()
  const [openDropdown, setOpenDropdown] = useState(null)

  const handleSearch = () => {
    // Check if at least ONE filter is set
    const hasKeywords = stagedFilters.keywords && stagedFilters.keywords.trim() !== ''
    const hasSources = Array.isArray(stagedFilters.source) && stagedFilters.source.length > 0
    const hasTypes = Array.isArray(stagedFilters.types) && stagedFilters.types.length > 0
    const hasTemporalStart = stagedFilters.temporal_start
    const hasTemporalEnd = stagedFilters.temporal_end
    const hasBbox = stagedFilters.bbox

    if (!hasKeywords && !hasSources && !hasTypes && !hasTemporalStart && !hasTemporalEnd && !hasBbox) {
      return // No filters set, don't proceed
    }

    const params = new URLSearchParams()
    if (hasKeywords) {
      params.set('q', stagedFilters.keywords.trim())
    } else {
      params.set('q', '') // Allow empty keywords for filter-only search
    }
    if (Array.isArray(stagedFilters.source) && stagedFilters.source.length > 0) {
      stagedFilters.source.forEach((s) => params.append('source', s))
    }
    if (Array.isArray(stagedFilters.types) && stagedFilters.types.length > 0) {
      stagedFilters.types.forEach((t) => params.append('types', t))
    }
    if (stagedFilters.temporal_start) params.set('temporal_start', stagedFilters.temporal_start)
    if (stagedFilters.temporal_end) params.set('temporal_end', stagedFilters.temporal_end)
    if (stagedFilters.bbox) params.set('bbox', stagedFilters.bbox.join(','))

    navigate(`/results?${params.toString()}`)
  }

  const getActiveCount = (filterId) => {
    switch (filterId) {
      case 'source':
        return Array.isArray(stagedFilters.source) ? stagedFilters.source.length : 0
      case 'dataType':
        return Array.isArray(stagedFilters.types) ? stagedFilters.types.length : 0
      case 'date':
        return (stagedFilters.temporal_start ? 1 : 0) + (stagedFilters.temporal_end ? 1 : 0)
      case 'location':
        return stagedFilters.bbox ? 1 : 0
      default:
        return 0
    }
  }

  const updateStaged = (key, value) => {
    setStagedFilters((s) => ({ ...s, [key]: value }))
  }

  return (
    <main className="relative min-h-screen bg-slate-50 px-6 py-10 text-slate-800">
      <div className={CORNER_CLASSES}>
        <HeaderMenu />
      </div>
      <div className="mx-auto flex w-full max-w-5xl flex-col items-center gap-8 pt-20 sm:pt-24 pb-24">
        {/* Header Section */}
        <section className="flex w-full flex-col items-center text-center">
          <img
            src="/auctus-logo.min.56edd9aa.svg"
            alt="Auctus logo"
            className="h-14 w-14 sm:h-16 sm:w-16 object-contain"
          />
          <h1 className="mt-6 text-5xl font-semibold tracking-[0.04em] text-[#64518c] sm:text-6xl">
            Auctus
          </h1>
          <p className="mt-3 text-sm font-medium tracking-[0.18em] text-slate-500 uppercase sm:text-base">
            Dataset Discovery Engine
          </p>
        </section>

        {/* Search Section */}
        <section className="w-full max-w-3xl space-y-6">
          {/* Search Bar (no logo on home page) */}
          <SearchBar
            value={stagedFilters.keywords}
            onChange={(e) => updateStaged('keywords', e.target.value)}
            onSearch={handleSearch}
            isCompact={false}
            showLogo={false}
            placeholder="Search for datasets..."
          />

          {/* Filter Dropdowns */}
          <div className="flex flex-wrap items-center justify-center gap-3">
            {FILTER_CATEGORIES.map(({ id, label }) => (
              <FilterDropdown
                key={id}
                label={label}
                activeCount={getActiveCount(id)}
                isOpen={openDropdown === id}
                onToggle={() => setOpenDropdown(openDropdown === id ? null : id)}
              >
                {/* Source Filter */}
                {id === 'source' && (
                  <SourceFilter
                    options={portalOptions}
                    selected={stagedFilters.source}
                    onChange={(arr) => updateStaged('source', arr)}
                  />
                )}

                {/* Data Type Filter */}
                {id === 'dataType' && (
                  <div className="grid grid-cols-2 gap-3 min-w-72">
                    {TYPE_OPTIONS.map((opt) => (
                      <label key={opt} className="inline-flex items-center gap-2 text-sm cursor-pointer hover:text-[#64518c]">
                        <input
                          type="checkbox"
                          checked={Array.isArray(stagedFilters.types) && stagedFilters.types.includes(opt)}
                          onChange={() => {
                            const arr = Array.isArray(stagedFilters.types) ? [...stagedFilters.types] : []
                            const idx = arr.indexOf(opt)
                            if (idx === -1) arr.push(opt)
                            else arr.splice(idx, 1)
                            updateStaged('types', arr)
                          }}
                          className="h-4 w-4 rounded border-gray-300 accent-[#64518c] focus:ring-[#64518c] cursor-pointer"
                        />
                        <span className="text-slate-700 capitalize">{opt}</span>
                      </label>
                    ))}
                  </div>
                )}

                {/* Temporal Filter */}
                {id === 'date' && (
                  <div className="flex flex-col gap-3 min-w-72">
                    <div>
                      <label className="block text-xs font-medium text-gray-600 mb-1">Start Date</label>
                      <input
                        type="date"
                        value={stagedFilters.temporal_start}
                        onChange={(e) => updateStaged('temporal_start', e.target.value)}
                        className="w-full rounded border border-gray-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-[#64518c] focus:outline-none focus:ring-2 focus:ring-[#64518c]/20"
                      />
                    </div>
                    <div>
                      <label className="block text-xs font-medium text-gray-600 mb-1">End Date</label>
                      <input
                        type="date"
                        value={stagedFilters.temporal_end}
                        onChange={(e) => updateStaged('temporal_end', e.target.value)}
                        className="w-full rounded border border-gray-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-[#64518c] focus:outline-none focus:ring-2 focus:ring-[#64518c]/20"
                      />
                    </div>
                  </div>
                )}

                {/* Spatial Filter */}
                {id === 'location' && (
                  <div className="w-80">
                    <BBoxPickerMap
                      bbox={stagedFilters.bbox}
                      onChange={(bb) => updateStaged('bbox', bb)}
                      mapClassName="h-56 w-full overflow-hidden rounded-md border border-gray-200"
                    />
                  </div>
                )}
              </FilterDropdown>
            ))}
          </div>

          <div className="flex flex-wrap items-center justify-center gap-2 pt-2 text-sm">
            <span className="text-slate-500">Try</span>
            {EXAMPLES.map((q) => (
              <Link
                key={q}
                to={`/results?q=${encodeURIComponent(q)}`}
                className="rounded-full border border-slate-200 bg-white px-3 py-1 text-slate-600 transition hover:border-[#64518c]/40 hover:text-[#56457a] focus:outline-none focus:ring-2 focus:ring-[#64518c]"
              >
                {q}
              </Link>
            ))}
          </div>
        </section>
      </div>
    </main>
  )
}

export default Home
