import { useMemo, useState } from 'react'
import {
  Ban,
  Calendar,
  CircleHelp,
  Globe,
  Hash,
  KeyRound,
  Tags,
  ToggleLeft,
  Type,
} from 'lucide-react'
import { COLUMN_KINDS, columnTooltip, datasetColumns } from '../utils/columnTypes'

const KIND_ICONS = {
  spatial: Globe,
  temporal: Calendar,
  identifier: KeyRound,
  boolean: ToggleLeft,
  categorical: Tags,
  numeric: Hash,
  text: Type,
  empty: Ban,
  unknown: CircleHelp,
}

/**
 * A dataset's columns as chips, each with an icon for its type (# numeric,
 * globe spatial, …; hover for details). Shows the first `limit` columns with a
 * "+N more" / "Show fewer columns" toggle.
 *
 * @param {object} dataset - a search result (uses `profiler_metadata`)
 * @param {number} limit - columns shown while collapsed
 * @param {boolean} showHeading - add a "Columns (N)" heading
 */
export default function ColumnList({ dataset, limit = 8, showHeading = false, className = '' }) {
  const columns = useMemo(() => datasetColumns(dataset), [dataset])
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
          return (
            <li
              key={`${column.name}-${i}`}
              title={columnTooltip(column)}
              className="inline-flex max-w-[16rem] items-center gap-1 rounded-md border border-slate-200 bg-white px-2 py-0.5 text-xs text-slate-700"
            >
              <Icon className="h-3.5 w-3.5 shrink-0 text-[#64518c]" aria-hidden="true" />
              <span className="sr-only">{COLUMN_KINDS[column.kind]?.label}: </span>
              <span className="truncate">{column.name}</span>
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
