import { useLayoutEffect, useRef, useState } from 'react'
import { Sparkles } from 'lucide-react'
import RichDescription from './RichDescription'
import ColumnList from './ColumnList'
import DataTypeTags from './DataTypeTags'
import { datasetSize, datasetSizeTooltip } from '../utils/format'

const NO_TYPES = []

/**
 * ResultSnippet displays a single dataset result.
 * @param {object} dataset - The dataset object from the API
 * @param {string[]} highlightTypes - semantic types searched for: their columns are shown first
 */
export function ResultSnippet({ dataset, highlightTypes = NO_TYPES }) {
  const {
    title = 'Untitled Dataset',
    description = 'No description available',
    domain,
  } = dataset

  const size = datasetSize(dataset)
  // Found only by the semantic search: none of the search words appear in it.
  const byMeaningOnly =
    Array.isArray(dataset.matched_by) && dataset.matched_by.length === 1 && dataset.matched_by[0] === 'meaning'
  const [expanded, setExpanded] = useState(false)
  const [overflows, setOverflows] = useState(false)
  const descriptionRef = useRef(null)

  // Show the toggle only when the clamped text is actually cut off. Re-check
  // when the list is resized, since that changes where the lines break.
  useLayoutEffect(() => {
    const el = descriptionRef.current
    if (!el || expanded) return undefined
    const check = () => setOverflows(el.scrollHeight > el.clientHeight + 1)
    check()
    const observer = new ResizeObserver(check)
    observer.observe(el)
    return () => observer.disconnect()
  }, [description, expanded])

  return (
    <article className="border-b border-slate-200 px-6 py-5 transition hover:bg-slate-50">
      <h3 className="text-lg font-semibold text-slate-900 hover:text-[#64518c] transition">
        {title}
        {size && (
          <span className="ml-1.5 text-sm font-normal text-slate-500" title={datasetSizeTooltip(dataset)}>
            ({size})
          </span>
        )}
      </h3>
      {domain && (
        <p className="mt-0.5 text-sm text-slate-500">{domain}</p>
      )}
      {byMeaningOnly && (
        <p
          className="mt-1 inline-flex items-center gap-1 text-xs text-slate-500"
          title="None of your search words appear in this dataset. It was found because its topic is similar to your search."
        >
          <Sparkles className="h-3 w-3 text-[#64518c]" aria-hidden="true" />
          Matched by meaning
        </p>
      )}
      <RichDescription
        ref={descriptionRef}
        text={description}
        className={`mt-2 text-sm text-slate-600 leading-relaxed ${expanded ? '' : 'line-clamp-3'}`}
      />
      {(overflows || expanded) && (
        <button
          type="button"
          onClick={(e) => {
            // The whole snippet selects the dataset; only toggle here.
            e.stopPropagation()
            setExpanded((v) => !v)
          }}
          onKeyPress={(e) => e.stopPropagation()}
          aria-expanded={expanded}
          className="mt-1 text-xs font-medium text-[#64518c] hover:underline focus:outline-none focus:ring-2 focus:ring-[#64518c] rounded"
        >
          {expanded ? 'Show less' : 'Show more'}
        </button>
      )}
      <DataTypeTags dataset={dataset} className="mt-3" />
      <ColumnList dataset={dataset} limit={6} highlightTypes={highlightTypes} className="mt-3" />
    </article>
  )
}
