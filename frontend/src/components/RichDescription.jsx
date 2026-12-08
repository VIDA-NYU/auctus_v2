import { useMemo } from 'react'
import { descriptionToHtml } from '../utils/descriptionHtml'

const LINK_STYLES =
  '[&_a]:text-[#64518c] [&_a]:underline [&_a]:break-words hover:[&_a]:text-[#4b3d6a] ' +
  '[&_ul]:list-disc [&_ul]:pl-5 [&_ol]:list-decimal [&_ol]:pl-5 [&_p+p]:mt-2'

/**
 * A dataset description from a portal, with its links clickable.
 * Clicking a link doesn't trigger click handlers around it (e.g. selecting
 * the dataset in the results list).
 */
export default function RichDescription({ text, className = '', ref }) {
  const html = useMemo(() => descriptionToHtml(text), [text])

  return (
    <div
      ref={ref}
      className={`${LINK_STYLES} ${className}`}
      onClick={(e) => {
        if (e.target.closest('a')) e.stopPropagation()
      }}
      onKeyPress={(e) => {
        if (e.target.closest('a')) e.stopPropagation()
      }}
      dangerouslySetInnerHTML={{ __html: html }}
    />
  )
}
