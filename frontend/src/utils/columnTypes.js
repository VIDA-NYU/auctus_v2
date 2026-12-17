/**
 * Column types for display, from the profiler's `structural_type` and
 * `semantic_types` (schema.org / D3M URIs) in `profiler_metadata.columns`.
 */

const SCHEMA = 'http://schema.org/'
const MISSING_DATA = 'https://metadata.datadrivendiscovery.org/types/MissingData'

const SPATIAL_TYPES = new Set([
  `${SCHEMA}latitude`,
  `${SCHEMA}longitude`,
  `${SCHEMA}GeoCoordinates`,
  `${SCHEMA}GeoShape`,
  `${SCHEMA}address`,
  `${SCHEMA}AdministrativeArea`,
])

/**
 * Kinds, in priority order: a column gets the first kind that matches, so a
 * numeric latitude is "spatial" and an integer ID is "identifier".
 * `label` is shown in tooltips; ColumnList maps each id to an icon.
 */
export const COLUMN_KINDS = {
  spatial: { label: 'Spatial' },
  temporal: { label: 'Date/time' },
  identifier: { label: 'Identifier' },
  boolean: { label: 'Boolean' },
  categorical: { label: 'Categorical' },
  numeric: { label: 'Numeric' },
  text: { label: 'Text' },
  empty: { label: 'Empty (no values in the sample)' },
  unknown: { label: 'Type unknown' },
}

/** The kind id of a profiler column. */
export function columnKind(column) {
  const structural = column?.structural_type
  const semantic = new Set(Array.isArray(column?.semantic_types) ? column.semantic_types : [])
  const has = (type) => semantic.has(`${SCHEMA}${type}`)

  if (structural === `${SCHEMA}GeoCoordinates` || structural === `${SCHEMA}GeoShape`) return 'spatial'
  if ([...semantic].some((t) => SPATIAL_TYPES.has(t))) return 'spatial'
  if (has('DateTime')) return 'temporal'
  if (has('identifier')) return 'identifier'
  if (has('Boolean')) return 'boolean'
  if (has('Enumeration')) return 'categorical'
  if (structural === `${SCHEMA}Integer` || structural === `${SCHEMA}Float`) return 'numeric'
  if (structural === `${SCHEMA}Text`) return 'text'
  if (structural === MISSING_DATA) return 'empty'
  return 'unknown'
}

/** "Integer", "DateTime", … from a type URI. */
function typeName(uri) {
  if (uri === MISSING_DATA) return 'MissingData'
  return String(uri).split(/[/#]/).pop()
}

/** Tooltip text for a column: its kind plus the raw profiler types. */
export function columnTooltip(column) {
  const kind = COLUMN_KINDS[column.kind]?.label || 'Column'
  const types = [column.structural_type, ...(column.semantic_types || [])].filter(Boolean).map(typeName)
  const unique = [...new Set(types)]
  const text = unique.length ? `${column.name}\n${kind} (${unique.join(', ')})` : `${column.name}\n${kind}`
  const semantic = column.stratyper_types || []
  return semantic.length ? `${text}\nSemantic type: ${semantic.join(', ')}` : text
}

/**
 * A dataset's columns as `{ name, kind, structural_type, semantic_types,
 * stratyper_types }` (`stratyper_types`: semantic types from StraTyper).
 * Uses the profile's columns; when profiling failed, falls back to the column
 * names in `attribute_keywords` (which then holds just the portal's headers),
 * with kind "unknown".
 */
export function datasetColumns(dataset) {
  const pm = dataset?.profiler_metadata
  if (!pm || typeof pm !== 'object') return []

  const columns = Array.isArray(pm.columns) ? pm.columns.filter((c) => c && c.name != null) : []
  if (columns.length) {
    return columns.map((c) => ({
      name: String(c.name).trim() || '(unnamed)',
      kind: columnKind(c),
      structural_type: c.structural_type,
      semantic_types: c.semantic_types,
      stratyper_types: Array.isArray(c.stratyper_types) ? c.stratyper_types : [],
    }))
  }

  const names = Array.isArray(pm.attribute_keywords) ? pm.attribute_keywords : []
  return names.map((name) => ({ name: String(name).trim() || '(unnamed)', kind: 'unknown' }))
}
