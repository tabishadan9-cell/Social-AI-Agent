from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from app.agents.analytics import latest_report
from app.api.workspace import require_user, store
from app.database.workspace import WorkspaceStore
from app.services.analytics import get_report

router = APIRouter(prefix="/api/v1/analytics", tags=["analytics"])
Period = Literal["daily", "weekly", "monthly"]


@router.get("/reports/{period}")
def read_report(period: Period, user: UUID = Depends(require_user), database: WorkspaceStore = Depends(store)):
    data = get_report(database.engine, user, period)
    saved = latest_report(database.engine, user, period, valid_days=data["days"])
    return {**data, "recommendations": (saved or {}).get("recommendations", {}),
            "recommendation_evidence": (saved or {}).get("recommendation_evidence", []),
            "recommendation_status": (saved or {}).get("recommendation_status")}


@router.post("/reports/{period}", status_code=202)
def request_report(period: Period, user: UUID = Depends(require_user)):
    from app.workers.analytics import summarize_analytics

    try:
        summarize_analytics.apply_async(args=[str(user), period], retry=False)
    except Exception:
        raise HTTPException(503, "The analytics report worker is unavailable.") from None
    return {"status": "queued"}
