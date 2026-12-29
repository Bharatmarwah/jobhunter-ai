<div align="center">

# JobHunter

**A multi-agent assistant for job outreach.**

Ask in plain language. JobHunter finds HR contacts, drafts emails and adds contacts to your tracker when you ask.<br/>
By default, nothing is saved to Gmail or Google Sheets until you approve it. No email is ever sent for you.

[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.168-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![LangGraph](https://img.shields.io/badge/LangGraph-1.3-1C3C3C?logo=langchain&logoColor=white)](https://langchain-ai.github.io/langgraph/)
[![Gemini](https://img.shields.io/badge/LLM-Google%20Gemini-8E75B2?logo=googlegemini&logoColor=white)](https://ai.google.dev/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![React](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)](https://react.dev/)
[![TypeScript](https://img.shields.io/badge/TypeScript-5-3178C6?logo=typescript&logoColor=white)](https://www.typescriptlang.org/)
[![Vite](https://img.shields.io/badge/Vite-6-646CFF?logo=vite&logoColor=white)](https://vite.dev/)

[Overview](#overview) •
[Features](#key-features) •
[Screenshots](#screenshots) •
[Architecture](#architecture) •
[Quick start](#quick-start) •
[Configuration](#configuration) •
[API](#api-reference) •
[Agent workflow](AGENT_WORKFLOW.md)

<img src="screenshots/0page.png" alt="JobHunter home screen with four suggested prompts and a message box" width="900"/>

</div>

---

## Overview

Finding the right person to write to usually takes longer than writing the email. JobHunter puts the whole job in one conversation:

> *"Find HR for Stripe and draft a cold email"*

A **supervisor** reads the message, works out which tasks it contains, and passes each one to a specialised worker: **research**, **email** or **Google Sheets**. Your own database is searched first. The web is used when the database has too few results, when its best contact is old, or when you ask for the latest. The conversation is stored in PostgreSQL, so you can close the tab while an approval is waiting and pick it up later.

For how the agents work internally, see **[AGENT_WORKFLOW.md](AGENT_WORKFLOW.md)**.

## Key features

| | Feature | What it does |
|:-:|---|---|
| 🔎 | **HR contact lookup** | Finds recruiters, founders and careers inboxes at a company by domain, exact name or similar name. |
| 🏙️ | **Company discovery** | Finds companies by city, job role, industry (`tech`, `ai`) or tag (`yc`, `entry_level`). |
| ✍️ | **Email drafting** | Gemini writes one email, or up to 10 at once by default (one per company), in the tone and context you choose. You can ask for changes to a single draft in follow-up messages. |
| ✅ | **Human approval** | The agent pauses for tone, draft review, sheet updates and Google consent. Drafts can be edited before saving. |
| 📬 | **Gmail drafts** | Saves to your own Gmail drafts through OAuth, or inside the conversation if you choose not to connect Google or it isn't set up. |
| 📊 | **Google Sheets sync** | Creates or updates a tracker, matching rows on company and email so they aren't duplicated. |
| 💬 | **Forgiving input** | Handles typos and Hindi mixed with English, and checks the LLM's reading against what you actually typed. |
| 🛡️ | **Contact quality rules** | Web emails are saved only if they are on the company's own domain and that domain accepts mail. Emails that fail this check are quarantined. |
| 🚫 | **Block list** | Suppressed, bounced and invalid addresses are left out of results, and never drafted to or exported. |
| ♻️ | **Works when services fail** | Without the LLM, simple rules read messages and a fixed template writes emails. Provider errors become short notes, not crashes. |

## Screenshots

### 1. Discover companies and contacts

Ask for companies by place, role or industry. The reply lists the first 10 results.

![Tech companies in Delhi NCR listed with their HR contacts](screenshots/1page.png)

### 2. Choose the tone, then review the draft

| Set tone and context | Edit and approve |
|:---:|:---:|
| ![Card asking for the tone and context of the email](screenshots/3page.png) | ![Generated email with editable subject and body](screenshots/4page.png) |
| The agent pauses before writing. | Nothing is saved until you press **Save draft**. |

### 3. Connect Google and update your sheet

| Google consent | Approve the rows |
|:---:|:---:|
| ![Google consent window asking to manage Google Sheets and to manage drafts and send emails](screenshots/2page.png) | ![Preview of three contact rows to add to a Google Sheet](screenshots/5page.png) |
| Each user connects their own account. Google's permission also covers sending, but the app only saves drafts. | See the row count and up to five sample rows before anything is written. |

### 4. The finished tracker

Each row records the contact, its source and confidence, and the draft's status and ID.

![Google Sheet named JobHunt Outreach Tracker with contact and draft columns](screenshots/6page.png)

## Technology stack

| Layer | Technology |
|---|---|
| **Frontend** | React 19, TypeScript 5, Vite 6, Lucide icons, plain CSS |
| **API** | FastAPI, Uvicorn, Pydantic v2 |
| **Agents** | LangGraph (`StateGraph`, subgraphs, `interrupt()`), LangChain Core messages |
| **LLM** | Google Gemini through `langchain-google-genai` (default model `gemini-3.5-flash-lite`) |
| **Database** | PostgreSQL 16 with `pg_trgm`, psycopg 3 with async connection pools |
| **Conversation storage** | `AsyncPostgresSaver` in a separate `langgraph` schema |
| **HTTP and DNS** | One shared `httpx` client, `dnspython` for MX checks |
| **Testing** | pytest, pytest-asyncio |

**Integrations**

| Purpose | Service | Needed? |
|---|---|---|
| Understanding messages, writing emails | Google Gemini | Recommended |
| Web search | Tavily, or Serper when no Tavily key is set | Optional |
| Reading web pages | Firecrawl | Optional |
| Contact enrichment | Hunter, RocketReach or Apollo, in that order of preference | Optional |
| Drafts and tracker | Gmail API, Google Sheets API (OAuth 2.0) | Optional |

## Architecture

```mermaid
flowchart LR
    U([User]) --> FE["React app<br/>:5173"]
    FE -->|"REST + bearer token"| API["FastAPI<br/>:8000"]

    subgraph AG["LangGraph"]
        SUP["Supervisor"]
        R["Research worker"]
        E["Email worker"]
        S["Sheet worker"]
        SUP <--> R
        SUP <--> E
        SUP <--> S
    end

    API --> SUP
    SUP -.-> LLM["Google Gemini"]
    E -.-> LLM
    R --> WEB["Search, scraping<br/>and enrichment APIs"]
    E --> GM["Gmail API"]
    S --> GS["Sheets API"]

    API --> DB[("PostgreSQL<br/>contacts, tokens,<br/>conversations")]
    AG --> DB

    classDef core fill:#0f766e,stroke:#0b5a54,color:#ffffff
    classDef ext fill:#475569,stroke:#334155,color:#ffffff
    class SUP,R,E,S core
    class LLM,WEB,GM,GS ext
```

| Component | Responsibility |
|---|---|
| **React app** | Conversations, approval cards, results panel and Google connection. |
| **FastAPI** | Authentication, per-user threads, the chat endpoint and the OAuth flow. |
| **Supervisor** | Reads the message, validates it, queues the tasks and writes the reply. |
| **Research worker** | Searches the database, then the web if needed, and saves contacts that pass the checks. |
| **Email worker** | Picks recipients, writes drafts, asks for approval and saves them. |
| **Sheet worker** | Collects rows, asks for approval and syncs the Google Sheet. |

## Workflow overview

What happens for *"Find HR for Stripe and draft a cold email"*:

```mermaid
sequenceDiagram
    actor U as User
    participant S as Supervisor
    participant R as Research worker
    participant E as Email worker
    participant G as Gmail

    U->>S: Find HR for Stripe and draft a cold email
    S->>S: Read, check and queue two tasks
    S->>R: lookup_hr
    R-->>S: Contacts from the database, or the web if missing or old
    S->>E: draft_email
    E-->>U: Which tone and role?
    U->>E: Cold Outreach, backend role
    E->>E: Write the draft
    E-->>U: Review this email
    U->>E: Approve, with any edits
    E->>G: Save the draft
    E-->>S: Saved
    S-->>U: Contacts and draft summary
```

If Google OAuth is set up but your account isn't connected yet, the agent pauses once more before saving to ask for access. If OAuth isn't set up, the draft stays in the conversation.

## Project structure

```text
.
├── src/
│   ├── main.py                  # FastAPI app: startup, shutdown, CORS, routers
│   ├── config.py                # Shared Gemini client and concurrency limit
│   ├── schema.py                # Request and response models
│   ├── email_policy.py          # Which web emails may be saved
│   ├── web_text.py              # Cleans text from web pages and providers
│   ├── loop.py                  # Event loop needed by psycopg on Windows
│   ├── api/
│   │   ├── chat.py              # Chat, health and suppression endpoints
│   │   ├── auth.py              # Google OAuth endpoints
│   │   ├── security.py          # API tokens, current user, thread ownership
│   │   └── attachments.py       # Upload endpoints (not mounted yet)
│   ├── db/
│   │   ├── config.py            # Settings loaded from .env
│   │   ├── pool.py              # Application and checkpoint connection pools
│   │   └── repositories/        # SQL for outreach, OAuth tokens, attachments
│   ├── graphs/
│   │   ├── supervisor.py        # Master graph: intents, routing, replies
│   │   ├── planner.py           # LLM message reading and its checks
│   │   ├── state.py             # Shared AgentState
│   │   ├── result_filters.py    # "tech" and "ai" filters
│   │   └── agents/              # research, email and sheet workers
│   └── tools/                   # Web search, enrichment, Gmail, Sheets, OAuth, HTTP
├── frontend/
│   └── src/
│       ├── App.tsx              # Sign-in gate
│       ├── api.ts               # Backend client and OAuth popup
│       └── components/          # Workspace, Sidebar, InterruptCard, ContactsPanel...
├── tests/                       # Test suite and schema.sql (empty database schema)
├── scripts/smoke_test.py        # End-to-end check against live services
├── screenshots/                 # Images used in this README
├── docs/phase-0-audit.md        # Code audit and upgrade plan
├── backup_for_friend.sql        # Database dump with schema and seed data
├── .env.example                 # Backend settings template
├── AGENT_WORKFLOW.md            # How the agents work
└── README.md
```

## Quick start

### Prerequisites

| Requirement | Version | Notes |
|---|---|---|
| Python | 3.12 or newer | Older versions can't parse `src/graphs/supervisor.py`. |
| Node.js | 18, 20, or 22 and newer | Required by Vite 6. |
| PostgreSQL | 16 | Needs the `pg_trgm` extension. The steps below use Docker. |
| Gemini API key | – | Recommended. Without it, the app uses simple rules and a fixed email template (see the note below). |

> [!NOTE]
> The email template used when Gemini is missing or fails is signed "Bharat" and lists fixed skills. To use your own details, change `_fallback_draft` in [`src/graphs/agents/email_agent.py`](src/graphs/agents/email_agent.py).

### 1. Get the code

```bash
git clone https://github.com/Bharatmarwah/JOB_HUNTER.git
cd JOB_HUNTER
```

### 2. Set up the database

The app adds a few columns and its own token and conversation tables at startup, but it does **not** create the main tables. Load one of the two SQL files first.

```bash
docker run -d --name job_hunt_db -e POSTGRES_PASSWORD=CHANGE_ME \
  -e POSTGRES_DB=job_hunt -p 127.0.0.1:5432:5432 postgres:16
```

Wait a few seconds for PostgreSQL to start, then load **one** of these:

```bash
# Option A: with seed data (10,475 companies and 15,781 contacts)
docker cp backup_for_friend.sql job_hunt_db:/tmp/seed.sql
docker exec job_hunt_db psql -q -U postgres -d job_hunt -f /tmp/seed.sql

# Option B: empty tables
docker cp tests/schema.sql job_hunt_db:/tmp/schema.sql
docker exec job_hunt_db psql -q -U postgres -d job_hunt -f /tmp/schema.sql
```

> [!IMPORTANT]
> The seed file contains real business contact details. Keep it private.

### 3. Configure the backend

Create `.env` in the project root from the template. This replaces any `.env` already there.

```bash
cp .env.example .env
```

Set at least these two values. Everything else has a default or is optional.

```ini
DATABASE_URL=postgresql://postgres:CHANGE_ME@localhost:5432/job_hunt
GOOGLE_API_KEY=your_google_api_key
```

### 4. Run the backend

<table>
<tr><th>macOS / Linux</th><th>Windows (PowerShell)</th></tr>
<tr>
<td>

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m src.main
```

</td>
<td>

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m src.main
```

</td>
</tr>
</table>

Check that it's up. You should see `{"status":"ok","db":1}`.

```bash
curl http://127.0.0.1:8000/health/db
```

### 5. Run the frontend

In a second terminal:

```bash
cd frontend
npm install
npm run dev
```

Open **http://localhost:5173** and try *"Find HR for Stripe"*.

> [!TIP]
> If a company isn't in your database, include its website, as in *"HR for Acme, acme.com"*. Emails found on the web can only be saved when the company's domain is known.

<details>
<summary><b>Other ways to run it</b></summary>

<br/>

Several workers on macOS or Linux:

```bash
uvicorn src.main:app --host 0.0.0.0 --port 8000 --workers 4
```

Uvicorn directly on Windows, where psycopg needs a different event loop:

```powershell
python -m uvicorn src.main:app --host 0.0.0.0 --port 8000 --loop src.loop:selector_loop_factory
```

Plain `uvicorn src.main:app` on Windows stops with an error that points to these commands.

Production build of the frontend, written to `frontend/dist`:

```bash
cd frontend
npm run build
npm run preview
```

If the frontend runs on another address, add it to `CORS_ORIGINS`.

</details>

## Configuration

Settings are read from `.env` in the project root by [`src/db/config.py`](src/db/config.py). Environment variables with the same names override the file. **Only `DATABASE_URL` is required.**

Never commit real keys. `.gitignore` doesn't exclude `.env`, so check what is staged before you commit.

### Core

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | **required** | PostgreSQL connection string. |
| `APP_ENV` | `development` | With any other value, `API_TOKENS` and the Postgres checkpointer are mandatory. |
| `API_TOKENS` | empty | Who may call the API, as `alice:<token>,bob:<token>`. Tokens need 32 or more characters. |
| `CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | Allowed frontend addresses. They also receive the Google sign-in result. |
| `GOOGLE_API_KEY` | empty | Gemini API key. |
| `LLM_MODEL` | `gemini-3.5-flash-lite` | Gemini model name. |

### Optional services

| Variable | Purpose |
|---|---|
| `TAVILY_API_KEY` | Web search (preferred). |
| `SERPER_API_KEY` | Web search, used only when no Tavily key is set. |
| `FIRECRAWL_API_KEY` | Reads careers and contact pages. |
| `HUNTER_API_KEY` | Contact enrichment by company domain. |
| `ROCKETREACH_API_KEY` | Contact enrichment by company name. |
| `APOLLO_API_KEY` | Contact enrichment by domain or name. |

### Google OAuth, Gmail and Sheets

| Variable | Default | Purpose |
|---|---|---|
| `GOOGLE_CLIENT_ID` | empty | OAuth client ID. This is not the Gemini key. |
| `GOOGLE_CLIENT_SECRET` | empty | OAuth client secret. Also signs the OAuth `state`. |
| `GOOGLE_OAUTH_REDIRECT_URI` | `http://localhost:8000/auth/google/callback` | Must match Google Cloud exactly. |
| `GOOGLE_OAUTH_SCOPES` | `gmail.compose`, `spreadsheets`, `userinfo.email` (full URLs) | Scopes for the `all` preset. |
| `GOOGLE_OAUTH_SUCCESS_REDIRECT` | empty | Where to go after consent instead of the built-in page. |
| `GOOGLE_OAUTH_STATE_TTL_SECONDS` | `600` | How long a consent link stays valid. |
| `GMAIL_SENDER_EMAIL` | empty | Optional `From` address for drafts. |
| `GOOGLE_SHEETS_DEFAULT_ID` | empty | Sheet to use. If empty, a new one is created. |

### Agent behaviour

| Variable | Default | Purpose |
|---|---|---|
| `ENABLE_HITL_APPROVAL` | `true` | Ask for tone and approval. If `false`, those pauses are skipped; Google consent still pauses. |
| `CONTACT_TTL_DAYS` | `30` | Age after which a contact is looked up on the web again. |
| `DEFAULT_DISCOVER_TARGET_COUNT` | `10` | Companies to find when no number is given (1–50). |
| `MAX_BULK_DRAFTS` | `10` | Most emails drafted in one request (1–25). |

<details>
<summary><b>Tuning, limits and other variables</b></summary>

<br/>

| Variable | Default | Purpose |
|---|---|---|
| `DB_MIN_POOL_SIZE` / `DB_MAX_POOL_SIZE` | `2` / `20` | Application connection pool. |
| `DB_POOL_TIMEOUT_SECONDS` | `10` | Wait for a free connection. |
| `DB_STATEMENT_TIMEOUT_MS` | `5000` | Longest query allowed. |
| `DB_CHECKPOINT_SCHEMA` | `langgraph` | Schema for stored conversations. |
| `CHECKPOINT_MIN_POOL_SIZE` / `CHECKPOINT_MAX_POOL_SIZE` | `1` / `10` | Checkpoint connection pool. |
| `LLM_TEMPERATURE` | `0.2` | Gemini temperature. |
| `LLM_TIMEOUT_SECONDS` | `30` | Gemini request timeout. |
| `LLM_MAX_RETRIES` | `2` | Gemini retries (0–5). |
| `LLM_MAX_CONCURRENCY` | `20` | Gemini calls at the same time, per process. |
| `CHAT_MAX_MESSAGE_CHARS` | `4000` | Longest user message. |
| `HTTP_TIMEOUT_SECONDS` | `15` | Timeout for provider and Google calls. |
| `HTTP_MAX_CONNECTIONS` / `HTTP_MAX_KEEPALIVE_CONNECTIONS` | `100` / `20` | Shared HTTP client limits. |
| `UPLOADS_DIR` / `MAX_ATTACHMENT_BYTES` | `uploads` / `10485760` | Used only by the attachment code, which isn't mounted yet. |

These are read from the process environment, **not** from `.env`:

| Variable | Default | Purpose |
|---|---|---|
| `HOST` / `PORT` | `0.0.0.0` / `8000` | Address used by `python -m src.main`. |
| `ENV_FILE` | project `.env` | Another settings file, or empty for none. |
| `TEST_DATABASE_URL` | local test database | Used by the tests, which **erase it on every run**. The database name must end in `_test`. |

The frontend reads one variable from `frontend/.env`:

| Variable | Default | Purpose |
|---|---|---|
| `VITE_API_BASE_URL` | `http://localhost:8000` | Backend address. Set it to an empty value to use the Vite dev proxy. |

</details>

### Connecting Google

1. In Google Cloud Console, enable the **Gmail API** and the **Google Sheets API**.
2. Set up the **OAuth consent screen**. In *Testing* mode, add your account under **Test users**.
3. Create an **OAuth client ID** of type **Web application** with this redirect URI:
   `http://localhost:8000/auth/google/callback`
4. Put the client ID and secret in `.env` and restart the backend.
5. Press **Connect Google** in the app, or wait until the agent asks.

Access tokens are stored per user in PostgreSQL and refreshed automatically. The API never returns them. If a refresh fails while the agent needs Google, it asks you to connect again.

## API reference

Interactive docs are at **http://localhost:8000/docs** while the backend is running.

| Method | Endpoint | Purpose |
|:-:|---|---|
| `GET` | `/health/db` | Database check. No authentication. |
| `POST` | `/chat/{thread_id}` | Send a message, or answer a paused step. |
| `GET` | `/chat/{thread_id}` | Conversation, results and any pending step. |
| `POST` | `/suppressions` | Block an email address for all users. |
| `GET` | `/auth/google/url` | Consent link as JSON, for popups. |
| `GET` | `/auth/google/start` | Redirect to Google's consent screen. |
| `GET` | `/auth/google/callback` | Google returns here. Protected by a signed `state`. |
| `GET` | `/auth/google/status` | Connection state, never the tokens. |
| `POST` | `/auth/google/refresh` | Force a token refresh. |
| `POST` | `/auth/google/disconnect` | Revoke access and delete the tokens. |

### Authentication

- **Local development:** with `API_TOKENS` empty, only requests from the same computer are accepted, as the user `default`.
- **Everywhere else:** set `API_TOKENS` and send `Authorization: Bearer <token>`. Create a token with `openssl rand -hex 32`.
- **Web app:** give each person a private link, `https://your-address/#key=<token>`. Opening it once signs that browser in. Share it like a password.

The token decides the user, and each user has separate conversations and a separate Google account.

> [!WARNING]
> Set `API_TOKENS` before putting a proxy or tunnel in front of the API. A proxy on the same computer can make outside requests look local.

### Example: a request that pauses

```bash
# 1. Start. The reply has "status": "interrupted" and asks for the tone.
curl -X POST http://127.0.0.1:8000/chat/demo-1 \
  -H "Content-Type: application/json" \
  -d '{"message":"Find HR for Stripe and draft a cold email"}'

# 2. Answer. It pauses again with the draft to review.
curl -X POST http://127.0.0.1:8000/chat/demo-1 \
  -H "Content-Type: application/json" \
  -d '{"resume":{"tone":"Cold Outreach","context":"backend role"}}'

# 3. Approve the draft.
curl -X POST http://127.0.0.1:8000/chat/demo-1 \
  -H "Content-Type: application/json" \
  -d '{"resume":{"approved":true}}'

# 4. Ask for a change. It pauses again, so approve the new draft as in step 3.
curl -X POST http://127.0.0.1:8000/chat/demo-1 \
  -H "Content-Type: application/json" \
  -d '{"message":"Make it shorter and more formal."}'
```

If Google OAuth is set up but not connected, step 3 pauses with `google_oauth_required`. Give consent and send `{"resume":{"oauth_completed":true}}`, or keep the draft in the app with `{"resume":{"fallback_local":true}}`.

<details>
<summary><b>Response fields and error codes</b></summary>

<br/>

| Field | Meaning |
|---|---|
| `status` | `completed` or `interrupted`. `GET` can also return `running`. |
| `reply` | Text for the user. |
| `messages` | `GET` only. The conversation, as a list of `role` and `text`. |
| `interrupts`, `interrupt_id` | The pending question. Send `interrupt_id` with `resume` so an old card can't answer a new question. |
| `intents` | Tasks found in the message. |
| `matches` | Contacts and companies found, without blocked addresses. If there are none, web search results. |
| `draft_id`, `drafts` | Saved draft, and the list for bulk drafts. |
| `sheet_id`, `sheet_url` | The Google Sheet, once known. |
| `technical_errors` | Service errors for maintainers. API keys are removed. |

| Code | When |
|:-:|---|
| `400` | Invalid email in `/suppressions`, or a failed Google sign-in at the callback. |
| `401` | Missing or invalid token. |
| `403` | A `user_id` was sent that doesn't match the token. |
| `409` | The step was already answered, or a token refresh was requested but Google must be connected first. |
| `422` | Invalid request, such as an empty or too long message, or an invalid `thread_id`. |
| `500` | The agent failed. Details are only in the server log. |
| `502` | A forced Google token refresh failed. |
| `503` | A service isn't ready, or Google OAuth isn't configured. |

</details>

## Testing

The tests use a throwaway database, never load `.env`, and can't reach the network.

```bash
pip install -r requirements-dev.txt
docker run -d --name job_hunt_test_db -e POSTGRES_PASSWORD=test \
  -e POSTGRES_DB=job_hunt_test -p 127.0.0.1:55432:5432 postgres:16
pytest
```

There is also an end-to-end check. It uses the **real database and paid providers** from your `.env`:

```bash
python scripts/smoke_test.py
```

## Future improvements

None of these exist yet. They come from the plan in [`docs/phase-0-audit.md`](docs/phase-0-audit.md).

- Attach a resume to drafts. The upload code exists but isn't connected to the app or the agents.
- Try Serper when a Tavily request fails, not only when the Tavily key is missing.
- Cache provider results and set spending limits.
- Read careers pages more deeply, including public job boards.
- Manage database changes with Alembic migrations.
- Stream replies while the agents are working.

---

<div align="center">

**[Read how the agents work →](AGENT_WORKFLOW.md)**

</div>
