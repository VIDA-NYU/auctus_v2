import { useEffect, useState } from 'react'
import axios from 'axios'

const API_BASE_URL = import.meta.env.VITE_API_URL || 'http://localhost:8000'

/**
 * The stored profile of a dataset.
 *
 * The answer is kept with the ID it belongs to, so right after another dataset
 * is selected this returns "loading", never the previous dataset's profile.
 */
export function useDatasetProfile(datasetId) {
  // { id, profile } or { id, error }
  const [loaded, setLoaded] = useState(null)

  useEffect(() => {
    if (!datasetId) return undefined
    // Selecting another dataset cancels the download (some profiles are large).
    const controller = new AbortController()

    axios
      .get(`${API_BASE_URL}/api/datasets/${encodeURIComponent(datasetId)}/profile`, {
        responseType: 'json',
        timeout: 30000,
        signal: controller.signal,
      })
      .then((response) => setLoaded({ id: datasetId, profile: response.data || null }))
      .catch((err) => {
        if (axios.isCancel(err)) return
        setLoaded({
          id: datasetId,
          error:
            err.response?.status === 404
              ? 'No stored profiling preview is available for this dataset yet.'
              : 'Could not load the sample. Check your connection and try again.',
        })
      })

    return () => controller.abort()
  }, [datasetId])

  const current = loaded?.id === datasetId ? loaded : null
  return {
    profile: current?.profile ?? null,
    isLoadingProfile: Boolean(datasetId) && !current,
    profileError: current?.error ?? null,
  }
}
