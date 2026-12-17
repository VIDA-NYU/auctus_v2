import { useMemo, useState } from 'react'
import { CircleHelp } from 'lucide-react'
import { COLUMN_KINDS, columnTooltip, datasetColumns } from '../utils/columnTypes'
import { KIND_ICONS } from './kindIcons'

/**
 * A dataset's columns as chips, each with an icon for its type (# numeric,
 * globe spatial, …; hover for details). Shows the first `limit` columns with a
 * "+N more" / "Show fewer columns" toggle.
 *
 * With `highlightTypes` (the semantic types searched for), the columns of those
 * types come first, highlighted and labeled with their type.
 *
 * @param {object} dataset - a search result (uses `profiler_metadata`)
 * @param {number} limit - columns shown while collapsed
 * @param {boolean} showHeading - add a "Columns (N)" heading
 * @param {string[]} highlightTypes - semantic types whose columns to highlight
 */
const NO_TYPES = []

export default function ColumnList({ dataset, limit = 8, showHeading = false, highlightTypes = NO_TYPES, className = '' }) {
  const columns = useMemo(() => {
    const all = datasetColumns(dataset)
    if (!highlightTypes.length) return all
    const matched = (c) => c.stratyper_types?.some((t) => highlightTypes.includes(t))
    return [...all.filter(matched), ...all.filter((c) => !matched(c))]
  }, [dataset, highlightTypes])
  const [expanded, setExpanded] = useState(false)

  if (!columns.length) return null

  const shown = expanded ? columns : columns.slice(0, limit)
  const hidden = columns.length - shown.length
  const canToggle = columns.length > limit

  return (
    <div className={className}>
      {showHeading && (
        <h3 className="mb-2 text-sm font-medium text-slate-800">
          Columns <span className="font-normal text-slate-500">({columns.length})</span>
        </h3>
      )}
      <ul className="flex flex-wrap items-center gap-1.5" aria-label="Columns">
        {shown.map((column, i) => {
          const Icon = KIND_ICONS[column.kind] || CircleHelp
          const matchedTypes = highlightTypes.length
            ? (column.stratyper_types || []).filter((t) => highlightTypes.includes(t))
            : []
          return (
            <li
              key={`${column.name}-${i}`}
              title={columnTooltip(column)}
              className={`inline-flex max-w-[20rem] items-center gap-1 rounded-md border px-2 py-0.5 text-xs ${
                matchedTypes.length
                  ? 'border-[#64518c]/40 bg-[#f7f3fb] text-slate-900'
                  : 'border-slate-200 bg-white text-slate-700'
              }`}
            >
              <Icon className="h-3.5 w-3.5 shrink-0 text-[#64518c]" aria-hidden="true" />
              <span className="sr-only">{COLUMN_KINDS[column.kind]?.label}: </span>
              <span className="truncate">{column.name}</span>
              {matchedTypes.length > 0 && (
                <span className="shrink-0 font-medium text-[#56457a]">
                  <span aria-hidden="true">· </span>
                  <span className="sr-only">, semantic type </span>
                  {matchedTypes.join(', ')}
                </span>
              )}
            </li>
          )
        })}
        {canToggle && (
          <li>
            <button
              type="button"
              onClick={(e) => {
                // The whole snippet selects the dataset; only toggle here.
                e.stopPropagation()
                setExpanded((v) => !v)
              }}
              onKeyPress={(e) => e.stopPropagation()}
              aria-expanded={expanded}
              aria-label={expanded ? 'Show fewer columns' : `Show ${hidden} more columns`}
              className="rounded px-1 text-xs font-medium text-[#64518c] hover:underline focus:outline-none focus:ring-2 focus:ring-[#64518c]"
            >
              {expanded ? 'Show fewer columns' : `+${hidden} more`}
            </button>
          </li>
        )}
      </ul>
    </div>
  )
}
