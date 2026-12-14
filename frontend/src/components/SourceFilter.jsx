import { useMemo, useState } from 'react'
import { Search, X } from 'lucide-react'

/**
 * The Source filter: portal domains as checkboxes, with a search box to narrow
 * a long list. Matching ignores case, dots and spaces, so "data city of"
 * matches "data.cityofnewyork.us" and "data.cityofchicago.org" but not
 * "health.data.ny.gov". Selected sources are listed first.
 *
 * @param {string[]} options - portal domains
 * @param {string[]} selected - the checked ones
 * @param {(selected: string[]) => void} onChange
 */

/** Lowercase letters and digits only. */
function normalize(text) {
  return String(text).toLowerCase().replace(/[^a-z0-9]/g, '')
}

export default function SourceFilter({ options = [], selected = [], onChange }) {
  const [query, setQuery] = useState('')
  const chosen = useMemo(() => (Array.isArray(selected) ? selected : []), [selected])

  const visible = useMemo(() => {
    const q = normalize(query)
    const matches = options.filter((opt) => !q || normalize(opt).includes(q))
    const isChosen = (opt) => chosen.includes(opt)
    return matches.sort((a, b) => Number(isChosen(b)) - Number(isChosen(a)) || a.localeCompare(b))
  }, [options, chosen, query])

  const toggle = (opt) => {
    onChange(chosen.includes(opt) ? chosen.filter((s) => s !== opt) : [...chosen, opt])
  }

  return (
    <div className="w-80">
      <div className="relative">
        <Search className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" aria-hidden="true" />
        <input
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder={`Search ${options.length} sources...`}
          aria-label="Search sources"
          autoFocus
          className="w-full rounded-lg border border-slate-200 py-1.5 pl-8 pr-8 text-sm text-slate-900 placeholder:text-slate-400 focus:border-[#64518c] focus:outline-none focus:ring-1 focus:ring-[#64518c] [&::-webkit-search-cancel-button]:hidden"
        />
        {query && (
          <button
            type="button"
            onClick={() => setQuery('')}
            aria-label="Clear source search"
            className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-0.5 text-slate-400 hover:text-slate-700"
          >
            <X className="h-3.5 w-3.5" aria-hidden="true" />
          </button>
        )}
      </div>

      <div className="mt-2 flex items-center justify-between text-xs text-slate-500">
        <span>
          {query ? `${visible.length} of ${options.length} sources` : `${options.length} sources`}
        </span>
        {chosen.length > 0 && (
          <button type="button" onClick={() => onChange([])} className="font-medium text-[#64518c] hover:underline">
            Clear {chosen.length} selected
          </button>
        )}
      </div>

      <ul className="mt-2 max-h-64 space-y-1 overflow-y-auto pr-1" aria-label="Sources">
        {visible.map((opt) => (
          <li key={opt}>
            <label className="flex cursor-pointer items-center gap-2 rounded px-1 py-1 text-sm hover:bg-[#f7f3fb]">
              <input
                type="checkbox"
                checked={chosen.includes(opt)}
                onChange={() => toggle(opt)}
                className="h-4 w-4 cursor-pointer rounded border-slate-300 accent-[#64518c] focus:ring-[#64518c]"
              />
              <span className="truncate text-slate-700" title={opt}>{opt}</span>
            </label>
          </li>
        ))}
        {visible.length === 0 && (
          <li className="px-1 py-2 text-sm text-slate-500">No sources match &ldquo;{query}&rdquo;.</li>
        )}
      </ul>
    </div>
  )
}
