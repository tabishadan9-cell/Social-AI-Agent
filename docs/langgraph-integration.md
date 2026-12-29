# LangGraph integration

Verified package versions were LangGraph 1.3.1 and langgraph-checkpoint-postgres 3.3.0. The shared AgentState carries the plan, typed task outputs, bounded attempts, and the approval decision. The checkpoint thread ID combines the workspace owner and run ID. Agent services retrieve relevant RAG and memory records at execution time.

```mermaid
flowchart TD
  F[Frontend API] --> S[Supervisor route]
  A[Automation worker] --> S
  S --> R[Research]
  S --> W[Writer]
  S --> I[Image Retrieval]
  S --> V[Review]
  S --> X[Analytics on request]
  R --> S
  W --> S
  I --> S
  V -->|Results or bounded revision| S
  X --> S
  K[(RAG and memory)] -. relevant context .-> W
  K -. relevant context .-> V
  S -->|Reviewed manual batch| H[Approval interrupt]
  H -->|Approve| S
  H -->|Reject| E[End]
  S -->|Automatic or approved batch| T[Scheduling]
  T --> S
  S -->|Finished or blocked| E
  E --> D[(Workflow results and scheduled entries)]
  D --> M[Memory suggestions]
  D -->|Due entry| P[Celery publishing worker]
  P --> Q[(Verified delivery)]
  Q --> Y[Periodic analytics]
  Y --> K
```

## Endpoints

- POST /api/v1/workflows starts an account-scoped run.
- GET /api/v1/workflows/{run_id} reads progress and results.
- GET /api/v1/workflows/{run_id}/events streams sanitized progress.
- POST /api/v1/workspace/posts/{post_id}/approve records approval and resumes the graph when the batch is ready.
- POST /api/v1/workflows/{run_id}/reject ends a paused approval.
- POST /api/v1/workflows/{run_id}/resume resumes recovery or continues a fully approved batch.
- POST /api/v1/workflows/{run_id}/control/{action} applies existing run controls.

## Run locally

From the repository root, run docker compose --profile application up -d --build. Mount the local models under .cache/models and configure the existing specialist services as described in the README. Keep live publishing disabled during mocked integration tests.

This change reuses the existing workflow, scheduling, publishing, and checkpoint tables. No database migration is required. Workflows parked on the previous application-level approval checkpoint can still use that approval path.

## Changed files

- backend/app/agents/supervisor.py
- backend/app/main.py
- backend/app/services/application.py
- frontend/src/pages/ai-agents-page.tsx
- backend/tests/test_knowledge.py
- backend/app/schemas/supervisor.py
- backend/app/services/workflow_jobs.py
- backend/app/workers/automation.py
- backend/app/api/workflow_jobs.py
- backend/app/api/automation.py
- backend/tests/test_workspace.py
- backend/tests/test_automation.py
- docs/langgraph-integration.md

## Scope

The production graph uses AsyncPostgresSaver and astream through the existing background runtime. Specialist stages in one thread remain serialized because the review and revision state is shared. Publishing and periodic analytics run independently. Review can request bounded research, writing, or image revisions. User-requested revision continues through the existing Automation revision flow. AI Agents subscribes to the authenticated progress stream. Snapshot requests discover new runs and provide a fallback after disconnects.

[LangGraph interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts) · [LangGraph streaming](https://docs.langchain.com/oss/python/langgraph/streaming)
Automation History uses its existing rejection endpoint to end native approval interrupts.
Verification used a fresh PostgreSQL and pgvector database. All 74 tests passed, including native approval and rejection, resumed checkpoints, the progress endpoint, both automation approval modes, and existing mocked provider tests.
The async regression covers an interrupted stage resumed through a fresh checkpoint connection. The automation integration reaches mocked provider verification, analytics collection, and workflow memory suggestions, and verifies that repeated delivery executes only one provider create request.
