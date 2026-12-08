import { useLayoutEffect, useRef, useState } from 'react'
import { ExternalLink } from 'lucide-react'
import RichDescription from './RichDescription'
import { datasetSize, datasetSizeTooltip } from '../utils/format'

/**
 * ResultSnippet displays a single dataset result.
 * @param {object} dataset - The dataset object from the API
 */
export function ResultSnippet({ dataset }) {
  const {
    title = 'Untitled Dataset',
    description = 'No description available',
    types = [],
    domain,
  } = dataset

  const size = datasetSize(dataset)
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
      <div className="flex items-start justify-between gap-4">
        <div className="flex-1">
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
          {types && types.length > 0 && (
            <div className="mt-3 flex flex-wrap gap-2">
              {types.map((type, idx) => (
                <span
                  key={idx}
                  className="inline-block rounded-full bg-slate-100 px-3 py-1 text-xs font-medium text-slate-700"
                >
                  {type}
                </span>
              ))}
            </div>
          )}
        </div>
        <button
          type="button"
          className="mt-1 flex-shrink-0 rounded-lg p-2 text-slate-400 transition hover:bg-slate-200 hover:text-[#64518c] focus:outline-none focus:ring-2 focus:ring-[#64518c]"
          aria-label={`View details for ${title}`}
        >
          <ExternalLink className="h-5 w-5" aria-hidden="true" />
        </button>
      </div>
    </article>
  )
}
