import { useEffect } from 'react'

/** Browser tab title: "<title> · Auctus", or just "Auctus" without one. */
export function usePageTitle(title) {
  useEffect(() => {
    document.title = title ? `${title} · Auctus` : 'Auctus'
  }, [title])
}
