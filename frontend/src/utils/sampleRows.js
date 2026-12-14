/** Finding and parsing the sample rows stored in a dataset's profile. */

function parseCsvString(csv) {
  if (!csv || typeof csv !== 'string') return null
  const lines = csv.split(/\r?\n/).filter((l) => l.trim().length > 0)
  if (lines.length < 2) return null

  const parseLine = (line) => {
    const cols = []
    let cur = ''
    let inQuotes = false
    for (let i = 0; i < line.length; i++) {
      const ch = line[i]
      if (ch === '"') {
        if (inQuotes && line[i + 1] === '"') {
          cur += '"'
          i++
        } else {
          inQuotes = !inQuotes
        }
      } else if (ch === ',' && !inQuotes) {
        cols.push(cur)
        cur = ''
      } else {
        cur += ch
      }
    }
    cols.push(cur)
    return cols
  }

  const headers = parseLine(lines[0]).map((h) => h.trim())
  const rows = []
  for (let i = 1; i < lines.length; i++) {
    const cols = parseLine(lines[i])
    if (cols.length === 1 && cols[0] === '') continue
    const obj = {}
    for (let j = 0; j < headers.length; j++) {
      obj[headers[j]] = cols[j] !== undefined ? cols[j] : null
    }
    rows.push(obj)
  }
  return rows.length ? rows : null
}

export function findSampleData(profile) {
  const visited = new Set()

  const walk = (value) => {
    if (!value || (typeof value !== 'object' && typeof value !== 'string') || visited.has(value)) return null
    // if it's a string that contains CSV sample lines, try parsing
    if (typeof value === 'string') {
      const parsed = parseCsvString(value)
      if (Array.isArray(parsed)) return parsed
      return null
    }
    visited.add(value)

    if (Array.isArray(value.sample_data)) return value.sample_data
    if (Array.isArray(value.sampleData)) return value.sampleData
    if (Array.isArray(value.rows)) return value.rows
    if (Array.isArray(value.data)) return value.data
    // legacy/profile payload: CSV text is stored under `sample`
    if (typeof value.sample === 'string') {
      const parsed = parseCsvString(value.sample)
      if (Array.isArray(parsed)) return parsed
    }

    if (value.profiler_metadata) {
      const nested = walk(value.profiler_metadata)
      if (nested) return nested
    }

    if (Array.isArray(value.columns)) {
      for (const column of value.columns) {
        const nested = walk(column)
        if (nested) return nested
      }
    }

    for (const nestedValue of Object.values(value)) {
      if (nestedValue && (typeof nestedValue === 'object' || typeof nestedValue === 'string')) {
        const nested = walk(nestedValue)
        if (nested) return nested
      }
    }

    return null
  }

  const found = walk(profile)
  return Array.isArray(found) ? found : null
}

export function normalizeRows(sampleData) {
  if (!Array.isArray(sampleData)) return []
  return sampleData
    .map((row) => {
      if (row && typeof row === 'object' && !Array.isArray(row)) return row
      return { value: row }
    })
    .filter(Boolean)
}
