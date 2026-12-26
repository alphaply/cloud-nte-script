"""Read-only recommendations and active notices. Nothing here writes a plan or starts a run."""

from datetime import UTC, datetime
from typing import Literal

from cloud_nte import __version__
from cloud_nte.core.catalog_schema import PlayerNotice, RoutinePreset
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
    return [
        RoutinePreset(
            id="weekday-quick",
            name="工作日极速收菜",
            audience="上班或上学前，只想领完日常奖励",
            description="收邮件、经营收益与活跃奖励。跳过战斗、赠礼和体力消耗。",
            weekdays=[1, 2, 3, 4, 5],
            modules=[
                {"kind": "mail"},
                {"kind": "coffee", "params": {"coffee_wait_seconds": 30}},
                {"kind": "furniture"},
                {"kind": "courier"},
                {"kind": "fountain"},
                {"kind": "activity_rewards"},
            ],
        ),
        RoutinePreset(
            id="weekend-weekly",
            name="周末日常与周本",
            audience="周末集中补进度，愿意用体力刷材料",
            description="优先检查周本，再清体力、收菜并领活跃奖励。请先核对队伍和体力预算。",
            weekdays=[6, 7],
            modules=[
                {"kind": "mail"},
                {"kind": "stamina", "params": {"auto_weekly_first": True}},
                {"kind": "coffee"},
                {"kind": "furniture"},
                {"kind": "courier"},
                {"kind": "fountain"},
                {"kind": "pearls"},
                {"kind": "activity_rewards"},
            ],
        ),
        RoutinePreset(
            id="collect-dividends",
            name="即刻落槌 · 只领收益",
            audience="养成空档期，只想收取展览柜收益",
            description="周三和周六各安排一次领取。不会进入竞价，也不调整仓库或出价策略。",
            weekdays=[3, 6],
            modules=[{"kind": "pearls"}],
        ),
    ]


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
