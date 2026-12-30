import { Fragment, useLayoutEffect, useRef, useState } from 'react'
import { CalendarX, Sparkles } from 'lucide-react'
import RichDescription from './RichDescription'
import ColumnList from './ColumnList'
import DataTypeTags from './DataTypeTags'
import { datasetSize, datasetSizeTooltip } from '../utils/format'
import { datasetYears, outsidePeriod } from '../utils/coverage'

const NO_TYPES = []

/**
 * ResultSnippet displays a single dataset result.
 * @param {object} dataset - The dataset object from the API
 * @param {string[]} highlightTypes - semantic types searched for: their columns are shown first
 * @param {{start?: string, end?: string}} period - the dates searched for, to point out datasets with other dates
 */
export function ResultSnippet({ dataset, highlightTypes = NO_TYPES, period }) {
  const {
    title = 'Untitled Dataset',
    description = 'No description available',
    domain,
  } = dataset

  const size = datasetSize(dataset)
  const years = datasetYears(dataset)
  const otherDates = outsidePeriod(dataset, period?.start, period?.end)
  const rows = Number(dataset.row_count)
  const facts = [
    domain,
    rows > 0 && `${rows.toLocaleString('en-US')} ${rows === 1 ? 'row' : 'rows'}`,
    size && <span title={datasetSizeTooltip(dataset)}>{size}</span>,
    years && !otherDates && <span title="The dates found in the data">{years}</span>,
  ].filter(Boolean)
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
    <article>
      <h3 className="text-base font-semibold leading-snug text-slate-900">
        {title}
      </h3>
      <p className="mt-0.5 text-xs text-slate-500">
        {facts.map((fact, i) => (
          <Fragment key={i}>
            {i > 0 && ' · '}
            {fact}
          </Fragment>
        ))}
      </p>
      {otherDates && (
        <p className="mt-1 flex items-center gap-1 text-xs font-medium text-[#6e5320]">
          <CalendarX className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          Data from {years}, outside the dates you asked for
        </p>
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
        className={`mt-1.5 text-sm text-slate-600 leading-snug ${expanded ? '' : 'line-clamp-2'}`}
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
      <DataTypeTags dataset={dataset} className="mt-2" />
      <ColumnList dataset={dataset} limit={4} highlightTypes={highlightTypes} className="mt-2" />
    </article>
  )
}
