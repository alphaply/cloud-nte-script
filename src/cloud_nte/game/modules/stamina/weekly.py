"""Weekly reward allowance read from the guide before any travel or stamina spend."""

import asyncio
import re
import time
from dataclasses import asdict
from datetime import datetime, timezone

from cloud_nte.game.common.exit_dialog import ExitDialog
from cloud_nte.game.common.results import complete, skip
from cloud_nte.game.common.visual import GUIDE_DOMAIN_TABS, GameFrame, normalized_text, pixel_roi
from cloud_nte.game.modules.stamina.availability import (
    can_skip,
    record_fallback,
    remember_unavailable,
    target_key,
    unavailable_targets,
)
from cloud_nte.game.modules.stamina.reward_trace import trace_claim
from cloud_nte.planning.routine import FarmTarget, WeeklyConfig, resolve_plan
from cloud_nte.runtime.browser import TaskError


def parse_allowance(text: str | list[str]) -> int | None:
    texts = [normalized_text(item) for item in ([text] if isinstance(text, str) else text)]
    if "本周领取奖励次数" not in "".join(texts):
        return None
    # OCR can return a label ending in a duplicated 0 next to a complete 0/3.
    # Keep detections separate instead of concatenating those into an invalid 00/3.
    matches = [
        match for item in texts for match in re.findall(r"(?<![\d.+-])([0-3])/3(?![\d.])", item)
    ]
    if not matches:
        # OCR sometimes splits the numerator, slash and denominator into separate boxes.
        split = re.fullmatch(r".*本周领取奖励次数[:：]?([0-3])/3", "".join(texts))
        return int(split[1]) if split else None
    return int(matches[0]) if len(matches) == 1 else None


async def read_allowance(game) -> int:
    from cloud_nte.web.account_activity import observe_resource

    await game.guide("domains")
    await game.click_text("异象巡礼", GUIDE_DOMAIN_TABS)
    region = (.41, .195, .3, .065)
    for attempt in range(4):
        hits = await game.texts(region, fresh=True)
        texts = [hit.text for hit in hits if hit.score >= 0.8]
        count = parse_allowance(texts)
        if count is None:
            # Some clients render an untranslated heading and OCR reads 0 as O.
            # The icon to its left can merge with the opening bracket. Read the
            # text band alone before accepting that counter on the named tab.
            pattern = r"[<K]?MISSINGSTRINGTABLEENTRY>([0-3O])/3"
            placeholder = re.fullmatch(pattern, normalized_text("".join(texts)).upper())
            if not placeholder:
                band = await game.texts((.43, .21, .27, .042))
                band_text = [hit.text for hit in band if hit.score >= .85]
                count = parse_allowance(band_text)
                placeholder = re.fullmatch(pattern, normalized_text("".join(band_text)).upper())
            if placeholder and await game.find("异象巡礼", (.10, .724, .28, .083), score=.85):
                count = int(placeholder[1].replace("O", "0"))
        if count is not None:
            observe_resource(game, "weekly_remaining", count, 3, "weekly_guide")
            await game.capture_evidence("weekly_allowance", fresh=False)
            return count
        if attempt < 3:
            await asyncio.sleep(.25)
    details = {"counter_ocr": texts}
    frame = getattr(game, "current", None)
    if frame is not None:
        x, y, w, h = pixel_roi(region, frame.width, frame.height)
        crop = GameFrame(frame.pixels[y:y+h, x:x+w], b"", w, h, frame.captured_at)
        details["screenshot"] = await game.capture_evidence("weekly_allowance_unreadable", frame=crop, required=True)
    raise TaskError("weekly_allowance_unreadable", "无法可靠读取本周领奖次数，未进入周本", details=details)


async def boss_encounter(game, target_name, config):
    from cloud_nte.game.combat.combat import encounter_progress, fight

    plate = getattr(game, "weekly_boss_plate", None)
    if plate and plate[0] == target_name and config.combat.mode == "automatic":
        from cloud_nte.game.combat.continuous_combat import fight as fight_automatic
        from cloud_nte.game.modules.stamina.hunter_combat import HunterObserver

        observer = HunterObserver(game, target_name, weekly=True)
        observer.plate = plate[1]
        return await fight_automatic(game, config.combat, evidence_prefix="weekly_combat",
                                     progress_reader=observer.read_encounter, observer=observer, advance=False)

    async def observe(game):
        progress = await encounter_progress(game)
        if progress is not None and progress[1] != 1:
            await asyncio.sleep(.25)
            progress = await encounter_progress(game)
            if progress is not None and progress[1] != 1:
                raise TaskError(
                    "weekly_encounter_unconfirmed",
                    f"进入 {target_name} 后未确认单个周本敌人，停止战斗输入",
                )
        return progress

    # The named entrance is checked before loading. Boss display names can differ
    # from guide names; the observed weekly arena instead exposes a 0/1 counter.
    return await fight(
        game, config.combat, evidence_prefix="weekly_combat", progress_reader=observe
    )


async def open_entry(game, info, remaining, *, allow_zero=False):
    from cloud_nte.game.common.navigation import approach_interaction, entry_phase

    entry_phase(game, "weekly_entrance", "正在打开并核对周本入口", info["target_name"])
    labels = [info["arena_name"], info["target_name"]]
    if info["target_name"] == "墨菲克斯":
        labels.append("月光当铺")
    if info["target_name"] == "永不谢幕的阿拉克涅":
        labels.append("永不谢幕的阿拉克湿")
    await approach_interaction(game, labels, by_pointer=True, walk_seconds=10)
    try:
        await game.wait_text("异象界域", (0, 0, 0.25, 0.12))
    except TaskError as error:
        if error.code != "game_page_not_recognized":
            raise
        # At the hotel the named arena and hotel door share the interaction list.
        # F is safe only while the named arena row is visibly selected.
        row = await game.find(labels, (.60, .40, .26, .24), fresh=True)
        if not row or not _selected_entrance(game.current, row.y):
            raise
        await game.press("f", settle=.5)
        await game.wait_text("异象界域", (0, 0, 0.25, 0.12))
    title = labels[-2:] if info["target_name"] == "永不谢幕的阿拉克涅" else info["target_name"]
    await game.wait_text(title, (0.65, 0.1, 0.28, 0.1), contains=True)
    await game.wait_text("本性像素消耗", (0.68, 0.82, 0.2, 0.06))
    for attempt in range(3):
        if attempt:
            await asyncio.sleep(.25)
        hits = await game.texts((0.83, 0.82, 0.07, 0.06), fresh=attempt > 0)
        costs = [int(m[1]) for hit in hits if hit.score >= .85
                 and (m := re.fullmatch(r"[xX×](\d{1,3})", normalized_text(hit.text)))]
        if costs and costs != [60]:
            break
        if not costs:
            continue
        hits = await game.texts((0.665, 0.56, 0.28, 0.065))
        actual = parse_allowance([hit.text for hit in hits if hit.score >= .8])
        if actual is None:
            continue
        if actual != remaining or (actual == 0 and not allow_zero):
            raise TaskError("weekly_allowance_changed", "周本入口剩余次数未与指南一致，未进入挑战")
        return actual
    if costs != [60]:
        raise TaskError("weekly_cost_unconfirmed", "周本进入面板未确认单次 60 体力，未进入挑战")
    raise TaskError("weekly_allowance_changed", "未能读清周本入口剩余次数，未进入挑战")


def _selected_entrance(frame, row_y):
    import cv2

    w, h = frame.width, frame.height
    row = frame.pixels[round((row_y-.014)*h):round((row_y+.014)*h), round(.625*w):round(.645*w)]
    if not row.size:
        return False
    hsv = cv2.cvtColor(row, cv2.COLOR_BGR2HSV)
    return cv2.inRange(hsv, (155, 85, 100), (179, 255, 255)).mean() / 255 >= .20


async def wait_matchmaking(game, timeout, target_name="周本", *, allow_zero=False):
    from cloud_nte.game.common.navigation import wait_domain_entry

    start = time.monotonic()
    game.ctx.log(f"已开始周本匹配，最多等待 {timeout} 秒")
    try:
        result = await wait_domain_entry(game, target_name, timeout=timeout, matchmaking=True, allow_zero=allow_zero)
        return result["wait_seconds"]
    except TaskError as error:
        if error.code != "domain_entry_timeout":
            raise
    cancel = await game.find("取消匹配", (0.2, 0.05, 0.78, 0.92), fresh=True, score=0.85)
    if cancel:
        await game.tap(cancel.x, cancel.y)
    # A match can finish during the cancellation click. Observe the outcome and
    # never start another mode/target until either entry or cancellation is known.
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if await game.find("剩余敌人数", (0.02, 0.24, 0.18, 0.13), fresh=True):
            return round(time.monotonic() - start, 2)
        title = await game.find("异象界域", (0, 0, 0.25, 0.12))
        button = await game.find("匹配", (0.65, 0.87, 0.16, 0.08), score=0.85)
        pending = await game.find("取消匹配", (0.2, 0.05, 0.78, 0.92), score=0.85)
        if cancel and title and button and not pending:
            await game.capture_evidence("weekly_match_timeout")
            raise TaskError(
                "weekly_match_timeout",
                "周本匹配超时，已确认取消匹配，本次跳过此目标",
                details={"safe_to_skip": True, "wait_seconds": round(time.monotonic() - start, 2)},
            )
        await asyncio.sleep(0.5)
    raise TaskError("weekly_match_state_unknown", "匹配结束或取消状态未确认，停止后续操作")


async def enter_weekly(game, info, remaining, *, allow_zero=False, settings=None, combat_config=None):
    from cloud_nte.game.common.navigation import wait_domain_entry
    from cloud_nte.game.common.recovery import recover_before_combat

    settings = settings or WeeklyConfig()
    if combat_config and getattr(game.ctx, "combat_party", None):
        target = FarmTarget(category="weekly", target_name=info["target_name"])
        await recover_before_combat(game, target, info, combat_config)
    actual = await open_entry(game, info, remaining, allow_zero=allow_zero)
    if settings.mode == "matchmaking":
        await game.click_text("匹配", (0.65, 0.87, 0.16, 0.08))
        waited = await wait_matchmaking(
            game, settings.matchmaking_timeout_seconds, info["target_name"], allow_zero=allow_zero and actual == 0
        )
        return {"mode": settings.mode, "wait_seconds": waited}
    await game.click_text("进入", (0.8, 0.87, 0.14, 0.08))
    entry = await wait_domain_entry(game, info["target_name"], allow_zero=actual == 0 and allow_zero)
    return {"mode": settings.mode, **entry}


async def enter_and_fight_weekly(game, info, config, remaining, *, allow_zero=False):
    from cloud_nte.game.combat.automatic_combat import prepare
    from cloud_nte.game.common.recovery import RECOVERABLE, revive_party

    await prepare(game, config.combat, team_slot=config.combat_team_slot)
    recoveries, entries = [], []
    for attempt in range(config.combat.max_retries + 1):
        entries.append(
            await enter_weekly(game, info, remaining, allow_zero=allow_zero, settings=config.weekly,
                               combat_config=config.combat)
        )
        try:
            combat = await boss_encounter(game, info["target_name"], config)
            return {**combat, "retries": attempt, "recoveries": recoveries, "entries": entries}
        except TaskError as error:
            if error.code not in RECOVERABLE or not config.combat.revive_by_teleport:
                raise
            target = FarmTarget(category="weekly", target_name=info["target_name"])
            try:
                recoveries.append(await revive_party(game, target, info))
            except TaskError as recovery_error:
                recovery_error.details["combat"] = error.details.get("combat", {})
                recovery_error.details["original_code"] = error.code
                raise
            error.details["recoveries"] = recoveries
            if attempt >= config.combat.max_retries:
                raise
            if await read_allowance(game) != remaining:
                raise TaskError(
                    "weekly_allowance_changed", "恢复后周本次数发生变化，未再次进入挑战"
                ) from error
            await game.ensure_map()


async def combat_probe(game, target, config):
    """Developer-only zero-allowance probe; never open or submit a reward claim."""
    from cloud_nte.game.common.navigation import goto_domain, read_stamina
    from cloud_nte.game.modules.stamina.farming import abandon_domain

    if target.category != "weekly" or not target.target_name.strip():
        raise ValueError("Weekly combat inspection requires an explicitly named weekly target")
    if await read_allowance(game) != 0:
        raise TaskError("probe_requires_zero", "此诊断只允许在本周剩余领奖次数为 0 时运行")
    info = await goto_domain(game, target)
    if info["reward_cost"] != 60:
        raise TaskError("weekly_cost_unconfirmed", "未确认周本奖励消耗，未进入诊断挑战")
    try:
        combat = await enter_and_fight_weekly(game, info, config, 0, allow_zero=True)
    except TaskError as error:
        # The development session can remain open after a bounded probe. Do not
        # leave its party standing in a live arena after a handled combat error.
        if error.status != "waiting_login" and error.code not in {
            "account_mismatch",
            "video_stalled",
            "provider_network_error",
            "no_video",
            "video_layout_unstable",
            "network_offline",
        }:
            try:
                await abandon_domain(game)
            except TaskError as exit_error:
                error.details["exit_error"] = exit_error.code
        raise
    progress = {
        "diagnostic_only": True,
        "target_name": info["target_name"],
        "combat": combat,
        "reward_verified": False,
    }
    game.ctx.emit(
        {
            "type": "step_result",
            "message": "周本诊断战斗已结束；未进入领奖流程",
            "details": {
                "step": "weekly_probe",
                "status": "succeeded",
                "verified": True,
                "details": progress,
            },
        }
    )
    await abandon_domain(game)
    remaining = await read_allowance(game)
    after, _ = await read_stamina(game)
    if remaining != 0 or after < info["stamina"]:
        raise TaskError(
            "weekly_probe_state_changed",
            "诊断结束后的次数或体力与预期不符，停止继续操作",
            details={**progress, "remaining": remaining, "before": info["stamina"], "after": after},
        )
    return {**progress, "remaining": remaining, "before": info["stamina"], "after": after}


def receipt_week(config):
    from datetime import timedelta

    from cloud_nte.web.account_activity import game_day

    day = game_day(time.time(), config)
    return (day - timedelta(days=day.weekday())).isoformat()


def weekly_available(game, config, ledger, remaining):
    from cloud_nte.game.modules.stamina.planning import weekly_stop
    from cloud_nte.web.account_activity import game_day

    state = getattr(game.ctx, "account_state", None) or {}
    confirmed = state.get("weekly_receipts", {}).get(receipt_week(config), 0)
    weekday = game_day(time.time(), config).isoweekday()
    return weekly_stop(config, weekday, remaining, confirmed, ledger.weekly_claims) is None


async def weekly_round(game, target, config, ledger, before_allowance):
    from cloud_nte.game.common.navigation import goto_domain, read_stamina
    from cloud_nte.game.modules.stamina.catalog import SAFE_REWARD_PROMPTS, production_target
    from cloud_nte.game.modules.stamina.farming import abandon_domain
    from cloud_nte.game.modules.stamina.reward_navigation import (
        open_reward_panel,
        retry_reward_position,
    )
    from cloud_nte.game.modules.stamina.reward_panel import finish_submission, panel_visible, submit
    from cloud_nte.game.modules.stamina.weekly_reward import (
        approach_weekly_reward,
        reward_drop_visible,
        weekly_prompt,
    )

    if not production_target(target):
        raise TaskError("domain_unavailable", "该巡礼尚未开放生产执行", details={"safe_to_skip": True})
    if not weekly_available(game, config, ledger, before_allowance):
        return None
    info = await goto_domain(game, target)
    if info["reward_cost"] != 60:
        raise TaskError("weekly_cost_unconfirmed", "周本奖励消耗不是已适配的 60 体力，未进入挑战")
    if (
        before_allowance <= 0
        or ledger.weekly_claims >= config.weekly.max_rewards
        or not ledger.affordable(info["stamina"], 60)
    ):
        return None
    claimed = None
    try:
        combat = await enter_and_fight_weekly(game, info, config, before_allowance)
        async with trace_claim(game):
            game.ctx.log("战斗结束，开始定位巡礼奖励")
            for attempt in range(2):
                if await panel_visible(game):
                    break
                interaction = (
                    await approach_weekly_reward(game, target_name=info["target_name"], timeout=60, search_timeout=60)
                    if attempt
                    else await approach_weekly_reward(game, target_name=info["target_name"])
                )
                try:
                    await open_reward_panel(
                        game,
                        interaction,
                        read_prompt=weekly_prompt,
                        retry_drop_visible=reward_drop_visible,
                        allowed=SAFE_REWARD_PROMPTS.get(info["target_name"], ()),
                    )
                    break
                except TaskError as exc:
                    if exc.code != "reward_prompt_lost" or attempt == 1:
                        raise
                    await retry_reward_position(game)
                    if hasattr(getattr(game, "ctx", None), "log"):
                        game.ctx.log("松键后奖励交互暂时消失，重新靠近领奖")
            await submit(game, "weekly", info, ledger, info["stamina"])
            await game.wait_text("获得道具", (0.3, 0.15, 0.4, 0.18))
        after, capacity = await read_stamina(game, (0.4, 0.7, 0.4, 0.15))
        await game.click_text("退出", (0.3, 0.81, 0.25, 0.12), contains=True)
        await game.wait_map(exit_dialog=ExitDialog())
        remaining = await read_allowance(game)
        if remaining != before_allowance - 1:
            raise TaskError(
                "weekly_claim_unconfirmed", "奖励已领取，但本周剩余次数未按预期减少，停止继续挑战"
            )
        ledger.confirm(info["stamina"], after, 60, reward_seen=True)
        ledger.weekly_claims += 1
        claimed = {
            "target_name": target.target_name,
            "cost": 60,
            "before": info["stamina"],
            "after": after,
            "capacity": capacity,
            "reward_verified": True,
            "combat": combat,
        }
        ledger.receipts.append(claimed)
        game.ctx.emit(
            {
                "type": "step_result",
                "message": "实际领奖 · 周本",
                "details": {
                    "step": "weekly_claim",
                    "status": "succeeded",
                    "verified": True,
                    "details": claimed,
                },
            }
        )
        state = getattr(game.ctx, "account_state", None)
        if state is not None:
            counts = state.setdefault("weekly_receipts", {})
            week = receipt_week(config)
            counts[week] = counts.get(week, 0) + 1
        await finish_submission(game)
        await game.capture_evidence(f"weekly_reward_{ledger.claims}")
        return {**claimed, "remaining": remaining}
    except TaskError as exc:
        if claimed:
            exc.details["confirmed_claim"] = claimed
        if getattr(game.ctx, "pending_reward", None):
            exc.details["pending_claim"] = game.ctx.pending_reward
            raise
        if exc.status == "waiting_login" or exc.code in {
            "account_mismatch",
            "video_stalled",
            "provider_network_error",
            "no_video",
            "video_layout_unstable",
            "network_offline",
        }:
            raise
        try:
            await abandon_domain(game)
        except TaskError:
            raise TaskError(
                "domain_exit_unconfirmed", "周本退出状态未确认，停止本账号", details=exc.details
            ) from exc
        raise


async def weekly(game, config):
    from cloud_nte.game.modules.stamina.budget import run_ledger
    from cloud_nte.game.modules.stamina.cultivation import read_cultivation

    read = await read_cultivation(game) if config.prefer_game_cultivation else None
    plan = resolve_plan(
        config,
        datetime.now(timezone.utc),
        cultivation_state=read.state if read else "empty",
        cultivation_targets=read.targets if read else None,
    )
    targets = (
        [target for target in plan.targets if target.category == "weekly"]
        if plan.source == "cultivation"
        else [FarmTarget(category="weekly", target_name=name) for name in config.weekly.targets]
    )
    if plan.weekday < config.weekly.start_weekday:
        return skip("尚未到本周配置的执行日")
    remaining = await read_allowance(game)
    if remaining == 0:
        return skip("本周周本领奖次数已用完", verified=True, remaining=0)
    if not targets:
        return skip("培养计划和周本配置均没有待执行周本目标", remaining=remaining)
    ledger = run_ledger(game, config)
    initial_spent = ledger.spent
    available_rewards = config.weekly.max_rewards - ledger.weekly_claims
    if available_rewards <= 0:
        return skip("本次执行的周本领奖次数已达配置上限", verified=True, remaining=remaining)
    claims, fallbacks, relevant = [], [], {}
    blocked = unavailable_targets(game)
    index, used_fallback = 0, False
    while remaining > 0 and len(claims) < available_rewards:
        for target in targets:
            if target_key(target) in blocked:
                relevant[target_key(target)] = blocked[target_key(target)]
        available = [target for target in targets if target_key(target) not in blocked]
        if not available:
            if (
                targets
                and plan.source == "cultivation"
                and not used_fallback
                and config.unavailable_target_policy == "configured_fallback"
            ):
                targets = [
                    FarmTarget(category="weekly", target_name=name)
                    for name in config.weekly.targets
                ]
                used_fallback = True
                index = 0
                record_fallback(game, "cultivation", "weekly", fallbacks)
                continue
            break
        target = available[index % len(available)]
        try:
            result = await weekly_round(game, target, config, ledger, remaining)
        except TaskError as exc:
            if can_skip(exc):
                relevant[target_key(target)] = await remember_unavailable(game, target, exc)
                continue
            last_claim = exc.details.get("confirmed_claim")
            exc.details.update(
                claims=claims + ([last_claim] if last_claim else []),
                stamina_spent=ledger.spent - initial_spent,
                run_stamina_spent=ledger.spent,
                remaining=remaining,
                unavailable_targets=list(relevant.values()),
                fallbacks=fallbacks,
            )
            raise
        if result is None:
            break
        claims.append(result)
        remaining = result["remaining"]
        index += 1
    details = {
        "remaining": remaining,
        "unavailable_targets": list(relevant.values()),
        "fallbacks": fallbacks,
        "mode": config.weekly.mode,
    }
    if not claims:
        message = (
            "周本目标不可用，已跳过；没有其他可执行的配置目标"
            if relevant
            else "体力预算或剩余体力不足一次周本领奖"
        )
        return skip(message, verified=True, **details)
    return complete(
        "周本奖励、体力扣除和剩余次数已确认",
        claims=claims,
        stamina_spent=ledger.spent - initial_spent,
        run_stamina_spent=ledger.spent,
        **details,
    )


async def weekly_operation(game, config):
    result = asdict(await weekly(game, config))
    return {
        "status": result["status"],
        "message": result["message"],
        "steps": [{**result, "step": "weekly", "name": "异象巡礼周本"}],
    }
