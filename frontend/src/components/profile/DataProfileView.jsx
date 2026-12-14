import { useMemo, useState } from 'react'
import { CircleHelp } from 'lucide-react'
import ColumnHistogram from './ColumnHistogram'
import { KIND_ICONS } from '../kindIcons'
import { COLUMN_KINDS, columnKind } from '../../utils/columnTypes'

/**
 * A profile of the dataset's data, in three views (after DataProfileVis):
 * - Table: the sample rows, with each column's types in the header;
 * - Table + plots: the same, with each column's distribution under its header;
 * - Columns: one row per column, with its types, distribution and statistics.
 *
 * Plots and statistics come from the profiler's columns (computed on the
 * whole profiled sample, not only the rows shown here).
 */

const VIEWS = [
  { id: 'table', label: 'Table' },
  { id: 'plots', label: 'Table + plots' },
  { id: 'columns', label: 'Columns' },
]

const number = new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 })

/** "Integer", "DateTime", … from a type URI. */
function typeName(uri) {
  return String(uri)
    .replace('http://schema.org/', '')
    .replace('https://metadata.datadrivendiscovery.org/types/', '')
}

/** The profile's column metadata for each sample header (by name, else by position). */
function matchColumns(headers, profile) {
  const columns = profile?.profiler_metadata?.columns
  const list = Array.isArray(columns) ? columns.filter((c) => c && typeof c === 'object') : []
  const byName = new Map(list.map((c) => [String(c.name ?? '').trim().toLowerCase(), c]))
  const samePositions = list.length === headers.length
  return headers.map((h, i) => byName.get(String(h).trim().toLowerCase()) || (samePositions ? list[i] : null))
}

function ColumnName({ name, meta }) {
  const kind = meta ? columnKind(meta) : 'unknown'
  const Icon = KIND_ICONS[kind] || CircleHelp
  return (
    <span className="inline-flex items-center gap-1" title={COLUMN_KINDS[kind]?.label}>
      <Icon className="h-3.5 w-3.5 shrink-0 text-[#64518c]" aria-hidden="true" />
      <span>{name}</span>
    </span>
  )
}

function TypeBadges({ meta }) {
  if (!meta) return null
  const types = [meta.structural_type, ...(Array.isArray(meta.semantic_types) ? meta.semantic_types : [])]
    .filter(Boolean)
    .map(typeName)
  const unique = [...new Set(types)]
  if (!unique.length) return null
  return (
    <span className="mt-1 flex flex-wrap gap-1">
      {unique.map((t, i) => (
        <span
          key={t}
          className={`rounded-full px-1.5 py-px text-[10px] font-normal normal-case ${
            i === 0 ? 'bg-[#64518c]/10 text-[#4b3d6a]' : 'bg-slate-100 text-slate-600'
          }`}
        >
          {t}
        </span>
      ))}
    </span>
  )
}

function columnStats(meta) {
  if (!meta) return []
  const stats = []
  if (meta.num_distinct_values != null) stats.push(['Distinct values', number.format(meta.num_distinct_values)])
  if (meta.mean != null) stats.push(['Mean', number.format(meta.mean)])
  if (meta.stddev != null) stats.push(['Std. deviation', number.format(meta.stddev)])
  if (meta.missing_values_ratio != null) stats.push(['Missing', `${number.format(meta.missing_values_ratio * 100)}%`])
  return stats
}

function cellText(value) {
  if (value == null || value === '') return '—'
  return typeof value === 'object' ? JSON.stringify(value) : String(value)
}

function SampleTable({ headers, rows, metas, withPlots }) {
  return (
    <table className="min-w-full divide-y divide-slate-200 text-left text-sm">
      <thead className="sticky top-0 z-10 bg-slate-50">
        <tr>
          {headers.map((header, i) => (
            <th key={header} scope="col" className="min-w-[10rem] px-4 py-3 align-top text-xs font-semibold text-slate-700">
              <ColumnName name={header} meta={metas[i]} />
              <TypeBadges meta={metas[i]} />
              {withPlots && (
                <div className="mt-2 font-normal">
                  <ColumnHistogram plot={metas[i]?.plot} width={144} height={48} />
                </div>
              )}
            </th>
          ))}
        </tr>
      </thead>
      <tbody className="divide-y divide-slate-100 bg-white">
        {rows.map((row, r) => (
          <tr key={r} className="align-top">
            {headers.map((header) => (
              <td key={header} className="max-w-xs px-4 py-3 text-slate-700">
                <div className="max-h-24 overflow-auto whitespace-pre-wrap break-words">{cellText(row?.[header])}</div>
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function ColumnsTable({ headers, metas }) {
  return (
    <table className="min-w-full divide-y divide-slate-200 text-left text-sm">
      <thead className="sticky top-0 z-10 bg-slate-50 text-xs text-slate-700">
        <tr>
          <th scope="col" className="px-4 py-2 font-semibold">Column</th>
          <th scope="col" className="px-4 py-2 font-semibold">Distribution</th>
          <th scope="col" className="px-4 py-2 font-semibold">Statistics</th>
        </tr>
      </thead>
      <tbody className="divide-y divide-slate-100 bg-white">
        {headers.map((header, i) => {
          const stats = columnStats(metas[i])
          return (
            <tr key={header} className="align-top">
              <td className="px-4 py-3 text-xs font-semibold text-slate-700">
                <ColumnName name={header} meta={metas[i]} />
                <TypeBadges meta={metas[i]} />
              </td>
              <td className="px-4 py-3">
                <ColumnHistogram plot={metas[i]?.plot} width={200} height={56} />
              </td>
              <td className="px-4 py-3 text-xs text-slate-600">
                {stats.length ? (
                  <dl className="inline-grid grid-cols-[auto_auto] gap-x-2 gap-y-0.5">
                    {stats.map(([label, value]) => (
                      <div key={label} className="contents">
                        <dt className="text-slate-400">{label}</dt>
                        <dd className="tabular-nums">{value}</dd>
                      </div>
                    ))}
                  </dl>
                ) : (
                  <span className="text-slate-400">—</span>
                )}
              </td>
            </tr>
          )
        })}
      </tbody>
    </table>
  )
}

/**
 * @param {object} profile - the dataset's stored profile
 * @param {object[]} rows - sample rows (objects keyed by column name)
 * @param {string[]} headers - column names, in order
 */
export default function DataProfileView({ profile, rows, headers }) {
  const [view, setView] = useState('table')
  const metas = useMemo(() => matchColumns(headers, profile), [headers, profile])
  const hasPlots = metas.some((m) => m?.plot)

  return (
    <div className="mt-2">
      <div className="mb-2 flex items-center gap-3">
        <div role="tablist" aria-label="Sample view" className="inline-flex rounded-md border border-slate-200 p-0.5 text-xs">
          {VIEWS.map(({ id, label }) => (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={view === id}
              onClick={() => setView(id)}
              className={`rounded px-2.5 py-1 font-medium transition ${
                view === id ? 'bg-[#64518c] text-white' : 'text-slate-600 hover:bg-[#f7f3fb] hover:text-[#64518c]'
              }`}
            >
              {label}
            </button>
          ))}
        </div>
        {view !== 'table' && !hasPlots && (
          <p className="text-xs text-slate-500">This dataset was profiled without plots; re-index it to see them.</p>
        )}
      </div>

      <div className="overflow-hidden rounded-lg border border-slate-200 bg-white">
        <div className="max-h-[32rem] overflow-auto">
          {view === 'columns' ? (
            <ColumnsTable headers={headers} metas={metas} />
          ) : (
            <SampleTable headers={headers} rows={rows} metas={metas} withPlots={view === 'plots'} />
          )}
        </div>
      </div>
    </div>
  )
}
