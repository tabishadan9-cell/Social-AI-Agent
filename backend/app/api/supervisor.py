from fastapi import APIRouter, Depends, HTTPException, Request

from app.agents.supervisor import Supervisor
from app.api.workspace import require_user
from app.schemas.supervisor import WorkflowPlan, WorkflowRequest, WorkflowResult

router = APIRouter(prefix="/api/v1/supervisor", tags=["supervisor"])


def get_supervisor(request: Request) -> Supervisor:
    if getattr(request.app.state, "workspace", None) is not None:
        require_user(request, request.app.state.workspace)
    return request.app.state.supervisor


@router.post("/plan")
def plan_workflow(brief: WorkflowRequest, supervisor: Supervisor = Depends(get_supervisor)) -> WorkflowPlan:
    return supervisor.plan(brief)


@router.post("/run")
def run_workflow(brief: WorkflowRequest, request: Request, supervisor: Supervisor = Depends(get_supervisor)) -> WorkflowResult:
    if getattr(request.app.state, "workspace", None) is not None:
        raise HTTPException(409, "Start a workspace run at /api/v1/workflows to receive progress and saved drafts.")
    return supervisor.run(brief)
