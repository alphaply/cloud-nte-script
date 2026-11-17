"""Pow-Pow heist: verified preset, avoidance-only routes, bounded restoration."""

import asyncio
import time

from cloud_nte.browser import TaskError
from cloud_nte.game.fountain import recenter
from cloud_nte.game.heist_adapter import BrowserRoute, HeistVision
from cloud_nte.game.leisure import open_leisure
from cloud_nte.game.party import temporary_party
from cloud_nte.game.results import StepResult, complete
from cloud_nte.game.visual import normalized_text
from cloud_nte.game.witch import alt_tap

INTERACTION = (.60, .46, .26, .25)
NPC_NAMES = ("小吱", "小岐")  # The observed stylized label has a stable OCR substitution.


def validate_roles(members, config):
    if config.runner != "薄荷" or config.runner not in members:
        raise TaskError("heist_runner_missing", "移植路线需要薄荷跑图，请检查指定预设")
    if config.avoider not in members or config.avoider not in {"翳", "浔", "残虹"}:
        raise TaskError("heist_avoider_missing", "指定预设缺少受支持的避战角色")
    if any(name not in members for name in config.fighters):
        raise TaskError("heist_fighter_missing", "配置的战斗角色不在指定队伍中")
    if config.avoider == "翳" and "早雾" not in members:
        raise TaskError("heist_utility_missing", "翳路线还需要早雾控场；这套队伍可改用浔避战")
    route = "C" if config.avoider == "残虹" else "B"
    if config.route != "auto" and config.route != route:
        raise TaskError("heist_route_mismatch", "所选路线与避战角色不匹配")
    return {
        "runner": members.index(config.runner)+1,
        "avoider": members.index(config.avoider)+1,
        "fighters": [members.index(name)+1 for name in config.fighters],
        "utility": members.index("早雾")+1 if "早雾" in members else None,
        "method": {"翳": "skia", "浔": "hotori", "残虹": "zankou"}[config.avoider],
        "route": route,
    }


async def approach_entry(game, *, teleport=True):
    await game.ensure_map()
    nearby = await game.find(list(NPC_NAMES), INTERACTION, fresh=True, score=.85)
    if nearby:
        return nearby
    if teleport:
        await open_leisure(game, "粉爪大劫案")
        await game.wait_text("粉爪总行", (.72, .02, .27, .18))
        await game.click_text("传送", (.72, .82, .27, .15))
        await game.wait_map()
        await recenter(game)
    moved, missing = 0.0, 0
    deadline = time.monotonic()+120
    while moved < 20 and time.monotonic() < deadline:
        nearby = await game.find(list(NPC_NAMES), INTERACTION, fresh=True, score=.85)
        if nearby:
            return nearby
        hits = await game.texts((.2, .15, .65, .38))
        names = [h for h in hits if normalized_text(h.text) in NPC_NAMES and h.score >= .8]
        if len(names) == 1:
            missing = 0
            key = "d" if names[0].x > .58 else "a" if names[0].x < .43 else "w"
            duration = .28 if key != "w" else .5
        elif moved < 5 and teleport:
            key, duration = "w", .5
        else:
            missing += 1
            if missing >= 3:
                raise TaskError("heist_entrance_missing", "小吱地标丢失，已停止接近")
            await asyncio.sleep(.3)
            continue
        await game.browser.input.hold(key, duration)
        moved += duration
        await asyncio.sleep(.25)
    raise TaskError("heist_entrance_timeout", "未在有限距离内到达小吱，已释放移动键")


async def open_entry_panel(game, *, teleport=True):
    nearby = await approach_entry(game, teleport=teleport)
    await alt_tap(game, nearby.x, nearby.y)
    await game.wait_text(list(NPC_NAMES), (.35, .68, .3, .2), timeout=8)
    choice = await game.wait_text(["粉爪大劫案", "参加劫案", "开始劫案"],
                                  (.55, .28, .4, .4), contains=True, timeout=8)
    await game.tap(choice.x, choice.y)
    await game.wait_text("粉爪大劫案", (0, 0, .95, .35), contains=True, timeout=10)


async def inside(game):
    vision = HeistVision()
    frame = await game.frame(fresh=True)
    return vision.match(frame.pixels, "heist_timer", .78)


async def enter_round(game):
    await open_entry_panel(game)
    start = await game.wait_text(["开始行动", "开始挑战", "开始游戏", "开始劫案"],
                                 (.60, .76, .34, .19), timeout=8)
    await game.tap(start.x, start.y)
    deadline = time.monotonic()+90
    consecutive = 0
    while time.monotonic() < deadline:
        if await inside(game):
            consecutive += 1
            if consecutive >= 2:
                return
        else:
            consecutive = 0
            skip = await game.find("跳过", (.8, 0, .2, .18))
            if skip:
                await game.tap(skip.x, skip.y)
        await asyncio.sleep(.5)
    raise TaskError("heist_entry_unconfirmed", "未确认粉爪倒计时，停止路线")


async def retreat_if_inside(game):
    await game.browser.input.release()
    in_heist = await inside(game)
    if not in_heist:
        # Return from known selection/dialog panels without accepting an unknown prompt.
        if await game.find("粉爪大劫案", (0, 0, .95, .35), contains=True):
            await game.press("Escape")
        if await game.map_ready() and await game.find("F5", (0, 0, .2, .15)):
            return
        await game.ensure_map()
        if not await inside(game):
            return
    await game.press("Escape")
    leave = await game.wait_text(["退出挑战", "退出副本", "放弃挑战", "离开副本", "退出关卡"],
                                 (.2, .2, .6, .6), contains=True, timeout=5)
    confirm = await game.find(["确认", "确定"], (.5, .5, .35, .35), fresh=True)
    await game.tap(confirm.x if confirm else leave.x, confirm.y if confirm else leave.y)
    await game.wait_map(timeout=40)
    if await inside(game):
        raise TaskError("heist_exit_unconfirmed", "粉爪退出未确认，保留恢复记录")


async def extract(game):
    await game.browser.input.release()
    await game.wait_text("安全撤离", (.15, .1, .7, .7), contains=True, timeout=5)
    await game.capture_evidence("heist_extraction")
    # Preserve displayed amounts as evidence; unknown OCR is never counted as loot.
    cash = await game.texts((.35, .58, .17, .08))
    coins = await game.texts((.65, .58, .16, .08))
    def amount(hits):
        values = [int(h.text.replace(",", "")) for h in hits if h.score >= .9
                  and h.text.replace(",", "").isdigit()]
        return values[0] if len(values) == 1 else None
    rewards = {"heist_cash": amount(cash), "heist_coins": amount(coins)}
    button = await game.wait_text(["撤离", "确认撤离"], (.48, .62, .3, .18), timeout=5)
    await game.tap(button.x, button.y)
    await game.click_text(["确认", "确定"], (.4, .76, .3, .2), timeout=5)
    await game.wait_map(timeout=40)
    if await inside(game):
        raise TaskError("heist_extract_unconfirmed", "未确认撤离完成，不计入成功轮数")
    return {k: v for k, v in rewards.items() if v is not None}


async def heist(game, routine):
    config = routine.heist
    rounds, failures, consecutive = [], [], 0
    started = time.monotonic()
    async with temporary_party(game, config, validate_roles) as roles:
        async with asyncio.timeout(config.max_minutes*60):
            for number in range(1, config.max_rounds+1):
                success = False
                for attempt in range(config.max_retries+1):
                    began = time.monotonic()
                    try:
                        await enter_round(game)
                        async with BrowserRoute(game, roles) as adapter:
                            if roles["route"] == "C":
                                from cloud_nte.game.heist_routes.HeistPathC import HeistPathC
                                route = HeistPathC(adapter)
                            else:
                                from cloud_nte.game.heist_routes.HeistPathB import HeistPathB
                                route = HeistPathB(adapter)
                            async with asyncio.timeout(12*60):
                                await route.run_path()
                        rewards = await extract(game)
                        rounds.append({"round": number, "seconds": round(time.monotonic()-began, 2),
                                       "attempt": attempt+1, **rewards})
                        game.ctx.emit({"type": "step_result", "message": "粉爪已安全撤离",
                            "details": {"step": "heist", "status": "succeeded", "verified": True,
                                        "details": {"heist_rounds": 1, **rounds[-1]}}})
                        success, consecutive = True, 0
                        break
                    except TaskError as error:
                        failures.append({"round": number, "attempt": attempt+1, "code": error.code})
                        await game.capture_evidence(f"heist_failed_{number}_{attempt}")
                        await retreat_if_inside(game)
                        consecutive += 1
                        if consecutive >= 3:
                            break
                if not success and consecutive >= 3:
                    break
    details = {"rounds": rounds, "failures": failures, "attempted_rounds": len(rounds)+len(failures),
               "elapsed_seconds": round(time.monotonic()-started, 2),
               "original_party_restored": True}
    if len(rounds) == config.max_rounds:
        return complete(f"粉爪完成 {len(rounds)} 轮，已恢复原编队", **details)
    return StepResult("partial" if rounds else "failed", "粉爪达到失败上限，已恢复原编队",
                      bool(rounds), details)
