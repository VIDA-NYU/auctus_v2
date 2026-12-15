import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { BarChart3, BookOpen, ExternalLink, Menu } from 'lucide-react'

/** Pins the menu to the top-right corner of a `relative` page or header. */
export const CORNER_CLASSES = 'absolute right-4 top-4 z-50 sm:right-6'

export const DOCUMENTATION_URL = 'https://vida-nyu.github.io/auctus_v2/'

const ITEM_CLASSES =
  'flex w-full items-center gap-3 rounded-xl px-3 py-2 text-sm text-slate-700 transition hover:bg-[#64518c]/10 hover:text-[#64518c] focus:bg-[#64518c]/10 focus:outline-none'

/**
 * Menu button with links to the dataset statistics page and the documentation
 * (in a new tab). Pages place it in their top-right corner with CORNER_CLASSES.
 */
export default function HeaderMenu() {
  const [open, setOpen] = useState(false)
  const menuRef = useRef(null)

  // Close on a click outside or on Escape.
  useEffect(() => {
    if (!open) return undefined
    const onMouseDown = (e) => {
      if (menuRef.current && !menuRef.current.contains(e.target)) setOpen(false)
    }
    const onKeyDown = (e) => {
      if (e.key === 'Escape') setOpen(false)
    }
    document.addEventListener('mousedown', onMouseDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('mousedown', onMouseDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [open])

  return (
    <div className="relative" ref={menuRef}>
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-label="Menu"
        aria-haspopup="menu"
        aria-expanded={open}
        className="inline-flex h-10 w-10 items-center justify-center rounded-full border border-slate-200 bg-white text-slate-600 shadow-sm transition hover:border-slate-300 hover:text-[#64518c] focus:outline-none focus:ring-2 focus:ring-[#64518c] focus:ring-offset-2"
      >
        <Menu className="h-5 w-5" aria-hidden="true" />
      </button>

      {open && (
        <div
          role="menu"
          className="absolute right-0 top-full z-50 mt-2 w-60 rounded-2xl border border-slate-200 bg-white p-2 shadow-xl"
        >
          <Link to="/statistics" role="menuitem" className={ITEM_CLASSES} onClick={() => setOpen(false)}>
            <BarChart3 className="h-4 w-4 shrink-0" aria-hidden="true" />
            Dataset statistics
          </Link>
          <a
            href={DOCUMENTATION_URL}
            target="_blank"
            rel="noopener noreferrer"
            role="menuitem"
            className={ITEM_CLASSES}
            onClick={() => setOpen(false)}
          >
            <BookOpen className="h-4 w-4 shrink-0" aria-hidden="true" />
            Documentation
            <ExternalLink className="ml-auto h-3.5 w-3.5 text-slate-400" aria-hidden="true" />
          </a>
        </div>
      )}
    </div>
  )
}
