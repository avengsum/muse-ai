# Cooper AI

**Prompt it. Approve it. Get it done.**

Cooper AI is an autonomous personal AI assistant built with Expo (React Native) and FastAPI. Instead of stopping at chat replies, it runs persistent background workflows, delegates tasks to domain specialists, pauses for human-in-the-loop approvals, and manages real-world tools across web research, Python data analysis, workspace apps, food ordering, and scheduled routines.

## Demo

[![Cooper AI — While You Sleep demo preview](assets/cooper-preview.gif)](assets/Cooper-AI-While-You-Sleep.mp4)

> **[Watch or download the full 1080p demo with audio (`assets/Cooper-AI-While-You-Sleep.mp4`)](assets/Cooper-AI-While-You-Sleep.mp4)**

## Why Cooper AI Is Different

| Capability | Typical AI Chatbots | Cooper AI |
|---|---|---|
| **Long-running work** | Stream breaks if you close the app or lose Wi-Fi | **Persistent `AgentRun` + event log** survives disconnects and resumes cleanly |
| **Long conversations** | Silently drops early messages or hits context limits | **Token-aware context compaction** distills history + artifacts while keeping recent turns verbatim |
| **External actions** | Either read-only chat or risky unguarded execution | **Read-only runs freely; writes pause** with editable **Tool Approval** cards |
| **Web & authentication** | Fails on logins, forms, or dynamic pages | **Two-gear web engine** (Firecrawl + Browserbase) that **pauses for user input and auto-resumes** |
| **Math & data analysis** | Mental math or unverified code snippets | **E2B cloud microVM** runs Python (`pandas`, `matplotlib`) and renders real PNG charts inline |
| **Recurring routines** | Manual re-prompting every day or week | **Durable Inngest scheduler** runs routines in the background and delivers results + push alerts |

### What Makes Cooper AI Your Go-To Assistant

- **Persistent, resumable execution (`agent_run_service.py`)** — Every request is stored as a durable `AgentRun` with sequenced `AgentRunEvent`s (`POST /api/chat/stream`), dispatched through **Inngest** (with an automatic local background fallback after 1.5s if Inngest is not running). If your connection drops mid-stream, the mobile/web client polls `GET /api/agent/runs/{run_id}` and `events` (`recoverAgentRun`) to recover progress and final output, while `AsyncStorage` preserves your active thread across OAuth redirects and reloads.
- **Background routines & live delivery tracking (`task_runtime.py`, `inngest_service.py`)** — Scheduled tasks (`daily`, `weekly`, `interval`, or `once`, in either assistant or browser mode) execute durably in the background, write summaries back into chat or connected channels (`chat`, `email`, `slack`, `notion`), and send **Expo Push Notifications**. Swiggy orders are also tracked durably every 30s (`poll_swiggy_food_order`), pushing alerts when picked up, arriving within 2 minutes, and delivered.
- **Smart context compaction + long-term memory (`conversation_service.py`, `memory_service.py`)** — When unsummarized context passes `60,000` estimated tokens, a background Context Compaction Engine merges older turns (including browser results and tool artifacts) into a structured 4-part summary (*Goals & Constraints*, *Completed Actions & Data*, *Open Decisions*, *Key Entities*) while preserving the latest `16,000` tokens verbatim (capped safely under `90,000`). Separately, Cooper AI extracts durable facts across 6 categories (`dietary`, `constraint`, `location`, `preference`, `work`, `personal`), automatically supersedes outdated facts, and lets you inspect or delete memories in **Settings**.
- **Human-in-the-loop guardrails & autonomous reaction loop (`composio_service.py`, `chat.js`)** — Connected Composio read actions (`GET`, `LIST`, `SEARCH`, `READ`, etc.) execute immediately, while mutating actions (`SEND`, `CREATE`, `DELETE`, `UPDATE`, `POST`, `REPLY`, `SHARE`, etc.) pause and render an interactive **Tool Approval** card where you can edit every argument before running. Approving or cancelling a tool card or Swiggy cart immediately dispatches a quota-exempt `[UI Event: ...]` back to the agent so it can chain the next step or suggest alternatives automatically.
- **Two-gear web engine with live takeover & SSRF protection (`firecrawl_service.py`, `browser_runtime.py`)** — Starts with **Firecrawl** for fast Markdown search/scraping (with `is_safe_public_url` SSRF checks and redirect hop validation, plus `<untrusted_external_data>` isolation) and escalates to **Browserbase** for interactive browsing with persistent user Contexts and live preview. When a site requires login, OTP, CAPTCHA, or checkout—or when you tap **Take Over**—Cooper pauses cleanly and resumes right where you left off.
- **Proactive background heartbeat & quiet-hours digest (`heartbeat_sensors.py`, `heartbeat_service.py`)** — Monitors Gmail replies, 48-hour stalled follow-ups, Google Calendar meeting clashes, GitHub security PRs, and Firecrawl price drops using pure-Python delta detection and deduplication (`₹0` LLM cost when nothing changed), buffering off-hours alerts into an 8 AM digest and pre-staging Approval / Swiggy cards in chat.
- **Pre-flight Decisions API gate (`decision_service.py`)** — Routes incoming chat prompts through Google's `gemini-decision-2` Decisions API (`0` output tokens) to block prompt-injection attempts (`HTTP 400`) and answer simple greetings without touching paid LLM quota, failing open seamlessly to the active main LLM on `429`/`401`/network errors.
- **Inline OAuth auto-resume (`MessageBubble.js`)** — If a task needs an unconnected service (like Gmail, GitHub, or Swiggy), the agent surfaces an inline Connect button in chat; as soon as the popup or deep-link callback (`cooperai://`) completes, Cooper AI detects it and resumes the task automatically without making you retype anything.
- **Swiggy ordering with financial & crypto guardrails (`swiggy_service.py`)** — Enforces a hard `₹1,000` cart cap, requires explicit checkout-card approval (supporting both **UPI** QR/intent verification and **Cash on Delivery**), and keeps Swiggy OAuth PKCE tokens Fernet-encrypted on the backend so credentials never reach the client.
- **Multi-LLM provider freedom (`model_config.py`)** — Switch between **Gemini**, **DeepSeek**, and **Groq** via `LLM_PROVIDER`, with separate `*_MEMORY_MODEL` overrides for background memory extraction and context compaction.

## Capabilities

- **Streaming supervisor & execution plan** — Chat with **Cooper** (customizable name, accent color, and light/dark/system themes) with live tool activity steps and a multi-step scratchpad (`update_scratchpad`).
- **Specialist sub-agents (`OpenAI Agents SDK`)** — Automatically hands off work between **Cooper** (Supervisor) and domain specialists in `backend/app/subagents.py`:
  - **Food Specialist** — Restaurant search, menu comparison, Swiggy cart building, UPI/COD review card, and live order tracking.
  - **Browser Specialist** — Firecrawl search/scrape + live interactive Browserbase sessions with real-time human takeover.
  - **Code Specialist** — Isolated **E2B** cloud Python sandbox (`e2b-code-interpreter`) with inline `matplotlib`/`seaborn` PNG charts and exposed web preview ports (`expose_port`).
  - **Wrapped Specialist** — Generates **Spend & Habit Recap** story cards (`wrapped_service.py`, `wrapped_renderer.py`) from Gmail receipts and inbox/calendar patterns.
- **Connected workspace tools** — Out-of-the-box **Composio** integrations for **Gmail**, **Google Calendar**, **Google Tasks**, **Google Drive**, **Google Docs**, **Google Sheets**, **YouTube**, **Slack**, **Notion**, **GitHub**, **Splitwise**, **LinkedIn**, **Reddit**, **Discord**, and **Telegram** (plus automatic unlock for custom-OAuth tools like Spotify & X once configured in Composio), alongside **Swiggy Food**.
- **5-tab mobile/web workspace & custom mascot avatars** — **Chat**, **Feed** (needs-approval alerts, morning briefings, Hacker News & DEV Community digests, active agent activity), **Ideas** (AI-curated daily prompts), **Tasks** (standing instructions, proactive heartbeat controls, scheduled routines), and **Settings** (quota meter, character mascot avatars with animated focus/shy states, themes, tools, and saved memories).
- **Voice dictation & phone actions** — Voice-to-text input (`expo-speech-recognition`, configured for `en-IN`) and local contact calling / scheduled call reminders (`expo-contacts`, `expo-notifications`). *Requires a native development build; unavailable in standard Android Expo Go.*

## Architecture & Stack

| Layer | Technologies |
|---|---|
| **Mobile & Web App** | Expo (`~57`), React Native (`0.86`), Expo Router, Supabase Auth (Google OAuth) |
| **Backend API** | FastAPI, SQLAlchemy 2, PostgreSQL (`psycopg`), PyJWT (Supabase JWKS / HS256) |
| **AI Orchestration** | OpenAI Agents SDK (`gemini`, `deepseek`, or `groq` via OpenAI-compatible client) |
| **Execution & Tools** | Composio, Swiggy MCP, Firecrawl, Browserbase, E2B Code Interpreter, Inngest, Expo Push |

### Project Layout

```text
.
├── src/
│   ├── app/                # Expo Router screens (index, tools, wrapped, tabs: chat, feed, ideas, tasks, settings)
│   ├── components/         # Chat bubbles, approval cards, sandbox/browser previews, modals
│   ├── context/            # Auth, Conversation (persisted active thread), and Theme providers
│   ├── lib/                # Supabase client setup
│   └── services/           # API client (streaming, run recovery, OAuth, tasks, memories) & phone helper
├── backend/
│   ├── app/
│   │   ├── routers/        # FastAPI endpoints (chat, integrations, tasks, wrapped)
│   │   ├── ai_service.py   # Supervisor agent, tools, and streaming runtime
│   │   ├── subagents.py    # Food, Browser, Code, and Wrapped specialist registry
│   │   ├── agent_run_service.py    # Durable AgentRun + sequenced event stream
│   │   ├── conversation_service.py # Token-aware context compaction & Composio session restoration
│   │   ├── decision_service.py     # Gemini Decisions API prompt-injection & greeting router
│   │   ├── heartbeat_*.py          # Proactive sensors, triage engine & quiet-hours digest
│   │   └── *_service.py    # Auth, Browserbase, Composio, Firecrawl, Inngest, Memory, E2B, Quota, Swiggy, Wrapped
│   ├── tests/              # Backend unittest suite
│   ├── pyproject.toml      # Python >= 3.12 dependencies
│   └── run.py              # Uvicorn entry point (0.0.0.0:8000)
├── assets/                 # Cooper icons, splash screens, mascot avatars, and demo media (Cooper-AI-While-You-Sleep.mp4, cooper-preview.gif)
├── docs/                   # Architecture & implementation notes
├── .env.example            # Frontend (and shared) environment template
└── eas.json                # EAS Build profiles (development, preview, production)
```

## Getting Started

### Prerequisites

- **Node.js** & **npm**
- **Python `>= 3.12`** & **[`uv`](https://docs.astral.sh/uv/)**
- **PostgreSQL** database (or compatible `DATABASE_URL`)
- **Supabase** project with Google OAuth configured
- At least one supported LLM API key (**Gemini**, **DeepSeek**, or **Groq**)

### 1. Configure Environment Variables

Copy the example environment files for the frontend and backend:

```bash
cp .env.example .env
cp backend/.env.example backend/.env
```

> On Windows PowerShell, use `Copy-Item .env.example .env` and `Copy-Item backend\.env.example backend\.env`.

#### Frontend (`.env`)

| Variable | Required | Purpose |
|---|---|---|
| `EXPO_PUBLIC_SUPABASE_URL` | Yes | Supabase project URL for authentication |
| `EXPO_PUBLIC_SUPABASE_PUBLISHABLE_KEY` | Yes | Supabase publishable/anon key |
| `EXPO_PUBLIC_API_URL` | Recommended | Backend base URL (e.g. `http://127.0.0.1:8000` or your LAN IP for physical devices) |

#### Backend (`backend/.env`)

| Variable | Required | Purpose |
|---|---|---|
| `DATABASE_URL` | Yes | PostgreSQL connection string (`postgresql+psycopg://...`) |
| `LLM_PROVIDER` | Yes | `gemini` (default), `deepseek`, or `groq` |
| `GEMINI_API_KEY` / `DEEPSEEK_API_KEY` / `GROQ_API_KEY` | Yes (for active provider) | LLM API key and optional model/decision overrides (`*_MODEL`, `*_MEMORY_MODEL`, `GEMINI_DECISION_MODEL`) |
| `SUPABASE_URL` | Yes | Supabase project URL used for JWKS JWT verification |
| `SUPABASE_JWT_AUDIENCE` | Optional | Expected JWT audience (defaults to `authenticated`) |
| `SUPABASE_JWT_SECRET` | Optional | Only required for legacy `HS256` Supabase tokens |
| `COMPOSIO_API_KEY` | Optional | Enables Gmail, Calendar, Tasks, Drive, Docs, Sheets, YouTube, Slack, Notion, GitHub, Splitwise, LinkedIn, Reddit, Discord, and Telegram |
| `BROWSERBASE_API_KEY` / `BROWSERBASE_AGENT_ID` | Optional | Enables live interactive browser sessions (`browse_web`) |
| `FIRECRAWL_API_KEY` | Optional | Enables fast web search & Markdown scraping (`web_search_and_scrape`) |
| `E2B_API_KEY` | Optional | Enables the isolated Python & chart sandbox (`run_python_sandbox`) |
| `SWIGGY_TOKEN_ENCRYPTION_KEY` | Optional | Fernet key for encrypted Swiggy OAuth tokens (see root `.env.example` for `SWIGGY_*` vars) |
| `INNGEST_EVENT_KEY` / `INNGEST_SIGNING_KEY` | Optional | Enables durable scheduled runs and Swiggy order polling (falls back to local execution when unset) |
| `COOPER_ENFORCE_QUESTION_LIMIT` / `COOPER_MAX_FREE_QUESTIONS` | Optional | Controls the free-plan question quota (defaults to `true` / `3`) |
| `COMPACTION_TRIGGER_TOKENS` / `RECENT_VERBATIM_TOKENS` / `HARD_CONTEXT_TOKEN_LIMIT` | Optional | Tune context compaction thresholds (defaults: `60000` / `16000` / `90000`) |

To generate a `SWIGGY_TOKEN_ENCRYPTION_KEY`:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

### 2. Run the Backend

```bash
cd backend
uv sync
uv run python run.py
```

The FastAPI server starts on `http://0.0.0.0:8000` (so phones on the same Wi-Fi network can reach it) and exposes a health check at [`/health`](http://localhost:8000/health).

### 3. Run the Mobile / Web App

From the repository root:

```bash
npm install
npm start
```

Or launch a specific target directly:

```bash
npm run android
npm run ios
npm run web
```

To test native speech recognition and local contact/notification integrations on a device, create a development build using the profiles in [eas.json](eas.json).

## Testing & Linting

Run the backend unit tests from `backend/`:

```bash
cd backend
uv run python -m unittest discover -s tests -v
```

Run frontend linting from the repository root:

```bash
npm run lint
```

## Upcoming

- **Webhook-triggered autonomous agent** — Activate Cooper AI automatically from external webhook events with no manual prompt required, enabling event-driven routines and proactive notifications.

## License

MIT — see [LICENSE](LICENSE).
