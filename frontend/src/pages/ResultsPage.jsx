import { displayTypes } from '../utils/semanticAliases'
import { useEffect, useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import axios from 'axios'
import { useSearch } from '../hooks/useSearch'
import { usePortals } from '../hooks/usePortals'
import { ResultSnippet } from '../components/ResultSnippet'
import SearchBar from '../components/ui/SearchBar'
import FilterDropdown from '../components/ui/FilterDropdown'
import SemanticTypeFilter from '../components/SemanticTypeFilter'
import BBoxPickerMap from '../components/BBoxPickerMap'
import DatasetResults from '../components/DatasetResults'
import SourceFilter from '../components/SourceFilter'
import QueryInterpretation from '../components/QueryInterpretation'
import HeaderMenu, { CORNER_CLASSES } from '../components/ui/HeaderMenu'
import {
  carryInterpretation,
  needsInterpretation,
  searchKeywords,
  withExactWords,
  withInterpretation,
} from '../utils/interpretation'

const API_BASE_URL = import.meta.env.VITE_API_URL || 'http://localhost:8000'

const FILTER_CATEGORIES = [
  { id: 'source', label: 'Source' },
  { id: 'dataType', label: 'Data Types' },
  { id: 'semanticType', label: 'Semantic Types' },
  { id: 'date', label: 'Temporal' },
  { id: 'location', label: 'Spatial' },
]

const TYPE_OPTIONS = ['spatial', 'numerical', 'temporal', 'categorical']

function ResultsPage() {
  const [searchParams, setSearchParams] = useSearchParams()
  const [openDropdown, setOpenDropdown] = useState(null)
  const [editKeywords, setEditKeywords] = useState('')
  const [editFilters, setEditFilters] = useState({
    source: [],
    types: [],
    semantic_types: [],
    temporal_start: '',
    temporal_end: '',
    bbox: null,
  })
  const [selectedDataset, setSelectedDataset] = useState(null)
  const portals = usePortals()

  const query = useMemo(() => searchParams.get('q') || '', [searchParams])

  const filtersFromParams = useMemo(() => {
    const f = {}
    const sources = searchParams.getAll('source')
    const types = searchParams.getAll('types')
    const semanticTypes = searchParams.getAll('semantic_types')
    const temporalStart = searchParams.get('temporal_start')
    const temporalEnd = searchParams.get('temporal_end')
    const bboxStr = searchParams.get('bbox')

    if (sources && sources.length > 0) f.source = sources
    if (types && types.length > 0) f.types = types
    if (semanticTypes.length > 0) f.semantic_types = semanticTypes
    if (temporalStart) f.temporal_start = temporalStart
    if (temporalEnd) f.temporal_end = temporalEnd
    if (bboxStr) {
      const parts = bboxStr.split(',').map((v) => parseFloat(v))
      if (parts.length === 4 && parts.every((n) => !Number.isNaN(n))) {
        f.bbox = parts
      }
    }
    return f
  }, [searchParams.toString()])

  useEffect(() => {
    setEditKeywords(query)
    setEditFilters({
      source: filtersFromParams.source || [],
      types: filtersFromParams.types || [],
      semantic_types: filtersFromParams.semantic_types || [],
      temporal_start: filtersFromParams.temporal_start || '',
      temporal_end: filtersFromParams.temporal_end || '',
      bbox: filtersFromParams.bbox || null,
    })
  }, [query, filtersFromParams])

  // A natural-language query is first turned into a topic and filters (see
  // utils/interpretation.js); the search waits until that is in the URL.
  const interpreting = needsInterpretation(searchParams)
  const keywords = searchKeywords(searchParams)

  useEffect(() => {
    if (!needsInterpretation(searchParams)) return undefined
    let cancelled = false
    axios
      .post(`${API_BASE_URL}/api/v1/interpret`, { query: searchParams.get('q') })
      .then((response) => response.data)
      .catch(() => null) // search the query as typed
      .then((result) => {
        if (!cancelled) setSearchParams(withInterpretation(searchParams, result), { replace: true })
      })
    return () => {
      cancelled = true
    }
  }, [searchParams, setSearchParams])

  const { results, loading, error, totalResults, suggestion, aggregations, hasMore, loadingMore, loadMore } = useSearch(
    keywords,
    filtersFromParams,
    !interpreting,
  )

  const aliases = aggregations?.semantic_types_count?.aliases
  const selectedTypes = displayTypes(editFilters.semantic_types, aliases)
  const activeTypes = displayTypes(filtersFromParams.semantic_types, aliases)

  // Search again for the suggested spelling, keeping the filters.
  const searchSuggestion = () => {
    const params = new URLSearchParams(searchParams)
    params.set('q', suggestion)
    // A spelling fix of the exact words, searched as such.
    params.delete('topic')
    params.delete('auto')
    params.delete('place')
    params.set('exact', '1')
    setSearchParams(params)
  }

  // Keep sources already in the URL visible even if the portal list doesn't
  // have them (e.g. an old link), so they can still be unticked.
  const sourceOptions = useMemo(() => {
    const selected = Array.isArray(editFilters.source) ? editFilters.source : []
    return [...portals, ...selected.filter((s) => !portals.includes(s))]
  }, [portals, editFilters.source])

  // A new search selects its first result; loading more results keeps the
  // dataset that is selected.
  useEffect(() => {
    setSelectedDataset((selected) => {
      if (!Array.isArray(results) || results.length === 0) return null
      return selected && results.includes(selected) ? selected : results[0]
    })
  }, [results])

  const handleSearch = () => {
    const params = new URLSearchParams()

    if (editKeywords.trim()) {
      params.set('q', editKeywords.trim())
    } else {
      params.set('q', '')
    }

    if (Array.isArray(editFilters.source) && editFilters.source.length > 0) {
      editFilters.source.forEach((s) => params.append('source', s))
    }
    if (Array.isArray(editFilters.types) && editFilters.types.length > 0) {
      editFilters.types.forEach((t) => params.append('types', t))
    }
    if (selectedTypes.length > 0) {
      selectedTypes.forEach((t) => params.append('semantic_types', t))
    }
    if (editFilters.temporal_start) params.set('temporal_start', editFilters.temporal_start)
    if (editFilters.temporal_end) params.set('temporal_end', editFilters.temporal_end)
    if (editFilters.bbox) params.set('bbox', editFilters.bbox.join(','))

    setSearchParams(carryInterpretation(searchParams, params))
  }

  const getActiveCount = (filterId) => {
    switch (filterId) {
      case 'source':
        return Array.isArray(editFilters.source) ? editFilters.source.length : 0
      case 'dataType':
        return Array.isArray(editFilters.types) ? editFilters.types.length : 0
      case 'semanticType':
        return selectedTypes.length
      case 'date':
        return (editFilters.temporal_start ? 1 : 0) + (editFilters.temporal_end ? 1 : 0)
      case 'location':
        return editFilters.bbox ? 1 : 0
      default:
        return 0
    }
  }

  const updateEditFilter = (key, value) => {
    setEditFilters((s) => ({ ...s, [key]: value }))
  }

  // Add a semantic type to the current search's filters (from the dataset panel).
  const addSemanticType = (type) => {
    if (activeTypes.includes(type)) return
    const params = new URLSearchParams(searchParams)
    params.append('semantic_types', type)
    setSearchParams(params)
  }

  const toggleFilter = (id) => {
    setOpenDropdown((current) => (current === id ? null : id))
  }

  return (
    <main className="flex h-screen flex-col overflow-hidden bg-white">
      <header className="sticky top-0 z-40 border-b border-slate-200 bg-white/95 backdrop-blur shadow-sm">
        <div className={CORNER_CLASSES}>
          <HeaderMenu />
        </div>
        {/* Right padding keeps the search bar clear of the menu until the screen is wide enough. */}
        <div className="max-w-6xl mx-auto py-4 pl-6 pr-20 2xl:pr-6">
          <SearchBar
            value={editKeywords}
            onChange={(e) => setEditKeywords(e.target.value)}
            onSearch={handleSearch}
            isCompact={true}
            showLogo={true}
            placeholder="Search datasets..."
          />
          <QueryInterpretation params={searchParams} onExactWords={() => setSearchParams(withExactWords(searchParams))} />

          <div className="mt-4 flex flex-wrap items-center gap-2">
            {FILTER_CATEGORIES.map(({ id, label }) => (
              <FilterDropdown
                key={id}
                label={label}
                activeCount={getActiveCount(id)}
                isOpen={openDropdown === id}
                onToggle={() => toggleFilter(id)}
              >
                {id === 'source' && (
                  <SourceFilter
                    options={sourceOptions}
                    selected={editFilters.source}
                    onChange={(arr) => updateEditFilter('source', arr)}
                  />
                )}

                {id === 'dataType' && (
                  <div className="grid min-w-72 grid-cols-2 gap-3">
                    {TYPE_OPTIONS.map((opt) => (
                      <label key={opt} className="inline-flex cursor-pointer items-center gap-2 text-sm hover:text-[#64518c]">
                        <input
                          type="checkbox"
                          checked={Array.isArray(editFilters.types) && editFilters.types.includes(opt)}
                          onChange={() => {
                            const arr = Array.isArray(editFilters.types) ? [...editFilters.types] : []
                            const idx = arr.indexOf(opt)
                            if (idx === -1) arr.push(opt)
                            else arr.splice(idx, 1)
                            updateEditFilter('types', arr)
                          }}
                          className="h-4 w-4 cursor-pointer rounded border-slate-200 text-[#64518c] focus:ring-[#64518c]"
                        />
                        <span className="text-slate-700 capitalize">{opt}</span>
                      </label>
                    ))}
                  </div>
                )}

                {id === 'semanticType' && (
                  <SemanticTypeFilter
                    options={aggregations?.semantic_types_count?.buckets || []}
                    aliases={aliases}
                    selected={selectedTypes}
                    onChange={(arr) => updateEditFilter('semantic_types', arr)}
                  />
                )}

                {id === 'date' && (
                  <div className="flex min-w-72 flex-col gap-3">
                    <div>
                      <label className="mb-1 block text-xs font-medium text-slate-600">Start Date</label>
                      <input
                        type="date"
                        value={editFilters.temporal_start}
                        onChange={(e) => updateEditFilter('temporal_start', e.target.value)}
                        className="w-full rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-[#64518c] focus:outline-none focus:ring-2 focus:ring-[#64518c]/20"
                      />
                    </div>
                    <div>
                      <label className="mb-1 block text-xs font-medium text-slate-600">End Date</label>
                      <input
                        type="date"
                        value={editFilters.temporal_end}
                        onChange={(e) => updateEditFilter('temporal_end', e.target.value)}
                        className="w-full rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-[#64518c] focus:outline-none focus:ring-2 focus:ring-[#64518c]/20"
                      />
                    </div>
                  </div>
                )}

                {id === 'location' && (
                  <div className="flex min-w-72 flex-col gap-3">
                    <BBoxPickerMap bbox={editFilters.bbox} onChange={(bb) => updateEditFilter('bbox', bb)} />
                  </div>
                )}
              </FilterDropdown>
            ))}
          </div>
        </div>
      </header>

      <div className="flex min-h-0 flex-1 bg-white px-0 lg:px-6 py-8">
        <div className="min-h-0 w-full">
          {interpreting ? (
            <p className="text-center text-slate-600">Understanding your search…</p>
          ) : loading ? (
            <div className="space-y-4">
              <p className="text-center text-slate-600">
                Searching {totalResults.toLocaleString()}+ datasets...
              </p>
              <div className="space-y-3">
                {[...Array(3)].map((_, i) => (
                  <div key={i} className="h-24 animate-pulse rounded-lg bg-slate-100 p-4" />
                ))}
              </div>
            </div>
          ) : error ? (
            <div className="rounded-lg border border-red-200 bg-red-50 p-6 text-center">
              <p className="text-sm font-medium text-red-900">{error}</p>
              <p className="mt-2 text-xs text-red-700">
                Please ensure the FastAPI backend is running at localhost:8000
              </p>
            </div>
          ) : results.length === 0 && !loading ? (
            <div className="rounded-lg border border-slate-200 bg-slate-50 p-12 text-center">
              <p className="text-lg font-medium text-slate-900">No datasets found</p>
              {suggestion && (
                <p className="mt-3 text-base text-slate-700">
                  Did you mean{' '}
                  <button
                    type="button"
                    onClick={searchSuggestion}
                    className="font-semibold italic text-[#64518c] hover:underline focus:outline-none focus:ring-2 focus:ring-[#64518c] rounded"
                  >
                    {suggestion}
                  </button>
                  ?
                </p>
              )}
              <p className="mt-2 text-sm text-slate-600">
                Try adjusting your search terms or filters to find what you're looking for.
              </p>
            </div>
          ) : (
            <div className="flex min-h-0 h-full flex-col">
              <p className="mb-2 text-sm text-slate-600">
                Found <span className="font-semibold text-slate-900">{totalResults}</span> dataset
                {totalResults !== 1 ? 's' : ''}
                {keywords && (
                  <>
                    {' '}for "<span className="font-semibold text-[#64518c]">{keywords}</span>"
                  </>
                )}
              </p>
              <div className="min-h-0 flex-1">
              <DatasetResults
                  results={results}
                  selectedDataset={selectedDataset}
                  setSelectedDataset={setSelectedDataset}
                  totalResults={totalResults}
                  hasMore={hasMore}
                  loadingMore={loadingMore}
                  onLoadMore={loadMore}
                  highlightTypes={activeTypes}
                  onPickType={addSemanticType}
                />
              </div>
            </div>
          )}
        </div>
      </div>
    </main>
  )
}

export default ResultsPage
