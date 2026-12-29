import { FormEvent, KeyboardEvent, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ArrowUp, Menu, Users, X } from 'lucide-react'
import {
  ApiError,
  ChatPayload,
  disconnectGoogle,
  getGoogleOAuthStatus,
  getGoogleOAuthUrl,
  openOAuthConsentPopup,
  openThread,
  refreshGoogleToken,
  sendChatMessage,
  suppressEmail,
} from '../api'
import {
  listConversations,
  moveToTop,
  newConversationId,
  onListChange,
  removeConversation,
  titleFrom,
} from '../conversations'
import type { ChatResponse, GoogleOAuthStatus, Thread, ThreadResponse } from '../types'
import { ContactsPanel } from './ContactsPanel'
import { CopyButton } from './CopyButton'
import { InterruptCard } from './InterruptCard'
import { MessageText } from './MessageText'
import { Sidebar } from './Sidebar'

const SUGGESTIONS = [
  { title: 'Find HR at a company', prompt: 'Find HR for Stripe' },
  { title: 'Explore a city', prompt: 'Tech companies in Delhi NCR with HR contacts' },
  { title: 'Look for a role', prompt: 'Companies hiring React developers in Bengaluru' },
  { title: 'Write to someone', prompt: 'Find HR for Stripe and draft a cold email' },
]
const EMPTY: Thread = { messages: [], matches: [], interrupts: [], interruptId: null, draftId: null, sheetUrl: null }
const POLL_MS = 3000
const MAX_POLLS = 40

const isRefused = (err: unknown) => err instanceof ApiError && err.status === 401
const errorText = (err: unknown) =>
  err instanceof ApiError ? err.message : "Can't reach the server. Check your connection and try again."
const wait = (ms: number) => new Promise((resolve) => window.setTimeout(resolve, ms))

function without<T>(record: Record<string, T>, id: string): Record<string, T> {
  const { [id]: _, ...rest } = record
  return rest
}

const userTurns = (t: Pick<Thread, 'messages'>) => t.messages.filter((m) => m.role === 'user').length

const fromServer = (res: ChatResponse | ThreadResponse): Omit<Thread, 'messages'> => ({
  matches: res.matches,
  interrupts: res.interrupts,
  interruptId: res.interrupt_id,
  draftId: res.draft_id,
  sheetUrl: res.sheet_url,
})

/** The page shows a friendly note; the real reason goes to the browser console. */
function logTechnicalErrors(id: string, res: ChatResponse | ThreadResponse) {
  for (const error of res.technical_errors) console.error(`[JobHunter] ${id}: ${error}`)
}

interface Props {
  userId: string
  initialGoogle: GoogleOAuthStatus
  onLocked: () => void
  onSignOut?: () => void
}

export function Workspace({ userId, initialGoogle, onLocked, onSignOut }: Props) {
  const [links, setLinks] = useState(() => listConversations(userId))
  const [activeId, setActiveId] = useState(() => links[0]?.id ?? newConversationId())
  const [threads, setThreads] = useState<Record<string, Thread>>({})
  const [busy, setBusy] = useState<Record<string, true>>({})
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [inputs, setInputs] = useState<Record<string, string>>({})
  const [notice, setNotice] = useState<string | null>(null)
  const [google, setGoogle] = useState(initialGoogle)
  const [googleBusy, setGoogleBusy] = useState(false)
  const [blocked, setBlocked] = useState<Record<string, boolean>>({})
  const [menuOpen, setMenuOpen] = useState(false)
  const [contactsOpen, setContactsOpen] = useState(false)
  // The Google window calls back long after it was opened, so it needs the current value.
  const running = useRef(new Set<string>())
  const composer = useRef<HTMLTextAreaElement>(null)
  const bottom = useRef<HTMLDivElement>(null)

  const thread = threads[activeId]
  const { messages, matches, interrupts, interruptId, draftId, sheetUrl } = thread ?? EMPTY
  const listed = links.some((c) => c.id === activeId)
  const loading = listed && !thread
  const isBusy = Boolean(busy[activeId])
  const waiting = interrupts.length > 0
  const input = inputs[activeId] ?? ''
  const error = errors[activeId]
  const contacts = matches.filter((m) => m.email || m.company_id)
  const hasResults = contacts.length > 0 || Boolean(draftId || sheetUrl)

  useEffect(() => onListChange(userId, setLinks), [userId])

  useEffect(() => {
    bottom.current?.scrollIntoView({ block: 'end' })
  }, [activeId, messages.length, interruptId, isBusy, error])

  useLayoutEffect(() => {
    const box = composer.current
    if (!box) return
    box.style.height = 'auto'
    box.style.height = `${box.scrollHeight}px`
  }, [input])

  /** Runs one request for a conversation; false if one is already running there. */
  const exclusively = useCallback(
    async (id: string, work: () => Promise<void>): Promise<boolean> => {
      if (running.current.has(id)) return false
      running.current.add(id)
      setBusy((all) => ({ ...all, [id]: true }))
      setErrors((all) => without(all, id))
      try {
        await work()
      } catch (err) {
        if (isRefused(err)) onLocked()
        else setErrors((all) => ({ ...all, [id]: errorText(err) }))
      } finally {
        running.current.delete(id)
        setBusy((all) => without(all, id))
      }
      return true
    },
    [onLocked]
  )

  /** Shows what the server has, waiting for a reply that is still being worked on. */
  const load = useCallback(async (id: string): Promise<ThreadResponse | null> => {
    for (let i = 0; i < MAX_POLLS; i++) {
      const res = await openThread(id)
      setThreads((all) => ({ ...all, [id]: { ...fromServer(res), messages: res.messages } }))
      if (res.status !== 'running') {
        logTechnicalErrors(id, res)
        if (res.status === 'completed' && res.messages[res.messages.length - 1]?.role === 'user') {
          setErrors((all) => ({ ...all, [id]: 'This message got no reply. Please send it again.' }))
        }
        return res
      }
      await wait(POLL_MS)
    }
    setErrors((all) => ({ ...all, [id]: "The last request didn't finish. Please send it again." }))
    return null
  }, [])

  useEffect(() => {
    if (!loading || error) return
    void exclusively(activeId, async () => {
      await load(activeId)
    })
  }, [activeId, loading, error, exclusively, load])

  /** turns: how many messages the user has sent in this conversation, counting this one. */
  const request = (id: string, payload: ChatPayload, turns = 0) =>
    exclusively(id, async () => {
      try {
        const res = await sendChatMessage(id, payload)
        logTechnicalErrors(id, res)
        setThreads((all) => {
          const before = all[id]?.messages ?? []
          const after = res.reply ? [...before, { role: 'assistant' as const, text: res.reply }] : before
          return { ...all, [id]: { ...fromServer(res), messages: after } }
        })
      } catch (err) {
        if (isRefused(err)) throw err
        // The server may have done the work anyway, so show what it has, not what we last saw.
        const now = await load(id).catch(() => null)
        if (err instanceof ApiError && err.status === 409) return
        let arrived = false
        if (now) {
          arrived = 'message' in payload ? userTurns(now) >= turns : now.interrupt_id !== payload.interrupt_id
          const answered = now.interrupts.length > 0 || now.messages[now.messages.length - 1]?.role === 'assistant'
          if (arrived && answered) return
        } else {
          // We can't tell what the server has, so ask it again before anything else is sent.
          setThreads((all) => without(all, id))
        }
        if (!arrived && 'message' in payload) {
          setInputs((all) => ({ ...all, [id]: all[id] || payload.message }))
        }
        throw err
      }
    })

  const send = (text: string) => {
    const message = text.trim()
    if (!message || isBusy || waiting || loading) return
    setInputs((all) => without(all, activeId))
    setThreads((all) => {
      const current = all[activeId] ?? EMPTY
      return { ...all, [activeId]: { ...current, messages: [...current.messages, { role: 'user', text: message }] } }
    })
    setLinks(moveToTop(userId, { id: activeId, title: titleFrom(message) }))
    void request(activeId, { message }, userTurns({ messages }) + 1)
  }

  const loadGoogle = async () => {
    try {
      setGoogle(await getGoogleOAuthStatus())
    } catch (err) {
      if (isRefused(err)) onLocked()
      else setNotice(errorText(err))
    }
  }

  const startNew = () => {
    if (listed) setActiveId(newConversationId())
    setMenuOpen(false)
    setContactsOpen(false)
    composer.current?.focus()
  }

  const remove = (id: string) => {
    setLinks(removeConversation(userId, id))
    if (id === activeId) setActiveId(newConversationId())
  }

  const act = async (what: string, action: () => Promise<unknown>) => {
    setNotice(null)
    try {
      await action()
    } catch (err) {
      if (isRefused(err)) onLocked()
      else setNotice(`${what} ${errorText(err)}`)
    }
  }

  const changeGoogle = async (what: string, action: () => Promise<unknown>) => {
    setGoogleBusy(true)
    await act(what, action)
    await loadGoogle()
    setGoogleBusy(false)
  }

  const connectGoogle = () =>
    act("Google sign-in didn't open.", async () => {
      const { auth_url } = await getGoogleOAuthUrl('all')
      openOAuthConsentPopup(auth_url, (ok) => {
        if (!ok) setNotice("Google wasn't connected. You can try again.")
        void loadGoogle()
      })
    })

  const block = (email: string) =>
    act(`${email} was not blocked.`, async () => {
      await suppressEmail(email)
      setBlocked((all) => ({ ...all, [email.toLowerCase()]: true }))
    })

  const onSubmit = (e: FormEvent) => {
    e.preventDefault()
    send(input)
  }

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault()
      send(input)
    }
  }

  const closePanels = () => {
    setMenuOpen(false)
    setContactsOpen(false)
  }

  return (
    <div
      className={`app${hasResults ? ' with-contacts' : ''}`}
      onKeyDown={(e) => {
        if (e.key === 'Escape') closePanels()
      }}
    >
      <Sidebar
        open={menuOpen}
        conversations={links}
        activeId={activeId}
        google={google}
        googleBusy={googleBusy}
        onClose={closePanels}
        onNew={startNew}
        onSelect={(id) => {
          setActiveId(id)
          closePanels()
        }}
        onRemove={remove}
        onConnect={() => void connectGoogle()}
        onRefresh={() => void changeGoogle("Google access wasn't refreshed.", refreshGoogleToken)}
        onDisconnect={() => void changeGoogle("Google wasn't disconnected.", disconnectGoogle)}
        onSignOut={onSignOut}
      />
      {(menuOpen || contactsOpen) && (
        <button type="button" className="backdrop" aria-label="Close" onClick={closePanels} />
      )}

      <main className="chat">
        <header className="chat-head">
          <button type="button" className="icon-btn only-small" onClick={() => setMenuOpen(true)} aria-label="Open menu">
            <Menu size={20} />
          </button>
          <h1>{links.find((c) => c.id === activeId)?.title ?? 'New conversation'}</h1>
          {hasResults && (
            <button type="button" className="btn small only-medium" onClick={() => setContactsOpen(true)}>
              <Users size={15} /> Results ({contacts.length})
            </button>
          )}
        </header>

        {notice && (
          <div className="notice" role="alert">
            {notice}
            <button type="button" onClick={() => setNotice(null)} aria-label="Dismiss">
              <X size={16} />
            </button>
          </div>
        )}

        <div className="scroll">
          <div className="column">
            {!listed ? (
              <section className="welcome">
                <h2>Who do you want to reach?</h2>
                <p>Find HR contacts, explore companies, and write outreach emails. Type it any way you like; typos are fine.</p>
                <div className="suggestions">
                  {SUGGESTIONS.map((s) => (
                    <button key={s.title} type="button" onClick={() => send(s.prompt)}>
                      <strong>{s.title}</strong>
                      <span>{s.prompt}</span>
                    </button>
                  ))}
                </div>
              </section>
            ) : (
              <div className="messages" aria-live="polite">
                {messages.map((m, i) =>
                  m.role === 'user' ? (
                    <div key={i} className="message sent">
                      <div className="from-user">{m.text}</div>
                      <CopyButton text={m.text} label="Copy message" />
                    </div>
                  ) : (
                    <div key={i} className="message">
                      <MessageText text={m.text} />
                      <CopyButton text={m.text.replace(/^Note: /gm, '')} label="Copy reply" />
                    </div>
                  )
                )}
                {interrupts.map((interrupt, i) => (
                  <InterruptCard
                    key={`${interruptId}-${i}`}
                    id={`${interruptId}-${i}`}
                    interrupt={interrupt}
                    busy={isBusy}
                    onResume={async (resume) => {
                      await request(activeId, { resume, interrupt_id: interruptId })
                    }}
                    onOAuthCompleted={loadGoogle}
                  />
                ))}
                {isBusy && (
                  <div className="working">
                    <span />
                    <span />
                    <span />
                    <em>{loading ? 'Opening' : 'Working on it'}</em>
                  </div>
                )}
                {error && (
                  <div className="error" role="alert">
                    {error}
                    {loading && (
                      <button type="button" onClick={() => setErrors((all) => without(all, activeId))}>
                        Try again
                      </button>
                    )}
                  </div>
                )}
              </div>
            )}
            <div ref={bottom} />
          </div>
        </div>

        <form className="composer" onSubmit={onSubmit}>
          <div className="composer-box">
            <textarea
              ref={composer}
              rows={1}
              value={input}
              onChange={(e) => setInputs((all) => ({ ...all, [activeId]: e.target.value }))}
              onKeyDown={onKeyDown}
              disabled={waiting}
              placeholder={waiting ? 'Answer the question above to continue' : 'Ask for HR contacts, companies, or an email draft'}
              aria-label="Message"
            />
            <button type="submit" disabled={isBusy || waiting || loading || !input.trim()} aria-label="Send">
              <ArrowUp size={18} />
            </button>
          </div>
        </form>
      </main>

      {hasResults && (
        <ContactsPanel
          open={contactsOpen}
          contacts={contacts}
          draftId={draftId}
          sheetUrl={sheetUrl}
          blocked={blocked}
          onBlock={(email) => void block(email)}
          onClose={closePanels}
        />
      )}
    </div>
  )
}
