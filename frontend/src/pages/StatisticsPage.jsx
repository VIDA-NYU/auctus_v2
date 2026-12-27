import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Link, useNavigationType } from 'react-router-dom'
import { ExternalLink, RefreshCw } from 'lucide-react'
import HeaderMenu, { CORNER_CLASSES } from '../components/ui/HeaderMenu'
import DataTypeTags from '../components/DataTypeTags'
import SizeChart from '../components/SizeChart'
import { timeAgo } from '../utils/format'
import { usePageTitle } from '../hooks/usePageTitle'

const API_BASE_URL = import.meta.env.VITE_API_URL || 'http://localhost:8000'
const PAGE_SIZE = 50

// The page as it was left, so that going back to it (e.g. from a dataset) shows
// the same rows at the same place.
let leftAs = null

/** "New" for a dataset indexed once, "Updated" for one indexed again later. */
function IndexingBadge({ dataset }) {
  if (!dataset.indexed_at) return null
  return dataset.updated ? (
    <span
      className="rounded-full border border-[#ecd6a6] bg-[#fbf3e2] px-2 py-0.5 text-xs font-medium text-[#6e5320]"
      title={`First indexed ${new Date(dataset.first_indexed_at).toLocaleString()}`}
    >
      Updated
    </span>
  ) : (
    <span className="rounded-full border border-[#b9dccd] bg-[#e9f5ef] px-2 py-0.5 text-xs font-medium text-[#2c5f4d]">
      New
    </span>
  )
}

function DatasetRow({ dataset }) {
  const indexed = dataset.indexed_at ? new Date(dataset.indexed_at) : null
  return (
    <li className="border-b border-slate-200 py-4 last:border-b-0">
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-1">
        <h3 className="min-w-0 text-base font-semibold text-slate-900">
          <Link
            to={`/dataset/${encodeURIComponent(dataset.id)}`}
            state={{ from: 'statistics' }}
            className="hover:text-[#64518c] hover:underline"
          >
            {dataset.title || dataset.id}
          </Link>
        </h3>
        <div className="flex shrink-0 items-center gap-2 text-sm text-slate-500">
          <IndexingBadge dataset={dataset} />
          {indexed ? (
            <time dateTime={dataset.indexed_at} title={indexed.toLocaleString()}>
              {timeAgo(dataset.indexed_at)}
            </time>
          ) : (
            <span title="Indexed before indexing dates were recorded">Date unknown</span>
          )}
        </div>
      </div>
      <p className="mt-1 text-sm text-slate-600">
        {dataset.landing_page_url ? (
          <a
            href={dataset.landing_page_url}
            target="_blank"
            rel="noopener noreferrer"
            title={`View on ${dataset.domain}`}
            className="inline-flex items-center gap-1 hover:text-[#64518c] hover:underline"
          >
            {dataset.domain}
            <ExternalLink className="h-3 w-3 shrink-0 text-slate-400" aria-hidden="true" />
          </a>
        ) : (
          dataset.domain
        )}
      </p>
      <p className="mt-0.5 text-xs text-slate-500">
        Dataset ID: <span className="font-mono">{dataset.id}</span>
      </p>
      <DataTypeTags dataset={dataset} className="mt-2" />
    </li>
  )
}

async function fetchPage(offset) {
  const response = await fetch(`${API_BASE_URL}/api/v1/statistics?limit=${PAGE_SIZE}&offset=${offset}`)
  if (!response.ok) throw new Error(`Request failed with status ${response.status}`)
  return response.json()
}

function StatisticsPage() {
  usePageTitle('Dataset statistics')
  const goingBack = useNavigationType() === 'POP'
  const [saved] = useState(() => (goingBack ? leftAs : null))
  const [datasets, setDatasets] = useState(saved?.datasets ?? [])
  const [total, setTotal] = useState(saved?.total ?? 0)
  const [portals, setPortals] = useState(saved?.portals ?? [])
  const [sizes, setSizes] = useState(saved?.sizes ?? null)
  const [loading, setLoading] = useState(!saved)
  const [error, setError] = useState(null)

  // Results of one page request, applied after the response (not inside the
  // effect body, so the first load doesn't set state synchronously).
  const apply = useCallback((offset, payload) => {
    setTotal(payload.total || 0)
    setPortals(payload.portals || [])
    if (payload.sizes) setSizes(payload.sizes)
    setDatasets((current) => (offset === 0 ? payload.datasets || [] : [...current, ...(payload.datasets || [])]))
    setError(null)
    setLoading(false)
  }, [])

  const fail = useCallback(() => {
    setError('Could not load the statistics. Check your connection and try again.')
    setLoading(false)
  }, [])

  const load = (offset) => {
    setLoading(true)
    fetchPage(offset).then((payload) => apply(offset, payload), fail)
  }

  const shownRef = useRef(null)
  useEffect(() => {
    shownRef.current = { datasets, total, portals, sizes }
  }, [datasets, total, portals, sizes])

  useLayoutEffect(() => {
    if (saved) window.scrollTo(0, saved.scrollY)
    // Followed while scrolling: by the time the page is left, it is too late to ask.
    let scrollY = window.scrollY
    const onScroll = () => {
      scrollY = window.scrollY
    }
    window.addEventListener('scroll', onScroll, { passive: true })
    return () => {
      window.removeEventListener('scroll', onScroll)
      leftAs = shownRef.current?.datasets.length ? { ...shownRef.current, scrollY } : null
    }
  }, [saved])

  useEffect(() => {
    if (saved) return undefined
    let cancelled = false
    fetchPage(0).then(
      (payload) => !cancelled && apply(0, payload),
      () => !cancelled && fail(),
    )
    return () => {
      cancelled = true
    }
  }, [apply, fail, saved])

  return (
    <main className="min-h-screen bg-slate-50 text-slate-800">
      <header className="sticky top-0 z-40 border-b border-slate-200 bg-white/95 shadow-sm backdrop-blur">
        <div className={CORNER_CLASSES}>
          <HeaderMenu />
        </div>
        <div className="mx-auto max-w-5xl py-4 pl-6 pr-20 xl:pr-6">
          <Link
            to="/"
            className="inline-flex items-center gap-2 text-lg font-bold text-[#64518c] transition-colors hover:text-[#56457a]"
          >
            <img src="/auctus-logo.min.56edd9aa.svg" alt="" aria-hidden="true" className="h-7 w-7 object-contain" />
            AUCTUS
          </Link>
        </div>
      </header>

      <div className="mx-auto max-w-5xl px-6 py-8">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <h1 className="text-2xl font-semibold text-slate-900">Dataset statistics</h1>
            <p className="mt-1 text-sm text-slate-600">
              What Auctus has indexed: how many datasets, how big they are, and the latest added or updated.
            </p>
          </div>
          <button
            type="button"
            onClick={() => load(0)}
            disabled={loading}
            className="inline-flex items-center gap-2 rounded-full border border-slate-200 bg-white px-4 py-2 text-sm font-medium text-slate-600 transition hover:border-slate-300 hover:text-slate-900 focus:outline-none focus:ring-2 focus:ring-[#64518c] focus:ring-offset-2 disabled:opacity-50"
          >
            <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
            Refresh
          </button>
        </div>

        <section className="mt-6 flex flex-wrap gap-3" aria-label="Indexed datasets per portal">
          <div className="rounded-2xl border border-slate-200 bg-white px-5 py-3">
            <p className="text-xs font-medium uppercase tracking-wide text-slate-500">Datasets</p>
            <p className="text-2xl font-semibold tabular-nums text-slate-900">{total.toLocaleString()}</p>
          </div>
          {portals.map((portal) => (
            <div key={portal.domain} className="rounded-2xl border border-slate-200 bg-white px-5 py-3">
              <p className="text-xs font-medium text-slate-500">{portal.domain}</p>
              <p className="text-2xl font-semibold tabular-nums text-slate-900">
                {portal.dataset_count.toLocaleString()}
              </p>
            </div>
          ))}
        </section>

        {!sizes && loading && (
          // The size of the charts, so the list below doesn't jump when they come.
          <div className="mt-8 h-[23.5rem] animate-pulse rounded-2xl bg-slate-100 motion-reduce:animate-none" aria-hidden="true" />
        )}

        {sizes && (
          <section className="mt-8" aria-labelledby="sizes-heading">
            <h2 id="sizes-heading" className="text-lg font-semibold text-slate-900">
              Dataset sizes
            </h2>
            <p className="mt-1 text-sm text-slate-600">
              How many datasets have each number of rows and of columns, and each size.
            </p>
            <div className="mt-4 grid gap-4 md:grid-cols-2 lg:grid-cols-3">
              <SizeChart title="Rows per dataset" unit="rows" sizes={sizes.rows} />
              <SizeChart title="Columns per dataset" unit="columns" sizes={sizes.columns} wholeNumbers />
              {sizes.bytes && (
                <SizeChart title="Size per dataset" sizes={sizes.bytes} bytes className="md:col-span-2 lg:col-span-1" />
              )}
            </div>
          </section>
        )}

        <div className="mt-8">
          <h2 className="text-lg font-semibold text-slate-900">Latest indexed datasets</h2>
          <p className="mt-1 text-sm text-slate-600">
            The datasets most recently added to Auctus or updated after they changed at the source.
          </p>
        </div>

        {error && (
          <div className="mt-6 rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-900">{error}</div>
        )}

        <section className="mt-6 rounded-2xl border border-slate-200 bg-white px-6">
          {datasets.length > 0 ? (
            <ul>
              {datasets.map((dataset) => (
                <DatasetRow key={dataset.id} dataset={dataset} />
              ))}
            </ul>
          ) : (
            !loading && !error && <p className="py-10 text-center text-slate-600">No datasets indexed yet.</p>
          )}
          {loading && datasets.length === 0 && (
            <div className="space-y-3 py-4">
              {[...Array(4)].map((_, i) => (
                <div key={i} className="h-16 animate-pulse rounded-lg bg-slate-100" />
              ))}
            </div>
          )}
        </section>

        {datasets.length < total && (
          <div className="mt-6 text-center">
            <button
              type="button"
              onClick={() => load(datasets.length)}
              disabled={loading}
              className="rounded-full border border-slate-200 bg-white px-5 py-2 text-sm font-medium text-[#64518c] transition hover:bg-[#64518c]/10 focus:outline-none focus:ring-2 focus:ring-[#64518c] focus:ring-offset-2 disabled:opacity-50"
            >
              {loading ? 'Loading…' : `Show more (${(total - datasets.length).toLocaleString()} left)`}
            </button>
          </div>
        )}
      </div>
    </main>
  )
}

export default StatisticsPage
