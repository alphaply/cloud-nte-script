"""L2: give one bounded task to a local controller, not a stream of model calls."""

from importlib import import_module
from pathlib import Path
from typing import Literal

from pydantic import Field

from cloud_nte.game.agent.model import Parameters
from cloud_nte.game.agent.perception import (
    DIALOGUE_BODY,
    DIALOGUE_OPTIONS,
    DIALOGUE_SKIP,
    RISK,
    FrameWatchdog,
    check_notice,
    strip_texts,
    text,
    video_issue,
)
from cloud_nte.game.common.visual import GUIDE_TITLE, normalized_text
from cloud_nte.game.inspection.pause import PHONE_REGION
from cloud_nte.runtime.browser import TaskError

from .list_tools import ScrollToText, WeeklyList, on_weekly_tab, search_list
from .recorded import RecordedSkill, recording_preview, replay_recorded_skill
from .registry import AutonomyTier, Hud, RiskLevel, ToolResult, ToolSpec
from .vision_tools import scan_hud


async def open_weekly_list(ctx, args, preview):
    from cloud_nte.game.modules.stamina.weekly import read_allowance

    game = ctx.game
    if ctx.hud.scene == "menu" and not (
        await game.find("环期赏令", PHONE_REGION, fresh=True, score=0.9)
        or await game.find("探索指南", GUIDE_TITLE, score=0.9)
    ):
        return ToolResult(False, "当前菜单未确认是手机或探索指南，未发送输入")
    FrameWatchdog(ctx).check_control()
    if args.target and ctx.hud.menu == "guide" and await on_weekly_tab(game):
        return await search_list(ctx, ScrollToText(query=args.target), weekly=True)
    try:
        remaining = await read_allowance(game, on_progress=ctx.on_progress)
    except TaskError as exc:
        errors = {
            "weekly_allowance_unreadable": "未读清本周领奖次数，请核对当前列表",
            "map_not_ready": "尚未回到大世界，请核对当前页面",
            "game_page_not_recognized": "未找到探索指南或异象巡礼，请核对当前页面",
        }
        if exc.code not in errors:
            raise
        return ToolResult(False, errors[exc.code], {"verified": False}, mutated=True)
    if args.target:
        result = await search_list(ctx, ScrollToText(query=args.target), weekly=True)
        result.mutated = True
        result.data["weekly_remaining"] = remaining
        return result
    return ToolResult(
        True,
        f"已打开《异环》「异象巡礼」列表，本周剩余领奖次数 {remaining}/3。未进入挑战或领奖。",
        dict(weekly_remaining=remaining, verified=True),
    )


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
        # The party screen is locked during combat. The local controller can
        # resolve unknown slots, unless the player requested an exact team.
        if (
            args.team_slot
            or args.strict_party_read
            or (ctx.hud.scene != "combat" and not getattr(game.ctx, "combat_party", None))
        ):
            await automatic_combat.prepare(
                game, config, team_slot=args.team_slot, strict_party_read=args.strict_party_read
            )
        FrameWatchdog(ctx).check_control()
        if ctx.on_progress:
            ctx.on_progress("本地战斗已接手，结束后会汇报结果。")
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
    skip: bool = Field(
        default=True, description="YOLO 优先点跳过。玩家要求保留剧情或逐句推进时设为 false"
    )


async def skip_story(ctx):
    """Use the game's skip icon and its own confirmation, never a generic OK."""
    game = ctx.game
    watch = FrameWatchdog(ctx)
    icons = await game.markers("dialog_skip", DIALOGUE_SKIP)
    if len(icons) != 1:
        return ToolResult(False, "未定位到跳过图标，未点击。新图可见跳过时可直接按坐标点击")
    icon = icons[0]
    watch.check_control()
    await game.tap(icon.x, icon.y, settle=0.35, hover_settle=0.08, press_ms=80)
    result = ToolResult(
        True, "已点剧情跳过，请核对新画面", dict(executed_count=1, skip_clicked=True), mutated=True
    )
    ctx.interrupted_result = ToolResult(
        False, "已点剧情跳过，确认步骤中断，请核对新画面", result.data, mutated=True
    )
    if ctx.on_progress:
        ctx.on_progress("已点剧情跳过，正在查看是否需要确认。")
    frame = await ctx.next_frame()
    await check_notice(game)
    if video_issue(ctx.hud.frame, frame):
        return result
    question = await strip_texts(game, (0.30, 0.32, 0.42, 0.22))
    if not any(
        h.score >= 0.85 and normalized_text(h.text).rstrip("?") == "是否跳过剧情"
        for h in question
    ):
        return result
    buttons = [
        hit for hit in await strip_texts(game, (0.52, 0.55, 0.22, 0.14))
        if hit.score >= 0.85 and normalized_text(hit.text) in {"确认", "确定"}
    ]
    if len(buttons) != 1:
        return result
    watch.check_control()
    await game.tap(buttons[0].x, buttons[0].y, settle=0.1, hover_settle=0.08, press_ms=80)
    return ToolResult(
        True, "已点跳过并确认「是否跳过剧情」，请核对新任务或对白",
        dict(executed_count=2, skip_clicked=True, confirm_clicked=True),
    )


async def dialogue_frame(ctx, frame):
    """Only inspect dialogue regions for the local multi-line action."""
    game = ctx.game
    if len(await game.markers("dialog_skip", DIALOGUE_SKIP)) != 1:
        return Hud("unknown", frame)
    if text(await strip_texts(game, DIALOGUE_OPTIONS)):
        return Hud("unknown", frame, risk="可能出现对白选项或分支，请核对新画面")
    speaker = text(await strip_texts(game, (0.42, 0.70, 0.16, 0.10)))
    body = text(await strip_texts(game, DIALOGUE_BODY))
    if not speaker or not body:
        return Hud("unknown", frame)
    latest = await ctx.next_frame()
    await check_notice(game)
    if problem := video_issue(frame, latest):
        return Hud("unknown", latest, risk=problem)
    if len(await game.markers("dialog_skip", DIALOGUE_SKIP)) != 1:
        return Hud("unknown", latest)
    return Hud("dialogue", latest, speaker + "\n" + body)


async def advance_dialogue(ctx, args, preview):
    if ctx.mode == AutonomyTier.AUTO_PLAY and args.skip:
        return await skip_story(ctx)
    current = ctx.hud
    direct = current.scene == "visual"
    if direct:
        current = await dialogue_frame(ctx, current.frame)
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
        ctx.interrupted_result = ToolResult(
            False, f"已发送 {count} 次对白点击，剩余操作已停止，请按新画面继续",
            dict(executed_count=count), mutated=True,
        )
        if direct:
            following = await dialogue_frame(ctx, await ctx.next_frame())
        elif ctx.observe:
            following = await ctx.observe()
        else:
            following = await scan_hud(ctx.game, await ctx.next_frame())
        if following.risk or following.scene != "dialogue":
            stopped = following.risk or "已退出普通对白"
            break
        if following.line == current.line:
            stopped = "对白未变化，不重复点击"
            break
        if ctx.on_progress:
            ctx.on_progress(f"已推进 {count} 句，当前仍是普通对白。")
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
            "open_weekly_list",
            "L2",
            "打开周本「异象巡礼」。传 target 可自动翻找指定 Boss 并标出同一行的前往按钮。停在列表，不进入挑战",
            WeeklyList,
            open_weekly_list,
            mutated=True,
            scenes=("world", "talk", "menu"),
        )
    )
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
            "YOLO 默认点右上角跳过并确认跳过剧情。skip=false 或其他模式逐句推进普通对白，出现分支即停",
            Dialogue,
            advance_dialogue,
            mutated=True,
            scenes=("dialogue", "visual"),
        )
    )
    registry.register(
        ToolSpec(
            "run_daily_module",
            "L2",
            "按玩家明确目标执行邮件、咖啡、家具、派遣、展览柜、喷泉、活跃奖励或兑换码一次，禁止重放",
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
            "按名称回放本地示范或原语预设一次，可随时接管",
            RecordedSkill,
            replay_recorded_skill,
            RiskLevel.CONFIRM,
            True,
            preview=recording_preview,
        )
    )
