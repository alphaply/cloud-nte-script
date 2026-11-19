"""Pow-Pow heist: verified preset, avoidance-only routes, bounded restoration."""

import asyncio
import re
import time
from pathlib import Path

from cloud_nte.browser import TaskError
from cloud_nte.game.combat_hud import portrait_state, reference_frame
from cloud_nte.game.fountain import advance_dialog, recenter
from cloud_nte.game.heist_adapter import BrowserRoute, HeistVision
from cloud_nte.game.heist_playback import RecordedRoute
from cloud_nte.game.heist_diagnostics import record_failure
from cloud_nte.game.heist_settings import verify_camera
from cloud_nte.game.heist_stages import run_staged_route
from cloud_nte.game.heist_survival import prepare_health, world_health
from cloud_nte.game.leisure import open_leisure
from cloud_nte.game.party import temporary_party
from cloud_nte.game.results import StepResult, complete
from cloud_nte.game.visual import TextHit, normalized_text

INTERACTION = (.60, .46, .26, .25)
PARTICIPATION = (.66, .40, .29, .18)
NPC_NAMES = ("小吱", "小岐")  # The observed stylized label has a stable OCR substitution.
EXIT_CONFIRM = (.6465, .6125, .7047, .7049)
EXTRACT_CONFIRM = (.515, .645, .195, .105)
EXTRACT_CANCEL = (.29, .645, .195, .105)
SETTLEMENT_AMOUNTS = {
    "heist_cash": (.365, .397, .282, .096),
    "heist_coins": (.615, .556, .084, .060),
    "heist_loot_value": (.546, .316, .079, .059),
}


def entry_marker(pixels):
    """Locate Chiz's observed overhead bank icon, away from HUD and wall signs."""
    import cv2
    import numpy as np

    height, width = pixels.shape[:2]
    template = cv2.imread(str(Path(__file__).parent / "assets/heist_npc_marker.png"))
    left, top = round(.2*width), round(.15*height)
    roi = pixels[top:round(.53*height), left:round(.96*width)]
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
    vision = HeistVision()
    if not vision.match(frame.pixels, "interactable", .78):
        return False
    if vision.npc_interaction(frame.pixels) or entry_marker(frame.pixels):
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
    runner = members.index(config.runner) + 1
    avoider = members.index(config.avoider) + 1
    for label, chosen, actual, name in (
        ("跑图", config.runner_slot, runner, config.runner),
        ("避战", config.avoider_slot, avoider, config.avoider),
    ):
        if chosen is not None and chosen != actual:
            raise TaskError("heist_role_slot_mismatch",
                            f"第 {config.team_slot} 队的{name}在 {actual} 号位，{label}配置选了 {chosen} 号位")
    slots = config.fighter_slots
    if slots is not None and any(slot > len(members) for slot in slots):
        raise TaskError("heist_fighter_missing", "指定战斗号位未出现在已核对的队伍中")
    if slots is None and any(name not in members for name in config.fighters):
        raise TaskError("heist_fighter_missing", "配置的战斗角色不在指定队伍中")
    route = config.route
    if route == "auto":
        route = "C" if config.avoider == "残虹" else "B"
    if route == "B" and config.avoider == "翳" and "早雾" not in members:
        raise TaskError("heist_utility_missing", "翳路线还需要早雾控场；这套队伍可改用浔避战")
    if (route == "C" and config.avoider != "残虹") or (route == "B" and config.avoider == "残虹"):
        raise TaskError("heist_route_mismatch", "所选路线与避战角色不匹配")
    return {
        "runner": runner,
        "avoider": avoider,
        "fighters": list(slots) if slots is not None else [members.index(name)+1 for name in config.fighters],
        "utility": members.index("早雾")+1 if "早雾" in members else None,
        "method": {"翳": "skia", "浔": "hotori", "残虹": "zankou"}[config.avoider],
        "route": route,
    }


async def approach_entry(game, *, teleport=True, force_teleport=False, roles=None):
    await game.ensure_map()
    if not force_teleport and await entry_interaction(game):
        return
    if teleport:
        if roles:
            async with BrowserRoute(game, roles) as adapter:
                # The fixed walk was calibrated with the runner, whose
                # smaller model also leaves the NPC caption visible.
                await adapter.switch_to_runner(check_switched=True)
        await open_leisure(game, "粉爪大劫案")
        await game.wait_text("粉爪总行", (.72, .02, .27, .18))
        await game.click_text("传送", (.72, .82, .27, .15))
        await game.wait_map()
        await recenter(game)
    else:
        raise TaskError("heist_entry_start_unknown", "当前位置没有小吱交互，需从银行传送点开始固定路线")
    return await walk_to_entry(game)


BANK_ENTRY_ROUTE = (("w", 10.2), ("d", 1.2))


async def walk_to_entry(game):
    """Run fixed inputs from the bank teleport; recognize only after releasing."""
    started = time.monotonic()
    game.ctx.log("粉爪：执行到小吱的固定路线，移动期间不识别")
    try:
        for key, seconds in BANK_ENTRY_ROUTE:
            await game.browser.input.hold(key, seconds)
    finally:
        await game.browser.input.release()
    await asyncio.sleep(.25)
    choice = None
    if not await entry_interaction(game):
        # The hat/body can obscure Chiz's caption even at the correct position.
        # One interaction and the specific heist dialogue are stronger evidence.
        await game.press("f", settle=.5)
        choice = await wait_for_participation_choice(game)
        if not choice:
            raise TaskError("heist_entrance_missing", "固定路线已走完，交互后仍未确认粉爪入口")
        game.ctx.log("粉爪：头顶标识未识别，但已通过参加对话确认小吱")
    game.ctx.log(f"粉爪：固定路线结束，已确认小吱交互，用时 {time.monotonic()-started:.1f} 秒")
    return choice


def participation_choice(pixels):
    """The observed highlighted dialogue choice, independent of OCR."""
    import cv2

    height, width = pixels.shape[:2]
    label = cv2.imread(str(Path(__file__).parent / "assets/heist_participate_label.png"),
                       cv2.IMREAD_GRAYSCALE)
    scale = width / 1920
    label = cv2.resize(label, None, fx=scale, fy=scale,
                       interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    x, y, w, h = PARTICIPATION
    left, top = round(x*width), round(y*height)
    roi = cv2.cvtColor(pixels[top:round((y+h)*height), left:round((x+w)*width)], cv2.COLOR_BGR2GRAY)
    _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(roi, label, cv2.TM_CCOEFF_NORMED))
    if score >= .85:
        h, w = label.shape
        return TextHit("我要参加", score, (left+x+w/2)/width, (top+y+h/2)/height, w/width, h/height)
    return None


async def find_participation_choice(game, *, fresh=False):
    frame = await game.frame(fresh=fresh)
    return participation_choice(frame.pixels) or await game.find("我要参加", PARTICIPATION, contains=True)


async def wait_for_participation_choice(game, *, timeout=18):
    # Chiz's voice line can keep the options hidden beyond eight seconds.
    deadline = time.monotonic()+timeout
    while True:
        choice = await find_participation_choice(game, fresh=True)
        if choice or time.monotonic() >= deadline:
            return choice
        await advance_dialog(game, fresh=False)
        await asyncio.sleep(.3)


async def open_entry_panel(game, *, teleport=True, roles=None):
    if await game.find("挑战时间", (.61, .46, .31, .08), fresh=True) and await game.find(
            "粉爪大劫案", (.59, .04, .3, .13)):
        return
    choice = await find_participation_choice(game)
    if not choice:
        choice = await approach_entry(game, teleport=teleport, roles=roles)
    if not choice:
        await game.press("f")
        choice = await wait_for_participation_choice(game)
    if not choice:
        raise TaskError("heist_entry_dialog_missing", "未确认小吱的参加选项")
    await game.tap(choice.x, choice.y)
    deadline = time.monotonic()+20
    while time.monotonic() < deadline:
        if await advance_dialog(game):
            continue
        if await game.find("挑战时间", (.61, .46, .31, .08)):
            await game.wait_text("粉爪大劫案", (.59, .04, .3, .13))
            return
        await asyncio.sleep(.3)
    raise TaskError("heist_entry_panel_missing", "未确认粉爪挑战面板，未点击进入")


async def inside(game):
    vision = HeistVision()
    frame = await game.frame(fresh=True)
    return vision.match(frame.pixels, "heist_timer", .78)


async def enter_round(game, *, roles=None):
    game.ctx.log("粉爪：接近小吱并核对挑战入口")
    await open_entry_panel(game, roles=roles)
    start = await game.wait_text("进入",
                                 (.60, .76, .34, .19), timeout=8)
    await game.tap(start.x, start.y, settle=0)
    await wait_round_ready(game)


async def wait_round_ready(game, *, timeout=90):
    """Retain OK-NTE's HUD -> intro -> playable HUD entry transition."""
    vision = HeistVision()
    deadline = time.monotonic()+timeout
    recheck_entry_at = time.monotonic() + 4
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
            if (not seen_hud and not seen_intro and recheck_entry_at is not None
                    and time.monotonic() >= recheck_entry_at):
                recheck_entry_at = None
                # A cloud click can be ignored while the entry panel opens.
                # Verify its title and button on this same fresh frame.
                if await game.find("粉爪大劫案", (.58, .025, .30, .16)):
                    start = await game.find("进入", (.60, .76, .34, .19))
                    if start:
                        await game.tap(start.x, start.y, settle=0)
                        game.ctx.log("粉爪：挑战面板仍显示进入，已再次点击")
                        continue
            if seen_hud and not seen_intro:
                seen_intro = True
                game.ctx.log("粉爪入场：开场转场已出现，等待角色可操作")
            # Cloud capture may miss the brief HUD before the intro. A verified
            # story-skip UI is independent evidence; a generic black/loading
            # frame is not. Preserve the upstream skip-dialog behavior.
            if await advance_dialog(game, fresh=False):
                seen_intro = True
        await asyncio.sleep(.15)
    raise TaskError("heist_entry_unconfirmed", "未确认粉爪入场转场完成，停止路线",
                    details={"seen_hud": seen_hud, "seen_intro": seen_intro})


async def retreat_if_inside(game, *, reconnect=True):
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
        frame = await game.frame(fresh=True)
        if HeistVision().match(frame.pixels, "heist_exit_panel", .8):
            cancel = await game.wait_text("暂不撤离", EXTRACT_CANCEL, timeout=4)
            await game.tap(cancel.x, cancel.y)
            await game.wait_text(["LG1", "LG2"], (.015, .22, .22, .08), timeout=6, contains=True)
            in_heist = True
        elif await game.find("使用复活道具", (.32, .18, .36, .12)):
            # The single use attempt may have left its modal open. Dismiss
            # that exact modal before trying to leave the challenge.
            cancel = await game.wait_text("取消", (.25, .64, .23, .17), timeout=4)
            await game.tap(cancel.x, cancel.y)
            await game.wait_text(["LG1", "LG2"], (.015, .22, .22, .08), timeout=6, contains=True)
            in_heist = True
    if not in_heist:
        if reconnect and await game.find("进入游戏", (.34, .78, .32, .15), score=.85):
            from cloud_nte.tasks import enter_world

            game.ctx.log("粉爪：检测到游戏标题页，重新进入后核对副本和编队")
            await enter_world(game.ctx)
            return await retreat_if_inside(game, reconnect=False)
        # Return from known selection/dialog panels without accepting an unknown prompt.
        if participation_choice(frame.pixels):
            await game.tap(.75, .75)  # Observed fifth choice: 打扰了.
            await game.wait_map(timeout=10)
            return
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


async def settlement_rewards(game):
    rewards = {}
    for key, region in SETTLEMENT_AMOUNTS.items():
        amounts = []
        for hit in await game.texts(region):
            value = re.fullmatch(r"(?:本局收益\s*)?[×xX]?\s*(\d{1,3}(?:[,，]\d{3})+|\d+)",
                                 hit.text.strip())
            if value and hit.score >= .90:
                amounts.append(int(value[1].replace(",", "").replace("，", "")))
        if len(amounts) == 1:
            rewards[key] = amounts[0]
    return rewards


async def extract(game):
    await game.browser.input.release()
    await game.wait_text("安全撤离", (.15, .1, .7, .7), contains=True, timeout=5)
    await game.capture_evidence("heist_extraction")
    # The preview and the receipt both say 安全撤离. Only the preview offers
    # 确认撤离; the later receipt reports time/value and exits on its countdown.
    button = await game.wait_text("确认撤离", EXTRACT_CONFIRM, timeout=5)
    await game.tap(button.x, button.y)
    await game.wait_text(["本局用时", "本局藏品价值"], (.24, .235, .52, .19),
                         contains=True, timeout=20)
    receipt_ns = time.time_ns()
    evidence = await game.capture_evidence(f"heist_settlement_{receipt_ns}", fresh=False)
    # The preview shows collection value. Only the final receipt shows payout.
    rewards = await settlement_rewards(game)
    await game.wait_map(timeout=40)
    if await inside(game):
        raise TaskError("heist_extract_unconfirmed", "未确认撤离完成，不计入成功轮数")
    return {
        **rewards, "settled_at": receipt_ns / 1_000_000_000,
        **({"settlement_evidence": evidence} if evidence else {}),
    }


async def heist(game, routine, *, on_checkpoint=None, on_scene=None):
    config = routine.heist
    rounds, failures, consecutive = [], [], 0
    route_stopped = False
    started = time.monotonic()
    started_at = time.time()
    camera = await verify_camera(game, enabled=config.check_camera)
    async with temporary_party(game, config, validate_roles) as roles:
        async with asyncio.timeout(config.max_minutes*60):
            for number in range(1, config.max_rounds+1):
                success = False
                for attempt in range(config.max_retries+1):
                    began = time.monotonic()
                    phase = "world_health"
                    health = game.ctx.heist_health = {"downs": [], "heal_seconds": 0.}
                    try:
                        await prepare_health(game, roles, health)
                        phase = "entry"
                        await enter_round(game, roles=roles)
                        phase = "route"
                        async with RecordedRoute(game, roles, on_checkpoint=on_checkpoint,
                                                on_scene=on_scene) as adapter:
                            async with asyncio.timeout(12*60):
                                stage_result = await run_staged_route(adapter, roles)
                        phase = "extraction"
                        rewards = await extract(game)
                        rounds.append({"round": number, "seconds": round(time.monotonic()-began, 2),
                                       "attempt": attempt+1, "stages": stage_result["stages"],
                                       "reward_source": "settlement", "health": health, **rewards})
                        game.ctx.emit({"type": "step_result", "message": "粉爪已安全撤离",
                            "details": {"step": "heist", "status": "succeeded", "verified": True,
                                        "details": {"heist_rounds": 1, **rounds[-1]}}})
                        success, consecutive = True, 0
                        # The receipt and return are already verified. A failed health read
                        # must never turn a settled run into another payout attempt.
                        try:
                            health["after"] = await world_health(game, roles)
                        except (TaskError, TimeoutError) as error:
                            health["after_error"] = str(error)
                        rounds[-1]["seconds"] = round(time.monotonic()-began, 2)
                        break
                    except (TaskError, TimeoutError) as error:
                        code = getattr(error, "code", "heist_route_timeout")
                        snapshot = await record_failure(game, error,
                            label=f"heist_failed_{number}_{attempt}", phase=phase)
                        failures.append({"round": number, "attempt": attempt+1, "code": code,
                                         "phase": phase, "seconds": round(time.monotonic()-began, 2),
                                         "diagnostic": snapshot, "health": health})
                        game.ctx.log(f"粉爪本轮停止：{code}，正在核对退出")
                        await retreat_if_inside(game)
                        if phase in {"entry", "route", "extraction"}:
                            try:
                                health["after"] = await world_health(game, roles)
                            except (TaskError, TimeoutError) as after_error:
                                health["after_error"] = str(after_error)
                        failures[-1]["seconds"] = round(time.monotonic()-began, 2)
                        consecutive += 1
                        # A locked laser gate can retry only after safe retreat.
                        # Other route and extraction failures require inspection.
                        route_stopped = phase != "entry" and code != "heist_laser_locked"
                        if route_stopped or consecutive >= 3:
                            break
                if route_stopped or (not success and consecutive >= 3):
                    break
    details = {"rounds": rounds, "failures": failures, "attempted_rounds": len(rounds)+len(failures),
               "started_at": started_at,
               "elapsed_seconds": round(time.monotonic()-started, 2),
               "original_party_restored": config.restore_party,
               "party_kept": not config.restore_party}
    details["camera"] = camera
    party_result = "已恢复原编队" if config.restore_party else "已保留粉爪队伍"
    if len(rounds) == config.max_rounds:
        return complete(f"粉爪完成 {len(rounds)} 轮，{party_result}", **details)
    message = ("粉爪关键步骤未确认，已保存现场，" if route_stopped else "粉爪达到失败上限，") + party_result
    return StepResult("partial" if rounds else "failed", message,
                      bool(rounds), details)
