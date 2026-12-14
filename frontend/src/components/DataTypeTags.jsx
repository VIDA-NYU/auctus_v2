import { DATA_TYPE_ICONS } from './kindIcons'

/**
 * A dataset's data types (`types`: "spatial", "temporal", "numerical",
 * "categorical") as tags, each with its own color and icon, always in the
 * same order, so they're easy to tell apart when scanning results. The label
 * stays on each tag, so the color isn't the only cue.
 */

const ORDER = ['spatial', 'temporal', 'numerical', 'categorical']

// Soft but distinct tones: green, sand, blue, mauve.
// Full class names so Tailwind keeps them.
const STYLES = {
  spatial: 'border-[#b9dccd] bg-[#e9f5ef] text-[#2c5f4d]',
  temporal: 'border-[#ecd6a6] bg-[#fbf3e2] text-[#6e5320]',
  numerical: 'border-[#c0d3ea] bg-[#ebf2fa] text-[#2f4d70]',
  categorical: 'border-[#e2c8e2] bg-[#f8eef8] text-[#64406a]',
}
const OTHER_STYLE = 'border-slate-200 bg-slate-50 text-slate-700'

const ICON_STYLES = {
  spatial: 'text-[#3f8a6e]',
  temporal: 'text-[#b0842f]',
  numerical: 'text-[#4b78a8]',
  categorical: 'text-[#9a5f9b]',
}

/** The dataset's types, deduplicated, known ones first in a fixed order. */
function datasetTypes(dataset) {
  const types = [...new Set([].concat(dataset?.types || dataset?.dataType || []).filter(Boolean).map(String))]
  const rank = (t) => (ORDER.includes(t) ? ORDER.indexOf(t) : ORDER.length)
  return types.sort((a, b) => rank(a) - rank(b) || a.localeCompare(b))
}

export default function DataTypeTags({ dataset, className = '' }) {
  const types = datasetTypes(dataset)
  if (!types.length) return null

  return (
    <ul className={`flex flex-wrap items-center gap-2 ${className}`} aria-label="Data types">
      {types.map((t) => {
        const Icon = DATA_TYPE_ICONS[t]
        return (
          <li
            key={t}
            className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium ${STYLES[t] || OTHER_STYLE}`}
          >
            {Icon && <Icon className={`h-3.5 w-3.5 ${ICON_STYLES[t]}`} aria-hidden="true" />}
            {t.charAt(0).toUpperCase() + t.slice(1)}
          </li>
        )
      })}
    </ul>
  )
}
