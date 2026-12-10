import { useMemo, useState } from 'react'
import { useDatasetProfile } from '../hooks/useDatasetProfile.js'
import { Download, ExternalLink } from 'lucide-react'
import DatasetDescription from './DatasetDescription'
import SpatialCoverageMap from './SpatialCoverageMap'
import { coverageFromProfile } from '../utils/spatialCoverage'
import ColumnList from './ColumnList'
import { DATA_TYPE_ICONS } from './kindIcons'
import { datasetSize, datasetSizeTooltip, datasetUpdated } from '../utils/format'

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

function findSampleData(profile) {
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

function normalizeRows(sampleData) {
  if (!Array.isArray(sampleData)) return []
  return sampleData
    .map((row) => {
      if (row && typeof row === 'object' && !Array.isArray(row)) return row
      return { value: row }
    })
    .filter(Boolean)
}

export default function DatasetDetail({ dataset }) {
  const datasetId = dataset?.id || dataset?.dataset_id || null
  const { profile, isLoadingProfile, profileError } = useDatasetProfile(datasetId)
  // Portal or AutoDDG description; kept while browsing other datasets.
  const [descriptionSource, setDescriptionSource] = useState('portal')

  const sampleRows = useMemo(() => normalizeRows(findSampleData(profile)), [profile])
  const tableHeaders = useMemo(() => {
    const headers = new Set()
    sampleRows.forEach((row) => {
      Object.keys(row || {}).forEach((key) => headers.add(key))
    })
    return Array.from(headers)
  }, [sampleRows])

  if (!dataset) {
    return (
      <div className="flex h-full w-full items-center justify-center">
        <p className="text-slate-600">Select a dataset to view full details.</p>
      </div>
    )
  }

  const size = datasetSize(dataset)
  const updated = datasetUpdated(dataset)
  const rowCount = Number.isFinite(Number(dataset.row_count)) && dataset.row_count !== null ? Number(dataset.row_count) : null
  const tags = [].concat(dataset.types || dataset.dataType || []).filter(Boolean)
  const hasSpatialCoverage = Boolean(profile) && coverageFromProfile(profile).length > 0
  const fmt = (n) => n.toLocaleString('en-US')

  return (
    <div className="space-y-6">
      {/* Title (size), Download; View on <portal>; description */}
      <div>
        <div className="flex items-start justify-between gap-4">
          <h2 className="text-lg font-semibold text-slate-900">
            {dataset.title || dataset.name || dataset.id}
            {size && (
              <span className="ml-1.5 text-sm font-normal text-slate-500" title={datasetSizeTooltip(dataset)}>
                ({size})
              </span>
            )}
          </h2>
          {dataset.download_url && (
            <a
              href={dataset.download_url}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex shrink-0 items-center gap-1.5 rounded-md bg-[#64518c] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#4b3d6a] focus:outline-none focus:ring-2 focus:ring-[#64518c] focus:ring-offset-2"
            >
              <Download className="h-3.5 w-3.5" aria-hidden="true" />
              Download
            </a>
          )}
        </div>
        {(dataset.landing_page_url || updated) && (
          <p className="mt-1 text-sm text-slate-500">
            {dataset.landing_page_url && (
              <>
                View on{' '}
                <a
                  href={dataset.landing_page_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 font-medium text-[#64518c] underline hover:text-[#4b3d6a]"
                >
                  {dataset.domain || 'the original portal'}
                  <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
                </a>
                {dataset.source && <span className="text-slate-400"> · {dataset.source} portal</span>}
              </>
            )}
            {dataset.landing_page_url && updated && <span className="text-slate-400"> · </span>}
            {updated && (
              <span title="When the portal last updated this dataset">
                Last updated <time dateTime={updated.iso}>{updated.text}</time>
              </span>
            )}
          </p>
        )}
        <DatasetDescription
          dataset={dataset}
          source={descriptionSource}
          onSourceChange={setDescriptionSource}
        />
      </div>

      {tags.length > 0 && (
        <div>
          <h3 className="mb-2 text-sm font-medium text-slate-800">Data types</h3>
          <ul className="flex flex-wrap items-center gap-2" aria-label="Data types">
            {tags.map((t) => {
              const Icon = DATA_TYPE_ICONS[t]
              return (
                <li
                  key={t}
                  className="inline-flex items-center gap-1.5 rounded-full border border-slate-200 bg-slate-50 px-3 py-1 text-xs text-slate-700"
                >
                  {Icon && <Icon className="h-3.5 w-3.5 text-[#64518c]" aria-hidden="true" />}
                  {t.charAt(0).toUpperCase() + t.slice(1)}
                </li>
              )
            })}
          </ul>
        </div>
      )}

      <ColumnList key={datasetId} dataset={dataset} limit={12} showHeading />

      {rowCount !== null && (
        <h3 className="text-sm font-medium text-slate-800">
          Rows <span className="font-normal text-slate-500">({fmt(rowCount)})</span>
        </h3>
      )}

      {/* Only when the profile found locations; hidden otherwise. */}
      {(isLoadingProfile || hasSpatialCoverage) && (
        <div>
          <h3 className="text-sm font-medium text-slate-800">Spatial</h3>
          {isLoadingProfile ? (
            <p className="mt-2 text-sm text-slate-500">Loading spatial coverage...</p>
          ) : (
            <SpatialCoverageMap key={datasetId} profile={profile} />
          )}
        </div>
      )}


      <div>
        <h3 className="text-sm font-medium text-slate-800">
          Sample
          {!isLoadingProfile && sampleRows.length > 0 && (
            <span className="font-normal text-slate-500">
              {' '}({fmt(sampleRows.length)}
              {rowCount !== null && sampleRows.length < rowCount ? ` of ${fmt(rowCount)}` : ''}{' '}
              {(rowCount !== null && sampleRows.length < rowCount ? rowCount : sampleRows.length) === 1 ? 'row' : 'rows'})
            </span>
          )}
        </h3>

        {isLoadingProfile ? (
          <div className="mt-2 rounded-lg border border-slate-200 bg-slate-50 p-4 text-sm text-slate-500">
            Loading sample rows...
          </div>
        ) : profileError ? (
          <div className="mt-2 rounded-lg border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">
            {profileError}
          </div>
        ) : sampleRows.length > 0 && tableHeaders.length > 0 ? (
          <div className="mt-2 overflow-hidden rounded-lg border border-slate-200 bg-white">
            <div className="max-h-96 overflow-auto">
              <table className="min-w-full divide-y divide-slate-200 text-left text-sm">
                <thead className="sticky top-0 bg-slate-50">
                  <tr>
                    {tableHeaders.map((header) => (
                      <th key={header} className="px-4 py-3 font-semibold text-slate-700">
                        {header}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 bg-white">
                  {sampleRows.map((row, rowIndex) => (
                    <tr key={rowIndex} className="align-top">
                      {tableHeaders.map((header) => (
                        <td key={header} className="max-w-xs px-4 py-3 text-slate-700">
                          <div className="max-h-24 overflow-auto whitespace-pre-wrap break-words">
                            {row?.[header] == null ? '—' : typeof row[header] === 'object' ? JSON.stringify(row[header]) : String(row[header])}
                          </div>
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        ) : (
          <p className="mt-2 text-sm text-slate-500">No sample rows were found in the stored profile.</p>
        )}
      </div>
    </div>
  )
}
