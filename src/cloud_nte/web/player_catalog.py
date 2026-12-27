"""Read-only recommendations and active notices. Nothing here writes a plan or starts a run."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from cloud_nte import __version__
from cloud_nte.core.catalog_schema import PlayerNotice, PresetsCatalog, RoutinePreset
from cloud_nte.core.remote_catalog import load_player_pack
from cloud_nte.core.schemas import StrictModel


class CatalogStatus(StrictModel):
    source: Literal["builtin", "remote"]
    version: str | None
    synced_at: str | None


class PresetsView(StrictModel):
    status: CatalogStatus
    presets: list[RoutinePreset]


class NoticesView(StrictModel):
    status: CatalogStatus
    notices: list[PlayerNotice]


def builtin_presets() -> list[RoutinePreset]:
    raw = Path(__file__).with_name("builtin_presets.json").read_bytes()
    return PresetsCatalog.model_validate_json(raw).presets


def install_player_catalog_routes(app):
    @app.get("/api/v1/catalog/presets", response_model=PresetsView)
    def get_presets():
        pack, status = load_player_pack(app.state.settings.data_dir, "presets")
        return {"status": status, "presets": pack.presets if pack else builtin_presets()}

    @app.get("/api/v1/catalog/notices", response_model=NoticesView)
    def get_notices():
        pack, status = load_player_pack(app.state.settings.data_dir, "notices")
        now = datetime.now(UTC)
        notices = [n for n in pack.notices if n.active(now, __version__)] if pack else []
        return {"status": status, "notices": notices}
