import type { ConversationLink } from './types'

const MAX_LISTED = 50

// One list per user, so people who share a browser do not see each other's conversations.
const listKey = (userId: string) => `jh_conversations:${userId}`

export const newConversationId = () => `thread-${crypto.randomUUID()}`

export function listConversations(userId: string): ConversationLink[] {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(listKey(userId)) ?? '[]')
    return Array.isArray(saved) ? saved.filter((c) => typeof c?.id === 'string' && typeof c?.title === 'string') : []
  } catch {
    return []
  }
}

// Both changes start from what is stored now, because another tab may have changed it.
export function moveToTop(userId: string, link: ConversationLink): ConversationLink[] {
  const others = listConversations(userId)
  const title = others.find((c) => c.id === link.id)?.title ?? link.title
  return store(userId, [{ id: link.id, title }, ...others.filter((c) => c.id !== link.id)])
}

export function removeConversation(userId: string, id: string): ConversationLink[] {
  return store(userId, listConversations(userId).filter((c) => c.id !== id))
}

function store(userId: string, list: ConversationLink[]): ConversationLink[] {
  const kept = list.slice(0, MAX_LISTED)
  try {
    localStorage.setItem(listKey(userId), JSON.stringify(kept))
  } catch {
    // Storage is full or blocked; the list still works until the page closes.
  }
  return kept
}

/** Calls back when another tab changes the list. */
export function onListChange(userId: string, callback: (list: ConversationLink[]) => void): () => void {
  const listener = (e: StorageEvent) => {
    if (e.key === listKey(userId)) callback(listConversations(userId))
  }
  window.addEventListener('storage', listener)
  return () => window.removeEventListener('storage', listener)
}

export function titleFrom(text: string): string {
  const oneLine = text.replace(/\s+/g, ' ').trim()
  return oneLine.length > 60 ? `${oneLine.slice(0, 57)}...` : oneLine
}
