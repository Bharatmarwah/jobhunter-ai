export interface ContactMatch {
  company_id?: number;
  company_name?: string;
  normalized_name?: string;
  normalized_domain?: string;
  website?: string;
  career_page_url?: string;
  region?: string;
  email?: string;
  full_name?: string;
  title?: string;
  email_type?: string;
  linkedin_url?: string;
  source?: string;
  confidence?: number;
  match_tier?: string;
}

export interface GoogleOAuthInterrupt {
  action: 'google_oauth_required';
  provider: 'google';
  user_id: string;
  scope_preset: 'gmail' | 'sheets' | 'all' | string;
  required_scopes: string[];
  auth_url: string | null;
  start_url: string;
  allow_local_fallback: boolean;
  reason?: string;
  prompt: string;
}

export interface SaveDraftInterrupt {
  action: 'save_email_draft';
  recipient_email: string;
  subject: string;
  body: string;
  existing_draft_id?: string | null;
  prompt: string;
}

export interface ManageSheetInterrupt {
  action: 'manage_google_sheet';
  existing_sheet_id?: string | null;
  row_count: number;
  preview_rows: unknown[][];
  prompt: string;
}

export interface AskEmailContextInterrupt {
  action: 'ask_email_context';
  prompt: string;
  suggested_tones: string[];
  recipient_email?: string | null;
  company_name?: string | null;
  bulk?: boolean;
  draft_count?: number;
  recipients?: string[];
}

export interface BulkDraftItem {
  recipient_email: string;
  company_name?: string | null;
  contact_name?: string | null;
  subject: string;
  body: string;
}

export interface SaveBulkDraftsInterrupt {
  action: 'save_bulk_email_drafts';
  draft_count: number;
  recipients: string[];
  drafts: BulkDraftItem[];
  prompt: string;
}

export interface CreatedDraft {
  recipient_email: string;
  company_name?: string | null;
  contact_name?: string | null;
  subject?: string | null;
  body?: string | null;
  draft_id?: string | null;
  provider?: string | null;
  status?: string | null;
}

export type InterruptPayload =
  | GoogleOAuthInterrupt
  | SaveDraftInterrupt
  | ManageSheetInterrupt
  | AskEmailContextInterrupt
  | SaveBulkDraftsInterrupt
  | Record<string, unknown>;

export interface ChatResponse {
  status: 'completed' | 'interrupted';
  thread_id: string;
  interrupts: InterruptPayload[];
  intents: string[];
  reply: string | null;
  matches: ContactMatch[];
  draft_id: string | null;
  drafts?: CreatedDraft[];
  sheet_id: string | null;
  sheet_url: string | null;
  interrupt_id: string | null;
  /** What went wrong behind the scenes. For the console, never for the page. */
  technical_errors: string[];
}

export interface GoogleOAuthStatus {
  connected: boolean;
  user_id?: string;
  oauth_configured?: boolean;
  account_email?: string | null;
  scopes?: string[];
  expires_at?: string | null;
  has_refresh_token?: boolean;
  access_token_valid?: boolean;
  updated_at?: string | null;
}

export interface ChatMessageItem {
  role: 'user' | 'assistant';
  text: string;
}

/** A conversation as the server has it. */
export interface ThreadResponse extends Omit<ChatResponse, 'status'> {
  status: 'completed' | 'interrupted' | 'running';
  messages: ChatMessageItem[];
}

/** What is on screen for one conversation. */
export interface Thread {
  messages: ChatMessageItem[];
  matches: ContactMatch[];
  interrupts: InterruptPayload[];
  interruptId: string | null;
  draftId: string | null;
  sheetUrl: string | null;
}

/** An entry in the sidebar. The conversation itself stays on the server. */
export interface ConversationLink {
  id: string;
  title: string;
}
