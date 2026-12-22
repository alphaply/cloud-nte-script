"""L2: give one bounded task to a local controller, not a stream of model calls."""

from importlib import import_module
from pathlib import Path
from typing import Literal

from pydantic import Field

from cloud_nte.game.agent.model import Parameters
from cloud_nte.game.agent.perception import RISK, FrameWatchdog
from cloud_nte.runtime.browser import TaskError

from .recorded import RecordedSkill, recording_preview, replay_recorded_skill
from .registry import RiskLevel, ToolResult, ToolSpec
from .vision_tools import scan_hud


class AutoCombat(Parameters):
    timeout_seconds: int = Field(default=120, ge=30, le=240)
    team_slot: int | None = Field(default=None, ge=1, le=6)
    strict_party_read: bool = False


async def run_auto_combat(ctx, args, preview):
    from cloud_nte.game.combat import automatic_combat
    from cloud_nte.planning.routine import CombatConfig

    game = ctx.game
    config = CombatConfig(mode="automatic", timeout_seconds=args.timeout_seconds, max_retries=0)
    catalog = getattr(game.ctx, "remote_catalog", None)
    data_dir = getattr(ctx.control, "data_dir", None)
    if catalog is None and data_dir:
        # continuous_combat loads the pinned, locally synced v2 pair from this root.
        game.ctx.remote_catalog = Path(data_dir) / "remote-catalog"
    failure = ""
    try:
        if args.team_slot or not getattr(game.ctx, "combat_party", None) or args.strict_party_read:
            try:
                await automatic_combat.prepare(
                    game, config, team_slot=args.team_slot, strict_party_read=args.strict_party_read
                )
            except TaskError as exc:
                # Inside a confirmed encounter, opening the party menu may be impossible.
                # The combat loop can resolve missing slots, but never ignore a requested team.
                if (
                    args.team_slot
                    or args.strict_party_read
                    or ctx.hud.scene != "combat"
                    or exc.code not in {"party_open_failed", "party_members_unreadable"}
                ):
                    raise
        FrameWatchdog(ctx).check_control()
        report = await automatic_combat.fight(
            game, config, evidence_prefix="agent_combat", strict_party_read=args.strict_party_read
        )
    except TaskError as exc:
        if not exc.code.startswith("combat_") or "combat" not in exc.details:
            raise
        failure = exc.code
        report = exc.details["combat"]
    finally:
        game.ctx.remote_catalog = catalog
        await game.browser.input.release()
    profiles = report.get("profiles", {})
    data = dict(
        elapsed_seconds=report.get("elapsed_seconds"),
        attack_clicks=report.get("attack_clicks", 0),
        skill_inputs=report.get("skill_inputs", 0),
        hud_hz=report.get("performance", {}).get("hud_hz"),
        profiles={k: profiles[k] for k in ("sources", "opening_order") if k in profiles},
    )
    if failure:
        return ToolResult(
            False, "本地战斗中止，请人工核对", dict(data, stopped_reason=failure), mutated=True
        )
    return ToolResult(True, "本地自动战斗结束，请核对结算画面", data)


class Dialogue(Parameters):
    max_lines: int = Field(default=4, ge=1, le=4)


async def advance_dialogue(ctx, args, preview):
    current = ctx.hud
    count = 0
    stopped = ""
    watchdog = FrameWatchdog(ctx)
    while count < args.max_lines:
        if (
            current.scene != "dialogue"
            or current.risk
            or not current.line
            or RISK.search(current.line)
        ):
            stopped = current.risk or "未确认普通对白"
            break
        watchdog.check_control()
        await ctx.game.tap(0.50, 0.84, settle=0.65)
        count += 1
        following = (
            await ctx.observe() if ctx.observe else await scan_hud(ctx.game, await ctx.next_frame())
        )
        if following.risk or following.scene != "dialogue":
            stopped = following.risk or "已退出普通对白"
            break
        if following.line == current.line:
            stopped = "对白未变化，不重复点击"
            break
        current = following
    summary = f"已发送 {count} 次对白点击" + (f"，{stopped}" if stopped else "")
    return ToolResult(bool(count), summary, dict(executed_count=count, stopped_reason=stopped))


class DailyModule(Parameters):
    module: Literal[
        "mail", "coffee", "furniture", "courier", "pearls", "fountain", "activity_rewards", "redeem"
    ]


_DAILY = {
    "mail": ("daily", "mail"),
    "coffee": ("daily", "coffee"),
    "furniture": ("house", "furniture"),
    "courier": ("courier", "courier"),
    "pearls": ("pearls", "pearls"),
    "fountain": ("fountain", "fountain"),
    "activity_rewards": ("daily", "activity_rewards"),
    "redeem": ("redeem", "redeem_codes"),
}


async def run_daily_module(ctx, args, preview):
    module, entry = _DAILY[args.module]
    action = getattr(import_module("cloud_nte.game.modules.daily." + module), entry)
    try:
        receipt = await action(ctx.game)
    finally:
        await ctx.game.browser.input.release()
    # Do not include evidence paths, account details or individual redemption codes.
    data = dict(module=args.module, status=receipt.status, verified=receipt.verified)
    return ToolResult(
        receipt.status in {"succeeded", "skipped"}, receipt.message[:300], data, mutated=True
    )


def register(registry):
    registry.register(
        ToolSpec(
            "run_auto_combat",
            "L2",
            "交由本地 10 Hz 自动战斗，按编队加载已同步策略，缺失槽位降级",
            AutoCombat,
            run_auto_combat,
            RiskLevel.MODERATE,
            True,
            ("world", "talk", "combat"),
        )
    )
    registry.register(
        ToolSpec(
            "advance_dialogue",
            "L2",
            "逐句核对并推进普通对白，出现分支、敏感提示或转场即停",
            Dialogue,
            advance_dialogue,
            mutated=True,
            scenes=("dialogue",),
        )
    )
    registry.register(
        ToolSpec(
            "run_daily_module",
            "L2",
            "审批后执行一次日常模块，可能领奖、消耗或占次数，禁止重放",
            DailyModule,
            run_daily_module,
            RiskLevel.CONFIRM,
            True,
        )
    )
    registry.register(
        ToolSpec(
            "replay_recorded_skill",
            "L2",
            "审批后按名称回放本地示范或原语预设一次，可随时接管",
            RecordedSkill,
            replay_recorded_skill,
            RiskLevel.CONFIRM,
            True,
            preview=recording_preview,
        )
    )
