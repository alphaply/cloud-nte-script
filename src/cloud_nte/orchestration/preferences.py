"""Optional diagnostics never control accounting or game-state observations."""

from pydantic import Field

from cloud_nte.core.models import AppPreference
from cloud_nte.core.schemas import StrictModel


class DiagnosticPreferences(StrictModel):
    verbose_logs: bool = False
    screenshots: bool = False
    performance_history: bool = True
    retention_days: int = Field(default=7, ge=1, le=90)


def read_preferences(db):
    row = db.get(AppPreference, "diagnostics")
    return DiagnosticPreferences.model_validate(row.value if row else {})
