import { Sparkles } from 'lucide-react'
import { autoKeys } from '../utils/interpretation'

const TYPE_LABELS = { spatial: 'Spatial', temporal: 'Temporal', numerical: 'Numerical', categorical: 'Categorical' }

function formatDate(iso) {
  const d = new Date(`${iso}T00:00:00Z`)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleDateString(undefined, { timeZone: 'UTC', dateStyle: 'medium' })
}

/** The filters the interpretation set, as short readable parts. */
function filterParts(params) {
  const keys = autoKeys(params)
  const parts = []
  if (keys.includes('types')) {
    parts.push(`Data types: ${params.getAll('types').map((t) => TYPE_LABELS[t] || t).join(', ')}`)
  }
  const start = keys.includes('temporal_start') && params.get('temporal_start')
  const end = keys.includes('temporal_end') && params.get('temporal_end')
  if (start && end) parts.push(`${formatDate(start)} – ${formatDate(end)}`)
  else if (start) parts.push(`From ${formatDate(start)}`)
  else if (end) parts.push(`Until ${formatDate(end)}`)
  if (keys.includes('bbox')) parts.push(`Area: ${params.get('place') || 'selected area'}`)
  if (keys.includes('source')) parts.push(`Source: ${params.getAll('source').join(', ')}`)
  return parts
}

/**
 * How a natural-language query was understood, under the search box: the topic
 * searched for and the filters set from the query. Only a readout: the filters
 * are changed with the usual filter dropdowns. Shown only when the
 * interpretation changed something.
 */
export default function QueryInterpretation({ params, onExactWords }) {
  if (params.get('exact') === '1' || !params.has('topic')) return null
  const q = params.get('q') || ''
  const topic = params.get('topic')
  const parts = filterParts(params)
  if (!parts.length && topic === q) return null

  return (
    <div className="mt-3 text-sm text-slate-600">
      <p className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <Sparkles className="h-3.5 w-3.5 shrink-0 text-[#64518c]" aria-hidden="true" />
        {topic ? (
          <span>
            Searching for <span className="font-semibold text-slate-900">"{topic}"</span>
          </span>
        ) : (
          <span>Showing datasets</span>
        )}
        {parts.map((part) => (
          <span key={part} className="flex items-center gap-2">
            <span className="text-slate-300" aria-hidden="true">·</span>
            <span>{part}</span>
          </span>
        ))}
      </p>
      <button
        type="button"
        onClick={onExactWords}
        className="mt-1 text-xs font-medium text-[#64518c] hover:underline focus:outline-none focus:ring-2 focus:ring-[#64518c] rounded"
      >
        Search your exact words instead
      </button>
    </div>
  )
}
