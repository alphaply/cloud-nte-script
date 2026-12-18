"""Owner Selection navigation and bounded, verified business rounds."""

import asyncio
import re
import time
from dataclasses import asdict
from uuid import uuid4

from cloud_nte.game.common.minimap import map_legacy_minimap_bounds, map_legacy_minimap_point
from cloud_nte.game.common.parsing import integer_amount
from cloud_nte.game.common.results import complete, skip
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.game.modules.daily.daily import open_city
from cloud_nte.game.modules.daily.fountain import recenter, walk_to
from cloud_nte.runtime.browser import TaskError

INTERACTION = (0.62, 0.47, 0.18, 0.14)
TITLE = (0, 0, 0.35, 0.15)
START = (0.83, 0.9, 0.14, 0.06)
STAGE_HEADER = (0.23, 0.125, 0.3, 0.065)
VITALITY = (0.84, 0.02, 0.055, 0.048)
LEISURE_VITALITY = (0.72, 0.125, 0.07, 0.055)
BUSINESS_STAGE = (0.787, 0.02, 0.20, 0.32)
REVENUE = BUSINESS_STAGE
SETTLEMENT_STAGE = (0.29, 0.15, 0.42, 0.4)
SETTLEMENT_NAME = (0.435, 0.286, 0.13, 0.054)
CLAIM = (0.53, 0.74, 0.15, 0.07)
COST = (1185 / 1920, 870 / 1080, 60 / 1920, 60 / 1080)


def stage_one(text):
    # OCR sometimes omits the thin final Roman numeral, but never accept a
    # prefix such as 1-10 or a different stage title.
    return bool(re.fullmatch(r"1-1新品练习(?:I|l|1)?", normalized_text(text)))


def parse_ratio(text, capacity, *, overflow=False):
    match = re.fullmatch(r"(\d{1,6})/(\d{1,6})", normalized_text(text))
    if match and int(match[2]) == capacity and (overflow or int(match[1]) <= capacity):
        return int(match[1])
    return None


async def selection_ready(game, *, fresh=False):
    return bool(
        await game.find("店长特供", TITLE, fresh=fresh) and await game.find("开始营业", START)
    )


async def read_vitality(game, *, fresh=True, region=VITALITY, source="owner_selection"):
    from cloud_nte.web.account_activity import observe_resource

    # The success heading becomes readable before the top counter finishes
    # fading in. Retry only this read, without repeating any game input.
    for attempt in range(3):
        values = [
            value
            for hit in await game.texts(region, fresh=fresh or attempt > 0)
            if hit.score >= 0.85 and (value := parse_ratio(hit.text, 700)) is not None
        ]
        if len(values) == 1:
            observe_resource(game, "vitality", values[0], 700, source)
            return values[0]
        if len(values) > 1:
            break
        if attempt < 2:
            await asyncio.sleep(0.4)
    raise TaskError("city_vitality_unreadable", "未可靠读取都市活力，已停止开局与领取")


async def read_city_vitality(game):
    # The city leisure catalogue already exposes the shared 700-point counter.
    # Reading account status must not depend on cafe navigation or unlocked towers.
    await open_city(game)
    await game.tap(0.527, 0.473)
    await game.wait_text("都市闲趣", (0.2, 0.1, 0.25, 0.1))
    return await read_vitality(game, region=LEISURE_VITALITY, source="city_leisure")


async def require_stage(game, region, *, fresh=True):
    hits = [hit for hit in await game.texts(region, fresh=fresh) if hit.score >= 0.85]
    if len([hit for hit in hits if stage_one(hit.text)]) != 1:
        raise TaskError("owner_stage_unconfirmed", "未确认 1-1 新品练习 I，已停止操作")


async def select_owner_stage(game):
    if not await selection_ready(game):
        raise TaskError("owner_selection_missing", "未确认店长特供关卡列表")
    # The game resets to 1-5 after a round on the observed account. Select and
    # verify the actual header every round; never reuse the previous selection.
    for attempt in range(2):
        rows = [
            hit
            for hit in await game.texts((0.015, 0.21, 0.15, 0.62), fresh=attempt > 0)
            if hit.score >= 0.85 and stage_one(hit.text)
        ]
        if len(rows) == 1:
            await game.tap(rows[0].x, rows[0].y)
            await require_stage(game, STAGE_HEADER)
            return
        if not attempt:
            await game.scroll(-1200, x=0.09, y=0.5)
    raise TaskError("owner_stage_missing", "关卡列表未找到唯一的 1-1 新品练习 I")


async def require_afk_staff(game):
    from cloud_nte.game.modules.city.city_staff_ui import ensure_afk_staff

    return await ensure_afk_staff(game, prefer_fast=getattr(game, "owner_prefer_fast_team", False))


async def owner_interaction(game):
    return await game.find("店长特供", INTERACTION, fresh=True, score=0.85)


async def confirm_owner_tower(game):
    """Overlapping NPC and tower markers open a named choice before the panel."""
    choice_sent = False
    for _ in range(10):
        if await game.find("维特海默塔", (0.8, 0.06, 0.18, 0.07), fresh=True, score=0.85):
            return
        if not choice_sent:
            choice = await game.find("维特海默塔", (0.54, 0.25, 0.25, 0.5), score=0.9)
            if choice:
                await game.tap(choice.x, choice.y)
                choice_sent = True
        await asyncio.sleep(0.3)
    raise TaskError("owner_teleport_unconfirmed", "未确认海默塔传送面板，停止导航")


async def teleport_owner_tower(game):
    """Navigate to the verified, named tower without walking into the cafe."""
    await open_city(game)
    await game.tap(0.527, 0.473)
    await game.wait_text("都市闲趣", (0.2, 0.1, 0.25, 0.1))
    await game.scroll(-1200, x=0.83, y=0.6)
    await game.click_text("店长特供", (0.6, 0.25, 0.25, 0.62))
    await game.wait_text("一咖舍", (0.8, 0.06, 0.18, 0.07), contains=True)
    await game.wait_text("卷叶榕大道店", (0.73, 0.2, 0.26, 0.08), contains=True)
    towers = await game.markers("map_tower", (0.43, 0.46, 0.065, 0.085), fresh=True)
    if not towers:
        # The player arrow may cover the tower's lower half at this named shop.
        # An ambiguous full glyph must never be replaced by a partial guess.
        towers = await game.markers("map_tower_cap", (0.43, 0.46, 0.065, 0.085))
    if len(towers) != 1:
        raise TaskError("owner_teleport_missing", "未确认一咖舍附近的海默塔，停止导航")
    await game.tap(towers[0].x, towers[0].y)
    await confirm_owner_tower(game)
    await game.click_text("传送", (0.72, 0.86, 0.14, 0.07))
    await game.wait_map()


async def navigate_owner_cafe(game, *, stop_at_door=False):
    await teleport_owner_tower(game)
    await recenter(game)
    await walk_to(
        game,
        "minimap_tower",
        map_legacy_minimap_bounds(93, 157, 99, 163),
        "a",
        motion_limit=15,
        missing_limit=4,
        route_label="店长路线",
        arrival_tolerance=1,
    )
    await recenter(game)
    from cloud_nte.game.common.movement import align_landmark

    await align_landmark(game, "minimap_tower", map_legacy_minimap_point(88, 142.5))
    if stop_at_door:
        await game.browser.input.release()
        await game.capture_evidence("owner_door_approach")
        return
    for pulse in range(7):
        if await game.find("库存", (0.26, 0.02, 0.16, 0.07), fresh=True) and await game.find(
            "收入", (0.43, 0.02, 0.1, 0.07)
        ):
            await game.capture_evidence("owner_cafe_entered")
            return
        if pulse == 6:
            break
        await game.wait_map(timeout=3)
        await game.browser.input.hold("w", 0.5)
        game.current = None
        await asyncio.sleep(0.2)
    raise TaskError("owner_door_unconfirmed", "未确认进入一咖舍，已停止移动")


async def open_owner_selection(game):
    if await selection_ready(game, fresh=True):
        return {"selection_open": True}
    interaction = await owner_interaction(game)
    if not interaction:
        await navigate_owner_cafe(game)
        # Observed inside route: stop in front of the counter, take its left
        # aisle, then approach the interaction. Each leg ends on a fresh marker.
        for key, bounds in (
            ("w", (80, 147.5, 81, 149)),
            ("a", (82, 150.5, 83, 152)),
            ("w", (77, 152.5, 78, 154)),
        ):
            interaction = await owner_interaction(game)
            if interaction:
                break
            await walk_to(
                game,
                "minimap_tower",
                map_legacy_minimap_bounds(*bounds),
                key,
                motion_limit=3,
                arrival_tolerance=0.5,
                fine_distance=8,
                fine_step_seconds=0.15,
                route_label="柜台过道",
            )
        interaction = await owner_interaction(game)
    if not interaction:
        raise TaskError("owner_counter_missing", "未确认店长特供交互，已停止移动")
    await game.browser.input.key_down("Alt")
    try:
        await game.tap(interaction.x, interaction.y, settle=2)
    finally:
        await game.browser.input.key_up("Alt")
    await game.wait_text("店长特供", (0, 0, 0.35, 0.15))
    await game.capture_evidence("owner_selection")
    return {"selection_open": True}


async def wait_owner_goal(game):
    if getattr(game, "owner_hammer_enabled", False):
        return await hammer_goal(game)
    started = time.monotonic()
    business_started = None
    # 1-1 has a two-minute business timer. Include loading and settlement
    # animation, but stop without another start if the AFK build does not work.
    deadline = started + 150
    while time.monotonic() < deadline:
        if await game.find("挑战失败", SETTLEMENT_STAGE, fresh=True):
            raise TaskError("owner_goal_failed", "店长特供未达标，停止重新开局")
        if await game.find("挑战成功", SETTLEMENT_STAGE):
            await require_stage(game, SETTLEMENT_STAGE, fresh=False)
            return {"elapsed_seconds": round(time.monotonic() - started, 1)}
        if await game.find("营业额", BUSINESS_STAGE):
            if business_started is None:
                business_started = time.monotonic()
            await require_stage(game, BUSINESS_STAGE, fresh=False)
            values = [
                value
                for hit in await game.texts(REVENUE)
                if hit.score >= 0.85
                and (value := parse_ratio(hit.text, 100, overflow=True)) is not None
            ]
            if len(values) == 1 and values[0] >= 100:
                goals = await game.markers("owner_goal", (0.94, 0.147, 0.03, 0.046))
                if goals:
                    await game.capture_evidence("owner_target_reached")
                    await game.tap(0.023, 0.0361)
                    return {
                        "revenue": values[0],
                        "target_revenue": 100,
                        "elapsed_seconds": round(time.monotonic() - started, 1),
                        "business_seconds": round(time.monotonic() - business_started, 1),
                    }
            # The Bai Zang/Nanally combination needs the observed hammer input;
            # waiting for customers to leave alone misses the one-minute star.
            if getattr(game, "owner_hammer_enabled", False):
                await game.tap(0.0496, 0.4125, settle=0.05)
        await asyncio.sleep(0.25)
    raise TaskError("owner_goal_timeout", "店长特供未在限定时间内确认达标，停止重新开局")


async def hammer_goal(game):
    """Verify the stage once, then use local goal pixels during the short round."""
    from cloud_nte.game.modules.city.city_performance import business_stars

    started = time.monotonic()
    await game.wait_text("营业额", BUSINESS_STAGE, timeout=20)
    await require_stage(game, BUSINESS_STAGE, fresh=False)
    business_started = time.monotonic()
    next_click, unknown_since = 0.0, None
    while time.monotonic() - started < 90:
        frame = await game.frame(fresh=True)
        stars = business_stars(frame)
        now = time.monotonic()
        if stars is None:
            unknown_since = now if unknown_since is None else unknown_since
            if now - unknown_since > 3:
                raise TaskError("owner_business_unconfirmed", "营业画面标记消失，已停止锤子操作")
            await asyncio.sleep(0.15)
            continue
        unknown_since = None
        if stars == 3 or (stars >= 1 and now - business_started > 62):
            await require_stage(game, BUSINESS_STAGE, fresh=False)
            await game.capture_evidence("owner_target_reached", frame=frame)
            await game.tap(0.023, 0.0361)
            return {
                "target_revenue": 100,
                "elapsed_seconds": round(now - started, 2),
                "business_seconds": round(now - business_started, 2),
                "observed_goal_stars": stars,
            }
        if now >= next_click:
            await game.tap(0.0496, 0.4125, settle=0.02)
            next_click = time.monotonic() + 0.5
        await asyncio.sleep(0.1)
    raise TaskError("owner_goal_timeout", "未在上限内确认三星营业，已停止锤子操作")


async def save_owner_reward(game, submission, *, receipt=None):
    record = {**submission, "pending": receipt is None}
    if receipt is not None:
        record["receipt"] = receipt
    persist = getattr(game.ctx, "persist_state", None)
    if persist:
        await persist("owner_reward", record["id"], record)
    state = getattr(game.ctx, "account_state", None)
    if state is not None:
        if receipt is None:
            state["pending_owner_reward"] = record
        else:
            state.pop("pending_owner_reward", None)


async def record_owner_settlement(game, receipt, submission):
    records = getattr(game, "city_receipts", [])
    records.append(receipt)
    game.city_receipts = records
    verified = all(row["reward_verified"] for row in records)
    game.pending_step_results = [{
        "step": "city_vitality",
        "module_id": getattr(game, "current_module_id", "city_vitality"),
        "name": "店长特供 · 已核对结算",
        "status": "succeeded" if verified else "failed",
        "message": f"已核对 {len(records)} 轮结算的活力变化",
        "verified": verified,
        "details": {"city_rounds": records, "vitality_spent": sum(row["cost"] for row in records)},
    }]
    if submission and receipt["reward_verified"]:
        await save_owner_reward(game, submission, receipt=receipt)
        if not getattr(game.ctx, "persist_state", None):
            game.ctx.emit({
                "type": "step_result", "message": f"店长特供第 {submission['number']} 轮结算已确认",
                "details": {"step": "city_round", "status": "succeeded", "verified": True, "details": receipt},
            })


async def owner_round(
    game, before, round_number=1, *, deadline=None, minimum_stars=1, cycle_started=None
):
    """One start and one claim at most; a zero-balance call is a developer probe.

    The public task never starts at zero. Keeping the same round path available
    to the local inspection script allows checking UI flow without currency.
    """
    if cycle_started is None:
        cycle_started = time.monotonic()
    await require_stage(game, STAGE_HEADER, fresh=False)
    if await read_vitality(game, fresh=False) != before:
        raise TaskError("city_vitality_changed", "开局前都市活力已变化，请重新检查")
    staff_started = time.monotonic()
    staff = await require_afk_staff(game)
    staff_seconds = round(time.monotonic() - staff_started, 2)
    game.owner_hammer_enabled = {"白藏", "娜娜莉"} <= set(staff)
    if deadline is not None and time.monotonic() + 180 > deadline:
        raise TaskError("owner_time_reserve", "选人后剩余时间不足一轮营业与结算，未开局")
    # Staff selection opens another panel; re-check the stage after returning.
    await require_stage(game, STAGE_HEADER, fresh=False)
    launch_started = time.monotonic()
    await game.click_text("开始营业", START)
    launch_seconds = time.monotonic() - launch_started
    progress = await wait_owner_goal(game)
    if progress.get("observed_goal_stars") == 3:
        progress["three_star_seconds"] = round(launch_seconds + progress["elapsed_seconds"], 2)
    return await settle_owner_round(game, {
        "stage_name": "1-1 新品练习 I", "before": before, "staff": staff,
        "staff_seconds": staff_seconds, "zero_vitality_probe": before == 0, **progress,
    }, round_number=round_number, minimum_stars=minimum_stars, cycle_started=cycle_started,
        launch_started=launch_started)


async def settle_owner_round(
    game, round_details, *, round_number=1, minimum_stars=1, cycle_started=None, launch_started=None,
):
    """Verify the visible result, then submit once and reconcile the resource balance."""
    settlement_started = time.monotonic()
    before = round_details["before"]
    await game.wait_text("挑战成功", SETTLEMENT_STAGE, timeout=15)
    # The title can fade in after the success banner. Re-read the name strip
    # after it settles, without re-opening the match or sending a claim.
    try:
        await require_stage(game, SETTLEMENT_NAME, fresh=False)
    except TaskError as error:
        if error.code != "owner_stage_unconfirmed":
            raise
        await asyncio.sleep(.24)
        await require_stage(game, SETTLEMENT_NAME)
    from cloud_nte.game.modules.city.city_performance import settlement_stars

    stars = settlement_stars(await game.frame(fresh=True)) if minimum_stars == 3 else None
    stars_seen_at = time.monotonic()
    if minimum_stars == 3 and stars != 3:
        await game.capture_evidence("owner_stars_below_target")
        raise TaskError(
            "owner_three_stars_unconfirmed",
            "本轮未确认三星，停止领取和下一轮营业",
            details={"stars": stars, "progress": round_details},
        )
    if await read_vitality(game, fresh=False) != before:
        raise TaskError("city_vitality_changed", "结算前都市活力已变化，未点击领取")
    costs = [
        amount
        for hit in await game.texts(COST)
        if hit.score >= 0.85 and (amount := integer_amount(hit.text)) is not None
    ]
    if len(costs) != 1 or costs[0] not in {min(before, value) for value in (2, 4, 6)}:
        raise TaskError("owner_cost_unconfirmed", "未确认本轮结算消耗，未点击领取")
    await game.capture_evidence(f"owner_settlement_{round_number}", fresh=False)
    round_details = {
        **round_details, "cost": costs[0], "stars": stars,
    }
    if stars == 3 and launch_started is not None:
        round_details["settlement_stars_seconds"] = round(stars_seen_at - launch_started, 2)
    if "elapsed_seconds" in round_details:
        round_details["ten_second_goal"] = stars == 3 and round_details["elapsed_seconds"] <= 10
    submission = None
    if before > 0:
        submission = {"id": uuid4().hex, "number": round_number, "round": round_details, "reward_seen": False}
        await save_owner_reward(game, submission)
    await game.click_text("领取", CLAIM)
    reward_seen = False
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        reward_popup = await game.find(["获得物品", "获得道具"], (0.2, 0.12, 0.6, 0.5), fresh=True)
        if reward_popup:
            if not reward_seen:
                reward_seen = True
                if submission:
                    submission = {**submission, "reward_seen": True}
                    await save_owner_reward(game, submission)
            try:
                await game.capture_evidence(f"owner_reward_{round_number}")
            except OSError:
                game.ctx.log("奖励画面已识别，截图写入失败，继续核对活力")
            await game.dismiss_reward()
        if await selection_ready(game, fresh=bool(reward_popup)):
            after = await read_vitality(game, fresh=False)
            if before - after != costs[0]:
                raise TaskError(
                    "owner_claim_unconfirmed",
                    "领取后都市活力变化未与结算消耗一致，停止重复领取",
                    details={"before": before, "after": after, "cost": costs[0]},
                )
            finished = time.monotonic()
            receipt = {**round_details, "after": after, "settlement_verified": True,
                       "reward_verified": reward_seen, "settlement_seconds": round(finished - settlement_started, 2)}
            if cycle_started is not None:
                receipt["cycle_seconds"] = round(finished - cycle_started, 2)
            await record_owner_settlement(game, receipt, submission)
            await game.capture_evidence(f"owner_returned_{round_number}", fresh=False)
            if before > 0 and not reward_seen:
                raise TaskError(
                    "owner_reward_unconfirmed",
                    "已确认活力扣减，但奖励画面未确认，停止下一轮",
                    details={"city_round": receipt},
                )
            return receipt
        await asyncio.sleep(0.6)
    raise TaskError("owner_claim_unconfirmed", "领取后未确认返回关卡列表，停止重复领取")


async def city_vitality(game, config):
    game.city_receipts = []
    try:
        async with asyncio.timeout(config.city.max_minutes * 60):
            return await _city_vitality(game, config)
    except TimeoutError as exc:
        raise TaskError(
            "city_time_limit",
            "达到店长特供本次运行时间上限，已停止操作",
            details={
                "city_rounds": game.city_receipts,
                "vitality_spent": sum(r["cost"] for r in game.city_receipts),
            },
        ) from exc


async def _city_vitality(game, config):
    game.owner_prefer_fast_team = config.city.prefer_fast_team
    if not config.city.afk_build_ready:
        return skip("尚未启用店长 1-1 挂机，按配置跳过")
    if normalized_text(config.city.stage_name) not in {"1-1", "1-1新品练习I", "新品练习I"}:
        raise TaskError("owner_stage_unsupported", "当前仅支持 1-1 新品练习 I")
    rounds = []
    started = time.monotonic()
    stop_reason = "round_limit"
    try:
        await open_owner_selection(game)
        initial = before = await read_vitality(game)
        pending = (getattr(game.ctx, "account_state", None) or {}).get("pending_owner_reward")
        if pending:
            previous = pending["round"]
            if not pending["reward_seen"] or previous["before"] - before != previous["cost"]:
                raise TaskError("owner_claim_pending", "上次店长特供结算仍待核对，本轮已读回活力并暂停开局",
                                details={"vitality": before, "owner_submission": pending["id"]})
            receipt = {**previous, "after": before, "settlement_verified": True,
                       "reward_verified": True, "reconciled": True}
            await record_owner_settlement(game, receipt, pending)
            return complete("已读回并核对上一轮店长特供结算", city_rounds=[receipt],
                            vitality_spent=receipt["cost"], vitality=before, stop_reason="previous_round_reconciled")
        if before == 0:
            await game.capture_evidence("owner_vitality_empty")
            return skip("都市活力为 0，已停止开局", verified=True, vitality=0, city_rounds=[])
        setup_seconds = round(time.monotonic() - started, 2)
        for number in range(1, config.city.max_rounds + 1):
            # Reserve one bounded round plus settlement time. Never begin a
            # round that cannot fit within the user-specified time cap.
            if time.monotonic() - started + 180 > config.city.max_minutes * 60:
                stop_reason = "time_limit"
                break
            cycle_started = time.monotonic()
            await select_owner_stage(game)
            try:
                receipt = await owner_round(
                    game,
                    before,
                    number,
                    deadline=started + config.city.max_minutes * 60,
                    minimum_stars=3,
                    cycle_started=cycle_started,
                )
            except TaskError as error:
                if error.code != "owner_time_reserve":
                    raise
                game.ctx.log(error.message)
                stop_reason = "time_limit"
                break
            rounds.append(receipt)
            before = receipt["after"]
            if before == 0:
                stop_reason = "vitality_empty"
                break
        details = {
            "city_rounds": rounds,
            "vitality_spent": initial - before,
            "stop_reason": stop_reason,
            "vitality": before,
            "setup_seconds": setup_seconds,
        }
        from cloud_nte.game.modules.city.city_performance import estimate_700

        details["estimate_700"] = estimate_700(rounds)
        if not rounds:
            return skip("剩余挂机时间不足一轮，未开局", verified=True, **details)
        return complete(f"已确认 {len(rounds)} 轮结算，消耗 {initial - before} 都市活力", **details)
    except TaskError as exc:
        partial = exc.details.pop("city_round", None)
        receipts = game.city_receipts or rounds + ([partial] if partial else [])
        exc.details.update(
            {"city_rounds": receipts, "vitality_spent": sum(r["cost"] for r in receipts)}
        )
        raise


async def city_operation(game, config):
    result = asdict(await city_vitality(game, config))
    return {
        "status": result["status"],
        "message": result["message"],
        "steps": [{**result, "step": "city_vitality", "name": "店长特供 · 都市活力"}],
    }
