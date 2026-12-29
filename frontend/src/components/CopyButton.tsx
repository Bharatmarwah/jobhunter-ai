import { useEffect, useState } from 'react'
import { Check, Copy, X } from 'lucide-react'

type Outcome = 'copied' | 'failed'

/** Copies text and shows for a moment whether it worked. */
export function CopyButton({ text, label, size = 15 }: { text: string; label: string; size?: number }) {
  const [outcome, setOutcome] = useState<Outcome | null>(null)

  useEffect(() => {
    if (!outcome) return
    const timer = window.setTimeout(() => setOutcome(null), 1500)
    return () => window.clearTimeout(timer)
  }, [outcome])

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text)
      setOutcome('copied')
    } catch (err) {
      console.error('[JobHunter] Copy failed:', err)
      setOutcome('failed')
    }
  }

  const status = outcome === 'copied' ? 'Copied' : outcome === 'failed' ? "Couldn't copy" : null
  const Icon = outcome === 'copied' ? Check : outcome === 'failed' ? X : Copy
  return (
    <button type="button" className="icon-btn copy-btn" onClick={() => void copy()} aria-label={status ?? label} title={status ?? label}>
      <Icon size={size} />
    </button>
  )
}
