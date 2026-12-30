import { Sparkles, X } from 'lucide-react'
import { autoKeys } from '../utils/interpretation'
import { formatPeriod } from '../utils/coverage'

const capitalize = (text) => text.charAt(0).toUpperCase() + text.slice(1)

/** The active filters as chips: { key, value, label, auto }. */
function chips(params, semanticTypes) {
  const auto = autoKeys(params)
  const each = (key, label) =>
    params.getAll(key).map((value) => ({ key, value, label: label(value), auto: auto.includes(key) }))
  const start = params.get('temporal_start')
  const end = params.get('temporal_end')
  return [
    ...(params.get('bbox')
      ? [{ key: 'bbox', label: params.get('place') || 'Selected area', auto: auto.includes('bbox') }]
      : []),
    ...(start || end
      ? [{ key: 'temporal', label: formatPeriod(start, end), auto: auto.some((k) => k.startsWith('temporal_')) }]
      : []),
    ...each('source', (v) => v),
    ...each('types', (v) => `${capitalize(v)} data`),
    ...semanticTypes.map((value) => ({ key: 'semantic_types', value, label: `Column: ${value}` })),
  ]
}

/**
 * What the results are for, under the search box: the topic (when a question
 * was read as something shorter) and each active filter, removable with one
 * click. Filters read from the question have a sparkle.
 *
 * @param {URLSearchParams} params
 * @param {string[]} semanticTypes - Unique display names for the selected types. - the results page's URL
 * @param {(key: string, value?: string) => void} onRemove - key is a URL filter, or "temporal" for both dates
 * @param {() => void} onExactWords - search the words as typed instead
 */
export default function ActiveFilters({ params, semanticTypes, onRemove, onExactWords }) {
  const q = params.get('q') || ''
  const topic = params.get('exact') === '1' ? null : params.get('topic')
  const list = chips(params, semanticTypes)
  const interpreted = topic !== null && (topic !== q || list.some((c) => c.auto))
  if (!interpreted && !list.length) return null

  return (
    <div className="mt-3 flex flex-wrap items-center gap-x-2 gap-y-1.5 text-sm text-slate-600">
      {interpreted && (
        <span className="inline-flex items-center gap-1.5">
          <Sparkles className="h-3.5 w-3.5 shrink-0 text-[#64518c]" aria-hidden="true" />
          {topic ? (
            <span>
              Searching for <span className="font-semibold text-slate-900">{topic}</span>
            </span>
          ) : (
            <span>Showing datasets</span>
          )}
        </span>
      )}
      {list.length > 0 && (
        <ul className="flex flex-wrap items-center gap-1.5" aria-label="Active filters">
          {list.map(({ key, value, label, auto }) => (
            <li
              key={`${key}-${value || ''}`}
              className="inline-flex max-w-full items-center gap-1 rounded-full border border-[#64518c]/25 bg-[#f7f3fb] py-0.5 pl-2.5 pr-1 text-xs font-medium text-[#56457a]"
              title={auto ? 'Read from your question' : undefined}
            >
              {auto && <Sparkles className="h-3 w-3 shrink-0" aria-hidden="true" />}
              <span className="truncate">{label}</span>
              <button
                type="button"
                onClick={() => onRemove(key, value)}
                aria-label={`Remove filter: ${label}`}
                className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full hover:bg-[#64518c]/15 focus:outline-none focus:ring-2 focus:ring-[#64518c]"
              >
                <X className="h-3 w-3" aria-hidden="true" />
              </button>
            </li>
          ))}
        </ul>
      )}
      {interpreted && (
        <button
          type="button"
          onClick={onExactWords}
          className="rounded text-xs font-medium text-[#64518c] hover:underline focus:outline-none focus:ring-2 focus:ring-[#64518c]"
        >
          Search your exact words instead
        </button>
      )}
    </div>
  )
}
