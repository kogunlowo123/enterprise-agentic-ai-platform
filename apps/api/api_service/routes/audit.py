from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from api_service.dependencies import PlatformDep, require_role
from enterprise_ai_contracts.records import Principal
from identity import ROLE_PLATFORM_AUDIT

router = APIRouter(prefix="/v1/audit", tags=["audit"])


class ChainStatus(BaseModel):
    valid: bool
    events_checked: int
    first_invalid_seq: int | None


@router.get("/verify", response_model=ChainStatus, summary="Verify the audit hash chain")
def verify_chain(
    platform: PlatformDep, _principal: Annotated[Principal, Depends(require_role(ROLE_PLATFORM_AUDIT))]
) -> ChainStatus:
    result = platform.audit.verify_chain()
    return ChainStatus(
        valid=result.valid, events_checked=result.checked, first_invalid_seq=result.first_invalid_seq
    )
