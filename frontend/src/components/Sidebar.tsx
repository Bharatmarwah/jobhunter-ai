import { Briefcase, ChevronDown, LogOut, Plus, RefreshCw, Trash2, UserPlus, X } from 'lucide-react'
import type { ConversationLink, GoogleOAuthStatus } from '../types'

interface Props {
  open: boolean
  conversations: ConversationLink[]
  activeId: string
  google: GoogleOAuthStatus
  googleBusy: boolean
  onClose: () => void
  onNew: () => void
  onSelect: (id: string) => void
  onRemove: (id: string) => void
  onConnect: () => void
  onRefresh: () => void
  onDisconnect: () => void
  /** Absent when the app runs on this computer without private links. */
  onSignOut?: () => void
}

export function Sidebar(props: Props) {
  const { conversations, activeId, google, googleBusy } = props
  return (
    <aside className={`sidebar${props.open ? ' open' : ''}`} aria-label="Conversations">
      <div className="sidebar-head">
        <span className="brand">
          <span className="brand-mark">
            <Briefcase size={16} />
          </span>
          JobHunter
        </span>
        <button type="button" className="icon-btn only-small" onClick={props.onClose} aria-label="Close menu">
          <X size={18} />
        </button>
      </div>

      <button type="button" className="btn new-conversation" onClick={props.onNew}>
        <Plus size={16} /> New conversation
      </button>

      <nav className="conversation-list">
        {conversations.length > 0 && <h2>Recent</h2>}
        {conversations.map((c) => (
          <div key={c.id} className={`conversation${c.id === activeId ? ' active' : ''}`}>
            <button
              type="button"
              className="conversation-open"
              aria-current={c.id === activeId ? 'true' : undefined}
              onClick={() => props.onSelect(c.id)}
            >
              {c.title}
            </button>
            <button
              type="button"
              className="icon-btn conversation-remove"
              onClick={() => props.onRemove(c.id)}
              aria-label={`Remove "${c.title}" from this list`}
              title="Remove from this list"
            >
              <Trash2 size={14} />
            </button>
          </div>
        ))}
      </nav>

      <div className="google-box">
        {google.connected ? (
          <details>
            <summary>
              <span className="dot ok" />
              <span className="google-account">{google.account_email || 'Google connected'}</span>
              <ChevronDown size={14} />
            </summary>
            <button type="button" disabled={googleBusy} onClick={props.onRefresh}>
              <RefreshCw size={14} /> Refresh access
            </button>
            <button type="button" disabled={googleBusy} onClick={props.onConnect}>
              <UserPlus size={14} /> Change account or permissions
            </button>
            <button type="button" disabled={googleBusy} onClick={props.onDisconnect}>
              <LogOut size={14} /> Disconnect
            </button>
          </details>
        ) : (
          <>
            <p>Connect Google to save Gmail drafts and update Sheets.</p>
            <button type="button" className="btn" disabled={googleBusy} onClick={props.onConnect}>
              {googleBusy ? 'Waiting for Google...' : 'Connect Google'}
            </button>
          </>
        )}
      </div>

      {props.onSignOut && (
        <div className="signed-in">
          <span>{google.user_id === 'default' ? 'Signed in' : `Signed in as ${google.user_id}`}</span>
          <button type="button" onClick={props.onSignOut}>
            Sign out
          </button>
        </div>
      )}
    </aside>
  )
}
