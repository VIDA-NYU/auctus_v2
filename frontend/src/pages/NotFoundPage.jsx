import { Link } from 'react-router-dom'
import { usePageTitle } from '../hooks/usePageTitle'

/** Any address the app doesn't have. */
export default function NotFoundPage() {
  usePageTitle('Page not found')
  return (
    <main className="flex min-h-screen flex-col items-center justify-center bg-slate-50 px-6 text-center text-slate-800">
      <h1 className="text-2xl font-semibold text-slate-900">Page not found</h1>
      <p className="mt-2 text-sm text-slate-600">There is nothing at this address.</p>
      <Link to="/" className="mt-4 text-sm font-medium text-[#64518c] hover:underline">
        Search for datasets
      </Link>
    </main>
  )
}
