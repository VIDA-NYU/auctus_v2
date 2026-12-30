/**
 * Natural-language queries in the results page URL.
 *
 * The URL keeps the query as typed (`q`) and, once it has been understood
 * (POST /api/v1/interpret), the result, so reloading or sharing the page shows
 * the same search without asking the LLM again:
 *
 * - `topic`: what is searched for (may equal `q`, or be "" for filters only);
 *   its presence means the query was already interpreted;
 * - `auto`:  the filters the interpretation set, e.g. "types,temporal_start,bbox"
 *            (their values are in the usual filter params);
 * - `place`: the name of the area used for `bbox`, for the summary line;
 * - `exact`: "1" when the user chose to search their exact words.
 */

export const FILTER_KEYS = ['source', 'types', 'temporal_start', 'temporal_end', 'bbox']
const LIST_KEYS = new Set(['source', 'types'])
const INTERPRETATION_PARAMS = ['topic', 'auto', 'place', 'exact']

/** The filter keys the interpretation set, from the URL. */
export function autoKeys(params) {
  return (params.get('auto') || '').split(',').filter((k) => FILTER_KEYS.includes(k))
}

// A manually edited date stays strict even when the other bound is inferred.
export function softFilterKeys(params) {
  return autoKeys(params).filter((k) => k === 'bbox' || k === 'temporal_start' || k === 'temporal_end')
}

/** Whether the query in the URL still has to be interpreted. */
export function needsInterpretation(params) {
  const q = (params.get('q') || '').trim()
  return Boolean(q) && !params.has('topic') && params.get('exact') !== '1'
}

/** The text to search for: the topic once interpreted, else the query as typed. */
export function searchKeywords(params) {
  if (params.get('exact') !== '1' && params.has('topic')) return params.get('topic')
  return params.get('q') || ''
}

function setFilter(params, key, value) {
  params.delete(key)
  if (value == null || value === '') return
  if (LIST_KEYS.has(key)) value.forEach((v) => params.append(key, v))
  else if (key === 'bbox') params.set(key, value.join(','))
  else params.set(key, value)
}

/** The URL after an interpretation (`result` from POST /api/v1/interpret). */
export function withInterpretation(params, result) {
  const next = new URLSearchParams(params)
  INTERPRETATION_PARAMS.forEach((p) => next.delete(p))
  if (!result?.interpreted) {
    // Searched as typed; marking it done keeps the page from asking again.
    next.set('topic', next.get('q') || '')
    return next
  }
  const keys = FILTER_KEYS.filter((k) => {
    // A new question can supply missing dates, but cannot overwrite manual ones.
    if (k.startsWith('temporal_') && params.has(k) && !autoKeys(params).includes(k)) return false
    return result.filters?.[k] != null
  })
  keys.forEach((k) => setFilter(next, k, result.filters[k]))
  next.set('topic', result.topic ?? '')
  if (keys.length) next.set('auto', keys.join(','))
  if (result.place?.name && keys.includes('bbox')) next.set('place', result.place.name)
  return next
}

/** The URL for searching the exact words: the interpretation and its filters removed. */
export function withExactWords(params) {
  const next = new URLSearchParams(params)
  autoKeys(params).forEach((k) => next.delete(k))
  INTERPRETATION_PARAMS.forEach((p) => next.delete(p))
  next.set('exact', '1')
  return next
}

/**
 * Carry the interpretation over to a new search from the search bar.
 *
 * `next` holds the new query and the filters as they are now. With a new query,
 * the filters the old one set are dropped (unless the user changed them, which
 * makes them the user's) and the query is interpreted again. With the same
 * query, the interpretation stays; a filter the user changed is no longer
 * listed as set by it.
 */
export function carryInterpretation(previous, next) {
  const sameValue = (k) => JSON.stringify(previous.getAll(k)) === JSON.stringify(next.getAll(k))
  const keys = autoKeys(previous)
  const sameQuery = (previous.get('q') || '') === (next.get('q') || '')

  if (!sameQuery) {
    keys.filter(sameValue).forEach((k) => next.delete(k))
    return next
  }
  if (previous.get('exact') === '1') {
    next.set('exact', '1')
    return next
  }
  if (previous.has('topic')) next.set('topic', previous.get('topic'))
  const still = keys.filter(sameValue)
  if (still.length) next.set('auto', still.join(','))
  if (still.includes('bbox') && previous.get('place')) next.set('place', previous.get('place'))
  return next
}
