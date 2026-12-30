import { displayTypes } from '../utils/semanticAliases'
import { useEffect, useMemo, useState } from 'react'
import { useLocation, useSearchParams } from 'react-router-dom'
import axios from 'axios'
import { useSearch } from '../hooks/useSearch'
import { usePageTitle } from '../hooks/usePageTitle'
import { usePortals } from '../hooks/usePortals'
import SearchBar from '../components/ui/SearchBar'
import FilterDropdown from '../components/ui/FilterDropdown'
import SemanticTypeFilter from '../components/SemanticTypeFilter'
import BBoxPickerMap from '../components/BBoxPickerMap'
import DatasetResults from '../components/DatasetResults'
import SourceFilter from '../components/SourceFilter'
import ActiveFilters from '../components/ActiveFilters'
import SearchProgress from '../components/SearchProgress'
import HeaderMenu, { CORNER_CLASSES } from '../components/ui/HeaderMenu'
import {
  softFilterKeys,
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

// The query usually takes under a second to interpret, but the first request
// after a quiet period can stall; past this, search the words as typed.
const INTERPRET_TIMEOUT_MS = 5000

function ResultsPage() {
  const [searchParams, setSearchParams] = useSearchParams()
  const location = useLocation()
  const [openDropdown, setOpenDropdown] = useState(null)
  const [editFilters, setEditFilters] = useState({
    source: [],
    types: [],
    semantic_types: [],
    temporal_start: '',
    temporal_end: '',
    bbox: null,
  })
  // A dataset from the URL that isn't among the loaded results: { id, dataset } or { id, missing }.
  const [linked, setLinked] = useState(null)
  const portals = usePortals()

  const query = useMemo(() => searchParams.get('q') || '', [searchParams])
  // Filter-only navigation must not overwrite an unsubmitted query.
  const [draft, setDraft] = useState({ query, text: query })
  if (draft.query !== query) setDraft({ query, text: query })
  usePageTitle(query || 'Search')

  // The selected dataset is in the URL too, but isn't part of the search:
  // selecting one must not search again.
  const datasetId = searchParams.get('dataset')
  const searchKey = useMemo(() => {
    const params = new URLSearchParams(searchParams)
    params.delete('dataset')
    return params.toString()
  }, [searchParams])

  const filtersFromParams = useMemo(() => {
    const searchParams = new URLSearchParams(searchKey)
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
    // The question as asked, for ordering the results, and which filters were
    // read from it rather than set by the user (those keep datasets whose
    // location or dates aren't known).
    const q = searchParams.get('q')
    if (q && searchParams.get('exact') !== '1') f.question = q
    const soft = softFilterKeys(searchParams)
    if (soft.length) f.soft_filters = soft
    if (temporalStart) f.temporal_start = temporalStart
    if (temporalEnd) f.temporal_end = temporalEnd
    if (bboxStr) {
      const parts = bboxStr.split(',').map((v) => parseFloat(v))
      if (parts.length === 4 && parts.every((n) => !Number.isNaN(n))) {
        f.bbox = parts
      }
    }
    return f
  }, [searchKey])

  useEffect(() => {
    setEditFilters({
      source: filtersFromParams.source || [],
      types: filtersFromParams.types || [],
      semantic_types: filtersFromParams.semantic_types || [],
      temporal_start: filtersFromParams.temporal_start || '',
      temporal_end: filtersFromParams.temporal_end || '',
      bbox: filtersFromParams.bbox || null,
    })
  }, [filtersFromParams])

  // A natural-language query is first turned into a topic and filters (see
  // utils/interpretation.js); the search waits until that is in the URL.
  const interpreting = needsInterpretation(searchParams)
  const keywords = searchKeywords(searchParams)

  useEffect(() => {
    if (!needsInterpretation(searchParams)) return undefined
    const controller = new AbortController()
    axios
      .post(`${API_BASE_URL}/api/v1/interpret`, { query: searchParams.get('q') }, { timeout: INTERPRET_TIMEOUT_MS, signal: controller.signal })
      .then((response) => response.data)
      .catch(() => null) // search the query as typed
      .then((result) => {
        if (!controller.signal.aborted) setSearchParams(withInterpretation(searchParams, result), { replace: true })
      })
    return () => {
      controller.abort()
    }
  }, [searchParams, setSearchParams])

  const { results, loading, error, totalResults, suggestion, aggregations, aliases, hasMore, loadingMore, loadMore } = useSearch(
    keywords,
    filtersFromParams,
    !interpreting,
    Boolean(location.state?.filtering),
  )

  // Until the first response, a legacy URL can contain several names for one type.
  const resolvingTypes = !aliases && (interpreting || loading)
  const selectedTypes = resolvingTypes ? [] : displayTypes(editFilters.semantic_types, aliases)
  const activeTypes = resolvingTypes ? [] : displayTypes(filtersFromParams.semantic_types, aliases)

  // Search again for the suggested spelling, keeping the filters.
  const searchSuggestion = () => {
    const params = new URLSearchParams(searchParams)
    params.set('q', suggestion)
    // A spelling fix of the exact words, searched as such.
    params.delete('topic')
    params.delete('auto')
    params.delete('place')
    params.delete('dataset')
    params.set('exact', '1')
    setSearchParams(params)
  }

  // Keep sources already in the URL visible even if the portal list doesn't
  // have them (e.g. an old link), so they can still be unticked.
  const sourceOptions = useMemo(() => {
    const selected = Array.isArray(editFilters.source) ? editFilters.source : []
    return [...portals, ...selected.filter((s) => !portals.includes(s))]
  }, [portals, editFilters.source])

  // The selected dataset is the one in the URL (?dataset=<id>), so reloading or
  // sharing the page shows it again; without one, the first result. A new search
  // drops it from the URL.
  const inResults = datasetId ? results.find((r) => r.id === datasetId) : results[0]
  const needsLinked = Boolean(datasetId) && !inResults && results.length > 0 && !loading
  const linkedResult = linked?.id === datasetId ? linked : null
  const selectedDataset = inResults || linkedResult?.dataset || (linkedResult?.missing ? results[0] : null) || null

  useEffect(() => {
    if (!needsLinked) return undefined
    let cancelled = false
    axios
      .get(`${API_BASE_URL}/api/v1/datasets/${encodeURIComponent(datasetId)}`)
      .then((response) => ({ id: datasetId, dataset: response.data }))
      .catch(() => ({ id: datasetId, missing: true })) // show the first result
      .then((result) => {
        if (!cancelled) setLinked(result)
      })
    return () => {
      cancelled = true
    }
  }, [needsLinked, datasetId])

  const selectDataset = (dataset) => {
    const params = new URLSearchParams(searchParams)
    params.set('dataset', dataset.id)
    // Not a step in the browser history: Back leaves the results, not each dataset looked at.
    setSearchParams(params, { replace: true, state: location.state })
  }

  // The URL for a query and filters.
  const searchFor = (text, filters, options) => {
    const params = new URLSearchParams()
    params.set('q', text.trim())
    displayTypes(filters.semantic_types, aliases).forEach((v) => params.append('semantic_types', v))
    ;['source', 'types'].forEach((key) => (filters[key] || []).forEach((v) => params.append(key, v)))
    if (filters.temporal_start) params.set('temporal_start', filters.temporal_start)
    if (filters.temporal_end) params.set('temporal_end', filters.temporal_end)
    if (filters.bbox) params.set('bbox', filters.bbox.join(','))
    setSearchParams(carryInterpretation(searchParams, params), options)
  }

  // Changing filters several times in a row is one step in the browser history,
  // so Back returns to the search before them.
  const filterStep = { state: { filtering: true }, replace: Boolean(location.state?.filtering) }

  const handleSearch = () => searchFor(draft.text, editFilters)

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

  // Filters apply as soon as they change, to the query last searched (not to
  // text still being typed in the search box).
  const updateEditFilter = (key, value) => {
    const next = { ...editFilters, [key]: value }
    setEditFilters(next)
    // A date input reports half-typed years (0002-01-01): wait for the rest.
    if (key.startsWith('temporal_') && value && value < '1000') return
    searchFor(query, next, filterStep)
  }

  // Remove one filter (a chip under the search box), or one value of a list.
  const removeFilter = (key, value) => {
    const next = { ...editFilters }
    if (key === 'temporal') Object.assign(next, { temporal_start: '', temporal_end: '' })
    else if (key === 'bbox') next.bbox = null
    else if (key === 'semantic_types') next.semantic_types = selectedTypes.filter((t) => t !== value)
    else next[key] = next[key].filter((v) => v !== value)
    setEditFilters(next)
    searchFor(query, next, filterStep)
  }

  // On a phone only one of the list and the dataset is shown: back to the list.
  const closeDataset = () => {
    const params = new URLSearchParams(searchParams)
    params.delete('dataset')
    setSearchParams(params, { replace: true, state: location.state })
  }

  const activeFilters = FILTER_CATEGORIES.reduce((n, { id }) => n + getActiveCount(id), 0)
  const clearFilters = () =>
    searchFor(query, { source: [], types: [], semantic_types: [], temporal_start: '', temporal_end: '', bbox: null }, filterStep)

  // Add a semantic type to the current search's filters (from the dataset panel).
  const addSemanticType = (type) => {
    if (activeTypes.includes(type)) return
    const params = new URLSearchParams(searchParams)
    params.append('semantic_types', type)
    params.delete('dataset')
    setSearchParams(params, filterStep)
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
        <div className="mx-auto max-w-6xl py-3 pl-4 pr-20 sm:pl-6 2xl:pr-6">
          <SearchBar
            value={draft.text}
            onChange={(e) => setDraft({ query, text: e.target.value })}
            onSearch={handleSearch}
            isCompact={true}
            showLogo={true}
            placeholder="Search datasets..."
          />
          <ActiveFilters
            params={searchParams}
            semanticTypes={activeTypes}
            onRemove={removeFilter}
            onExactWords={() => setSearchParams(withExactWords(new URLSearchParams(searchKey)))}
          />

          {/* On a phone, an open dataset gets the room. */}
          <div className={`mt-3 flex-wrap items-center gap-2 md:flex ${datasetId ? 'hidden' : 'flex'}`}>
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
            {activeFilters > 0 && (
              <button
                type="button"
                onClick={clearFilters}
                className="rounded px-2 py-1 text-sm font-medium text-[#64518c] hover:underline focus:outline-none focus:ring-2 focus:ring-[#64518c]"
              >
                Clear filters
              </button>
            )}
          </div>
        </div>
      </header>

      <div className="flex min-h-0 flex-1 bg-white px-3 py-3 lg:px-6 lg:py-4">
        <div className="min-h-0 w-full">
          {interpreting || (loading && results.length === 0) ? (
            <SearchProgress query={query} topic={keywords} interpreting={interpreting} />
          ) : error ? (
            <div className="rounded-lg border border-red-200 bg-red-50 p-6 text-center">
              <p className="text-sm font-medium text-red-900">{error}</p>
            </div>
          ) : !keywords.trim() && Object.keys(filtersFromParams).length === 0 ? (
            <div className="rounded-lg border border-slate-200 bg-slate-50 p-12 text-center">
              <p className="text-lg font-medium text-slate-900">Search for datasets</p>
              <p className="mt-2 text-sm text-slate-600">Type what you are looking for, or pick a filter.</p>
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
            <div className={`flex min-h-0 h-full flex-col transition-opacity ${loading ? 'opacity-50' : ''}`} aria-busy={loading}>
              <p className="mb-2 text-sm text-slate-600" role="status">
                {loading && 'Updating results… '}
                Found <span className="font-semibold text-slate-900">{totalResults.toLocaleString()}</span> dataset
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
                  setSelectedDataset={selectDataset}
                  loadingSelected={needsLinked && !linkedResult}
                  totalResults={totalResults}
                  hasMore={hasMore}
                  loadingMore={loadingMore}
                  onLoadMore={loadMore}
                  highlightTypes={activeTypes}
                  onPickType={addSemanticType}
                  period={{ start: filtersFromParams.temporal_start, end: filtersFromParams.temporal_end }}
                  datasetOpen={Boolean(datasetId)}
                  onCloseDataset={closeDataset}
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
