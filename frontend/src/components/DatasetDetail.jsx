import { useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useDatasetProfile } from '../hooks/useDatasetProfile.js'
import { Download, ExternalLink, Maximize2 } from 'lucide-react'
import DatasetDescription from './DatasetDescription'
import SpatialCoverageMap from './SpatialCoverageMap'
import { coverageFromProfile } from '../utils/spatialCoverage'
import ColumnList from './ColumnList'
import DataTypeTags from './DataTypeTags'
import { datasetSize, datasetSizeTooltip, datasetUpdated } from '../utils/format'
import { datasetYears } from '../utils/coverage'
import { findSampleData, normalizeRows } from '../utils/sampleRows'
import DataProfileView from './profile/DataProfileView'

const NO_TYPES = []

/**
 * The dataset's semantic types (StraTyper), each a link to the datasets with a
 * column of that type; with `onPickType`, picking one calls it instead (e.g. to
 * add it to the current search's filters). Types in `selectedTypes` are shown
 * as selected and come first. Shows the first `limit` types with a "+N more" /
 * "Show fewer types" toggle, like ColumnList.
 */
function SemanticTypes({ types, selectedTypes, onPickType, limit = 12 }) {
  const [expanded, setExpanded] = useState(false)
  const isSelected = (type) => selectedTypes.includes(type)
  const ordered = [...types.filter(isSelected), ...types.filter((t) => !isSelected(t))]
  const shown = expanded ? ordered : ordered.slice(0, limit)
  const hidden = ordered.length - shown.length
  const base = 'inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-medium transition focus:outline-none focus:ring-2 focus:ring-[#64518c]'
  const style = (type) =>
    isSelected(type)
      ? `${base} border-[#64518c]/40 bg-[#f7f3fb] text-[#56457a]`
      : `${base} border-slate-200 bg-white text-slate-700 hover:border-[#64518c]/40 hover:text-[#56457a]`
  return (
    <div>
      <h3 className="mb-2 text-sm font-medium text-slate-800">
        Semantic types <span className="font-normal text-slate-500">({types.length})</span>
      </h3>
      <ul className="flex flex-wrap items-center gap-1.5" aria-label="Semantic types">
        {shown.map((type) => (
          <li key={type}>
            {onPickType ? (
              <button
                type="button"
                onClick={() => onPickType(type)}
                className={style(type)}
                title={`Show datasets with a column of type ${type}`}
              >
                {type}
              </button>
            ) : (
              <Link
                to={`/results?q=&semantic_types=${encodeURIComponent(type)}`}
                className={style(type)}
                title={`Show datasets with a column of type ${type}`}
              >
                {type}
              </Link>
            )}
          </li>
        ))}
        {types.length > limit && (
          <li>
            <button
              type="button"
              onClick={() => setExpanded((v) => !v)}
              aria-expanded={expanded}
              aria-label={expanded ? 'Show fewer types' : `Show ${hidden} more semantic types`}
              className="rounded px-1 text-xs font-medium text-[#64518c] hover:underline focus:outline-none focus:ring-2 focus:ring-[#64518c]"
            >
              {expanded ? 'Show fewer types' : `+${hidden} more`}
            </button>
          </li>
        )}
      </ul>
    </div>
  )
}

/**
 * A dataset's details. `stickyTop`: where the section links stop when scrolling
 * (below a page's own header). `pageLink`: link to the dataset's own page.
 */
export default function DatasetDetail({ dataset, highlightTypes = NO_TYPES, onPickType, stickyTop = 0, pageLink = false }) {
  const rootRef = useRef(null)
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
  const years = datasetYears(dataset)
  const columnCount = Number(dataset.column_count) || dataset.profiler_metadata?.columns?.length || 0
  const facts = [
    rowCount !== null && `${fmt(rowCount)} ${rowCount === 1 ? 'row' : 'rows'}`,
    columnCount > 0 && `${fmt(columnCount)} ${columnCount === 1 ? 'column' : 'columns'}`,
    years && `Dates in the data: ${years}`,
  ].filter(Boolean)
  const showSpatial = (isLoadingProfile && tags.includes('spatial')) || hasSpatialCoverage
  const hasSemanticTypes = Array.isArray(dataset.stratyper_types) && dataset.stratyper_types.length > 0
  const sections = [
    ['about', 'About'],
    hasSemanticTypes && ['semantic', 'Semantic types'],
    columnCount > 0 && ['columns', 'Columns'],
    showSpatial && ['map', 'Map'],
    ['sample', 'Sample'],
  ].filter(Boolean)
  const goTo = (id) => rootRef.current?.querySelector(`[data-section="${id}"]`)?.scrollIntoView({ block: 'start', behavior: 'smooth' })
  // Sections stop below the section links.
  const section = { scrollMarginTop: stickyTop + 52 }

  return (
    <div className="space-y-5" ref={rootRef}>
      {/* Title (size), Download; View on <portal>; description */}
      <div>
        <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
          <h2 className="text-lg font-semibold text-slate-900">
            {dataset.title || dataset.name || dataset.id}
            {size && (
              <span className="ml-1.5 text-sm font-normal text-slate-500" title={datasetSizeTooltip(dataset)}>
                ({size})
              </span>
            )}
          </h2>
          <div className="flex shrink-0 items-center gap-2">
          {pageLink && datasetId && (
            <Link
              to={`/dataset/${encodeURIComponent(datasetId)}`}
              target="_blank"
              className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:border-[#64518c]/40 hover:text-[#56457a] focus:outline-none focus:ring-2 focus:ring-[#64518c] focus:ring-offset-2"
            >
              <Maximize2 className="h-3.5 w-3.5" aria-hidden="true" />
              Full page
            </Link>
          )}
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
        {facts.length > 0 && <p className="mt-1 text-sm text-slate-700">{facts.join(' · ')}</p>}
      </div>

      <nav
        aria-label="Dataset sections"
        style={{ top: stickyTop }}
        className="sticky z-20 -mx-4 flex gap-1 overflow-x-auto border-b border-slate-200 bg-white px-3 sm:-mx-6 sm:px-5"
      >
        {sections.map(([id, label]) => (
          <button
            key={id}
            type="button"
            onClick={() => goTo(id)}
            className="shrink-0 rounded px-2 py-2 text-sm font-medium text-slate-600 hover:text-[#64518c] focus:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[#64518c]"
          >
            {label}
          </button>
        ))}
      </nav>

      <div data-section="about" style={section}>
        <DatasetDescription
          dataset={dataset}
          source={descriptionSource}
          onSourceChange={setDescriptionSource}
        />
      </div>

      {tags.length > 0 && (
        <div>
          <h3 className="mb-2 text-sm font-medium text-slate-800">Data types</h3>
          <DataTypeTags dataset={dataset} />
        </div>
      )}

      {hasSemanticTypes && (
        <div data-section="semantic" style={section}>
          <SemanticTypes key={datasetId} types={dataset.stratyper_types} selectedTypes={highlightTypes} onPickType={onPickType} />
        </div>
      )}

      <div data-section="columns" style={section}>
        <ColumnList key={datasetId} dataset={dataset} limit={12} showHeading highlightTypes={highlightTypes} />
      </div>

      {/* Only when the profile found locations; hidden otherwise. */}
      {showSpatial && (
        <div data-section="map" style={section}>
          <h3 className="text-sm font-medium text-slate-800">Spatial</h3>
          {isLoadingProfile ? (
            <p className="mt-2 text-sm text-slate-500">Loading spatial coverage...</p>
          ) : (
            <SpatialCoverageMap key={datasetId} profile={profile} />
          )}
        </div>
      )}

      <div data-section="sample" style={section}>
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
          <DataProfileView key={datasetId} profile={profile} rows={sampleRows} headers={tableHeaders} />
        ) : (
          <p className="mt-2 text-sm text-slate-500">No sample rows were found in the stored profile.</p>
        )}
      </div>
    </div>
  )
}
