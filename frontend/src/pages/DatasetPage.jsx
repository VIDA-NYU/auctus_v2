import { useEffect, useState } from 'react'
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom'
import { ArrowLeft } from 'lucide-react'
import HeaderMenu, { CORNER_CLASSES } from '../components/ui/HeaderMenu'
import DatasetDetail from '../components/DatasetDetail'
import { usePageTitle } from '../hooks/usePageTitle'

const API_BASE_URL = import.meta.env.VITE_API_URL || 'http://localhost:8000'

/**
 * One dataset at a stable address, /dataset/<id>, e.g. linked from the
 * statistics page. Shows the same detail panel as the results page.
 */
function DatasetPage() {
  const { datasetId } = useParams()
  const navigate = useNavigate()
  // Opened from the statistics page: offer a way back to it.
  const fromStatistics = useLocation().state?.from === 'statistics'
  // The result for the dataset in the URL: { id, dataset } or { id, error }.
  const [loaded, setLoaded] = useState(null)

  useEffect(() => {
    let cancelled = false
    fetch(`${API_BASE_URL}/api/v1/datasets/${encodeURIComponent(datasetId)}`)
      .then(async (response) => {
        if (response.status === 404) return { error: 'This dataset is not in the Auctus index.' }
        if (!response.ok) throw new Error(`Request failed with status ${response.status}`)
        return { dataset: await response.json() }
      })
      .catch(() => ({ error: 'Could not load the dataset. Check your connection and try again.' }))
      .then((result) => {
        if (!cancelled) setLoaded({ id: datasetId, ...result })
      })
    return () => {
      cancelled = true
    }
  }, [datasetId])

  // Ignore a result for the previous URL while the new one loads.
  const current = loaded?.id === datasetId ? loaded : null
  usePageTitle(current?.dataset?.title || 'Dataset')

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
        {fromStatistics && (
          <button
            type="button"
            // Back in history, so the statistics page comes back as it was left.
            onClick={() => navigate(-1)}
            className="mb-4 inline-flex items-center gap-2 rounded-full border border-slate-200 bg-white px-4 py-2 text-sm font-medium text-slate-600 transition hover:border-slate-300 hover:text-[#64518c] focus:outline-none focus:ring-2 focus:ring-[#64518c] focus:ring-offset-2"
          >
            <ArrowLeft className="h-4 w-4" aria-hidden="true" />
            Back to dataset statistics
          </button>
        )}
        {!current ? (
          <div className="space-y-3 rounded-2xl border border-slate-200 bg-white p-6">
            <div className="h-7 w-2/3 animate-pulse rounded bg-slate-100" />
            <div className="h-24 animate-pulse rounded bg-slate-100" />
            <div className="h-48 animate-pulse rounded bg-slate-100" />
          </div>
        ) : current.error ? (
          <div className="rounded-2xl border border-slate-200 bg-white p-10 text-center">
            <p className="text-lg font-medium text-slate-900">{current.error}</p>
            <p className="mt-2 text-sm text-slate-600">
              Dataset ID: <span className="font-mono">{datasetId}</span>
            </p>
            <Link to="/statistics" className="mt-4 inline-block text-sm font-medium text-[#64518c] hover:underline">
              See the latest indexed datasets
            </Link>
          </div>
        ) : (
          <div className="rounded-2xl border border-slate-200 bg-white p-6">
            <DatasetDetail dataset={current.dataset} stickyTop={66} />
          </div>
        )}
      </div>
    </main>
  )
}

export default DatasetPage
