"""Health checks for whatever runs the app (Docker, a proxy, a deploy script). No login needed.

/health/live  : "the process is up". Touches nothing else, so a database outage cannot make it fail
                (a platform that restarts on a failed live check would restart a healthy app).
/health/ready : "I can serve requests now": Postgres and Redis both answer. 503 if either does not.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Response

from notes_api.deps import get_readiness_problems

router = APIRouter()


@router.get("/health/live")
def live() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health/ready")
def ready(
    response: Response,
    problems: Annotated[list[str], Depends(get_readiness_problems)],
) -> dict[str, object]:
    if problems:
        response.status_code = 503
        return {"status": "unavailable", "failing": problems}
    return {"status": "ok"}
