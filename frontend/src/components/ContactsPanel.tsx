import { Ban, Check, ExternalLink, Sheet, X } from 'lucide-react'
import { safeUrl } from '../links'
import { CopyButton } from './CopyButton'
import type { ContactMatch } from '../types'

const TYPE_LABELS: Record<string, string> = {
  hr_direct: 'HR',
  founder: 'Founder',
  careers: 'Careers inbox',
  contact: 'Contact inbox',
  general: 'General inbox',
}

interface Props {
  open: boolean
  contacts: ContactMatch[]
  draftId: string | null
  sheetUrl: string | null
  blocked: Record<string, boolean>
  onBlock: (email: string) => void
  onClose: () => void
}

export function ContactsPanel({ open, contacts, draftId, sheetUrl, blocked, onBlock, onClose }: Props) {
  const sheet = safeUrl(sheetUrl)

  return (
    <aside className={`contacts${open ? ' open' : ''}`} aria-label="Results">
      <div className="contacts-head">
        <h2>
          Results <span className="count">{contacts.length}</span>
        </h2>
        <button type="button" className="icon-btn only-medium" onClick={onClose} aria-label="Close results">
          <X size={18} />
        </button>
      </div>

      {(draftId || sheet) && (
        <div className="saved">
          {draftId && (
            <span>
              <Check size={14} /> {draftId.startsWith('local-') ? 'Draft saved in this app' : 'Draft saved in Gmail'}
            </span>
          )}
          {sheet && (
            <a href={sheet} target="_blank" rel="noreferrer">
              <Sheet size={14} /> Open Google Sheet
            </a>
          )}
        </div>
      )}

      <ul>
        {contacts.map((c, i) => {
          const email = c.email ?? ''
          const isBlocked = blocked[email.toLowerCase()]
          const linkedin = safeUrl(c.linkedin_url)
          const careers = safeUrl(c.career_page_url)
          const role = c.title || TYPE_LABELS[c.email_type ?? '']
          return (
            <li key={`${email}-${i}`} className={isBlocked ? 'blocked' : undefined}>
              <strong>{c.company_name || c.normalized_name}</strong>
              <span className="who">{[c.full_name, role].filter(Boolean).join(' · ')}</span>
              {email && (
                <div className="email-row">
                  <span className="email">{email}</span>
                  <CopyButton text={email} label={`Copy ${email}`} size={14} />
                  <button
                    type="button"
                    className="icon-btn"
                    disabled={isBlocked}
                    onClick={() => onBlock(email)}
                    aria-label={`Never email ${email}`}
                    title={isBlocked ? 'Blocked' : 'Never email this address'}
                  >
                    <Ban size={14} />
                  </button>
                </div>
              )}
              {(linkedin || careers) && (
                <div className="contact-links">
                  {linkedin && (
                    <a href={linkedin} target="_blank" rel="noreferrer">
                      LinkedIn <ExternalLink size={12} />
                    </a>
                  )}
                  {careers && (
                    <a href={careers} target="_blank" rel="noreferrer">
                      Careers page <ExternalLink size={12} />
                    </a>
                  )}
                </div>
              )}
            </li>
          )
        })}
      </ul>
    </aside>
  )
}
