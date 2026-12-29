import { useState } from 'react'
import { useKept } from '../kept'
import { Check, ExternalLink, KeyRound, Mail, Sheet, X } from 'lucide-react'
import { API_BASE, openOAuthConsentPopup } from '../api'
import type {
  AskEmailContextInterrupt,
  BulkDraftItem,
  GoogleOAuthInterrupt,
  InterruptPayload,
  ManageSheetInterrupt,
  SaveBulkDraftsInterrupt,
  SaveDraftInterrupt,
} from '../types'

interface Props {
  /** Identifies this question, so typed answers survive switching conversation or a failed save. */
  id: string
  interrupt: InterruptPayload
  busy: boolean
  onResume: (payload: unknown) => Promise<void>
  onOAuthCompleted?: () => Promise<void>
}

export function InterruptCard({ id, interrupt, busy, onResume, onOAuthCompleted }: Props) {
  const action = String((interrupt as { action?: string }).action || '')
  const [oauthWaiting, setOauthWaiting] = useState(false)
  const [popupError, setPopupError] = useState<string | null>(null)

  const draftInit = action === 'save_email_draft' ? (interrupt as SaveDraftInterrupt) : null
  const [subject, setSubject] = useKept(`${id}:subject`, draftInit?.subject ?? '')
  const [body, setBody] = useKept(`${id}:body`, draftInit?.body ?? '')

  const contextInit =
    action === 'ask_email_context' ? (interrupt as AskEmailContextInterrupt) : null
  const bulkInit =
    action === 'save_bulk_email_drafts' ? (interrupt as SaveBulkDraftsInterrupt) : null
  const [tone, setTone] = useKept(`${id}:tone`, contextInit?.suggested_tones?.[0] ?? 'Cold Outreach')
  const [context, setContext] = useKept(`${id}:context`, '')
  const [bulkDrafts, setBulkDrafts] = useKept<BulkDraftItem[]>(
    `${id}:drafts`,
    bulkInit?.drafts?.map((d) => ({ ...d })) ?? []
  )

  const updateBulkDraft = (idx: number, field: 'subject' | 'body', value: string) => {
    setBulkDrafts(bulkDrafts.map((d, i) => (i === idx ? { ...d, [field]: value } : d)))
  }

  if (action === 'google_oauth_required') {
    const oauth = interrupt as GoogleOAuthInterrupt
    const consentUrl = oauth.auth_url || `${API_BASE}${oauth.start_url}`

    const handleOpenConsent = () => {
      setPopupError(null)
      setOauthWaiting(true)
      try {
        openOAuthConsentPopup(consentUrl, async (ok) => {
          setOauthWaiting(false)
          if (onOAuthCompleted) {
            await onOAuthCompleted()
          }
          if (ok) {
            await onResume({ oauth_completed: true })
          } else {
            setPopupError("Google wasn't connected. You can try again.")
          }
        })
      } catch (err) {
        setOauthWaiting(false)
        setPopupError(err instanceof Error ? err.message : 'Could not open consent popup')
      }
    }

    return (
      <div className="interrupt-card">
        <div className="interrupt-head">
          <KeyRound size={18} />
          <span>Google permission needed</span>
        </div>
        <p className="interrupt-desc">{oauth.reason || oauth.prompt}</p>
        {popupError && <p className="error-text">{popupError}</p>}
        <div className="interrupt-actions">
          <button
            type="button"
            className="btn primary"
            disabled={busy || oauthWaiting}
            onClick={handleOpenConsent}
          >
            <ExternalLink size={15} />
            {oauthWaiting ? 'Waiting for Google...' : 'Allow access'}
          </button>
          <a
            className="btn"
            href={consentUrl}
            target="_blank"
            rel="noreferrer"
          >
            Open in a new tab
          </a>
          <button
            type="button"
            className="btn"
            disabled={busy}
            onClick={() => onResume({ oauth_completed: true })}
          >
            <Check size={15} /> I've allowed it, continue
          </button>
          {oauth.allow_local_fallback && (
            <button
              type="button"
              className="btn quiet"
              disabled={busy}
              onClick={() => onResume({ fallback_local: true })}
            >
              Save in this app instead
            </button>
          )}
          <button
            type="button"
            className="btn quiet"
            disabled={busy}
            onClick={() => onResume({ cancelled: true })}
          >
            <X size={15} /> Cancel
          </button>
        </div>
      </div>
    )
  }

  if (action === 'save_email_draft' && draftInit) {
    return (
      <div className="interrupt-card">
        <div className="interrupt-head">
          <Mail size={18} />
          <span>Email to {draftInit.recipient_email}</span>
        </div>
        <label className="field-label">
          Subject
          <input
            className="input"
            value={subject}
            onChange={(e) => setSubject(e.target.value)}
            disabled={busy}
          />
        </label>
        <label className="field-label">
          Body
          <textarea
            className="textarea"
            rows={7}
            value={body}
            onChange={(e) => setBody(e.target.value)}
            disabled={busy}
          />
        </label>
        <div className="interrupt-actions">
          <button
            type="button"
            className="btn primary"
            disabled={busy}
            onClick={() => onResume({ approved: true, subject, body })}
          >
            <Check size={15} /> Save draft
          </button>
          <button
            type="button"
            className="btn quiet"
            disabled={busy}
            onClick={() => onResume({ approved: false })}
          >
            <X size={15} /> Don't save
          </button>
        </div>
      </div>
    )
  }

  if (action === 'ask_email_context' && contextInit) {
    const draftCount = contextInit.draft_count ?? contextInit.recipients?.length ?? 0
    return (
      <div className="interrupt-card">
        <div className="interrupt-head">
          <Mail size={18} />
          <span>
            {contextInit.bulk
              ? `Before I write ${draftCount} emails`
              : 'Before I write this email'}
          </span>
        </div>
        <p className="interrupt-desc">
          {contextInit.recipient_email && !contextInit.bulk
            ? `What should the email to ${contextInit.recipient_email} sound like?`
            : 'What should they sound like?'}
        </p>
        {contextInit.bulk && (contextInit.recipients?.length ?? 0) > 0 && (
          <div className="scope-chips">
            {contextInit.recipients!.map((r) => (
              <span key={r} className="chip">
                {r}
              </span>
            ))}
          </div>
        )}
        {contextInit.suggested_tones?.length > 0 && (
          <div className="tone-chips">
            {contextInit.suggested_tones.map((t) => (
              <button
                key={t}
                type="button"
                className={`tone-chip${tone === t ? ' active' : ''}`}
                disabled={busy}
                onClick={() => setTone(t)}
              >
                {t}
              </button>
            ))}
          </div>
        )}
        <label className="field-label">
          Tone
          <input
            className="input"
            value={tone}
            onChange={(e) => setTone(e.target.value)}
            disabled={busy}
            placeholder="e.g. Cold Outreach"
          />
        </label>
        <label className="field-label">
          The role, or anything I should mention (optional)
          <textarea
            className="textarea"
            rows={3}
            value={context}
            onChange={(e) => setContext(e.target.value)}
            disabled={busy}
            placeholder="e.g. Backend engineering role, referral ask, internship..."
          />
        </label>
        <div className="interrupt-actions">
          <button
            type="button"
            className="btn primary"
            disabled={busy}
            onClick={() =>
              onResume({ tone: tone.trim() || 'Cold Outreach', context: context.trim() })
            }
          >
            <Check size={15} /> Continue
          </button>
          <button
            type="button"
            className="btn quiet"
            disabled={busy}
            onClick={() => onResume({ cancelled: true })}
          >
            <X size={15} /> Cancel
          </button>
        </div>
      </div>
    )
  }

  if (action === 'save_bulk_email_drafts' && bulkInit) {
    const count = bulkInit.draft_count ?? bulkDrafts.length
    return (
      <div className="interrupt-card">
        <div className="interrupt-head">
          <Mail size={18} />
          <span>
            Review {count} email draft{count === 1 ? '' : 's'}
          </span>
        </div>
        <p className="interrupt-desc">Edit anything you like. Nothing is sent; they are only saved as drafts.</p>
        <div className="bulk-draft-list">
          {bulkDrafts.map((d, idx) => (
            <div key={`${d.recipient_email}-${idx}`} className="bulk-draft-item">
              <div className="bulk-draft-head">
                <strong>{d.company_name || 'Company'}</strong>
                <span className="bulk-draft-email">{d.recipient_email}</span>
              </div>
              <label className="field-label">
                Subject
                <input
                  className="input"
                  value={d.subject}
                  onChange={(e) => updateBulkDraft(idx, 'subject', e.target.value)}
                  disabled={busy}
                />
              </label>
              <label className="field-label">
                Body
                <textarea
                  className="textarea"
                  rows={5}
                  value={d.body}
                  onChange={(e) => updateBulkDraft(idx, 'body', e.target.value)}
                  disabled={busy}
                />
              </label>
            </div>
          ))}
        </div>
        <div className="interrupt-actions">
          <button
            type="button"
            className="btn primary"
            disabled={busy}
            onClick={() => onResume({ approved: true, drafts: bulkDrafts })}
          >
            <Check size={15} /> Save {bulkDrafts.length} draft
            {bulkDrafts.length === 1 ? '' : 's'}
          </button>
          <button
            type="button"
            className="btn quiet"
            disabled={busy}
            onClick={() => onResume({ approved: false })}
          >
            <X size={15} /> Don't save
          </button>
        </div>
      </div>
    )
  }

  if (action === 'manage_google_sheet') {
    const sheet = interrupt as ManageSheetInterrupt
    return (
      <div className="interrupt-card">
        <div className="interrupt-head">
          <Sheet size={18} />
          <span>Add {sheet.row_count} row{sheet.row_count === 1 ? '' : 's'} to your Google Sheet?</span>
        </div>
        {sheet.preview_rows?.length > 0 && (
          <div className="preview-table-wrap">
            <table className="preview-table">
              <thead>
                <tr>
                  <th>Company</th>
                  <th>Name</th>
                  <th>Email</th>
                  <th>Type</th>
                </tr>
              </thead>
              <tbody>
                {sheet.preview_rows.map((r, idx) => (
                  <tr key={idx}>
                    <td>{String(r[0] ?? '')}</td>
                    <td>{String(r[2] ?? '')}</td>
                    <td>{String(r[4] ?? '')}</td>
                    <td>{String(r[5] ?? '')}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <div className="interrupt-actions">
          <button
            type="button"
            className="btn primary"
            disabled={busy}
            onClick={() => onResume({ approved: true })}
          >
            <Check size={15} /> Add to sheet
          </button>
          <button
            type="button"
            className="btn quiet"
            disabled={busy}
            onClick={() => onResume({ approved: false })}
          >
            <X size={15} /> Don't save
          </button>
        </div>
      </div>
    )
  }

  return (
    <div className="interrupt-card">
      <div className="interrupt-head">Approve this step?</div>
      <pre className="json-pre">{JSON.stringify(interrupt, null, 2)}</pre>
      <div className="interrupt-actions">
        <button
          type="button"
          className="btn primary"
          disabled={busy}
          onClick={() => onResume({ approved: true })}
        >
          Approve
        </button>
        <button
          type="button"
          className="btn quiet"
          disabled={busy}
          onClick={() => onResume({ approved: false })}
        >
          Reject
        </button>
      </div>
    </div>
  )
}
