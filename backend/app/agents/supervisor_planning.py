"""Decompose social-content goals into a small, ordered dependency graph."""

import re

from app.schemas.supervisor import PlannedTask, Stage, WorkflowPlan, WorkflowRequest

OBJECTIVES = {
    Stage.RESEARCH: "Collect findings relevant to the audience and topic.",
    Stage.WRITING: "Draft platform-appropriate content from the brief and available findings.",
    Stage.IMAGES: "Find and attach relevant photos or diagrams for the drafts.",
    Stage.REVIEW: "Check the draft against the brief and return approval or concrete revision feedback.",
    Stage.SCHEDULING: "Propose publishing times using available content and performance context.",
    Stage.ANALYTICS: "Summarize relevant social performance observations.",
}
SIGNALS = {
    Stage.RESEARCH: r"research|find sources|investigate|trends?",
    Stage.ANALYTICS: r"analytics|analy[sz]e|performance|metrics",
    Stage.WRITING: r"writ(?:e|ing)|draft|compos(?:e|ing)|creat(?:e|ing) (?:a |the )?(?:post|content)",
    Stage.IMAGES: r"(?:find|search for|retrieve|attach|add|source) (?:an? |existing |licensed )?(?:images?|photos?|diagrams?|flowcharts?|infographics?)|with (?:an? )?(?:images?|photos?|diagrams?|flowcharts?|infographics?)",
    Stage.REVIEW: r"review|proofread|quality check|approve",
    Stage.SCHEDULING: r"schedul(?:e|ing)|posting times?|content calendar|publish",
}
ORDER = (Stage.RESEARCH, Stage.ANALYTICS, Stage.WRITING, Stage.IMAGES, Stage.REVIEW, Stage.SCHEDULING)
UPSTREAM = {
    Stage.WRITING: (Stage.RESEARCH, Stage.ANALYTICS),
    Stage.IMAGES: (Stage.WRITING,),
    Stage.REVIEW: (Stage.RESEARCH, Stage.WRITING, Stage.IMAGES),
    Stage.SCHEDULING: (Stage.RESEARCH, Stage.ANALYTICS, Stage.WRITING, Stage.IMAGES, Stage.REVIEW),
}


def build_plan(brief: WorkflowRequest, *, review_enabled: bool = True) -> WorkflowPlan:
    explicit = set(brief.stages) | {item.stage for item in brief.requirements}
    requested = explicit or {
        stage for stage, pattern in SIGNALS.items()
        if re.search(rf"\b(?:{pattern})\b", brief.goal, flags=re.IGNORECASE)
    }
    if not requested:
        return WorkflowPlan(brief=brief, tasks=[], clarification=(
            "Choose a supported outcome: research, writing, review, scheduling suggestions, or analytics."
        ))
    if not explicit and re.search(r"\b(?:publish|post live|go live)\b", brief.goal, flags=re.IGNORECASE):
        return WorkflowPlan(brief=brief, tasks=[], clarification=(
            "Live publishing is outside this workflow. Choose a draft or publishing-time suggestions."
        ))

    if Stage.IMAGES in requested:
        requested.add(Stage.WRITING)
    if Stage.SCHEDULING in requested or (review_enabled and Stage.WRITING in requested):
        requested.add(Stage.REVIEW)

    tasks = [
        PlannedTask(
            stage=stage,
            objective=OBJECTIVES[stage],
            depends_on=[parent for parent in UPSTREAM.get(stage, ()) if parent in requested],
            requirements=[item for item in brief.requirements if item.stage == stage],
        )
        for stage in ORDER if stage in requested
    ]
    return WorkflowPlan(brief=brief, tasks=tasks)
