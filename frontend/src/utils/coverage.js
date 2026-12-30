/** The dates a dataset's data covers, and how they compare with the dates searched for. */

const isDay = (iso) => /^\d{4}-\d{2}-\d{2}/.test(iso || '')

function formatDay(iso) {
  const d = new Date(`${iso.slice(0, 10)}T00:00:00Z`)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleDateString(undefined, { timeZone: 'UTC', dateStyle: 'medium' })
}

/** "2016 to 2018", "since 2020", "Mar 1, 2020 to Mar 31, 2020": whole years as years. */
export function formatPeriod(start, end) {
  const wholeYears = (!start || start.slice(5, 10) === '01-01') && (!end || end.slice(5, 10) === '12-31')
  const show = (iso) => (wholeYears ? iso.slice(0, 4) : formatDay(iso))
  if (start && end) return show(start) === show(end) ? show(start) : `${show(start)} to ${show(end)}`
  return start ? `Since ${show(start)}` : `Until ${show(end)}`
}

/** The years found in a dataset's data, e.g. "2007 to 2014", or null when unknown. */
export function datasetYears(dataset) {
  const { start, end } = dataset?.temporal_coverage || {}
  if (!isDay(start) || !isDay(end)) return null
  const [a, b] = [start.slice(0, 4), end.slice(0, 4)]
  return a === b ? a : `${a} to ${b}`
}

/** Whether a dataset's known dates are all outside the period searched for (either end may be missing). */
export function outsidePeriod(dataset, from, to) {
  const { start, end } = dataset?.temporal_coverage || {}
  if (!isDay(start) || !isDay(end)) return false
  return Boolean((from && end.slice(0, 10) < from) || (to && start.slice(0, 10) > to))
}
