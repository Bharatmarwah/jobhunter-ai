# Agent workflow

How JobHunter's agents turn a message into contacts, email drafts and spreadsheet rows. This describes the code as it is today. For setup and the API, see the [README](README.md).

## Contents

1. [At a glance](#1-at-a-glance)
2. [Architecture](#2-architecture)
3. [Agents and responsibilities](#3-agents-and-responsibilities)
4. [Request lifecycle](#4-request-lifecycle)
5. [Understanding the message](#5-understanding-the-message)
6. [Validation, queueing and routing](#6-validation-queueing-and-routing)
7. [The workers](#7-the-workers)
8. [State and context flow](#8-state-and-context-flow)
9. [Tools](#9-tools)
10. [Human approval](#10-human-approval)
11. [Memory](#11-memory)
12. [Decision reference](#12-decision-reference)
13. [Errors and fallbacks](#13-errors-and-fallbacks)
14. [End-to-end example](#14-end-to-end-example)
15. [Current limits](#15-current-limits)
16. [Source map](#16-source-map)

---

## 1. At a glance

JobHunter is a **supervisor with three workers**, built as one LangGraph `StateGraph`. The LLM does two jobs only: it **reads the message** and **writes emails**. Everything else, including routing and every tool call, is decided by ordinary code.

| Question | Answer |
|---|---|
| Orchestration | One master graph with three compiled subgraphs |
| Intent classification | Gemini returns JSON, code checks it, and regex rules take over if the LLM fails |
| Routing | A task queue (`pending_tasks`) and conditional edges, in code |
| Tool calling | Graph nodes call Python functions directly. The LLM is **not** given tools to choose from |
| Agent-to-agent messages | None. Workers share state and always return to the supervisor |
| Task execution | One task at a time. Bulk drafting runs in parallel inside one task |
| Human in the loop | LangGraph `interrupt()` at four kinds of step: tone, draft, sheet and Google consent |
| Short-term memory | `AgentState`, checkpointed in PostgreSQL per conversation |
| Long-term memory | PostgreSQL tables for contacts, blocks and OAuth tokens. No vector store or user profile |

## 2. Architecture

This is the topology of the compiled master graph. Each worker is a subgraph, shown in [section 7](#7-the-workers).

```mermaid
flowchart TD
    START([START]) --> IC["intent_classification"]
    IC -->|"only 'general'"| RESP["respond"]
    IC -->|"anything else"| VC["validation_check"]
    VC -->|"something is missing"| ASK["ask_clarification"]
    VC -->|"valid"| D{"dispatch"}

    D -->|"lookup_hr or<br/>discover_companies"| RW["research_worker"]
    D -->|"draft_email"| EW["email_worker"]
    D -->|"manage_sheet"| SW["sheet_worker"]
    D -->|"queue empty<br/>or 'general'"| RESP

    RW --> D
    EW --> D
    SW --> D

    ASK --> FIN([END])
    RESP --> FIN

    classDef sup fill:#0f766e,stroke:#0b5a54,color:#ffffff
    classDef wrk fill:#4338ca,stroke:#312e81,color:#ffffff
    class IC,VC,ASK,D,RESP sup
    class RW,EW,SW wrk
```

The graph is built once at startup by `build_master_graph()` and shared by all requests. Each request supplies its own `thread_id` and `user_id` through LangGraph's `config`, so neither is stored in the state.

## 3. Agents and responsibilities

| Agent | Handles | Responsibility | Uses the LLM? |
|---|---|---|---|
| **Supervisor** | Every message | Reads and checks the message, validates it, queues tasks, routes them and writes the final reply | Yes, to read the message |
| **Research worker** | `lookup_hr`, `discover_companies` | Searches the database, falls back to web and enrichment services, checks and saves contacts | No |
| **Email worker** | `draft_email` | Picks recipients, asks for tone, writes drafts, gets approval and saves them | Yes, to write emails |
| **Sheet worker** | `manage_sheet` | Gets Google access, collects rows, gets approval and syncs the sheet | No |

The supervisor isn't a single prompt. It is five nodes: `intent_classification`, `validation_check`, `ask_clarification`, `dispatch` and `respond`. The final reply is assembled by code from the state, not written by the LLM.

## 4. Request lifecycle

Each turn uses `POST /chat/{thread_id}`. The body has either a new `message` or a `resume` value that answers a paused step.

```mermaid
sequenceDiagram
    actor U as User
    participant W as React app
    participant A as FastAPI
    participant G as Master graph
    participant P as PostgreSQL

    U->>W: Types a message
    W->>A: POST /chat/{thread_id} with message
    A->>A: Authenticate and build the thread key
    A->>G: ainvoke(HumanMessage, config)
    G->>P: Load the conversation's checkpoint
    loop Until the queue is empty or a step pauses
        G->>G: dispatch, then one worker
        G->>P: Save a checkpoint after each step
    end
    alt A step needs the user
        G-->>A: Interrupt payload
        A-->>W: status interrupted, with interrupt_id
        W-->>U: Shows a card
        U->>W: Answers
        W->>A: POST with resume and interrupt_id
        A->>A: Check that this step is still pending
        A->>G: ainvoke(Command(resume), config)
        G->>P: Load the checkpoint and continue
    end
    G-->>A: Final state
    A->>P: Check the block list, to leave blocked contacts out
    A-->>W: reply, matches, drafts, sheet
    W-->>U: Shows the reply
```

- **Thread key.** The local user `default` uses the plain `thread_id`. Other users get `user_id/thread_id`. A `thread_id` can't contain `/`, so nobody can address another user's conversation.
- **Reopening.** `GET /chat/{thread_id}` returns the messages, the results and any pending step from the checkpoint.
- **No streaming.** The API answers when the graph finishes or pauses.

## 5. Understanding the message

### Intents

| Intent | Meaning | Order |
|---|---|:-:|
| `lookup_hr` | Contacts at one named company | 0 |
| `discover_companies` | Companies, their contacts or jobs, by place, industry, role or tag | 0 |
| `draft_email` | Write a new email or change the current draft | 1 |
| `manage_sheet` | Put contacts in a Google Sheet | 2 |
| `general` | Greetings, questions about the assistant, anything else | 3 |

One message can have several intents. They are sorted by this order, so research always runs before drafting, and drafting before the sheet.

### How a message is read

```mermaid
flowchart TD
    M["User message, exactly as typed"] --> RULES["Rules:<br/>_rule_based_classify"]
    M --> LLM["Gemini:<br/>read_message"]
    CTX["Short context from earlier turns"] --> LLM
    LLM --> OK{"Valid JSON with a<br/>known intent?"}
    OK -->|"yes"| USE["Use the LLM's reading"]
    OK -->|"no, error or no key"| FB["Use the rules' reading"]
    RULES --> FB
    USE --> CHECK["Check names, places, domains<br/>and addresses against the text"]
    FB --> CHECK
    CHECK --> ADJ["Adjust intents"]
    ADJ --> OUT["intents, entities,<br/>pending_tasks"]

    classDef llm fill:#7c3aed,stroke:#5b21b6,color:#ffffff
    class LLM llm
```

The LLM gets the message as typed plus a short context: the previous user message (up to 500 characters), the question the assistant just asked, the company under discussion, how many contacts were found, and whether a draft exists. It never gets the full history or any web page text.

### The LLM's answer is checked

The LLM may fix spelling, but it can't introduce a company, address, domain, place or tag. `planner.py` and `intent_classification` apply these checks:

| Field | Accepted only if |
|---|---|
| Company | The quoted words are in this message or the previous one, or the name closely matches words there. An unconfirmed name triggers a question, unless it is the company already being discussed. In a discovery request it is ignored instead. |
| Initials | If the user typed initials such as "TCS", the database is searched for them first, and for the full name only if nothing is found. |
| Website domain | It was typed in the current message. This matters because the domain decides which emails may be saved. |
| Email address | It was typed in the current message. |
| Place | The user wrote it, allowing for typos and old names such as Bangalore. Otherwise it is ignored, and discovery results carry a note. |
| Tag | It is `yc` or `entry_level`, and the text has matching words. |
| Result filter | It is `tech` or `ai`. |

Roles and the number of companies (50 at most) are used without being compared with the text. The result filter is only checked against its two allowed values.

### Adjustments made by code

- *"HR in Delhi"* names no company, so `lookup_hr` becomes `discover_companies`.
- *"Email Stripe"* gets a `lookup_hr` first, so the draft goes to that company's contacts and not to earlier ones.
- A request counts as a **revision** only if a draft exists and the message isn't about another company or address.

### When the LLM isn't available

With no API key, on an error, or if the JSON has no known intent, `_rule_based_classify` takes over. It uses regular expressions for companies, cities, roles, counts, revisions and references such as "them" or "the ones you found", and corrects common typos.

These rules also run when the LLM works, but only to help in three places: finding a typed email address, catching a domain the LLM missed, and detecting "for all of them".

## 6. Validation, queueing and routing

**Validation** checks that each intent has what it needs. If anything is missing, `ask_clarification` replies with a question and the turn ends. The user's next message is then read together with that question.

| Intent | Needs one of |
|---|---|
| `lookup_hr` | Company name or domain |
| `discover_companies` | Region, tag, role or result filter |
| `draft_email` | A known address or draft, or a research task in the same message |
| `manage_sheet` | Earlier results or a sheet, or a research task in the same message |

**Dispatch** takes the first item from `pending_tasks`, stores it in `current_task` and `next_intent`, and a conditional edge picks the worker. Every worker returns to `dispatch`, so the loop runs until the queue is empty.

A task that fails or is cancelled doesn't stop the ones after it. If the user cancels an email, a queued sheet update still runs.

## 7. The workers

### 7.1 Research worker

```mermaid
flowchart TD
    N["normalize"] --> DB["db_lookup"]
    DB -->|"lookup_hr: has an email<br/>and is fresh"| E1([END])
    DB -->|"discover: enough companies"| E1
    DB -->|"lookup_hr: missing or old"| FE["fallback_enrich"]
    DB -->|"discover: too few"| WS["web_search"]
    WS --> FE
    FE --> V["verify_and_dedupe"]
    V --> UP["upsert_db"]
    UP --> E2([END])
```

| Node | What it does |
|---|---|
| `normalize` | Cleans the company name, domain and region. Ignores a job board's domain unless the board is the company itself. |
| `db_lookup` | Searches PostgreSQL and decides whether the result is good enough. |
| `web_search` | Discovery only. Searches the web for up to 6 pages. |
| `fallback_enrich` | Collects candidate emails from enrichment services, search snippets and scraped pages. |
| `verify_and_dedupe` | Drops malformed, masked, blocked and repeated addresses. |
| `upsert_db` | Applies the saving policy, stores accepted contacts and adds them to the results. |

**Company lookup** tries three tiers and stops at the first with results: exact domain, exact normalised name, then `pg_trgm` similarity. The similarity threshold is 0.4 for a single word of five or more letters and 0.5 otherwise. HR contacts come first, then founders, careers inboxes and contact inboxes. In the similarity tier, the closest company name comes first.

**A lookup goes to the web** if there is no email, if the top contact hasn't been checked for `CONTACT_TTL_DAYS`, or if the user's message has a word such as "latest", "live" or "online". It then tries, in order:

1. The enrichment service, for up to 5 contacts.
2. If that finds nothing, a web search for up to 5 pages, reading emails from the snippets.
3. If the snippets have none and Firecrawl is set up, the top 2 pages, stopping at the first with an email.

**Discovery** looks for `target_count` companies (10 by default, 50 at most) with up to 3 contacts each. It tells the user whenever it has to widen the search:

- If a developer role has too few matches, it adds similar software companies.
- If nothing matches the role but a place or tag was given, it lists companies there without the role.
- With a `tech` or `ai` filter, known matches come first, then companies with no industry recorded.

It goes to the web if the exact search found too few companies (even if similar ones filled the list), if the user asked for contacts and too few companies have an email, or if the message has a word such as "latest" or "live". That work is limited:

1. Up to 3 known companies without an email are enriched. If that finds nothing and Firecrawl is set up, their careers page is read.
2. At most 5 search results are checked, skipping job boards. Emails come from the snippet or, if it has none, from enriching the company that owns the site.

**Saving policy.** Contacts found on the web pass through [`email_policy.py`](src/email_policy.py) before they are stored:

```mermaid
flowchart LR
    C["Candidate email"] --> B{"Blocked?"}
    B -->|"yes"| X["Dropped"]
    B -->|"no"| F{"Placeholder or<br/>free mail?"}
    F -->|"yes"| Q[("import_quarantine")]
    F -->|"no"| D{"On the company's<br/>own domain?"}
    D -->|"no or unknown"| Q
    D -->|"yes"| MX{"Domain has an<br/>MX record?"}
    MX -->|"no or lookup failed"| Q
    MX -->|"yes"| S[("contacts<br/>as 'unverified'")]
```

The company's domain comes from the database, from the user's message or, in discovery, from the site that owns the page. It is never guessed from the email. The user is told how many addresses were rejected.

### 7.2 Email worker

```mermaid
flowchart TD
    EC["ensure_contact"] -->|"no recipient<br/>or blocked"| X1([END])
    EC -->|"no tone, context or draft yet"| AC["ask_context_and_tone<br/>PAUSE"]
    EC -->|"tone, context or<br/>draft exists"| GP["generate_preview<br/>LLM"]
    AC -->|"cancelled"| X1
    AC -->|"answered"| GP
    GP --> AP["approve_preview<br/>PAUSE"]
    AP -->|"rejected"| X2([END])
    AP -->|"approved, maybe edited"| DE["draft_email_node<br/>may PAUSE for Google"]
    DE --> X2

    classDef pause fill:#b45309,stroke:#78350f,color:#ffffff
    class AC,AP,DE pause
```

| Node | What it does |
|---|---|
| `ensure_contact` | Uses a typed address first, then the first contact with an email in the results, then a database lookup. Stops if the address is blocked. |
| `ask_context_and_tone` | Asks for tone and role. Skipped if the message already states a tone, such as "formal", and for revisions. |
| `generate_preview` | Asks Gemini for a subject and body. A revision includes the previous draft. |
| `approve_preview` | Shows the draft and applies the user's edits. |
| `draft_email_node` | Checks the block list again, gets a Gmail token and saves the draft. |

**Bulk drafting** ("draft emails for all of them") picks the best contact per company, up to `MAX_BULK_DRAFTS`. Emails are written in parallel, reviewed on one card, and saved at most 5 at a time.

**Saving** creates a Gmail draft, or updates the existing one after a single draft is revised. Bulk saving always creates new drafts. Without a Google token, the draft stays in the conversation with a `local-draft-…` ID. The code only calls Gmail's drafts endpoints, so nothing is sent.

### 7.3 Sheet worker

```mermaid
flowchart TD
    RT["resolve_sheet_target<br/>may PAUSE for Google"] -->|"no access"| X([END])
    RT -->|"access granted"| GR["gather_hr_rows"]
    GR -->|"no rows and no sheet,<br/>or no filter match"| X
    GR -->|"otherwise"| SS["sheets_sync_node<br/>PAUSE for approval"]
    SS --> X2([END])

    classDef pause fill:#b45309,stroke:#78350f,color:#ffffff
    class RT,SS pause
```

| Node | What it does |
|---|---|
| `resolve_sheet_target` | Uses this conversation's sheet, then `GOOGLE_SHEETS_DEFAULT_ID`. Makes sure Sheets access exists. |
| `gather_hr_rows` | Uses the current results, or a database lookup if there are none. Removes blocked contacts and applies the `tech` or `ai` filter. |
| `sheets_sync_node` | Shows up to 5 preview rows, checks the block list again after approval, then writes. |

If there is no sheet yet, one named **JobHunt Outreach Tracker** is created. Otherwise rows are matched on company and email: known rows are overwritten in full and new ones added.

The draft status and ID come from the latest email request in the conversation. The status is written even if that draft was cancelled or failed, for example `rejected_by_user`. For contacts who aren't part of that request, both columns are left blank, which also clears earlier values in a matched row.

## 8. State and context flow

All agents share one typed dictionary, `AgentState` in [`state.py`](src/graphs/state.py).

| Group | Fields |
|---|---|
| Conversation | `messages` (appended with `add_messages`) |
| Routing | `intents`, `pending_tasks`, `current_task`, `next_intent` |
| Entities | `raw_company_name`, `other_company_name`, `company_unclear`, `normalized_name`, `normalized_domain`, `region`, `role_keywords`, `tag`, `target_count` |
| Validation | `is_valid`, `missing_fields` |
| Research | `db_matches`, `db_hit`, `is_fresh`, `fallback_used`, `fallback_results`, `staged_candidates` |
| Email | `email_tone`, `email_context`, `draft_id`, `draft_subject`, `draft_body`, `draft_status`, `recipient_email`, `draft_all`, `draft_targets`, `staged_drafts`, `created_drafts` |
| Sheet | `sheet_id`, `sheet_url`, `sheet_status`, `result_filter` |
| Output | `final_response`, `errors` |

Only `messages` accumulates. Every other field is replaced when a node returns it.

### How workers pass information

Workers never call each other. They read what earlier workers left in the state:

```mermaid
flowchart LR
    R["Research worker"] -->|"db_matches"| ST[("AgentState")]
    ST -->|"db_matches,<br/>recipient_email"| E["Email worker"]
    E -->|"draft_status, draft_id,<br/>created_drafts"| ST
    ST -->|"contacts and<br/>draft details"| S["Sheet worker"]
    S -->|"sheet_id, sheet_url"| ST
    ST --> RS["respond"]
```

The email and sheet workers can also narrow `db_matches`. When a `tech` or `ai` filter applies to a bulk draft or sheet update, only the matching contacts stay in the results afterwards.

A worker's changes reach the shared state when the worker finishes. While it is paused, its progress is kept in its own part of the checkpoint.

### What carries over between turns

| When | What is reset |
|---|---|
| Every message | Queue, validation result, final reply and errors |
| A new lookup or discovery | Previous results, recipient and result filter. The company and domain change together, so one never keeps the other's value. A discovery also replaces the place, tag, roles and count |
| A new email, not a revision | Tone, context, draft text, draft ID and bulk lists, so an old draft isn't overwritten |
| The company was unclear | Earlier results and company are kept, because the agent is about to ask |

`sheet_id` carries over, so later updates in a conversation go to the same sheet.

## 9. Tools

Tools are async Python functions in [`src/tools/`](src/tools). Nodes call them at fixed points. There is no LLM function calling, `ToolNode` or MCP.

| Tool | Called by | Service | Without a key or token |
|---|---|---|---|
| `search_web` | Research | Tavily, or Serper if there is no Tavily key | Returns an error, and the graph continues |
| `scrape_page_text` | Research | Firecrawl | Not called |
| `enrich_company_contacts` | Research | Hunter (needs a domain), then RocketReach, then Apollo | Returns an error, and the graph continues |
| `create_or_update_draft` | Email | Gmail API | Keeps the draft in the conversation |
| `create_or_append_sheet` | Sheet | Google Sheets API | Not reached; the task ends with `auth_required` |
| `ensure_google_access_token_or_interrupt` | Email, Sheet | Google OAuth | Pauses for consent if OAuth is set up |

- **One provider per call.** The first configured provider is used. If it fails, the next one is *not* tried.
- **Same result shape.** Search, enrichment, draft and sheet tools catch exceptions and return a dictionary with `ok` and `error`.
- **Shared HTTP client.** All calls use one connection pool with a 15-second timeout by default.
- **No held connections.** Database connections are released before LLM calls, web requests and pauses.

## 10. Human approval

A node pauses by calling `interrupt(payload)`. LangGraph saves the checkpoint, the API returns the payload, and the app shows a card. The answer is sent back as `resume`.

| `action` | Raised by | Expected `resume` value |
|---|---|---|
| `ask_email_context` | `ask_context_and_tone` | `{"tone": "...", "context": "..."}` or `{"cancelled": true}` |
| `save_email_draft` | `approve_preview` | `{"approved": true, "subject": "...", "body": "..."}` or `{"approved": false}` |
| `save_bulk_email_drafts` | `approve_preview` | `{"approved": true, "drafts": [...]}` or `{"approved": false}` |
| `manage_google_sheet` | `sheets_sync_node` | `{"approved": true}` or `{"approved": false}` |
| `google_oauth_required` | `draft_email_node`, `resolve_sheet_target` | `{"oauth_completed": true}`, `{"cancelled": true}` or, for email only, `{"fallback_local": true}` |

`subject`, `body` and `drafts` are optional. They carry the user's edits.

**Google consent**

```mermaid
flowchart TD
    A["Need a Google token"] --> B{"Stored token has the<br/>needed permission?"}
    B -->|"yes, still valid"| OK["Use it"]
    B -->|"yes, expired"| RF["Refresh it"]
    RF -->|"works"| OK
    RF -->|"fails"| C
    B -->|"no"| C{"Is OAuth set up<br/>on the server?"}
    C -->|"no"| NO["Continue without Google"]
    C -->|"yes"| P["PAUSE: google_oauth_required"]
    P -->|"oauth_completed"| B
    P -->|"cancelled or<br/>fallback_local"| NO
    NO --> EM["Email: keep the draft<br/>in the conversation"]
    NO --> SH["Sheet: stop with auth_required"]

    classDef pause fill:#b45309,stroke:#78350f,color:#ffffff
    class P pause
```

- Cancelling consent for an email still keeps the draft in the conversation.
- The sheet worker has no local fallback, so it asks again if it gets `fallback_local`.
- The consent link carries a signed `state` that holds the user and expires after 10 minutes by default.

**Safeguards**

- **No repeated LLM calls.** LangGraph reruns a paused node from its start. Writing and approving are separate nodes, so approving a draft doesn't write it again.
- **Old cards are refused.** If `interrupt_id` doesn't match the pending step, the API returns `409`.
- **Blocks are checked again** just before a draft or row is written, in case an address was blocked while waiting.
- **A new message replaces a pending step.** The web app disables the message box while a step is pending. Through the API, a new `message` drops the pending step and starts a new turn.

With `ENABLE_HITL_APPROVAL=false`, the tone, draft and sheet pauses are skipped. Google consent still pauses.

## 11. Memory

```mermaid
flowchart LR
    subgraph ST["Short-term: one conversation"]
        CP[("langgraph schema<br/>checkpoints")]
    end
    subgraph LT["Long-term: across conversations"]
        CO[("companies<br/>contacts")]
        SE[("suppressed_emails<br/>import_quarantine")]
        OT[("oauth_tokens")]
    end
    G["Agents"] <--> CP
    G <--> CO
    G <--> SE
    G <--> OT
```

**Short-term.** LangGraph's `AsyncPostgresSaver` stores the whole `AgentState` after each step, by thread key. This is what makes follow-ups, pauses, reopened tabs and restarts work. The history isn't trimmed or summarised, but the LLM never gets all of it. To read a message, it gets the short context in [section 5](#5-understanding-the-message). To write an email, it gets the request, tone, context, recipient and, for a revision, the previous draft. In development, if the Postgres saver can't start, an in-memory one is used and conversations are lost on restart. In any other environment, startup fails instead.

**Long-term.**

| Table | Purpose | Shared by |
|---|---|---|
| `companies`, `contacts` | Known companies and contacts. Contacts that pass the checks are added, so later searches need the web less. | All users |
| `suppressed_emails` | Addresses never to show or write to. Contacts marked `bounced` or `invalid` are blocked too. | All users |
| `import_quarantine` | Rejected web emails with the reason and source. Kept for review, never read by the agents. | All users |
| `oauth_tokens` | Google tokens. | One row per user |

There is no semantic or vector memory, and the agents don't learn user preferences between conversations.

**In the browser**, `localStorage` holds the access key and a list of up to 50 conversation titles per user. The conversations themselves stay on the server.

## 12. Decision reference

| Decision point | Condition | Result |
|---|---|---|
| After reading | Only `general` | `respond` with a help message |
| After validation | Something is missing | `ask_clarification` |
| `dispatch` | Queue is empty | `respond` |
| `db_lookup`, one company | Email found, top contact fresh, no "live" or "latest" wording | End |
| | Otherwise | `fallback_enrich` |
| `db_lookup`, discovery | Enough companies before similar ones are added, with emails if the user asked for contacts, and no "live" wording | End |
| | Otherwise | `web_search` |
| `ensure_contact` | No recipient or blocked | End |
| | No tone, context or draft, and approvals are on | `ask_context_and_tone` |
| | Otherwise | `generate_preview` |
| `approve_preview` | Rejected | End |
| | Approved | `draft_email_node` |
| `resolve_sheet_target` | No Google access | End with `auth_required` |
| `gather_hr_rows` | No rows and no sheet, or nothing matches the filter | End with `no_rows` |

## 13. Errors and fallbacks

A failing service shouldn't end the conversation. Most failures become an entry in `errors`, and the graph continues.

| Failure | What happens |
|---|---|
| LLM can't read the message | Rule-based reading |
| LLM can't write the email | A template email. If the call failed, the reply says so |
| LLM email isn't valid JSON | Subject and body are recovered from the text where possible |
| Search, scraping or enrichment fails | Continues with what it has. The reply gets a note, except for scraping failures, which only appear in `technical_errors` |
| Google token expired | Refreshed automatically, with a 60-second margin |
| Google refresh token revoked | Consent is requested again. The stored row is deleted only if the error text contains `invalid_grant` |
| Gmail save fails | Status `save_failed`. In bulk, the other drafts are still saved (`saved_partial`) |
| Sheets request fails | Status `failed`, with one exception in [section 15](#15-current-limits) |
| A bad record while saving contacts | That record is skipped and the others are saved |
| Unhandled exception | HTTP 500 with a generic message. Details go to the server log |
| Postgres checkpointer can't start | In-memory in development; startup fails elsewhere |

**What the user sees.** `respond` turns service errors into plain notes, such as *"I couldn't check every source this time, so there may be more contacts to find."* The original error is returned separately in `technical_errors`, with API keys removed, and the web app writes it to the browser console.

**If a request is cut off**, the web app reloads the conversation from the server. While the status is `running`, it checks every 3 seconds, up to 40 times.

## 14. End-to-end example

**Message:** *"Find HR for Stripe, draft an email and add to my sheet"*, with Google not connected yet.

| # | Step | Result |
|:-:|---|---|
| 1 | `intent_classification` | Queue: `lookup_hr`, `draft_email`, `manage_sheet` |
| 2 | `validation_check` | Valid, because a company is named |
| 3 | `dispatch` → research: `normalize`, `db_lookup` | Fresh contacts found, so no web search |
| 4 | `dispatch` → email: `ensure_contact` | Best contact chosen |
| 5 | `ask_context_and_tone` | ⏸ **Pause:** tone and role |
| 6 | `generate_preview` | Gemini writes the draft |
| 7 | `approve_preview` | ⏸ **Pause:** review and edit |
| 8 | `draft_email_node` | ⏸ **Pause:** Gmail access, then the draft is saved |
| 9 | `dispatch` → sheet: `resolve_sheet_target` | ⏸ **Pause:** Sheets access, because step 8 asks only for Gmail |
| 10 | `gather_hr_rows` | Contacts collected, blocked ones removed |
| 11 | `sheets_sync_node` | ⏸ **Pause:** approve the rows, then the sheet is written |
| 12 | `dispatch` → `respond` | One reply with contacts, the draft and the sheet link |

**Follow-up:** *"Make it shorter and more formal."* A draft exists and nobody else is named, so this is a revision. The tone question is skipped, Gemini gets the previous draft, and after approval the same Gmail draft is updated.

## 15. Current limits

Useful to know before changing the code:

- **Attachments aren't connected.** `api/attachments.py`, `attachment_repo.py` and the `attachments` argument of `create_or_update_draft` exist, but the router isn't mounted and the email worker never passes files.
- **No failover between providers.** Serper is used only when there is no Tavily key, and enrichment uses the first configured service, skipping Hunter if there is no domain. If the chosen service fails, no other is tried.
- **Similar names can match.** If a company has no usable contact, the similarity search can return a different company with a similar name.
- **"Unverified" means unverified.** An MX record shows that a domain accepts mail, not that the mailbox exists.
- **Unusual approval values.** In the email worker, a `resume` value that isn't an object, a boolean or text counts as approval. The web app always sends an object.
- **Bulk drafts can't be revised.** Asking again for all of them writes new emails without the previous text and saves new Gmail drafts, leaving the old ones in place.
- **The template email is personal.** The email used when Gemini isn't available is signed "Bharat" and lists fixed skills. It is set in `_fallback_draft` in `email_agent.py`.
- **Sheet rows can be duplicated.** If reading the existing rows returns an HTTP error, the sheet is treated as empty and every row is added again.
- **Google's revoked-token reply.** `invalid_grant` is looked for in the error description first, and the error code is used only if there is no description. If the description doesn't contain it, the old token row stays until the user reconnects.
- **Unused table.** `faculty_contacts` exists in the database, but no agent uses it.

## 16. Source map

| Topic | File |
|---|---|
| Master graph, checks, routing, reply | [`src/graphs/supervisor.py`](src/graphs/supervisor.py) |
| LLM prompt and text checks | [`src/graphs/planner.py`](src/graphs/planner.py) |
| Shared state | [`src/graphs/state.py`](src/graphs/state.py) |
| Research worker | [`src/graphs/agents/research_agent.py`](src/graphs/agents/research_agent.py) |
| Email worker | [`src/graphs/agents/email_agent.py`](src/graphs/agents/email_agent.py) |
| Sheet worker | [`src/graphs/agents/sheet_agent.py`](src/graphs/agents/sheet_agent.py) |
| `tech` and `ai` filters | [`src/graphs/result_filters.py`](src/graphs/result_filters.py) |
| Tools | [`src/tools/`](src/tools) |
| Email saving policy | [`src/email_policy.py`](src/email_policy.py) |
| Contact queries and saving | [`src/db/repositories/outreach_repo.py`](src/db/repositories/outreach_repo.py) |
| Gemini client | [`src/config.py`](src/config.py) |
| Chat endpoint, pause and resume | [`src/api/chat.py`](src/api/chat.py) |
| Checkpointer and startup | [`src/main.py`](src/main.py) |
| Approval cards | [`frontend/src/components/InterruptCard.tsx`](frontend/src/components/InterruptCard.tsx) |
