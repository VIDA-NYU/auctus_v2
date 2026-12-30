import { useEffect, useMemo, useRef, useState } from 'react'

/**
 * A column's distribution from the profiler's `plot`, drawn with Vega-Lite.
 * Hovering a bar shows what it covers (a value range, a date range, a value or
 * a word) and how many rows fall in it: all of the dataset's rows when the plot
 * says `computed_on: "all_rows"` (full-dataset profiles), else the profiled sample's.
 *
 * Plot types (atlas-profiler 0.1.0; older profiles have 10 plain bins):
 * - histogram_numerical:   [{ bin_start, bin_end, count }] equal bins over a range that
 *   leaves out outliers, counted in `below`/`above`; with `discrete: true`, one bar per
 *   integer value (bin_start = value - 0.5)
 * - histogram_temporal:    [{ date_start, date_end, count }] calendar bins of `step`
 *   `unit`s (hour, day, month, year; UTC, no "Z"), with `below`/`above` too
 * - histogram_categorical: [{ bin, count }]                 most frequent values
 * - histogram_text:        [{ bin, count }]                 most frequent words
 *
 * Vega is large, so it's loaded on first use (a separate chunk), not with the
 * search page. Each plot is drawn when it scrolls into view: some datasets have
 * hundreds of columns, and drawing them all at once freezes the page.
 */

const COLOR = '#64518c'
const HOVER_COLOR = '#f1ecf8'
const COUNT_TITLE = 'Rows in sample'
const ALL_ROWS_COUNT_TITLE = 'Rows'

const number = new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 })

function formatNumber(value) {
  const n = Number(value)
  if (!Number.isFinite(n)) return String(value)
  const abs = Math.abs(n)
  if (abs !== 0 && (abs >= 1e12 || abs < 0.01)) return n.toExponential(2)
  return number.format(n)
}

function parseUtc(value) {
  const text = String(value)
  return new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(text) ? text : `${text}Z`)
}

function formatDate(date, withTime) {
  if (Number.isNaN(date.getTime())) return '?'
  return withTime
    ? date.toLocaleString(undefined, { timeZone: 'UTC', dateStyle: 'medium', timeStyle: 'short' })
    : date.toLocaleDateString(undefined, { timeZone: 'UTC', dateStyle: 'medium' })
}

// How precisely to write a date for each calendar unit of a temporal histogram.
const UNIT_FORMATS = {
  year: { timeZone: 'UTC', year: 'numeric' },
  month: { timeZone: 'UTC', year: 'numeric', month: 'short' },
  day: { timeZone: 'UTC', dateStyle: 'medium' },
  hour: { timeZone: 'UTC', dateStyle: 'medium', timeStyle: 'short' },
}

/**
 * A calendar bin as text at its unit's precision: "Jun 2024" for one month,
 * "Jun 2024 – Aug 2024" for a quarter, "2020 – 2024" for five years. Bin ends are
 * exclusive, so the last moment inside the bin is used.
 */
function formatAtUnit(date, unit) {
  return Number.isNaN(date.getTime()) ? '?' : date.toLocaleString(undefined, UNIT_FORMATS[unit])
}

/** The last moment inside a bin whose end is exclusive. */
function lastMoment(end) {
  return new Date(end.getTime() - 1000)
}

function formatCalendarBin(start, end, unit) {
  const first = formatAtUnit(start, unit)
  const last = formatAtUnit(lastMoment(end), unit)
  return first === last ? first : `${first} – ${last}`
}

/** "26 below and 42 above this range not shown", or null. */
function outsideNote(plot, below, above) {
  const parts = []
  const b = Number(plot?.below) || 0
  const a = Number(plot?.above) || 0
  if (b) parts.push(`${number.format(b)} ${below}`)
  if (a) parts.push(`${number.format(a)} ${above}`)
  if (!parts.length) return null
  return `${parts.join(' and ')} ${b + a === 1 ? 'row' : 'rows'} not shown`
}

/**
 * The chart's data: `kind` "binned" (equal-width bins, drawn by index, with a
 * `range` label each) or "top" (values/words with counts), or null.
 */
function chartData(plot) {
  const data = Array.isArray(plot?.data) ? plot.data.filter((d) => d && Number.isFinite(Number(d.count))) : []
  if (!data.length) return null

  if (plot.type === 'histogram_numerical') {
    if (plot.discrete) {
      // One bar per integer value: bins are [value - 0.5, value + 0.5].
      const values = data.map((d) => Number(d.bin_start) + 0.5)
      return {
        kind: 'binned',
        rangeTitle: 'Value',
        rows: data.map((d, i) => ({ i, count: Number(d.count), range: formatNumber(values[i]) })),
        axis: [formatNumber(values[0]), formatNumber(values[values.length - 1])],
        note: outsideNote(plot, 'lower', 'higher'),
      }
    }
    return {
      kind: 'binned',
      rangeTitle: 'Values',
      rows: data.map((d, i) => ({
        i,
        count: Number(d.count),
        range: `${formatNumber(d.bin_start)} – ${formatNumber(d.bin_end)}`,
      })),
      axis: [formatNumber(data[0].bin_start), formatNumber(data[data.length - 1].bin_end)],
      note: outsideNote(plot, 'lower', 'higher'),
    }
  }

  if (plot.type === 'histogram_temporal') {
    const starts = data.map((d) => parseUtc(d.date_start))
    const ends = data.map((d) => parseUtc(d.date_end))
    const note = outsideNote(plot, 'earlier', 'later')

    // Calendar bins (atlas-profiler 0.1.0): write each at its unit's precision.
    if (UNIT_FORMATS[plot.unit]) {
      return {
        kind: 'binned',
        rangeTitle: 'Dates',
        rows: data.map((d, i) => ({ i, count: Number(d.count), range: formatCalendarBin(starts[i], ends[i], plot.unit) })),
        axis: [formatAtUnit(starts[0], plot.unit), formatAtUnit(lastMoment(ends[ends.length - 1]), plot.unit)],
        note,
      }
    }

    // Older profiles: 10 equal bins; times matter only when the range spans a few days.
    const span = ends[ends.length - 1] - starts[0]
    const withTime = Number.isFinite(span) && span < 3 * 24 * 3600 * 1000
    return {
      kind: 'binned',
      rangeTitle: 'Dates',
      rows: data.map((d, i) => ({
        i,
        count: Number(d.count),
        range: `${formatDate(starts[i], withTime)} – ${formatDate(ends[i], withTime)}`,
      })),
      axis: [formatDate(starts[0], false), formatDate(ends[ends.length - 1], false)],
      note,
    }
  }

  if (plot.type === 'histogram_categorical' || plot.type === 'histogram_text') {
    return {
      kind: 'top',
      label: plot.type === 'histogram_text' ? 'Top words' : 'Top values',
      valueTitle: plot.type === 'histogram_text' ? 'Word' : 'Value',
      rows: data.map((d) => ({ value: String(d.bin) || '(empty)', count: Number(d.count) })),
    }
  }

  return null
}

const BASE_CONFIG = {
  view: { stroke: null },
  axis: { labelFont: 'inherit', labelColor: '#475569', labelFontSize: 10 },
}

function binnedSpec(chart, width, height) {
  const n = chart.rows.length
  const max = Math.max(...chart.rows.map((d) => d.count), 1)
  const tooltip = [
    { field: 'range', type: 'nominal', title: chart.rangeTitle },
    { field: 'count', type: 'quantitative', title: chart.countTitle, format: ',' },
  ]
  const x = { field: 'i', type: 'quantitative', bin: { binned: true }, axis: null, scale: { domain: [0, n] } }
  return {
    $schema: 'https://vega.github.io/schema/vega-lite/v6.json',
    width,
    height,
    padding: 0,
    background: null,
    config: BASE_CONFIG,
    data: { values: chart.rows.map((d) => ({ ...d, i2: d.i + 1, full: max })) },
    layer: [
      // A full-height target per bin, so empty or short bins are easy to hover.
      {
        params: [{ name: 'hover', select: { type: 'point', on: 'pointerover', clear: 'pointerout' } }],
        mark: { type: 'bar', binSpacing: 1, cursor: 'default' },
        encoding: {
          x,
          x2: { field: 'i2' },
          y: { field: 'full', type: 'quantitative', axis: null, scale: { domain: [0, max] } },
          color: { value: HOVER_COLOR },
          opacity: { condition: { param: 'hover', empty: false, value: 1 }, value: 0 },
          tooltip,
        },
      },
      {
        // No cornerRadiusEnd here: it makes Vega-Lite draw binned bars with zero width.
        mark: { type: 'bar', binSpacing: 1, color: COLOR, cursor: 'default' },
        encoding: {
          x,
          x2: { field: 'i2' },
          y: { field: 'count', type: 'quantitative', axis: null, scale: { domain: [0, max] } },
          tooltip,
        },
      },
    ],
  }
}

function topSpec(chart, width) {
  return {
    $schema: 'https://vega.github.io/schema/vega-lite/v6.json',
    width: 'container',
    height: { step: 15 },
    // Room for the first letters of the labels, which Vega otherwise clips.
    padding: { left: 6, top: 0, right: 0, bottom: 0 },
    background: null,
    autosize: { type: 'fit-x', contains: 'padding' },
    config: { ...BASE_CONFIG, axisY: { labelLimit: Math.round(width * 0.45), labelPadding: 4 } },
    data: { values: chart.rows },
    mark: { type: 'bar', color: COLOR, cornerRadiusEnd: 2, cursor: 'default' },
    encoding: {
      y: { field: 'value', type: 'nominal', sort: '-x', title: null, axis: { ticks: false, domain: false } },
      x: { field: 'count', type: 'quantitative', axis: null },
      tooltip: [
        { field: 'value', type: 'nominal', title: chart.valueTitle },
        { field: 'count', type: 'quantitative', title: chart.countTitle, format: ',' },
      ],
    },
  }
}

/**
 * @param {object} plot - a profiler column's `plot`
 * @param {number} width - in px
 * @param {number} height - in px, for binned plots (top values/words use one row each)
 */
export default function ColumnHistogram({ plot, width = 160, height = 56 }) {
  const chart = useMemo(() => {
    const data = chartData(plot)
    return data && { ...data, countTitle: plot.computed_on === 'all_rows' ? ALL_ROWS_COUNT_TITLE : COUNT_TITLE }
  }, [plot])
  const ref = useRef(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    const el = ref.current
    if (!chart || !el) return undefined
    let cancelled = false
    let result = null
    const spec = chart.kind === 'binned' ? binnedSpec(chart, width, height) : topSpec(chart, width)

    const draw = () =>
      import('vega-embed')
        .then(({ default: embed }) => {
          if (cancelled) return null
          return embed(el, spec, { actions: false, renderer: 'svg', tooltip: { theme: 'light' } })
        })
        .then((res) => {
          if (cancelled) res?.finalize()
          else result = res
        })
        .catch(() => {
          if (!cancelled) setFailed(true)
        })

    const observer = new IntersectionObserver((entries) => {
      if (!entries.some((entry) => entry.isIntersecting)) return
      observer.disconnect()
      draw()
    })
    observer.observe(el)

    return () => {
      cancelled = true
      observer.disconnect()
      result?.finalize()
    }
  }, [chart, width, height])

  if (!chart || failed) return <p className="text-xs text-slate-400">No plot</p>

  if (chart.kind === 'top') {
    return (
      <div style={{ width }}>
        <p className="text-[10px] uppercase tracking-wide text-slate-400">{chart.label}</p>
        <div ref={ref} style={{ width, minHeight: chart.rows.length * 15 }} />
      </div>
    )
  }

  return (
    <div style={{ width }}>
      <div ref={ref} style={{ width, height }} />
      <div className="mt-0.5 flex justify-between gap-2 text-[10px] leading-3 text-slate-400">
        <span className="truncate">{chart.axis[0]}</span>
        <span className="truncate text-right">{chart.axis[1]}</span>
      </div>
      {chart.note && (
        <p className="mt-0.5 text-[10px] leading-3 text-amber-700" title="Outliers outside the plotted range">
          {chart.note}
        </p>
      )}
    </div>
  )
}
