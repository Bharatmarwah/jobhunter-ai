import type { ReactNode } from 'react'
import { safeUrl } from '../links'

const TITLED_LINK = /^(.*\S) \((https?:\/\/\S+)\)$/
const LINK_OR_EMAIL = /(https?:\/\/[^\s<>]+[^\s<>.,;:!?)]|[\w.+-]+@[\w-]+(?:\.[\w-]+)+)/g

function inline(text: string): ReactNode {
  const titled = TITLED_LINK.exec(text)
  const titledUrl = titled && safeUrl(titled[2])
  if (titled && titledUrl) {
    // Page titles are written by the site, so always show where the link really goes.
    return (
      <>
        <a href={titledUrl} target="_blank" rel="noreferrer">
          {titled[1]}
        </a>{' '}
        <span className="host">{new URL(titledUrl).hostname}</span>
      </>
    )
  }
  return text.split(LINK_OR_EMAIL).map((part, i) => {
    if (i % 2 === 0) return part
    const url = safeUrl(part)
    return (
      <a key={i} href={url ?? `mailto:${part}`} target={url ? '_blank' : undefined} rel="noreferrer">
        {part}
      </a>
    )
  })
}

/** Shows a reply's paragraphs, "- " lists, links and notes. Never renders HTML from it. */
export function MessageText({ text }: { text: string }) {
  const blocks: { list: boolean; lines: string[] }[] = []
  for (const line of text.split('\n')) {
    const list = line.startsWith('- ')
    const last = blocks[blocks.length - 1]
    if (last && last.list === list) last.lines.push(line)
    else blocks.push({ list, lines: [line] })
  }
  return (
    <div className="message-text">
      {blocks.map((block, i) =>
        block.list ? (
          <ul key={i}>
            {block.lines.map((line, j) => (
              <li key={j}>{inline(line.slice(2))}</li>
            ))}
          </ul>
        ) : (
          block.lines
            .filter((line) => line.trim())
            .map((line, j) => (
              <p key={`${i}-${j}`} className={line.startsWith('Note: ') ? 'note' : undefined}>
                {inline(line.replace(/^Note: /, ''))}
              </p>
            ))
        )
      )}
    </div>
  )
}
