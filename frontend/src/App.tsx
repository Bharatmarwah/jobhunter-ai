import { useCallback, useEffect, useState } from 'react'
import { Lock, PlugZap } from 'lucide-react'
import { ApiError, forgetKey, getGoogleOAuthStatus, hasKey, keepKey, keyFromLink, whoIs } from './api'
import { Workspace } from './components/Workspace'
import type { GoogleOAuthStatus } from './types'

type Gate =
  | { state: 'checking' }
  | { state: 'locked' }
  | { state: 'offline' }
  | { state: 'open'; google: GoogleOAuthStatus }

const refused = (err: unknown) => err instanceof ApiError && err.status === 401

async function currentUser(): Promise<GoogleOAuthStatus | null> {
  try {
    return await getGoogleOAuthStatus()
  } catch (err) {
    if (refused(err)) return null
    throw err
  }
}

/** Signs in with a private link, but never swaps a working account without asking. */
async function signIn(key: string | null): Promise<GoogleOAuthStatus | null> {
  const current = await currentUser()
  if (!key) return current
  let next: GoogleOAuthStatus
  try {
    next = await whoIs(key)
  } catch (err) {
    if (refused(err)) return current
    throw err
  }
  const switching = current && hasKey() && current.user_id !== next.user_id
  if (switching && !window.confirm(`You are signed in as ${current.user_id}. Switch to ${next.user_id}?`)) {
    return current
  }
  keepKey(key)
  return next
}

/** Shows nothing private until the server has said who this is. */
export default function App() {
  const [gate, setGate] = useState<Gate>({ state: 'checking' })
  // Read during the first render: effects run twice in development, and the link is used up once.
  const [linkKey, setLinkKey] = useState(keyFromLink)

  const check = useCallback(async (key: string | null) => {
    try {
      const google = await signIn(key)
      setGate(google ? { state: 'open', google } : { state: 'locked' })
    } catch {
      setGate({ state: 'offline' })
    }
  }, [])

  useEffect(() => {
    void check(linkKey)
  }, [check, linkKey])

  useEffect(() => {
    // Opening a private link in a tab that already shows the app only changes the hash.
    const onHash = () => {
      const key = keyFromLink()
      if (key) setLinkKey(key)
    }
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  if (gate.state === 'open') {
    const { google } = gate
    return (
      <Workspace
        key={google.user_id}
        userId={google.user_id ?? 'default'}
        initialGoogle={google}
        onLocked={() => setGate({ state: 'locked' })}
        onSignOut={
          hasKey()
            ? () => {
                forgetKey()
                setLinkKey(null)
                setGate({ state: 'locked' })
              }
            : undefined
        }
      />
    )
  }
  if (gate.state === 'checking') return null
  return (
    <main className="gate">
      {gate.state === 'locked' ? (
        <>
          <Lock size={28} />
          <h1>Open your private link</h1>
          <p>This page opens from the full private link you were given. Open it once on this device and you stay signed in.</p>
        </>
      ) : (
        <>
          <PlugZap size={28} />
          <h1>Can't reach the app</h1>
          <p>The server isn't answering. It may be restarting, or the connection may have dropped.</p>
          <button type="button" className="btn primary" onClick={() => void check(linkKey)}>
            Try again
          </button>
        </>
      )}
    </main>
  )
}
