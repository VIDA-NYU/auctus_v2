import { useMemo, useState } from 'react'
import { Search, X } from 'lucide-react'

/**
 * The Semantic Types filter: the semantic types of columns (from StraTyper) as
 * checkboxes, each with the number of datasets of the current search that have
 * a column of that type, most common first, with a search box to narrow the
 * list. Selected types are listed first, also when the search has none.
 *
 * @param {{key: string, doc_count: number}[]} options - `semantic_types_count` buckets
 * @param {string[]} selected - the checked types
 * @param {(selected: string[]) => void} onChange
 */

/** Lowercase letters and digits only, so "zip code" matches "ZipCode". */
function normalize(text) {
  return String(text).toLowerCase().replace(/[^a-z0-9]/g, '')
}

export default function SemanticTypeFilter({ options = [], selected = [], onChange }) {
  const [query, setQuery] = useState('')
  const chosen = useMemo(() => (Array.isArray(selected) ? selected : []), [selected])

  const all = useMemo(() => {
    const counts = new Map(options.map((o) => [o.key, o.doc_count]))
    chosen.forEach((t) => {
      if (!counts.has(t)) counts.set(t, null)
    })
    return [...counts.entries()].map(([type, count]) => ({ type, count }))
  }, [options, chosen])

  const visible = useMemo(() => {
    const q = normalize(query)
    const isChosen = (o) => chosen.includes(o.type)
    return all
      .filter((o) => !q || normalize(o.type).includes(q))
      .sort((a, b) => Number(isChosen(b)) - Number(isChosen(a)) || (b.count ?? 0) - (a.count ?? 0) || a.type.localeCompare(b.type))
  }, [all, chosen, query])

  const toggle = (type) => {
    onChange(chosen.includes(type) ? chosen.filter((t) => t !== type) : [...chosen, type])
  }

  if (!all.length) {
    return (
      <p className="w-72 text-sm text-slate-600">
        No semantic types for these datasets yet. Semantic types describe what a column holds, such as a borough or a
        BBL.
      </p>
    )
  }

  return (
    <div className="w-80">
      <p className="mb-2 text-xs text-slate-500">Datasets with a column of any of the selected types.</p>
      <div className="relative">
        <Search className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" aria-hidden="true" />
        <input
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder={`Search ${all.length} semantic types...`}
          aria-label="Search semantic types"
          autoFocus
          className="w-full rounded-lg border border-slate-200 py-1.5 pl-8 pr-8 text-sm text-slate-900 placeholder:text-slate-400 focus:border-[#64518c] focus:outline-none focus:ring-1 focus:ring-[#64518c] [&::-webkit-search-cancel-button]:hidden"
        />
        {query && (
          <button
            type="button"
            onClick={() => setQuery('')}
            aria-label="Clear semantic type search"
            className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-0.5 text-slate-400 hover:text-slate-700"
          >
            <X className="h-3.5 w-3.5" aria-hidden="true" />
          </button>
        )}
      </div>

      <div className="mt-2 flex items-center justify-between text-xs text-slate-500">
        <span>{query ? `${visible.length} of ${all.length} types` : `${all.length} types`}</span>
        {chosen.length > 0 && (
          <button type="button" onClick={() => onChange([])} className="font-medium text-[#64518c] hover:underline">
            Clear {chosen.length} selected
          </button>
        )}
      </div>

      <ul className="mt-2 max-h-64 space-y-1 overflow-y-auto pr-1" aria-label="Semantic types">
        {visible.map(({ type, count }) => (
          <li key={type}>
            <label className="flex cursor-pointer items-center gap-2 rounded px-1 py-1 text-sm hover:bg-[#f7f3fb]">
              <input
                type="checkbox"
                checked={chosen.includes(type)}
                onChange={() => toggle(type)}
                className="h-4 w-4 cursor-pointer rounded border-slate-300 accent-[#64518c] focus:ring-[#64518c]"
              />
              <span className="min-w-0 flex-1 truncate text-slate-700" title={type}>
                {type}
              </span>
              {count != null && <span className="shrink-0 text-xs tabular-nums text-slate-500">{count.toLocaleString()}</span>}
            </label>
          </li>
        ))}
        {visible.length === 0 && (
          <li className="px-1 py-2 text-sm text-slate-500">No semantic types match &ldquo;{query}&rdquo;.</li>
        )}
      </ul>
    </div>
  )
}
