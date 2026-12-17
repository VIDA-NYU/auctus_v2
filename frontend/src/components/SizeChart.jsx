import { useLayoutEffect, useRef, useState } from 'react'
import { formatBytes } from '../utils/format'

// Bar color: the Auctus purple, a little more saturated so it reads as a color
// and not gray (checked for contrast against the white card).
const BAR_COLOR = '#6a4fa8'
const BAR_HOVER_COLOR = '#56457a'

const PLOT_HEIGHT = 152
// The top margin leaves room for the tooltip above the bars and their counts;
// the bottom one for the range labels, flat or tilted.
const MARGIN = { top: 66, right: 4, left: 4 }
const BOTTOM_FLAT = 36
const BOTTOM_TILTED = 66
const BAR_WIDTH = 24
const CORNER = 4
// Range labels are tilted by this angle when they don't fit side by side.
const TILT_DEGREES = 40
// Approximate width of a character of the 11px labels, to tell whether they fit.
const CHAR_WIDTH = 6.3
const TOOLTIP_HALF_WIDTH = 80

/** 950 -> "950", 1000 -> "1K", 2500000 -> "2.5M". */
function compact(n) {
  return new Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 1 }).format(n)
}

/** Bytes as [number, unit] in decimal units, as formatBytes: 100000 -> ["100", "KB"]. */
function byteParts(bytes) {
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let n = bytes
  let i = 0
  while (n >= 1000 && i < units.length - 1) {
    n /= 1000
    i += 1
  }
  return [compact(n), units[i]]
}

/** 100000 -> "100 KB". */
function bytesLabel(bytes) {
  return byteParts(bytes).join(' ')
}

/**
 * A range's label. Ranges are [from, to): with `wholeNumbers` the end is shown
 * inclusive (6 to 11 -> "6–10"), otherwise as is (1,000 to 10,000 -> "1K–10K").
 * With `bytes`, sizes in bytes ("10–100 KB", "100 KB–1 MB").
 */
function rangeLabel({ from, to }, { wholeNumbers = false, bytes = false } = {}) {
  const format = bytes ? bytesLabel : compact
  if (to == null) return `${format(from)}+`
  if (!from) return `<${format(to)}`
  const end = format(wholeNumbers ? to - 1 : to)
  // "10–100 KB": the unit once when both ends have the same one.
  const start = bytes && byteParts(from)[1] === byteParts(to)[1] ? byteParts(from)[0] : format(from)
  return `${start}–${end}`
}

/** A column with a 4px rounded top and a square base on the baseline. */
function columnPath(x, y, width, height) {
  const r = Math.min(CORNER, height / 2, width / 2)
  const bottom = y + height
  return `M${x},${bottom} V${y + r} Q${x},${y} ${x + r},${y} H${x + width - r} Q${x + width},${y} ${x + width},${y + r} V${bottom} Z`
}

/** "27%", or "<1%" for a share that rounds to 0. */
function percent(part, whole) {
  if (!whole || !part) return '0%'
  const value = Math.round((part / whole) * 100)
  return value === 0 ? '<1%' : `${value}%`
}

/**
 * How many datasets fall in each size range (rows, columns or bytes), as
 * columns, each labeled with its count; hover or focus one for its share.
 *
 * `sizes`: {ranges: [{from, to, datasets}], median, unknown} from
 * /api/v1/statistics; `unit`: "rows" or "columns", or none with `bytes`
 * (sizes in bytes, shown as KB, MB, ...).
 */
export default function SizeChart({ title, unit, sizes, wholeNumbers = false, bytes = false, className = '' }) {
  const [active, setActive] = useState(null)
  const [width, setWidth] = useState(480)
  const containerRef = useRef(null)

  // Draw at the chart's real width, so the text keeps its size on small screens.
  useLayoutEffect(() => {
    const element = containerRef.current
    if (!element) return
    const observer = new ResizeObserver(([entry]) => setWidth(Math.max(240, Math.round(entry.contentRect.width))))
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  const ranges = sizes?.ranges || []
  const counted = ranges.reduce((sum, r) => sum + r.datasets, 0)
  const max = Math.max(1, ...ranges.map((r) => r.datasets))
  const plotWidth = width - MARGIN.left - MARGIN.right
  const plotHeight = PLOT_HEIGHT
  const slot = plotWidth / Math.max(1, ranges.length)
  const label = (range) => rangeLabel(range, { wholeNumbers, bytes })
  // Tilt the labels when the longest one doesn't fit under its column.
  const longest = Math.max(0, ...ranges.map((range) => label(range).length)) * CHAR_WIDTH
  const tilted = longest > slot - 8
  const height = MARGIN.top + plotHeight + (tilted ? BOTTOM_TILTED : BOTTOM_FLAT)
  const baseline = MARGIN.top + plotHeight
  const centerOf = (i) => MARGIN.left + slot * i + slot / 2
  const rangeName = (range) => (bytes ? label(range) : `${label(range)} ${unit}`)

  // Keep the tooltip inside the card: centered on its column, unless that
  // column is near an edge.
  const tooltipStyle = (i) => {
    const center = centerOf(i)
    if (center < TOOLTIP_HALF_WIDTH) return { left: 0 }
    if (center > width - TOOLTIP_HALF_WIDTH) return { right: 0 }
    return { left: center, transform: 'translateX(-50%)' }
  }

  return (
    <figure className={`rounded-2xl border border-slate-200 bg-white p-4 sm:p-5 ${className}`}>
      <figcaption>
        <h3 className="text-sm font-semibold text-slate-900">{title}</h3>
        <p className="mt-0.5 text-sm text-slate-600">
          {sizes?.median != null ? (
            <>
              Median:{' '}
              <span className="font-medium tabular-nums text-slate-900">
                {bytes ? formatBytes(sizes.median) : sizes.median.toLocaleString()}
              </span>
              {!bytes && ` ${unit}`}
            </>
          ) : (
            'No sizes known yet'
          )}
        </p>
      </figcaption>

      <div ref={containerRef} className="relative mt-1">
        <svg width={width} height={height} className="block max-w-full overflow-visible" aria-hidden="true">
          <line x1={MARGIN.left} x2={width - MARGIN.right} y1={baseline} y2={baseline} stroke="#e2e8f0" strokeWidth="1" />
          {ranges.map((range, i) => {
            const barHeight = range.datasets ? Math.max(2, (range.datasets / max) * plotHeight) : 0
            const center = centerOf(i)
            const isActive = active === i
            return (
              <g
                key={`${range.from}-${range.to}`}
                tabIndex={0}
                onMouseEnter={() => setActive(i)}
                onMouseLeave={() => setActive(null)}
                onFocus={() => setActive(i)}
                onBlur={() => setActive(null)}
                className="cursor-default outline-none"
              >
                {/* Hit target: the whole slot, not only the column. */}
                <rect x={MARGIN.left + slot * i} y={MARGIN.top - 20} width={slot} height={height - MARGIN.top + 20} fill="transparent" />
                {barHeight > 0 && (
                  <path
                    d={columnPath(center - BAR_WIDTH / 2, baseline - barHeight, BAR_WIDTH, barHeight)}
                    fill={isActive ? BAR_HOVER_COLOR : BAR_COLOR}
                  />
                )}
                <text x={center} y={baseline - barHeight - 6} textAnchor="middle" className="fill-slate-700 text-[11px] font-medium tabular-nums">
                  {range.datasets.toLocaleString()}
                </text>
                <text
                  x={tilted ? center + 4 : center}
                  y={baseline + (tilted ? 12 : 16)}
                  textAnchor={tilted ? 'end' : 'middle'}
                  transform={tilted ? `rotate(-${TILT_DEGREES} ${center + 4} ${baseline + 12})` : undefined}
                  className={`pointer-events-none text-[11px] tabular-nums ${isActive ? 'fill-slate-900' : 'fill-slate-500'}`}
                >
                  {label(range)}
                </text>
              </g>
            )
          })}
        </svg>

        {active != null && ranges[active] && (
          <div
            className="pointer-events-none absolute top-0 z-10 whitespace-nowrap rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs shadow-md"
            style={tooltipStyle(active)}
          >
            <p className="font-medium text-slate-900">
              {rangeName(ranges[active])}
            </p>
            <p className="text-slate-600">
              <span className="tabular-nums">{ranges[active].datasets.toLocaleString()}</span> datasets (
              {percent(ranges[active].datasets, counted)})
            </p>
          </div>
        )}
      </div>

      {sizes?.unknown > 0 && (
        <p className="mt-2 text-xs text-slate-500">
          {sizes.unknown.toLocaleString()} {sizes.unknown === 1 ? 'dataset' : 'datasets'} with an unknown{' '}
          {bytes ? 'size' : `number of ${unit}`} {sizes.unknown === 1 ? 'is' : 'are'} not shown.
        </p>
      )}

      <table className="sr-only">
        <caption>{title}</caption>
        <thead>
          <tr>
            <th scope="col">{bytes ? 'Size' : `Number of ${unit}`}</th>
            <th scope="col">Datasets</th>
          </tr>
        </thead>
        <tbody>
          {ranges.map((range) => (
            <tr key={`${range.from}-${range.to}`}>
              <td>{label(range)}</td>
              <td>{range.datasets}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </figure>
  )
}
