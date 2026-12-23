from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from api_service.dependencies import PlatformDep

router = APIRouter(tags=["health"])


@router.get("/healthz", summary="Liveness")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz", summary="Readiness: the database is reachable")
def readyz(platform: PlatformDep) -> JSONResponse:
    try:
        ready = platform.db.ping()
    except Exception:
        ready = False
    return JSONResponse({"status": "ready" if ready else "unavailable"}, status_code=200 if ready else 503)
