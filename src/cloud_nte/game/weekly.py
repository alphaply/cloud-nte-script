"""Weekly reward allowance read from the guide before any travel or stamina spend."""

import asyncio
import re
import time
from dataclasses import asdict
from datetime import datetime, timezone

from cloud_nte.browser import TaskError
from cloud_nte.game.results import complete, skip
from cloud_nte.game.visual import normalized_text
from cloud_nte.routine import FarmTarget, resolve_plan


def parse_allowance(text: str) -> int | None:
    text = normalized_text(text)
    if "本周领取奖励次数" not in text:
        return None
    matches = re.findall(r"(?<![\d.+-])([0-3])/3(?![\d.])", text)
    return int(matches[0]) if len(matches) == 1 else None


async def read_allowance(game) -> int:
    await game.guide("domains")
    await game.click_text("异象巡礼", (0.1, 0.11, 0.88, 0.09))
    hits = await game.texts((0.41, 0.195, 0.3, 0.065), fresh=True)
    count = parse_allowance("".join(hit.text for hit in hits if hit.score >= 0.8))
    if count is None:
        raise TaskError("weekly_allowance_unreadable", "无法可靠读取本周领奖次数，未进入周本")
    await game.capture_evidence("weekly_allowance")
    return count


async def boss_encounter(game, target_name, config):
    from cloud_nte.game.combat import fight

    async def observe(game):
        hit = await game.find(
            target_name, (0.2, 0.015, 0.65, 0.18), contains=True, fresh=True, score=0.85
        )
        return (0, 1) if hit else None

    # Movement is restricted to an arena whose entry and team confirmations have
    # already been observed. The target's own name must appear before attacking.
    deadline, moves = time.monotonic() + 90, 0
    while time.monotonic() < deadline and moves < 12:
        if await observe(game):
            return await fight(
                game,
                config.combat,
                evidence_prefix="weekly_combat",
                progress_reader=observe,
                advance=False,
            )
        hp = await game.texts((0.4, 0.91, 0.2, 0.05))
        if not any(re.fullmatch(r"\d{2,7}/\d{2,7}", normalized_text(hit.text)) for hit in hp):
            await asyncio.sleep(0.7)
            continue
        await game.browser.input.hold("w", 0.4)
        moves += 1
        game.current = None
    raise TaskError("weekly_encounter_unconfirmed", "未确认目标周本的战斗名称，已停止移动")


async def weekly_round(game, target, config, ledger, before_allowance):
    from cloud_nte.game.farming import abandon_domain
    from cloud_nte.game.navigation import approach_interaction, goto_domain, read_stamina
    from cloud_nte.game.parsing import integer_amount
    from cloud_nte.game.targets import approach_treasure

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
        await approach_interaction(game, info["arena_name"], by_pointer=True)
        await game.wait_text(target.target_name, (0.55, 0.04, 0.42, 0.35), contains=True)
        await game.click_text(["挑战", "进入", "开始挑战"], (0.7, 0.82, 0.28, 0.14))
        await game.wait_text(["队伍配置", "队伍"], (0, 0, 0.5, 0.18), contains=True)
        await game.click_text(["开始挑战", "出战", "挑战"], (0.27, 0.85, 0.22, 0.12))
        await asyncio.sleep(2)
        for attempt in range(config.combat.max_retries + 1):
            try:
                combat = await boss_encounter(game, target.target_name, config)
                combat["retries"] = attempt
                break
            except TaskError as error:
                if error.code != "combat_defeat" or attempt >= config.combat.max_retries:
                    raise
                await game.click_text(["重新挑战", "重试"], (0.3, 0.5, 0.5, 0.35))
                await asyncio.sleep(2)
        await approach_treasure(game)
        await game.press("f")
        await game.wait_text("领取奖励", (0.3, 0.28, 0.4, 0.14))
        await game.wait_text("本性像素", (0.2, 0.4, 0.6, 0.2), contains=True)
        costs = [
            integer_amount(hit.text)
            for hit in await game.texts((0.25, 0.58, 0.5, 0.13))
            if hit.score >= 0.85 and integer_amount(hit.text) is not None
        ]
        if costs != [60]:
            raise TaskError("weekly_cost_unconfirmed", "未在周本领奖框确认单次 60 体力")
        await game.click_text("领取", (0.4, 0.59, 0.22, 0.13), settle=0.5)
        await game.wait_text("获得道具", (0.3, 0.15, 0.4, 0.18))
        after, capacity = await read_stamina(game, (0.4, 0.7, 0.4, 0.15))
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
        await game.capture_evidence(f"weekly_reward_{ledger.claims}")
        game.ctx.emit(
            {
                "type": "step_result",
                "message": "周本奖励与体力扣除已确认",
                "details": {
                    "step": "weekly_claim",
                    "status": "succeeded",
                    "verified": True,
                    "details": claimed,
                },
            }
        )
        await game.click_text("退出", (0.3, 0.81, 0.25, 0.12), contains=True)
        await game.wait_map()
        remaining = await read_allowance(game)
        if remaining != before_allowance - 1:
            raise TaskError(
                "weekly_claim_unconfirmed", "奖励已领取，但本周剩余次数未按预期减少，停止继续挑战"
            )
        return {**claimed, "remaining": remaining}
    except TaskError as exc:
        if claimed:
            exc.details["confirmed_claim"] = claimed
        if exc.status == "waiting_login" or exc.code in {
            "account_mismatch",
            "video_stalled",
            "provider_network_error",
            "no_video",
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
    from cloud_nte.game.budget import run_ledger
    from cloud_nte.game.cultivation import read_cultivation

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
    claims = []
    for index in range(min(remaining, available_rewards)):
        try:
            result = await weekly_round(
                game, targets[index % len(targets)], config, ledger, remaining
            )
        except TaskError as exc:
            last_claim = exc.details.get("confirmed_claim")
            exc.details.update(
                claims=claims + ([last_claim] if last_claim else []),
                stamina_spent=ledger.spent - initial_spent,
                run_stamina_spent=ledger.spent,
                remaining=remaining,
            )
            raise
        if result is None:
            break
        claims.append(result)
        remaining = result["remaining"]
    if not claims:
        return skip("体力预算或剩余体力不足一次周本领奖", verified=True, remaining=remaining)
    return complete(
        "周本奖励、体力扣除和剩余次数已确认",
        claims=claims,
        stamina_spent=ledger.spent - initial_spent,
        run_stamina_spent=ledger.spent,
        remaining=remaining,
    )


async def weekly_operation(game, config):
    result = asdict(await weekly(game, config))
    return {
        "status": result["status"],
        "message": result["message"],
        "steps": [{**result, "step": "weekly", "name": "异象巡礼周本"}],
    }
