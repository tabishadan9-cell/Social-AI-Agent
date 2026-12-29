# SocialAgent AI

SocialAgent AI is a self-hosted workspace for researching, writing, reviewing, and scheduling social posts. It runs Qwen3 1.7B locally through Ollama. You can step through a workflow one stage at a time or let it run automatically, then review the result in Content Studio.

The workspace supports LinkedIn, Facebook, Instagram, and X. Drafting and review work without a social account connection. Publishing and analytics collection are opt-in.

## What you can do

- **AI Agents** — Start with a topic, choose the stages, and follow progress. Pause, step, resume, or cancel between stages. PostgreSQL checkpoints let interrupted runs resume from the last completed stage.
- **Content Studio** — Write or edit drafts, inspect review scores and sources, upload media, and approve reviewed posts. Select multiple items to delete drafts or media, or withdraw approval requests while keeping the drafts.
- **Calendar** — Preview suggested times, schedule approved drafts, and manage recurring rules in your time zone.
- **Knowledge & Memory** — Index notes, feedback, PDFs, DOCX, TXT, Markdown, and public pages. Search by keyword or meaning. Review suggested memories before saving them.
- **Accounts and Analytics** — Connect provider profiles, track publishing outcomes, and review daily, weekly, or monthly reports when provider permissions allow.

## Run locally

The instructions below use Docker Compose v2, Python 3.12, and Node.js 24 with npm. Run them from the repository root. On Windows, you can run the Docker commands in WSL and the application in PowerShell.

### 1. Configure the workspace

Clone the repository and create a local `.env` from [the example](.env.example). On a fresh checkout, this command generates independent random secrets for the empty entries and refuses to overwrite an existing file.

```sh
git clone https://github.com/tabishadan9-cell/Social-AI-Agent.git
cd Social-AI-Agent
python -c "from pathlib import Path; from secrets import token_hex; lines = Path('.env.example').read_text().splitlines(); Path('.env').open('x').write('\n'.join(s + token_hex(32) if s.endswith('=') and s != 'PUBLISHING_KEY_FILE=' else s for s in lines) + '\n')"
```

Keep `.env`, provider credentials, and encryption keys private. The example disables the local publishing worker. The Compose application profile also defaults to disabled delivery and analytics collection.

### 2. Start the local services

```sh
docker compose up -d postgres ollama searxng
docker compose exec ollama ollama pull qwen3:1.7b
docker compose run --rm -d --no-deps -p 127.0.0.1:8010:8081 language-tool
```

The last command exposes LanguageTool for a host-based API. For the all-container setup below, skip that command and let Compose start LanguageTool on its internal network.

### 3. Install the Python dependencies and download the models

Create a virtual environment under `backend`. In PowerShell, use `.\.venv\Scripts\Activate.ps1` in place of the activation command below.

```sh
cd backend
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cd ..
```

Download the embedding model for writing and knowledge search, and CLIP for image ranking. The application loads both from disk.

```sh
python -c "from huggingface_hub import snapshot_download; snapshot_download('BAAI/bge-small-en-v1.5', local_dir='.cache/models/bge-small-en-v1.5'); snapshot_download('openai/clip-vit-base-patch32', local_dir='.cache/models/clip-vit-base-patch32')"
```

### 4. Start the API and frontend

From the project root with the virtual environment active, start FastAPI. This command reads the local database password, sets the connection URL for this process, and disables publishing. The API creates the PostgreSQL tables and LangGraph checkpoint storage at startup.

```sh
cd backend
python -c "import os, uvicorn; from dotenv import dotenv_values; from urllib.parse import quote; password = quote(dotenv_values('../.env')['POSTGRES_PASSWORD'], safe=''); os.environ['APP_DATABASE_URL'] = f'postgresql+psycopg://socialagent:{password}@127.0.0.1:5433/socialagent'; os.environ['PUBLISHING_ENABLED'] = '0'; uvicorn.run('app.main:app', host='127.0.0.1', port=8000, access_log=False)"
```

In a second terminal, from the repository root:

```sh
cd frontend
npm ci
npm run dev
```

Open [SocialAgent AI](http://localhost:5173) and sign up for a local workspace. Save your recovery code. The frontend proxies `/api` to FastAPI. Check [API health](http://localhost:8000/health) or explore the [interactive API reference](http://localhost:8000/docs).

| Service | Host address |
| --- | --- |
| Frontend | `http://localhost:5173` |
| FastAPI | `http://localhost:8000` |
| PostgreSQL with pgvector | `127.0.0.1:5433` |
| Ollama | `http://localhost:11434` |
| SearXNG | `http://localhost:8888` |
| LanguageTool | `http://localhost:8010` |

### Run the application in Docker instead

After preparing `.env`, pulling Qwen3, and downloading the two Python models, run the application profile from the root. It includes the API, frontend, LanguageTool, Valkey, Celery Beat, and separate workers for automation and general tasks.

```sh
docker compose --profile application up -d api frontend celery-worker automation-worker celery-beat
docker compose --profile application ps
```

The containers mount `.cache/models` read-only and use Docker volumes for uploads and retrieved images. Host development stores media under `.cache/uploads` and `.cache/post-images`. Use one runtime at a time on the default ports.

## Try a first workflow

1. In **AI Agents**, enable Writer and Review. Add Research for a source-backed post, or Image Retrieval for a photo or diagram.
2. Choose a platform and enter a topic such as *Explain how a neural network passes inputs through hidden layers*. Start in manual or automatic mode.
3. Follow the stage results. Research checks source excerpts and requires evidence from at least two publisher groups. If it cannot substantiate a topic, dependent stages stop and the run displays the gaps.
4. Open **Content Studio** to inspect the draft. A score of 51/100 or higher can pass Review. Critical issues and failed validation checks can still block approval.
5. To schedule, enable a profile with post and scheduling permissions in **Accounts**. Preview available times in **Calendar**. Delivery requires a separate provider connection and publishing authorization.

The Supervisor uses LangGraph to coordinate Research, Analytics, Writer, Image Retrieval, Review, and Scheduling. Interactive runs use `POST /api/v1/workflows`. The UI receives progress through server-sent events and uses a WebSocket for automation updates.

### Images and approval

SearXNG finds existing photos and diagrams. CLIP ranks the candidates against the post, and Review checks the resulting image. With `IMAGE_ALLOW_UNVERIFIED=true`, the tool records the source and labels the license as unverified. These drafts require human approval. Set the flag to `false` for verified CC0 search, or also enable `IMAGE_ALLOW_CC_BY=true` for supported CC BY 4.0 assets.

Deleting media detaches it from drafts and clears their approvals. Scheduled and published posts retain their attachments. Withdrawing a pending workflow request keeps the draft and cancels the pending batch, including its other requests.

## Automation and publishing

In **Settings → Automation**, create a rule for a profile, topic, time zone, recurrence, and approval mode. Celery Beat scans for due occurrences. The automation worker deduplicates occurrences and resumes eligible checkpoints. Keep the automation queue at concurrency one when using a single local model.

The application can plan and schedule posts with publishing disabled. To enable delivery, configure the provider connection, a stable Fernet key in `PUBLISHING_ENCRYPTION_KEY`, and workspace authorization. Set `PUBLISHING_ENABLED=1` on the publishing worker. The emergency stop blocks new provider requests. Verify an uncertain delivery before retrying it.

- **LinkedIn** — Set `PUBLISH_LINKEDIN_CLIENT_ID`, `PUBLISH_LINKEDIN_CLIENT_SECRET`, and `PUBLISH_LINKEDIN_REDIRECT_URI`. Register the HTTPS callback ending in `/api/v1/publishing/linkedin/callback`. Profile sign-in uses OpenID Connect. Sharing also requires `w_member_social`. Personal publishing checks human approval against the exact reviewed text and image.
- **X** — Configure `PUBLISH_X_CLIENT_ID` and, for confidential clients, `PUBLISH_X_CLIENT_SECRET`. The OAuth callback ends in `/api/v1/publishing/x/callback`.
- **Facebook Pages and Instagram professional accounts** — Use the operator connection tool from `backend` with the required provider scopes. Instagram image delivery also needs a reachable HTTPS `PUBLISHING_MEDIA_ORIGIN`.

For local HTTPS with Vite, set `SOCIALAGENT_HTTPS_CERT` and `SOCIALAGENT_HTTPS_KEY` to trusted PEM files. Keep OAuth query strings and signed media URLs out of access logs.

For the Windows host API, the optional LinkedIn-only worker polls every five seconds. Set `SOCIALAGENT_START_PUBLISHER=1` and supply the encryption key or a `PUBLISHING_KEY_FILE` path. Use this worker or Celery delivery for a given database.

Analytics collection is independent. Set `ANALYTICS_COLLECTION_ENABLED=1` for authorized collection from verified deliveries. Available metrics depend on provider permissions. Reports retain missing values and feed recent recommendations into later workflows.

## Development and tests

```sh
cd backend
python -m pytest -q
```

For the database integration tests, point `APP_TEST_DATABASE_URL`, `RESEARCH_TEST_DATABASE_URL`, `WRITER_TEST_DATABASE_URL`, `IMAGE_TEST_DATABASE_URL`, and `REVIEW_TEST_DATABASE_URL` at an **isolated PostgreSQL test database with pgvector**. Tests requiring an unset URL are skipped. Use a disposable database, since the tests write records and initialize tables.

```sh
cd frontend
npm run build
```

The frontend build runs TypeScript checks and bundles the application with Vite.

## Project layout

| Path | Purpose |
| --- | --- |
| [backend/app](backend/app) | FastAPI routes, LangGraph agents, integrations, storage, and workers |
| [backend/tests](backend/tests) | Agent, API, persistence, and provider tests |
| [frontend/src](frontend/src) | React and TypeScript workspace, pages, and API clients |
| [infrastructure](infrastructure) | Dockerfiles, database initialization, and monitoring configuration |
| [docker-compose.yml](docker-compose.yml) | Local services, application workers, and optional tracing |
| [docs](docs) | [Architecture](docs/architecture.md), [API examples](docs/api-documentation.md), and [LangGraph integration](docs/langgraph-integration.md) |
