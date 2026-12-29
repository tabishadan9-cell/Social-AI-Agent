from asyncio import to_thread
from contextlib import ExitStack, asynccontextmanager
from os import environ, getenv
from pathlib import Path

from fastapi import FastAPI

from app.agents.supervisor import Supervisor
from app.api.knowledge import router as knowledge_router
from app.api.automation import router as automation_router
from app.api.analytics import router as analytics_router
from app.api.publishing import router as publishing_router
from app.api.scheduling import router as scheduling_router
from app.api.workspace import router as workspace_router
from app.api.workflow_jobs import router as jobs_router
from app.api.supervisor import router as supervisor_router
from app.core.image_settings import ImageSettings
from app.core.research_settings import ResearchSettings
from app.core.review_settings import ReviewSettings
from app.core.writer_settings import WriterSettings
from app.schemas.supervisor import Stage


def start_local_publisher(stack: ExitStack):
    from dotenv import dotenv_values
    from app.core.writer_settings import PROJECT

    settings = dotenv_values(PROJECT / ".env")
    if environ.get("SOCIALAGENT_START_PUBLISHER", settings.get("SOCIALAGENT_START_PUBLISHER")) != "1":
        return
    if environ.get("PUBLISHING_ENABLED", settings.get("PUBLISHING_ENABLED", "1")) != "1":
        return
    from app.services.publishing import cipher
    from app.workers.scheduling import local_publisher

    if not environ.get("PUBLISHING_ENCRYPTION_KEY"):
        key_path = environ.get("PUBLISHING_KEY_FILE", settings.get("PUBLISHING_KEY_FILE"))
        if not key_path:
            raise RuntimeError("The local publisher requires a configured key file.")
        environ["PUBLISHING_ENCRYPTION_KEY"] = Path(key_path).read_text(encoding="utf-8").strip()
    cipher()
    environ["PUBLISHING_ENABLED"] = "1"
    stack.enter_context(local_publisher())


def create_app(supervisor: Supervisor | None = None, *, database_url: str | None = None, workflow_factory=None, media_root: Path | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        with ExitStack() as stack:
            url = database_url or getenv("APP_DATABASE_URL")
            if url:
                from sqlalchemy import text

                from app.core.writer_settings import PROJECT
                from app.database import images, research, review, workspace, writer
                from app.services import scheduling
                from app.services.application import workspace_supervisor
                from app.services.workflow_jobs import WorkflowJobs

                engine = research.research_engine(url)
                stack.callback(engine.dispose)
                with engine.begin() as connection:
                    connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
                    for module in (workspace, research, writer, images, review, scheduling):
                        module.metadata.create_all(connection)
                from app.rag.workflow_memory import backfill_recent
                with engine.begin() as connection:
                    backfill_recent(connection)
                from app.agents.supervisor import run_checkpoint_async, setup_checkpoints

                checkpoint_url = engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
                await to_thread(run_checkpoint_async, setup_checkpoints(checkpoint_url))
                app.state.workspace = workspace.WorkspaceStore(engine)
                app.state.media_root = media_root or Path(getenv("APP_MEDIA_ROOT", str(PROJECT / ".cache" / "uploads")))
                app.state.workflows = WorkflowJobs(
                    app.state.workspace, workflow_factory or (lambda user, state, resources: workspace_supervisor(url,user,state,resources)),
                    app.state.media_root, ImageSettings().storage_path,
                )
                stack.callback(app.state.workflows.close)
                if database_url is None:
                    start_local_publisher(stack)
            elif supervisor is None:
                workers = {}
                settings = ResearchSettings()
                writer = WriterSettings()
                if settings.database_url:
                    from app.services.research import build_research_agent

                    workers[Stage.RESEARCH] = build_research_agent(settings, stack)
                if writer.database_url:
                    from app.services.writer import build_writer_agent

                    workers[Stage.WRITING] = build_writer_agent(writer, stack)
                images = ImageSettings()
                if images.database_url:
                    from app.services.images import build_image_tool

                    workers[Stage.IMAGES] = build_image_tool(images, stack)
                review = ReviewSettings()
                if review.database_url:
                    from app.services.review import build_review_agent

                    workers[Stage.REVIEW] = build_review_agent(review, stack)
                app.state.supervisor = Supervisor(workers)
            yield

    app = FastAPI(title="SocialAgent AI", lifespan=lifespan)
    app.state.supervisor = supervisor if supervisor is not None else Supervisor()
    app.include_router(supervisor_router)
    app.include_router(workspace_router)
    app.include_router(jobs_router)
    app.include_router(scheduling_router)
    app.include_router(publishing_router)
    app.include_router(analytics_router)
    app.include_router(automation_router)
    app.include_router(knowledge_router)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
