export function displayTypes(types, aliases = {}) {
  return [...new Set((types || []).map(t => Object.hasOwn(aliases, t) ? aliases[t] : t))]
}

function normalize(text) {
  return String(text).toLowerCase().replace(/[^a-z0-9]/g, '')
}

export function matchingNames(query, aliases = {}) {
  const q = normalize(query)
  const matches = new Set(Object.entries(aliases).filter(([name]) => normalize(name).includes(q)).map(([, t]) => t))
  return type => !q || matches.has(type) || normalize(type).includes(q)
}
