# Supervisor Agent API

Run the backend from the backend directory with:

```powershell
.venv/Scripts/python.exe -m uvicorn app.main:app
```

## Plan a workflow

**POST /api/v1/supervisor/plan**

```json
{
  "goal": "Research and draft a LinkedIn post about workflow testing",
  "platform": "linkedin",
  "instructions": ["Use a practical tone"],
  "requirements": [
    {"stage": "research", "instruction": "Find common testing problems"},
    {"stage": "writing", "instruction": "Include an example", "required_terms": ["example"]}
  ]
}
```

Optional fields include `source_material` for supplied drafts or evidence and `stages` for explicit stage selection. When explicit stages or stage-specific requirements are supplied, the requested stages are their union. Otherwise the planner infers supported stages from the goal text. Writing always adds review. Scheduling produces proposed times.

## Run a workflow

**POST /api/v1/supervisor/run**

Accepts the same brief and returns the run ID, planned tasks, per-task attempts, verified outputs, and a termination reason. Run statuses are `succeeded`, `failed`, `blocked`, and `needs_input`. Invalid request bodies return HTTP 422. The current endpoint executes within one request and returns the run state in its response.

The default backend starts with an empty specialist registry. Planning works immediately. A run that requires an unimplemented specialist reports that dependency as blocked. No live publishing action is exposed.

## Research Agent

With PostgreSQL, SearXNG, and Ollama running, enable the Research specialist by exporting `RESEARCH_DATABASE_URL` in the backend process environment. Use a PostgreSQL URL with the app database credentials. The Compose configuration maps the app database to 127.0.0.1:5433, SearXNG to port 8888, and Ollama to port 11434.

From the repository root, the existing containers can be started with `docker compose up -d postgres searxng ollama`. Provision `qwen3:1.7b` inside the Ollama service if needed. SearXNG must permit JSON responses. The supplied Compose settings already include JSON.

From `backend`, run `.venv/Scripts/python.exe -m app.database.research` once to create the research table, then start the FastAPI service. Optional environment overrides are `RESEARCH_SEARXNG_URL`, `RESEARCH_OLLAMA_URL`, `RESEARCH_MODEL`, and `RESEARCH_ROUNDS` (1–4, default 3).

Submit a brief with `"stages":["research"]` to the Supervisor run endpoint to run research before a Writer is available. Its research artifact contains a summary, claim-level evidence quotes, source IDs, original and resolved URLs, source credibility assessments, retrieval and available publication dates, post topics, and unresolved gaps. PostgreSQL stores the report by workflow ID. Insufficient research is saved and blocks dependent writing. An unavailable service is reported as blocked. A full research-and-writing request will still need a registered Writer and Review Agent.

The normal test suite uses controlled search and reasoning responses. Point `RESEARCH_TEST_DATABASE_URL` at an isolated PostgreSQL test database to additionally verify storage and retry-safe updates.

## Content Writer Agent

Set `WRITER_DATABASE_URL` to a PostgreSQL database with pgvector available. Initialize the Writer tables from `backend` with `.venv/Scripts/python.exe -m app.database.writer`. Optional environment overrides are `WRITER_OLLAMA_URL`, `WRITER_MODEL` (default `qwen3:1.7b`), `WRITER_EMBEDDING_PATH` (default the project BGE-small-en-v1.5 cache), and `WRITER_WORKSPACE` (default `local`).

To populate the development workspace's writing RAG, pass `--notes path/to/notes.json` to the storage initialization command. This replaces that workspace's saved notes. For example:

```json
[
  {"kind": "preference", "text": "Use a conversational tone. Prefer clear examples and short paragraphs."},
  {"kind": "knowledge", "text": "Our workshops are intended for software engineers new to AI workflows."}
]
```

Include a `writing` object in the Supervisor brief to specify `count` (1–3 posts), `variations` per topic (1–3), `language`, `content_type` (`post` or `caption`), `audience`, and `tone` (`professional`, `educational`, or `conversational`). The top-level `platform` selects LinkedIn, Facebook, Instagram, or X. Explicit options take precedence over inferred defaults.

Request research and writing together to use original URLs from the Research report. The writing task returns a `content` batch with the selected plan and structured drafts. Each draft contains its hook, body, caption, hashtags, CTA, image prompt, source URLs and assembled `publish_text`. Draft IDs remain stable across revisions within a workflow. A missing Review Agent blocks the final workflow after writing, while the Writer's validated drafts remain saved as drafts.

The backend currently uses a configured local workspace. Frontend settings and authenticated per-user workspaces can be connected when the frontend integrates with the backend. The X budget uses a conservative weighted estimate for standard posts. Final network-specific acceptance checks belong at the publishing boundary.

## Image Search and Retrieval

Include `"images"` in the requested stages, or request that the Supervisor find or attach an image while preparing a post. The Supervisor adds writing as a prerequisite and routes the draft and exact attachment version to review. A request without the image stage retains the text-only workflow.

Set `IMAGE_DATABASE_URL` to the same database as the Writer and match `IMAGE_WORKSPACE` to `WRITER_WORKSPACE`. Initialize the Writer tables first, then run `.venv/Scripts/python.exe -m app.database.images` from `backend`. Ensure the local CLIP model `openai/clip-vit-base-patch32` is present in `.cache/models/clip-vit-base-patch32`, or set `IMAGE_CLIP_PATH` to an existing local model directory. Optional overrides include `IMAGE_OLLAMA_URL`, `IMAGE_SEARXNG_URL`, `IMAGE_OPENVERSE_URL`, `IMAGE_STORAGE_PATH`, and `IMAGE_ROUNDS` (1–3).

Set IMAGE_ALLOW_UNVERIFIED=false to require verified CC0 assets. Set `IMAGE_ALLOW_CC_BY=true` only after confirming the target account's publishing terms permit that workflow. It additionally accepts CC BY 4.0 when the source identifies a creator and the complete credit, license link, source link and modification notice fit the post. Unknown and other licenses are filtered out. Metadata checks do not independently establish ownership, releases, or the validity of all rights. The Reviewer should examine these details before publishing.

Review receives images keyed by Writer draft ID. The response includes the relative storage filename, landing page, original and downloaded URLs, creator, license, attribution, dimensions, byte size, perceptual hash, relevance score and attribution-inclusive publish text. The reference schema pairs each attachment with a fingerprint of the exact draft copy. Optimized media is stored locally; the path in the response is relative to `IMAGE_STORAGE_PATH`. A missing image blocks review and is reported for each affected draft. By default, `IMAGE_ALLOW_UNVERIFIED=true` searches for relevant photos and diagrams without a license filter. This mode records the source, labels the license as unverified and requires human approval.

## Review Agent

Set `REVIEW_DATABASE_URL` to the application PostgreSQL database, match `REVIEW_WORKSPACE` to the Writer and Images workspace, and initialize the Writer tables before running `.venv/Scripts/python.exe -m app.database.review` from `backend`. Configure a private LanguageTool HTTP server with `REVIEW_LANGUAGE_TOOL_URL` (default `http://127.0.0.1:8010`). The Review Agent sends draft text to that service, so use an endpoint approved for the workspace. Ollama defaults to `qwen3:1.7b` and can be configured with `REVIEW_OLLAMA_URL` and `REVIEW_MODEL`. Image review uses the same CLIP model path, storage directory, and CC BY policy as the Images stage.

To seed the duplicate-check corpus, run `.venv/Scripts/python.exe -m app.database.review --published path/to/posts.json` with an array of records containing `post_id` (UUID) and `text` (published text). Entries are upserted in the configured workspace. A future publisher can update the same index after posts are published.

The Review task returns per-post scores, weighted category points, issue codes, feedback, and an aggregate `passed`, `needs_revision`, or `rejected` status. The default passing score is 51 out of 100. A score of 50 requires revision. Scores below 50 are rejected. A critical issue forces rejection independently of the score. Style, grammar and general quality suggestions remain visible as feedback. A blocking violation can prevent passing even when the total meets 51. For text-only posts, image quality is marked inapplicable and the remaining weights are normalized to 100.

Configure the scoring policy through `REVIEW_POLICY` as JSON with `pass_threshold`, `revision_threshold`, and an optional complete `weights` object totaling 100. Review history is saved by workspace, workflow ID and attempt. The Supervisor returns `needs_human_review` when required, with an escalation reason and structured issues. That response is the notification for API clients; delivery to a frontend or external alert channel is a separate integration.
