/** Bytes as "323.7 KB", "1.7 GB" (decimal units). */
export function formatBytes(bytes) {
  const value = Number(bytes)
  if (!Number.isFinite(value) || value < 0) return null
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let n = value
  let i = 0
  while (n >= 1000 && i < units.length - 1) {
    n /= 1000
    i += 1
  }
  return i === 0 ? `${Math.round(n)} B` : `${n.toFixed(1)} ${units[i]}`
}

/**
 * A dataset's size for display, e.g. "~434.3 MB", or null if unknown.
 * Estimated sizes (see backend dataset_size.py) get a "~".
 */
export function datasetSize(dataset) {
  const text = formatBytes(dataset?.size_bytes)
  if (!text) return null
  return dataset.size_estimated ? `~${text}` : text
}

/** "854,811 rows × 116 columns", or whichever part is known, or null. */
export function datasetShape(dataset) {
  const parts = []
  if (dataset?.row_count !== null && dataset?.row_count !== undefined && Number.isFinite(Number(dataset.row_count))) {
    const rows = Number(dataset.row_count)
    parts.push(`${rows.toLocaleString('en-US')} ${rows === 1 ? 'row' : 'rows'}`)
  }
  if (dataset?.column_count) {
    const cols = Number(dataset.column_count)
    parts.push(`${cols.toLocaleString('en-US')} ${cols === 1 ? 'column' : 'columns'}`)
  }
  return parts.length ? parts.join(' × ') : null
}

/** Tooltip explaining a dataset's size. */
export function datasetSizeTooltip(dataset) {
  const shape = datasetShape(dataset)
  if (dataset?.size_estimated) {
    return `Estimated from a sample${shape ? `; the full dataset has ${shape}` : ''}`
  }
  return shape || undefined
}

/**
 * When the portal last updated a dataset, e.g. "4/1/2025, 9:33:32 PM" in the
 * viewer's locale, or null. Uses `source_updated_at` (a timestamp), falling
 * back to `last_update_date` (a date only, shown without a time).
 */
export function datasetUpdated(dataset) {
  const timestamp = dataset?.source_updated_at
  if (timestamp) {
    const date = new Date(timestamp)
    if (!Number.isNaN(date.getTime())) return { text: date.toLocaleString(), iso: date.toISOString() }
  }
  const day = dataset?.last_update_date
  if (day && /^\d{4}-\d{2}-\d{2}$/.test(day)) {
    // Parse as a local date, so it isn't shifted by the time zone.
    const [y, m, d] = day.split('-').map(Number)
    return { text: new Date(y, m - 1, d).toLocaleDateString(), iso: day }
  }
  return null
}

/** How long ago an ISO timestamp was, e.g. "3 months ago", "just now", or null. */
export function timeAgo(iso, now = Date.now()) {
  const time = new Date(iso).getTime()
  if (!iso || Number.isNaN(time)) return null
  const seconds = Math.round((now - time) / 1000)
  if (seconds < 45) return 'just now'
  const units = [
    ['year', 365 * 24 * 3600],
    ['month', 30 * 24 * 3600],
    ['week', 7 * 24 * 3600],
    ['day', 24 * 3600],
    ['hour', 3600],
    ['minute', 60],
  ]
  for (const [unit, size] of units) {
    if (seconds >= size) {
      const n = Math.round(seconds / size)
      return `${n} ${unit}${n === 1 ? '' : 's'} ago`
    }
  }
  return '1 minute ago'
}
