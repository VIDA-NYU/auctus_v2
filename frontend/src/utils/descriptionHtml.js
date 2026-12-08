import DOMPurify from 'dompurify'

// Descriptions come straight from the data portals and may contain HTML
// (links, bold text, lists) or bare URLs. Keep only simple formatting and
// safe links; everything else is stripped.
const ALLOWED_TAGS = ['a', 'b', 'strong', 'i', 'em', 'u', 'br', 'p', 'ul', 'ol', 'li']
const ALLOWED_ATTR = ['href']
const SAFE_HREF = /^(https?:|mailto:)/i
// A bare URL, without trailing punctuation that usually ends the sentence.
const BARE_URL = /https?:\/\/[^\s<>"']+[^\s<>"'.,;:!?)\]]/g

function linkifyTextNodes(root) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  const textNodes = []
  while (walker.nextNode()) {
    if (!walker.currentNode.parentElement?.closest('a')) textNodes.push(walker.currentNode)
  }

  for (const node of textNodes) {
    const text = node.nodeValue
    BARE_URL.lastIndex = 0
    if (!BARE_URL.test(text)) continue

    const fragment = document.createDocumentFragment()
    let last = 0
    BARE_URL.lastIndex = 0
    for (const match of text.matchAll(BARE_URL)) {
      fragment.append(text.slice(last, match.index))
      const a = document.createElement('a')
      a.setAttribute('href', match[0])
      a.textContent = match[0]
      fragment.append(a)
      last = match.index + match[0].length
    }
    fragment.append(text.slice(last))
    node.replaceWith(fragment)
  }
}

/**
 * Turn a portal description into safe HTML: allowed tags only, bare URLs made
 * into links, and every link opening in a new tab.
 */
export function descriptionToHtml(description) {
  if (!description) return ''

  const container = document.createElement('div')
  container.append(
    DOMPurify.sanitize(String(description), { ALLOWED_TAGS, ALLOWED_ATTR, RETURN_DOM_FRAGMENT: true }),
  )
  linkifyTextNodes(container)

  for (const a of container.querySelectorAll('a')) {
    const href = a.getAttribute('href') || ''
    if (!SAFE_HREF.test(href.trim())) {
      a.replaceWith(...a.childNodes)
      continue
    }
    a.setAttribute('target', '_blank')
    a.setAttribute('rel', 'noopener noreferrer')
  }

  return container.innerHTML
}
