from contextlib import ExitStack
from functools import partial
from uuid import UUID

from pydantic import SecretStr

from app.agents.analytics import analytics_worker, latest_report
from app.agents.scheduling import scheduling_worker
from app.agents.supervisor import Supervisor
from app.agents.supervisor_planning import build_plan
from app.core.image_settings import ImageSettings
from app.core.research_settings import ResearchSettings
from app.core.review_settings import ReviewSettings
from app.core.writer_settings import WriterSettings
from app.schemas.supervisor import Stage
from app.rag.knowledge import retrieve


def workspace_supervisor(database_url: str, user: UUID, state: dict, stack: ExitStack) -> Supervisor:
    from app.services.images import build_image_tool
    from app.services.research import build_research_agent
    from app.services.review import build_review_agent
    from app.services.writer import build_writer_agent

    credentials = SecretStr(database_url)
    workspace = str(user)
    writing = (state.get("preferences") or {}).get("writing") or {}
    notes = [writing.get("guidance", ""), "Tone preference: " + writing.get("tone", "Professional")]
    notes.extend(writing.get("tags", []))
    store_notes = [str(note).strip()[:500] for note in notes[:10] if str(note).strip()]
    from app.database.research import research_engine
    from app.services.scheduling import preferences_for

    analytics_engine = research_engine(database_url)
    stack.callback(analytics_engine.dispose)
    feedback = latest_report(analytics_engine, user, "weekly") or {}
    advice = feedback.get("recommendations", {})
    store_notes.extend(advice.get("writing", [])[:3])
    preferences = preferences_for(state)
    if feedback.get("timezone") == preferences["timezone"] and feedback.get("publishing_windows"):
        preferences = {**preferences, "engagement": feedback["publishing_windows"]}
    scheduling_state = {**state, "schedulingPreferences": preferences}

    workers = {
        Stage.ANALYTICS: analytics_worker(analytics_engine, user),
        Stage.SCHEDULING: scheduling_worker(scheduling_state),
        Stage.RESEARCH: build_research_agent(ResearchSettings(database_url=credentials), stack),
        Stage.WRITING: build_writer_agent(
            WriterSettings(database_url=credentials, workspace=workspace), stack, preferences=store_notes,
        ),
        Stage.IMAGES: build_image_tool(ImageSettings(database_url=credentials, workspace=workspace), stack),
        Stage.REVIEW: build_review_agent(ReviewSettings(database_url=credentials, workspace=workspace), stack, preferences=store_notes),
    }
    def with_feedback(worker, suggestions):
        def run(context):
            if suggestions:
                instructions = [*context.brief.instructions, *suggestions[:3]][:20]
                context = context.model_copy(update={"brief": context.brief.model_copy(update={"instructions": instructions})})
            return worker(context)
        return run

    def with_knowledge(worker, stage):
        categories = ("profile", "experience", "skills", "projects", "achievements",
                      "writing", "brand", "preferences", "feedback")

        def run(context):
            query = context.brief.goal + " " + " ".join(context.brief.instructions)
            try:
                result = retrieve(analytics_engine, user, query[:1000], categories=categories, purpose=stage.value)
            except ValueError:
                result = {"matches": []}
            notes = [{key: str(item[key]) for key in ("id", "title", "text", "category", "provenance", "updated_at")}
                     for item in result["matches"] if item["provenance"] == "user_provided"]
            if stage == Stage.WRITING:
                notes.extend({"id": str(item["id"]), "title": item["title"], "text": item["text"],
                              "category": item["category"], "provenance": item["provenance"],
                              "source": item["source"] or "", "updated_at": str(item["updated_at"])}
                             for item in result["matches"] if item["provenance"] == "unverified_external")
            return worker(context.model_copy(update={"workspace_knowledge": notes}))
        return run

    for stage in (Stage.WRITING, Stage.REVIEW):
        workers[stage] = with_knowledge(workers[stage], stage)
    for stage in (Stage.RESEARCH, Stage.IMAGES):
        workers[stage] = with_feedback(workers[stage], advice.get(stage.value, []))
    review_enabled = (state.get("agentSettings") or {}).get("review", True)

    url = analytics_engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
    return Supervisor(workers, planner=partial(build_plan, review_enabled=review_enabled),
                      checkpoint_url=url, checkpoint_owner=str(user))
