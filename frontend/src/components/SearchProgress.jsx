import { useEffect, useState } from 'react'
import { Check, LoaderCircle } from 'lucide-react'

// When a step takes longer than usual, say so.
const SLOW_MS = 2500

function Step({ state, children }) {
  return (
    <li className={`flex items-start gap-2.5 ${state === 'waiting' ? 'text-slate-400' : 'text-slate-700'}`}>
      <span className="mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center" aria-hidden="true">
        {state === 'done' && <Check className="h-4 w-4 text-[#64518c]" />}
        {state === 'active' && <LoaderCircle className="h-4 w-4 animate-spin text-[#64518c] motion-reduce:animate-none" />}
        {state === 'waiting' && <span className="h-1.5 w-1.5 rounded-full bg-slate-300" />}
      </span>
      <span>{children}</span>
    </li>
  )
}

/**
 * What is happening while a search runs: reading the question (place, dates and
 * topic), then searching. Above placeholders in the shape of the results.
 *
 * @param {string} query - the query as typed
 * @param {string} topic - what is searched for, once the query was interpreted
 * @param {boolean} interpreting - the query is still being interpreted
 */
export default function SearchProgress({ query, topic, interpreting }) {
  const [slow, setSlow] = useState(false)
  useEffect(() => {
    const timer = setTimeout(() => setSlow(true), SLOW_MS)
    return () => clearTimeout(timer)
  }, [])

  return (
    <div>
      <div className="mx-auto max-w-xl" role="status">
        {query && (
          <ol className="space-y-2 text-sm">
            <Step state={interpreting ? 'active' : 'done'}>
              {interpreting ? 'Looking for a topic, place and dates in your search' : 'Read your search'}
            </Step>
            <Step state={interpreting ? 'waiting' : 'active'}>
              {interpreting || !topic ? 'Search dataset titles, descriptions and columns' : `Searching titles, descriptions and columns for "${topic}"`}
            </Step>
          </ol>
        )}
        {!query && <p className="text-center text-sm text-slate-600">Finding datasets that match your filters</p>}
        {slow && (
          <p className="mt-3 text-sm text-slate-500">
            {interpreting ? "Taking longer than usual. If it doesn't finish, we'll search your exact words." : 'Taking longer than usual.'}
          </p>
        )}
      </div>
      <div className="mt-8 space-y-3" aria-hidden="true">
        {[0, 1, 2, 3].map((i) => (
          <div key={i} className="rounded-lg border border-slate-100 p-4">
            <div className="h-4 w-1/3 animate-pulse rounded bg-slate-200 motion-reduce:animate-none" />
            <div className="mt-3 h-3 w-5/6 animate-pulse rounded bg-slate-100 motion-reduce:animate-none" />
            <div className="mt-2 h-3 w-2/3 animate-pulse rounded bg-slate-100 motion-reduce:animate-none" />
          </div>
        ))}
      </div>
    </div>
  )
}
