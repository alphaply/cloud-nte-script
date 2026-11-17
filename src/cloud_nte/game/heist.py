"""Pow-Pow heist: verified preset, avoidance-only routes, bounded restoration."""

import asyncio
import time
from pathlib import Path

from cloud_nte.browser import TaskError
from cloud_nte.game.combat_hud import portrait_state, reference_frame
from cloud_nte.game.fountain import advance_dialog, recenter
from cloud_nte.game.heist_adapter import BrowserRoute, HeistVision
from cloud_nte.game.heist_diagnostics import record_failure
from cloud_nte.game.heist_settings import verify_camera
from cloud_nte.game.leisure import open_leisure
from cloud_nte.game.party import temporary_party
from cloud_nte.game.results import StepResult, complete
from cloud_nte.game.visual import TextHit, normalized_text

INTERACTION = (.60, .46, .26, .25)
NPC_NAMES = ("小吱", "小岐")  # The observed stylized label has a stable OCR substitution.
EXIT_CONFIRM = (.6465, .6125, .7047, .7049)
EXTRACT_CONFIRM = (.5359, .8139, .5852, .9062)


def entry_marker(pixels):
    """Locate Chiz's observed overhead bank icon, away from HUD and wall signs."""
    import cv2
    import numpy as np

    height, width = pixels.shape[:2]
    template = cv2.imread(str(Path(__file__).parent / "assets/heist_npc_marker.png"))
    left, top = round(.2*width), round(.15*height)
    roi = pixels[top:round(.53*height), left:round(.85*width)]
    best = None
    for factor in (.9, 1, 1.1):
        scale = width/1920*factor
        variant = cv2.resize(template, None, fx=scale, fy=scale)
        h, w = variant.shape[:2]
        if h > roi.shape[0] or w > roi.shape[1]:
            continue
        # The icon's background changes between dark walls and bright columns.
        # Match its white/red foreground, retaining a full-shape check as well.
        mask = ((variant[:, :, 2] > 160) & ((variant[:, :, 1] < 110) |
                ((variant[:, :, 0] > 180) & (variant[:, :, 1] > 180)))).astype("uint8")*255
        shape = cv2.matchTemplate(roi, variant, cv2.TM_CCOEFF_NORMED)
        color = cv2.matchTemplate(roi, variant, cv2.TM_CCORR_NORMED, mask=mask)
        scores = np.where(shape >= .8, np.nan_to_num(color, nan=-1, posinf=-1), -1)
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        if score < .98 or best is not None and score <= best.score:
            continue
        scores[max(0, y-h):y+h, max(0, x-w):x+w] = -1
        if cv2.minMaxLoc(scores)[1] >= .97:
            continue
        # Use the caption's approximate height for the existing approach speed.
        best = TextHit("heist_npc", score, (left+x+w/2)/width,
                       (top+y+h/2)/height+.06, w/width, h/height)
    return best


async def entry_interaction(game):
    frame = await game.frame(fresh=True)
    if not HeistVision().match(frame.pixels, "interactable", .78):
        return False
    if entry_marker(frame.pixels):
        return True
    # The interaction's stylized name is often misread. Require both the F
    # prompt and this NPC's independently observed job caption instead.
    hits = await game.texts((.25, .15, .65, .35))
    return any(h.score >= .85 and ("大堂经理" in normalized_text(h.text)
               or "粉爪银行" in normalized_text(h.text)) for h in hits)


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
    if await entry_interaction(game):
        return
    if teleport:
        await open_leisure(game, "粉爪大劫案")
        await game.wait_text("粉爪总行", (.72, .02, .27, .18))
        await game.click_text("传送", (.72, .82, .27, .15))
        await game.wait_map()
        await recenter(game)
    moved, missing, stalled, search_shifts = 0.0, 0, 0, 0
    previous, last_key = None, None
    deadline = time.monotonic()+120
    while moved < 20 and time.monotonic() < deadline:
        if await entry_interaction(game):
            return
        marker = entry_marker((await game.frame()).pixels)
        hits = [] if marker else await game.texts((.2, .15, .65, .38))
        # At lobby distance the small name is often read as 小咕 with low
        # confidence. Her unique orange job caption remains clear and supplies
        # the same horizontal landmark without trusting a guessed name.
        captions = [h for h in hits if h.score >= .85 and
                    ("大堂经理" in normalized_text(h.text) or "粉爪银行" in normalized_text(h.text) or
                     "银行" in normalized_text(h.text) and "大堂" in normalized_text(h.text))]
        names = [marker] if marker else captions or [h for h in hits
                  if normalized_text(h.text) in NPC_NAMES and h.score >= .8]
        if len(names) == 1:
            missing = 0
            hit = names[0]
            stalled = (stalled+1 if previous and last_key == "w" and
                       abs(hit.x-previous.x)+abs(hit.y-previous.y) < .012 else 0)
            previous = hit
            if stalled >= 2:
                # Bystanders can physically block the lobby; use one bounded
                # sidestep and re-read the landmark before moving further.
                key, duration, stalled = "a", .35, 0
            else:
                # Keep the caption beside the player model. Centering it at .5
                # hides it behind tall characters and Mint's wide cosmetic hat.
                key = "d" if hit.x > .68 else "a" if hit.x < .60 else "w"
                duration = .16 if key != "w" else .28 if hit.y < .36 else .45
        elif previous is None and moved < 5 and teleport:
            key, duration = "w", .5
        else:
            missing += 1
            if missing >= 3:
                await game.capture_evidence("heist_entrance_missing")
                raise TaskError("heist_entrance_missing", "小吱地标丢失，已停止接近",
                                details={"movement_seconds": round(moved, 2), "last_key": last_key})
            if previous is not None and missing == 2 and search_shifts < 2 and previous.x < .68:
                key, duration = "a", .35
                search_shifts += 1
            else:
                await asyncio.sleep(.3)
                continue
        await game.browser.input.hold(key, duration)
        last_key = key
        moved += duration
        await asyncio.sleep(.25)
    raise TaskError("heist_entrance_timeout", "未在有限距离内到达小吱，已释放移动键")


async def open_entry_panel(game, *, teleport=True):
    if await game.find("挑战时间", (.61, .46, .31, .08), fresh=True) and await game.find(
            "粉爪大劫案", (.59, .04, .3, .13)):
        return
    await approach_entry(game, teleport=teleport)
    await game.press("f")
    await game.wait_text("粉爪大劫案", (.3, .79, .45, .08), contains=True, timeout=8)
    choice = await game.wait_text("我要参加", (.68, .43, .25, .08), timeout=8)
    await game.tap(choice.x, choice.y)
    deadline = time.monotonic()+20
    while time.monotonic() < deadline:
        if await game.find("挑战时间", (.61, .46, .31, .08), fresh=True):
            await game.wait_text("粉爪大劫案", (.59, .04, .3, .13))
            return
        await advance_dialog(game)
        await asyncio.sleep(.3)
    raise TaskError("heist_entry_panel_missing", "未确认粉爪挑战面板，未点击进入")


async def inside(game):
    vision = HeistVision()
    frame = await game.frame(fresh=True)
    return vision.match(frame.pixels, "heist_timer", .78)


async def enter_round(game, *, roles=None):
    if roles:
        await game.ensure_map()
        async with BrowserRoute(game, roles) as adapter:
            # The large avoider model can occlude Chiz's small job caption.
            # Navigate with the verified runner before the instance resets the view.
            await adapter.switch_to_runner(check_switched=True)
    game.ctx.log("粉爪：接近小吱并核对挑战入口")
    await open_entry_panel(game)
    start = await game.wait_text("进入",
                                 (.60, .76, .34, .19), timeout=8)
    await game.tap(start.x, start.y, settle=0)
    await wait_round_ready(game)


async def wait_round_ready(game, *, timeout=90):
    """Retain OK-NTE's HUD -> intro -> playable HUD entry transition."""
    vision = HeistVision()
    deadline = time.monotonic()+timeout
    seen_hud, seen_intro = False, False
    consecutive = 0
    while time.monotonic() < deadline:
        frame = await game.frame(fresh=True)
        active, _, _ = portrait_state(reference_frame(frame.pixels))
        ready = vision.match(frame.pixels, "heist_timer", .78) and active is not None
        if ready:
            if not seen_hud:
                seen_hud = True
                game.ctx.log("粉爪入场：已看到倒计时与角色 HUD")
            if seen_intro:
                consecutive += 1
            if consecutive >= 2:
                await game.capture_evidence("heist_round_start")
                game.ctx.log("粉爪：倒计时和角色状态已确认，开始副本路线")
                return
        else:
            consecutive = 0
            if seen_hud and not seen_intro:
                seen_intro = True
                game.ctx.log("粉爪入场：开场转场已出现，等待角色可操作")
            # Cloud capture may miss the brief HUD before the intro. A verified
            # story-skip UI is independent evidence; a generic black/loading
            # frame is not. Preserve the upstream skip-dialog behavior.
            if await advance_dialog(game):
                seen_intro = True
        await asyncio.sleep(.15)
    raise TaskError("heist_entry_unconfirmed", "未确认粉爪入场转场完成，停止路线",
                    details={"seen_hud": seen_hud, "seen_intro": seen_intro})


async def retreat_if_inside(game):
    await game.browser.input.release()
    in_heist = await inside(game)
    pending_exit = await game.find(["退出挑战", "退出副本", "放弃挑战", "离开副本", "退出关卡",
                                    "确定退出", "确认退出", "是否退出"],
                                   (.2, .2, .6, .6), contains=True)
    if pending_exit:
        await confirm_heist_dialog(game, EXIT_CONFIRM)
        await game.wait_map(timeout=35)
        return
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
    await game.capture_evidence("heist_exit_prompt")
    await game.wait_text(["退出", "放弃"],
                                 (.2, .2, .6, .6), contains=True, timeout=5)
    await confirm_heist_dialog(game, EXIT_CONFIRM)
    await game.wait_map(timeout=40)
    if await inside(game):
        raise TaskError("heist_exit_unconfirmed", "粉爪退出未确认，保留恢复记录")


async def confirm_heist_dialog(game, region):
    vision = HeistVision()
    deadline = time.monotonic()+8
    while time.monotonic() < deadline:
        frame = await game.frame(fresh=True)
        center = vision.confirm_center(frame.pixels, region)
        if center:
            await game.tap(*center)
            return
        await asyncio.sleep(.2)
    raise TaskError("heist_confirmation_missing", "未识别粉爪确认按钮，保留当前结果以便核对")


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
    # Upstream uses one confirmation at the bottom of the extraction panel.
    # Sending a second guessed confirmation can act on the following world UI.
    await confirm_heist_dialog(game, EXTRACT_CONFIRM)
    await game.wait_map(timeout=40)
    if await inside(game):
        raise TaskError("heist_extract_unconfirmed", "未确认撤离完成，不计入成功轮数")
    return {k: v for k, v in rewards.items() if v is not None}


async def heist(game, routine):
    config = routine.heist
    rounds, failures, consecutive = [], [], 0
    route_stopped = False
    started = time.monotonic()
    await verify_camera(game)
    async with temporary_party(game, config, validate_roles) as roles:
        async with asyncio.timeout(config.max_minutes*60):
            for number in range(1, config.max_rounds+1):
                success = False
                for attempt in range(config.max_retries+1):
                    began = time.monotonic()
                    phase = "entry"
                    try:
                        await enter_round(game, roles=roles)
                        phase = "route"
                        async with BrowserRoute(game, roles) as adapter:
                            if roles["route"] == "C":
                                from cloud_nte.game.heist_routes.HeistPathC import HeistPathC
                                route = HeistPathC(adapter)
                            else:
                                from cloud_nte.game.heist_routes.HeistPathB import HeistPathB
                                route = HeistPathB(adapter)
                            async with asyncio.timeout(12*60):
                                await route.run_path()
                        phase = "extraction"
                        rewards = await extract(game)
                        rounds.append({"round": number, "seconds": round(time.monotonic()-began, 2),
                                       "attempt": attempt+1, **rewards})
                        game.ctx.emit({"type": "step_result", "message": "粉爪已安全撤离",
                            "details": {"step": "heist", "status": "succeeded", "verified": True,
                                        "details": {"heist_rounds": 1, **rounds[-1]}}})
                        success, consecutive = True, 0
                        break
                    except (TaskError, TimeoutError) as error:
                        code = getattr(error, "code", "heist_route_timeout")
                        snapshot = await record_failure(game, error,
                            label=f"heist_failed_{number}_{attempt}", phase=phase)
                        failures.append({"round": number, "attempt": attempt+1, "code": code,
                                         "phase": phase, "seconds": round(time.monotonic()-began, 2),
                                         "diagnostic": snapshot})
                        game.ctx.log(f"粉爪本轮停止：{code}，正在核对退出并恢复")
                        await retreat_if_inside(game)
                        consecutive += 1
                        # Entry can retry transient loading errors. A failed route
                        # or uncertain extraction requires inspection, not a blind
                        # replay of the same path with an injured character.
                        route_stopped = phase != "entry"
                        if route_stopped or consecutive >= 3:
                            break
                if route_stopped or (not success and consecutive >= 3):
                    break
    details = {"rounds": rounds, "failures": failures, "attempted_rounds": len(rounds)+len(failures),
               "elapsed_seconds": round(time.monotonic()-started, 2),
               "original_party_restored": True}
    details["camera_after"] = await verify_camera(game, phase="after")
    if len(rounds) == config.max_rounds:
        return complete(f"粉爪完成 {len(rounds)} 轮，已恢复原编队", **details)
    message = "粉爪关键步骤未确认，已保存现场并恢复原编队" if route_stopped else "粉爪达到失败上限，已恢复原编队"
    return StepResult("partial" if rounds else "failed", message,
                      bool(rounds), details)
