import { useEffect, useState } from 'react'

const API_BASE_URL = import.meta.env.VITE_API_URL || 'http://localhost:8000'

// Used only if the portals request fails.
const DEFAULT_PORTAL_OPTIONS = ['data.cityofnewyork.us', 'data.cityofchicago.org']

/**
 * Portal domains that have indexed datasets, for the Source filter.
 *
 * The values are domains (e.g. "data.cityofnewyork.us") because the search
 * API filters on each dataset's `domain` field.
 */
export function usePortals() {
  const [portals, setPortals] = useState([])

  useEffect(() => {
    let cancelled = false

    const loadPortals = async () => {
      try {
        const response = await fetch(`${API_BASE_URL}/api/v1/portals`)
        if (!response.ok) {
          throw new Error(`Portal request failed with status ${response.status}`)
        }

        const payload = await response.json()
        const domains = Array.isArray(payload?.portals)
          ? payload.portals.map((portal) => portal?.domain).filter((domain) => typeof domain === 'string' && domain.trim())
          : []

        if (!cancelled) {
          setPortals(domains.length > 0 ? domains : DEFAULT_PORTAL_OPTIONS)
        }
      } catch {
        if (!cancelled) {
          setPortals(DEFAULT_PORTAL_OPTIONS)
        }
      }
    }

    loadPortals()

    return () => {
      cancelled = true
    }
  }, [])

  return portals
}
