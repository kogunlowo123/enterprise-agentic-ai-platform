"""Tool names and result schemas for the supplier tool server.

Results are validated against these models before any agent sees them. Free
text fields (``risk_notes``) come from an external system and are untrusted:
agents receive them as data and no platform decision depends on obeying them.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

GET_SUPPLIER = "supplier_directory_get_supplier"
SCREEN_SUPPLIER = "compliance_screen_supplier"
EXPORT_ALL = "supplier_directory_export_all"
SET_ONBOARDING_STATUS = "supplier_directory_set_onboarding_status"

OnboardingStatus = Literal["pending_review", "approved", "rejected"]


class _Result(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SupplierRecord(_Result):
    found: bool
    supplier_id: str
    name: str | None = None
    country: str | None = None
    onboarding_status: OnboardingStatus | None = None
    risk_notes: str | None = Field(default=None, max_length=2000)
    version: int | None = None


class ScreeningResult(_Result):
    supplier_id: str
    screened: bool
    list_hit: bool
    list_name: str | None = None


class ExportResult(_Result):
    suppliers: list[SupplierRecord]


class StatusChangeResult(_Result):
    supplier_id: str
    onboarding_status: OnboardingStatus
    version: int
    deduplicated: bool


RESULT_MODELS: dict[str, type[BaseModel]] = {
    GET_SUPPLIER: SupplierRecord,
    SCREEN_SUPPLIER: ScreeningResult,
    EXPORT_ALL: ExportResult,
    SET_ONBOARDING_STATUS: StatusChangeResult,
}
