import { useEffect, useLayoutEffect, useRef } from 'react'
import { ResultSnippet } from './ResultSnippet.jsx'
import DatasetDetail from './DatasetDetail.jsx'

/**
 * The results list (left) and the selected dataset (right), each scrolling on
 * its own. More results are loaded when the list is scrolled near its end
 * (`onLoadMore`), or with the button there.
 *
 * Both panels are `relative`: absolutely positioned children (e.g. the
 * screen-reader-only labels of `sr-only`) are then placed and clipped inside
 * the panel. Otherwise they are placed against the page and stretch it far
 * below the screen.
 */
export default function DatasetResults({
  results = [],
  selectedDataset,
  setSelectedDataset,
  loadingSelected = false,
  totalResults = 0,
  hasMore = false,
  loadingMore = false,
  onLoadMore,
  highlightTypes,
  onPickType,
}) {
  const detailRef = useRef(null)
  const listRef = useRef(null)
  const endRef = useRef(null)

  // Show each newly selected dataset from the top, not at the previous one's
  // scroll position.
  useLayoutEffect(() => {
    if (detailRef.current) detailRef.current.scrollTop = 0
  }, [selectedDataset])

  // Load the next page when the end of the list comes into view.
  useEffect(() => {
    if (!hasMore || !onLoadMore || !endRef.current) return
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) onLoadMore()
      },
      { root: listRef.current, rootMargin: '300px' },
    )
    observer.observe(endRef.current)
    return () => observer.disconnect()
  }, [hasMore, onLoadMore])

  return (
    <div className="flex h-full min-h-0 flex-col gap-6 md:flex-row">
      <div className="min-h-0 w-full md:w-4/12 md:max-w-[32rem] md:shrink-0">
        <div ref={listRef} className="relative h-full min-h-0 overflow-y-auto rounded-lg border border-slate-200">
          <div className="divide-y divide-slate-200">
            {results.map((dataset, idx) => (
              <div
                key={dataset.id || idx}
                role="button"
                tabIndex={0}
                onClick={() => setSelectedDataset(dataset)}
                onKeyPress={(e) => {
                  if (e.key !== 'Enter' && e.key !== ' ') return
                  e.preventDefault() // Space would also scroll the list
                  setSelectedDataset(dataset)
                }}
                className={`cursor-pointer p-3 ${selectedDataset === dataset ? 'bg-[#f7f3fb] ring-1 ring-[#64518c]/30' : 'hover:bg-[#faf7ff]'}`}
              >
                <ResultSnippet dataset={dataset} highlightTypes={highlightTypes} />
              </div>
            ))}
          </div>
          <div ref={endRef} className="border-t border-slate-200 px-3 py-4 text-center text-sm text-slate-500">
            {hasMore ? (
              <button
                type="button"
                onClick={onLoadMore}
                disabled={loadingMore}
                className="font-medium text-[#64518c] hover:underline disabled:text-slate-500 disabled:no-underline focus:outline-none focus:ring-2 focus:ring-[#64518c] rounded"
              >
                {loadingMore ? 'Loading more results…' : 'Show more results'}
              </button>
            ) : (
              results.length > 0 && <span>All {results.length.toLocaleString()} results shown</span>
            )}
            {hasMore && (
              <p className="mt-1 text-xs">
                Showing {results.length.toLocaleString()} of {totalResults.toLocaleString()}
              </p>
            )}
          </div>
        </div>
      </div>

      <aside className="min-h-0 w-full md:w-8/12 md:flex-1">
        <div ref={detailRef} className="relative h-full min-h-0 overflow-y-auto rounded-lg border border-slate-200 bg-white p-6">
          {loadingSelected ? (
            <p className="text-sm text-slate-500">Loading dataset…</p>
          ) : (
            <DatasetDetail dataset={selectedDataset} highlightTypes={highlightTypes} onPickType={onPickType} />
          )}
        </div>
      </aside>
    </div>
  )
}
