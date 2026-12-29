import { useState, useEffect, useRef, useCallback } from 'react'
import axios from 'axios'

const API_BASE_URL = import.meta.env.VITE_API_URL || 'http://localhost:8000'

// Results fetched per request: the first page, then each loadMore().
const PAGE_SIZE = 20

/**
 * Hook to search datasets from the FastAPI backend.
 * @param {string} query - The search query
 * @param {object} filters - Optional filter object
 * @param {boolean} enabled - false to hold the search (e.g. while the query is being interpreted)
 * @returns {object} { results, loading, error, totalResults, suggestion, aggregations, hasMore, loadingMore, loadMore }
 *   `suggestion`: a corrected spelling of the query when nothing was found, or null.
 *   `aggregations`: counts over all matching datasets (e.g. `semantic_types_count`).
 *   `loadMore()`: append the next page of results; `hasMore` tells whether there is one.
 */
export function useSearch(query, filters = {}, enabled = true) {
  const [results, setResults] = useState([])
  // The search the results are for. Until it is the current one, the search is
  // loading: also in the render before the request starts, so the page never
  // shows "no datasets" for a search that hasn't run.
  const [settled, setSettled] = useState(null)
  const loading = enabled && (settled?.query !== query || settled?.filters !== filters)
  const [loadingMore, setLoadingMore] = useState(false)
  const [error, setError] = useState(null)
  const [totalResults, setTotalResults] = useState(0)
  const [suggestion, setSuggestion] = useState(null)
  const [aggregations, setAggregations] = useState({})
  const [hasMore, setHasMore] = useState(false)
  // The current search's payload (without offset), so loadMore() asks for the
  // same search; and a counter so a response to an older search is ignored.
  const searchRef = useRef(null)
  const searchIdRef = useRef(0)

  useEffect(() => {
    if (!enabled) return
    const searchId = ++searchIdRef.current

    // Allow search if query is present OR if filters are set
    const hasQuery = query && query.trim() !== ''
    const hasSources = Array.isArray(filters.source) && filters.source.length > 0
    const hasTypes = Array.isArray(filters.types) && filters.types.length > 0
    const hasSemanticTypes = Array.isArray(filters.semantic_types) && filters.semantic_types.length > 0
    const hasTemporalStart = filters.temporal_start
    const hasTemporalEnd = filters.temporal_end
    const hasBbox = filters.bbox

    if (!hasQuery && !hasSources && !hasTypes && !hasSemanticTypes && !hasTemporalStart && !hasTemporalEnd && !hasBbox) {
      searchRef.current = null
      setResults([])
      setTotalResults(0)
      setSuggestion(null)
      setAggregations({})
      setHasMore(false)
      setError(null)
      setSettled({ query, filters })
      return
    }

    const payload = {
      keywords: query.trim(),
      source: filters.source || null,
      types: filters.types || null,
      semantic_types: filters.semantic_types || null,
      temporal_start: filters.temporal_start || null,
      temporal_end: filters.temporal_end || null,
      bbox: filters.bbox || null,
      soft_filters: filters.soft_filters || null,
      question: filters.question || null,
      limit: PAGE_SIZE,
    }
    searchRef.current = payload

    const performSearch = async () => {
      setLoadingMore(false)
      setError(null)

      try {
        const response = await axios.post(`${API_BASE_URL}/api/v1/search`, { ...payload, offset: 0 })
        if (searchId !== searchIdRef.current) return
        const page = response.data.results || []
        const total = response.data.total || 0
        setResults(page)
        setTotalResults(total)
        setSuggestion(response.data.suggestion || null)
        setAggregations(response.data.aggregations || {})
        setHasMore(page.length === PAGE_SIZE && page.length < total)
      } catch (err) {
        if (searchId !== searchIdRef.current) return
        console.error('Search error:', err)
        setError(
          err.message === 'Network Error'
            ? "Can't reach the search service. Check your connection (the site needs the NYU network or VPN) and try again."
            : 'The search failed. Please try again.',
        )
        setResults([])
        setTotalResults(0)
        setSuggestion(null)
        setAggregations({})
        setHasMore(false)
      } finally {
        if (searchId === searchIdRef.current) setSettled({ query, filters })
      }
    }

    performSearch()
  }, [query, filters, enabled])

  const loadMore = useCallback(async () => {
    const payload = searchRef.current
    if (!payload || loading || loadingMore || !hasMore) return
    const searchId = searchIdRef.current
    setLoadingMore(true)
    try {
      const response = await axios.post(`${API_BASE_URL}/api/v1/search`, { ...payload, offset: results.length })
      if (searchId !== searchIdRef.current) return
      const page = response.data.results || []
      const seen = new Set(results.map((r) => r.id))
      const added = page.filter((r) => !seen.has(r.id))
      setResults((previous) => [...previous, ...added])
      setHasMore(page.length === PAGE_SIZE && added.length > 0 && results.length + added.length < totalResults)
    } catch (err) {
      if (searchId !== searchIdRef.current) return
      console.error('Search error (more results):', err)
      // Keep the results shown; the user can try again.
    } finally {
      if (searchId === searchIdRef.current) setLoadingMore(false)
    }
  }, [loading, loadingMore, hasMore, results, totalResults])

  return { results, loading, error, totalResults, suggestion, aggregations, hasMore, loadingMore, loadMore }
}
