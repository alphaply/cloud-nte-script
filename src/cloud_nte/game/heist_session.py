"""Retain a diagnostic heist only after proving its exit dialog freezes the timer."""

import asyncio
import json
import re
import time
from pathlib import Path

from cloud_nte.browser import TaskError


async def timer_seconds(game):
    hits = await game.texts((.015, .275, .16, .07), fresh=True)
    for hit in hits:
        match = re.search(r"(\d{2}):(\d{2}):(\d{2})", hit.text.replace(" ", ""))
        if match and hit.score >= .8:
            hours, minutes, seconds = map(int, match.groups())
            return hours*3600+minutes*60+seconds
    return None


async def exit_dialog(game):
    return bool(await game.find("确认退出", (.25, .3, .5, .4), fresh=True))


async def cancel_exit(game):
    if not await exit_dialog(game):
        raise TaskError("heist_pause_missing", "未确认保留的退出对话框")
    for _ in range(3):
        cancel = await game.wait_text("取消", (.28, .59, .21, .14), timeout=3)
        await game.tap(cancel.x, cancel.y, settle=.6)
        if not await exit_dialog(game):
            return
    raise TaskError("heist_pause_cancel_failed", "取消退出未生效，停止恢复现场")


async def retain(game, roles, floor, *, anchor="failure"):
    if floor not in (1, 2):
        return False
    await game.browser.input.release()
    before = await timer_seconds(game)
    before_captured = game.current.captured_at if before is not None else None
    if before is None:
        game.ctx.log("粉爪：未读到副本倒计时，无法验证暂停，退出本轮")
        return False
    await game.press("Escape", settle=.3)
    if not await exit_dialog(game):
        game.ctx.log("粉爪：未确认退出对话框，不能保留现场")
        return False
    await asyncio.sleep(4)
    await cancel_exit(game)
    after = await timer_seconds(game)
    for _ in range(3):
        if after is not None:
            break
        await asyncio.sleep(.3)
        after = await timer_seconds(game)
    elapsed = game.current.captured_at-before_captured
    # An unchanged-looking menu is insufficient: resume once and compare the
    # game's countdown against the wall time spent in the dialog.
    if after is None or before < after or elapsed-(before-after) < 2.5:
        game.ctx.log(f"粉爪：暂停验证未通过，画面间隔 {elapsed:.1f}s，倒计时 {before}→{after}")
        return False
    await game.press("Escape", settle=.3)
    if not await exit_dialog(game):
        return False
    game.ctx.heist_diagnostic_pause = {"roles": roles, "floor": floor, "anchor": anchor,
                                       "timer": after, "verified_at": time.time()}
    await game.capture_evidence("heist_verified_pause")
    game.ctx.log("粉爪：已实测退出对话框冻结倒计时，保留副本等待局部诊断")
    return True


async def resume(game):
    state = getattr(game.ctx, "heist_diagnostic_pause", None)
    if not state:
        raise TaskError("heist_resume_missing", "本会话没有已确认暂停的粉爪现场")
    await cancel_exit(game)
    game.ctx.heist_diagnostic_pause = None
    if not await game.find(f"LG{state['floor']}", (.015, .23, .18, .06),
                           fresh=True, contains=True):
        raise TaskError("heist_resume_floor_changed", "恢复后楼层与保留现场不一致")
    return state


async def scene_probe(game, command):
    """Short script-controlled moves, followed by another verified pause."""
    actions = command.get("motions", [])
    if len(actions) > 8:
        raise ValueError("At most eight bounded scene motions")
    for action in actions:
        keys = action.get("keys", [])
        if any(key not in {"w", "a", "s", "d", "Shift", "Space", "f"} for key in keys):
            raise ValueError("Unsupported scene key")
        if not 0 <= action.get("seconds", .1) <= 3:
            raise ValueError("Scene motion must be at most three seconds")
        if "look" in action and (len(action["look"]) != 2 or
                                 any(abs(delta) > 900 for delta in action["look"])):
            raise ValueError("Camera delta is too large")
    try:
        state = await resume(game)
        for action in actions:
            if "look" in action:
                await game.browser.input.move_relative(*action["look"])
            for key in action.get("keys", []):
                await game.browser.input.key_down(key)
            try:
                await asyncio.sleep(action.get("seconds", .1))
            finally:
                await game.browser.input.release()
        await asyncio.sleep(.4)
        await game.capture_evidence("heist_scene_endpoint")
        floor = state["floor"]
        if await game.find("LG2", (.015, .23, .18, .06), fresh=True, contains=True):
            floor = 2
        kept = await retain(game, state["roles"], floor, anchor="manual")
        return {"paused_heist": kept, "floor": floor, "round_completed": False}
    finally:
        if not getattr(game.ctx, "heist_diagnostic_pause", None):
            from cloud_nte.game.heist import retreat_if_inside
            from cloud_nte.game.party import finish_restore

            await retreat_if_inside(game)
            await finish_restore(game)


async def probe_office_desk_loop(adapter, frame):
    import cv2

    template = cv2.imread(str(Path(__file__).parent / "assets/heist_office_wait_cabinet.png"),
                          cv2.IMREAD_GRAYSCALE)

    def cabinet(pixels):
        gray = cv2.resize(cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY), (640, 360))
        scores = cv2.matchTemplate(gray[128:270, 106:278], template, cv2.TM_CCOEFF_NORMED)
        _, score, _, point = cv2.minMaxLoc(scores)
        return point if score >= .83 else None

    start = cabinet(frame.pixels)
    if start is None:
        adapter.game.ctx.log("粉爪绕桌试验：未确认办公区蓝柜起点，继续原等待流程")
        return
    picking = adapter.pick
    if picking:
        await adapter.send_key_up("f")
    began = time.monotonic()
    adapter.game.ctx.log("粉爪绕桌试验：从已确认的蓝柜旁出发")
    for key, seconds in (("s", .9), ("d", 1.2), ("w", .9), ("a", 1.2)):
        await adapter.send_key(key, down_time=seconds)
    await adapter.sleep(.2)
    endpoint = await adapter.game.frame(fresh=True)
    end = cabinet(endpoint.pixels)
    await adapter.game.capture_evidence("heist_office_desk_loop_end")
    if end is None or max(abs(x-y) for x,y in zip(start, end, strict=True)) > 7:
        raise TaskError("heist_office_loop_unconfirmed", "绕桌后未回到原过门起点，停止试验",
                        details={"start": start, "end": end})
    adapter.game.ctx.log(f"粉爪绕桌试验：已回到原起点，用时 {time.monotonic()-began:.1f} 秒")
    if picking:
        await adapter.send_key_down("f")


async def drive_scene(game, roles, floor, *, on_checkpoint=None, on_scene=None):
    """Actively supervised commands in one round; this does not pause the game.

    Code changes require retreat first. Every command releases all inputs at its
    endpoint; original held directions/pickup can resume with the next route part.
    """
    from cloud_nte.game.heist import extract, record_failure
    from cloud_nte.game.heist_adapter import BrowserRoute
    from cloud_nte.game.heist_routes.HeistPathB import HeistPathB
    from cloud_nte.game.heist_stages import run_staged_route

    if roles["route"] != "B":
        raise ValueError("Live scene diagnostics currently cover route B")
    commands = game.ctx.artifact_dir / "heist-live-commands.jsonl"
    status_file = game.ctx.artifact_dir / "heist-live-status.json"
    commands.write_text("", encoding="utf-8")
    consumed, held, picking = 0, set(), False
    exit_state = dict.fromkeys(range(1, 5), False)
    idle_deadline, deadline = time.monotonic()+90, time.monotonic()+10*60
    allowed = {name for name in dir(HeistPathB) if name.startswith(("lg1_wp", "lg2_wp"))}

    async def status(state, **details):
        value = {"state": state, "floor": floor, "completed_commands": consumed,
                 "round_completed": False, **details}
        status_file.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        await game.capture_evidence(f"heist_live_{consumed:03}_{state}")
        game.ctx.log(f"粉爪连续诊断：{state}，LG{floor}，已完成 {consumed} 条命令")

    await status("ready")
    while time.monotonic() < deadline:
        lines = commands.read_text(encoding="utf-8-sig").splitlines()
        if consumed >= len(lines):
            if time.monotonic() >= idle_deadline:
                game.ctx.log("粉爪连续诊断：90 秒没有后续命令，退出本轮")
                break
            await asyncio.sleep(.2)
            continue
        command = json.loads(lines[consumed])
        consumed += 1
        step = command["step"]
        if step == "retreat":
            break
        status_file.write_text(json.dumps({"state": "running", "step": step, "floor": floor,
                                          "completed_commands": consumed-1}), encoding="utf-8")
        try:
            if step == "extract":
                rewards = await extract(game)
                await status("extracted", round_completed=True, rewards=rewards)
                return {"round_completed": True, "rewards": rewards}
            async with BrowserRoute(game, roles, on_checkpoint=on_checkpoint, on_scene=on_scene) as adapter:
                adapter.floor = floor
                route = HeistPathB(adapter)
                route.exit_state = exit_state
                if step in allowed:
                    for key in held:
                        await adapter.send_key_down(key)
                    if picking:
                        await adapter.send_key_down("f")
                    await getattr(route, step)()
                    if step.startswith("lg1_wp5"):
                        await adapter.wait_team_ui_settle()
                elif step == "motion":
                    motions = command.get("motions", [])
                    if len(motions) > 8:
                        raise ValueError("At most eight motions")
                    for motion in motions:
                        keys, seconds = motion.get("keys", []), motion.get("seconds", .1)
                        if any(key not in {"w", "a", "s", "d", "Shift", "space", "f"} for key in keys) or not 0 <= seconds <= 3:
                            raise ValueError("Invalid bounded motion")
                        for key in keys:
                            await adapter.send_key_down(key)
                        await adapter.sleep(seconds)
                        for key in keys:
                            await adapter.send_key_up(key)
                elif step == "runner":
                    await adapter.switch_to_runner(check_switched=True)
                elif step == "camera":
                    if "delta" in command:
                        dx, dy = command["delta"]
                        if abs(dx) > 900 or abs(dy) > 900:
                            raise ValueError("Camera delta too large")
                        await game.browser.input.move_relative(dx, dy)
                        await adapter.sleep(.5)
                    else:
                        await adapter.reset_camera()
                elif step == "confirm_floor":
                    await adapter.wait_team_ui_settle()
                elif step == "run_lg2" and floor == 2:
                    result = await run_staged_route(adapter, roles, start_floor=2)
                    exit_state = result["exit_state"]
                else:
                    raise ValueError(f"Unsupported live step: {step}")
                held, picking, floor = set(adapter.held), adapter.pick, adapter.floor
                exit_state = route.exit_state if step in allowed else exit_state
            await status("ready", step=step)
        except (TaskError, ValueError) as error:
            held, picking = set(), False
            await game.browser.input.release()
            await record_failure(game, error, label="heist_live_step_failed", phase=step)
            await status("step_failed", step=step, code=getattr(error, "code", "invalid_live_step"))
        idle_deadline = time.monotonic()+90
    return {"round_completed": False, "diagnostic_commands": consumed, "floor": floor}
