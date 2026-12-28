import { useEffect, useLayoutEffect, useRef } from 'react'
import { ArrowLeft } from 'lucide-react'
import { ResultSnippet } from './ResultSnippet.jsx'
import DatasetDetail from './DatasetDetail.jsx'

/**
 * The results list (left) and the selected dataset (right), each scrolling on
 * its own. More results are loaded when the list is scrolled near its end
 * (`onLoadMore`), or with the button there.
 *
 * Up and Down move through the results, Enter shows one. On a phone only one
 * panel fits: the list, or the dataset (`datasetOpen`) with a way back.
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
  period,
  datasetOpen = false,
  onCloseDataset,
}) {
  const detailRef = useRef(null)
  const listRef = useRef(null)
  const endRef = useRef(null)

  // Show each newly selected dataset from the top, not at the previous one's
  // scroll position.
  useLayoutEffect(() => {
    if (detailRef.current) detailRef.current.scrollTop = 0
  }, [selectedDataset])

  // Up and Down move between results, when one has the focus.
  const moveFocus = (e) => {
    const step = { ArrowDown: 1, ArrowUp: -1 }[e.key]
    if (!step || e.target.getAttribute('data-result') === null) return
    const cards = [...listRef.current.querySelectorAll('[data-result]')]
    const next = cards[cards.indexOf(e.target) + step]
    if (!next) return
    e.preventDefault()
    next.focus()
    next.scrollIntoView({ block: 'nearest' })
  }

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
      <div className={`h-full min-h-0 w-full md:block md:w-4/12 md:max-w-[32rem] md:shrink-0 ${datasetOpen ? 'hidden' : ''}`}>
        <div ref={listRef} onKeyDown={moveFocus} className="relative h-full min-h-0 overflow-y-auto rounded-lg border border-slate-200">
          <div className="divide-y divide-slate-200">
            {results.map((dataset, idx) => (
              <div
                key={dataset.id || idx}
                role="button"
                data-result=""
                aria-pressed={selectedDataset === dataset}
                tabIndex={0}
                onClick={() => setSelectedDataset(dataset)}
                onKeyPress={(e) => {
                  if (e.key !== 'Enter' && e.key !== ' ') return
                  e.preventDefault() // Space would also scroll the list
                  setSelectedDataset(dataset)
                }}
                className={`cursor-pointer border-l-4 py-3 pl-3 pr-4 focus:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[#64518c] ${
                  selectedDataset === dataset ? 'border-l-[#64518c] bg-[#f7f3fb]' : 'border-l-transparent hover:bg-[#faf7ff]'
                }`}
              >
                <ResultSnippet dataset={dataset} highlightTypes={highlightTypes} period={period} />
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

      <aside className={`h-full min-h-0 w-full flex-col md:flex md:w-8/12 md:flex-1 ${datasetOpen ? 'flex' : 'hidden'}`}>
        <button
          type="button"
          onClick={onCloseDataset}
          className="mb-2 inline-flex items-center gap-1.5 self-start rounded text-sm font-medium text-[#64518c] hover:underline focus:outline-none focus:ring-2 focus:ring-[#64518c] md:hidden"
        >
          <ArrowLeft className="h-4 w-4" aria-hidden="true" />
          Back to results
        </button>
        <div ref={detailRef} className="relative min-h-0 flex-1 overflow-y-auto rounded-lg border border-slate-200 bg-white px-4 pb-6 pt-5 sm:px-6">
          {loadingSelected ? (
            <p className="text-sm text-slate-500">Loading dataset…</p>
          ) : (
            <DatasetDetail dataset={selectedDataset} highlightTypes={highlightTypes} onPickType={onPickType} pageLink />
          )}
        </div>
      </aside>
    </div>
  )
}
