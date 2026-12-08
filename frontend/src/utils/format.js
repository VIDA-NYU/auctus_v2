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
