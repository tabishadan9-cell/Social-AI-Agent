from datetime import UTC, datetime, timedelta
import logging
from os import getenv
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, Field

from app.core.models import DEFAULT_OLLAMA_MODEL
from app.schemas.supervisor import SchedulingOutput, Stage
from app.services.scheduling import local_time, preferences_for, propose

PLATFORM_NAMES = {"linkedin": "LinkedIn", "facebook": "Facebook", "instagram": "Instagram", "x": "X (Twitter)"}


class RankedSlots(BaseModel):
    slots: list[AwareDatetime] = Field(max_length=25)


def rank_historical_slots(state, platform, count):
    prefs = preferences_for(state)
    history = [item for item in prefs.get("engagement", []) if item["platform"] == platform]
    if not history:
        return []
    zone = ZoneInfo(prefs["timezone"])
    now = datetime.now(UTC)
    today = now.astimezone(zone).date()
    observed = {(item["weekday"], item["time"]): item for item in history if item["observations"] >= 3}
    candidates = {}
    for offset in range(14):
        day = today + timedelta(days=offset)
        if day.weekday() not in prefs["days"]:
            continue
        for hour in prefs["times"]:
            evidence = observed.get((day.weekday(), hour))
            if evidence is None:
                continue
            try:
                slot = local_time(f"{day}T{hour}", zone.key)
            except ValueError:
                continue
            if slot > now:
                candidates[slot] = evidence
    ranked = sorted(candidates, key=lambda slot: (-candidates[slot]["mean_engagement"], slot))
    if not ranked:
        return []
    try:
        from langchain_ollama import ChatOllama

        client = ChatOllama(model=getenv("SCHEDULING_MODEL", DEFAULT_OLLAMA_MODEL),
                           base_url=getenv("SCHEDULING_OLLAMA_URL", "http://127.0.0.1:11434"),
                           temperature=0, client_kwargs={"timeout": 35})
        evidence = [{"utc": slot.isoformat(), **candidates[slot]} for slot in ranked[:25]]
        response = client.with_structured_output(RankedSlots).invoke([
            ("system", "Rank publishing times using only the supplied engagement evidence. "
                       "Favor stronger evidence and distribute posts across days. Return only supplied UTC timestamps."),
            ("human", f"Rank up to {count} timestamps from the following observations: {evidence}"),
        ])
        choices = list(dict.fromkeys(slot for slot in response.slots if slot in candidates))
        return (choices + [slot for slot in ranked if slot not in choices])[:count]
    except Exception as error:
        logging.getLogger(__name__).info("Scheduling model unavailable: %s", type(error).__name__)
        return ranked[:count]


def scheduling_worker(state):
    def schedule(context):
        writing = context.previous_outputs.get(Stage.WRITING)
        reviewed = context.previous_outputs.get(Stage.REVIEW)
        batch = getattr(writing, "content", None)
        report = getattr(reviewed, "report", None)
        if not batch or not report or report.status != "passed":
            raise ValueError("Scheduling needs a reviewed draft batch.")
        platform = PLATFORM_NAMES[batch.plan.platform]
        drafts = [{"id": str(draft.id), "title": draft.title, "status": "Draft",
                   "platform": platform, "approval": "Approved"} for draft in batch.drafts]
        projected = {**state, "posts": [*state["posts"], *drafts]}
        try:
            plan = propose(projected, [post["id"] for post in drafts],
                           preferred=rank_historical_slots(projected, platform, len(drafts)))
        except ValueError as error:
            return SchedulingOutput(suggested_times=[], detail=str(error))
        return SchedulingOutput(slots=plan, suggested_times=[item["scheduled_at"] for item in plan],
                                detail="Publishing times are subject to approval and calendar availability.")
    return schedule
