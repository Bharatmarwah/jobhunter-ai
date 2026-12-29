import type { ChatResponse, GoogleOAuthStatus, ThreadResponse } from './types'

export const API_BASE = (import.meta.env.VITE_API_BASE_URL ?? 'http://localhost:8000').replace(/\/$/, '')

const ACCESS_KEY = 'jh_access_key'

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message) // Shown to the user, so always in plain words.
  }
}

async function apiFetch<T>(
  path: string,
  options: RequestInit = {},
  key = localStorage.getItem(ACCESS_KEY)
): Promise<T> {
  const request = `[JobHunter] ${options.method ?? 'GET'} ${path}`
  const res = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...(key ? { Authorization: `Bearer ${key}` } : {}),
      ...(options.headers ?? {}),
    },
  }).catch((err: unknown) => {
    console.error(`${request} got no answer:`, err)
    throw err
  })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) {
    if (res.status !== 401) console.error(`${request} failed with HTTP ${res.status}:`, data?.detail ?? res.statusText)
    // Only refusals are written for the user; a server failure can hold technical text.
    const readable = res.status < 500 && typeof data?.detail === 'string'
    throw new ApiError(readable ? data.detail : 'Something went wrong. Please try again in a moment.', res.status)
  }
  return data as T
}

/** The key in a private link (#key=...), which is then taken out of the address bar. */
export function keyFromLink(): string | null {
  const key = new URLSearchParams(window.location.hash.slice(1)).get('key')?.trim()
  if (!key) return null
  window.history.replaceState(null, '', window.location.pathname + window.location.search)
  return key
}

export function hasKey(): boolean {
  return localStorage.getItem(ACCESS_KEY) !== null
}

export function keepKey(key: string): void {
  localStorage.setItem(ACCESS_KEY, key)
}

export function forgetKey(): void {
  localStorage.removeItem(ACCESS_KEY)
}

/** Who a key belongs to, without signing in with it. */
export function whoIs(key: string): Promise<GoogleOAuthStatus> {
  return apiFetch('/auth/google/status', {}, key)
}

export function openThread(threadId: string): Promise<ThreadResponse> {
  return apiFetch(`/chat/${encodeURIComponent(threadId)}`)
}

export type ChatPayload = { message: string } | { resume: unknown; interrupt_id: string | null }

export function sendChatMessage(threadId: string, payload: ChatPayload): Promise<ChatResponse> {
  return apiFetch(`/chat/${encodeURIComponent(threadId)}`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function getGoogleOAuthStatus(): Promise<GoogleOAuthStatus> {
  return apiFetch('/auth/google/status')
}

export function getGoogleOAuthUrl(
  scopePreset: 'gmail' | 'sheets' | 'all' = 'all'
): Promise<{ auth_url: string; user_id: string; scope_preset: string }> {
  return apiFetch(`/auth/google/url?scope_preset=${encodeURIComponent(scopePreset)}&force_consent=true`)
}

export function refreshGoogleToken(): Promise<GoogleOAuthStatus & { status: string }> {
  return apiFetch<GoogleOAuthStatus & { status: string }>('/auth/google/refresh', { method: 'POST' }).catch((err) => {
    if (err instanceof ApiError && err.status === 409) {
      throw new ApiError('Disconnect Google, then connect it again.', err.status)
    }
    throw err
  })
}

export function disconnectGoogle(): Promise<{ status: string; was_connected: boolean }> {
  return apiFetch('/auth/google/disconnect', { method: 'POST' })
}

export function suppressEmail(email: string, reason = 'user_suppressed'): Promise<{ status: string }> {
  return apiFetch('/suppressions', {
    method: 'POST',
    body: JSON.stringify({ email, reason, source_file: 'frontend_ui' }),
  })
}

/** Google returns the popup to our API, so only that origin may report the result. */
function callbackOrigin(authUrl: string): string {
  const redirectUri = new URL(authUrl, window.location.href).searchParams.get('redirect_uri')
  return new URL(redirectUri ?? (API_BASE || window.location.href)).origin
}

export function openOAuthConsentPopup(
  authUrl: string,
  onComplete: (ok: boolean) => void
): () => void {
  const width = 520
  const height = 640
  const left = Math.max(0, window.screenX + (window.outerWidth - width) / 2)
  const top = Math.max(0, window.screenY + (window.outerHeight - height) / 2)
  const popup = window.open(
    authUrl,
    'jobhunter_google_oauth',
    `width=${width},height=${height},left=${left},top=${top},resizable=yes,scrollbars=yes`
  )

  const trustedOrigin = callbackOrigin(authUrl)
  let finished = false
  const cleanup = () => {
    window.removeEventListener('message', handleMessage)
    window.clearInterval(pollTimer)
  }

  const finish = (ok: boolean) => {
    if (finished) return
    finished = true
    cleanup()
    onComplete(ok)
  }

  const handleMessage = (event: MessageEvent) => {
    if (event.origin === trustedOrigin && event.data?.type === 'google_oauth_complete') {
      if (!event.data.ok) console.error('[JobHunter] Google sign-in failed:', event.data.error)
      finish(Boolean(event.data.ok))
    }
  }

  window.addEventListener('message', handleMessage)

  const pollTimer = window.setInterval(() => {
    if (popup && popup.closed) {
      finish(true)
    }
  }, 500)

  if (!popup) {
    cleanup()
    console.error('[JobHunter] The browser blocked the Google sign-in window.')
    throw new ApiError('Your browser blocked the Google window. Allow pop-ups for this page and try again.', 0)
  }

  return cleanup
}
