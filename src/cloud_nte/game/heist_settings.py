"""Check camera prerequisites once, then reuse the account's durable confirmation."""

import time

from cloud_nte.browser import TaskError
from cloud_nte.game.visual import normalized_text

HEADER = (0, 0, .2, .12)
CAMERA = {"移动镜头修正": "禁用", "按下锁定镜头回正": "启用"}
CACHE_VERSION = 1


def camera_values(hits):
    values = {}
    for label in CAMERA:
        rows = [hit for hit in hits if hit.score >= .9 and hit.x < .6
                and normalized_text(hit.text) == label]
        if len(rows) != 1:
            continue
        choices = [normalized_text(hit.text) for hit in hits
                   if hit.score >= .9 and hit.x > .65 and abs(hit.y-rows[0].y) < .025
                   and normalized_text(hit.text) in {"启用", "禁用"}]
        if len(choices) == 1:
            values[label] = choices[0]
    return values


async def save_camera(game, record):
    persist = getattr(game.ctx, "persist_state", None)
    if persist is None:
        raise TaskError("heist_camera_state_unavailable", "无法保存镜头检查结果，已停止粉爪准备")
    await persist("heist_camera", "camera", record)
    if game.ctx.account_state is None:
        game.ctx.account_state = {}
    game.ctx.account_state["heist_camera"] = record


async def verify_camera(game, *, phase="before", require=True, force=False, enabled=True):
    """A successful check survives task/process restarts; force explicitly rechecks."""
    if not enabled and not force:
        game.ctx.log("粉爪：已关闭镜头设置检查，使用云端已有设置直接准备入场")
        return {}
    cached = (getattr(game.ctx, "account_state", None) or {}).get("heist_camera", {})
    identity = getattr(game.ctx, "expected_uid", None)
    if (not force and identity and cached.get("version") == CACHE_VERSION
            and cached.get("uid") == identity and cached.get("observed") == CAMERA):
        game.ctx.log("粉爪：复用已保存的镜头检查，直接准备入场")
        return dict(cached["observed"])
    # An explicit recheck must not leave an older success usable if it fails.
    if cached:
        await save_camera(game, {})
    values = await read_camera(game, phase=phase, require=require)
    if values == CAMERA:
        await save_camera(game, {"version": CACHE_VERSION, "uid": identity,
                                "observed": values, "checked_at": time.time()})
        game.ctx.log("粉爪：镜头检查已持久保存，后续任务跳过设置检查")
    return values


async def read_camera(game, *, phase, require):
    await game.browser.input.release()
    await game.phone()
    # The settings cog and Control tab were observed in the official cloud UI.
    await game.tap(.809, .875)
    await game.wait_text(["声音", "控制", "按键", "其他"], HEADER, timeout=5)
    await game.tap(.422, .06)
    try:
        await game.wait_text("控制", HEADER, timeout=5)
        for page in range(12):
            await game.wait_text("控制", HEADER, timeout=3)
            values = camera_values(await game.texts((.065, .17, .86, .67)))
            if len(values) == len(CAMERA):
                await game.capture_evidence("heist_camera_settings")
                game.ctx.emit({"type": "settings_check", "message": "已读取云端游戏镜头设置",
                               "details": {"phase": phase, "observed": values,
                                           "required": CAMERA, "verified": values == CAMERA}})
                if require and values != CAMERA:
                    raise TaskError("heist_camera_mismatch",
                        "粉爪需要在设置→控制→摄像机设置中禁用移动镜头修正、启用按下锁定镜头回正",
                        details={"observed": values, "required": CAMERA})
                game.ctx.log(f"镜头设置复核（{phase}）："+
                             "，".join(label+value for label, value in values.items()))
                return values
            if page < 11:
                await game.scroll(1440, x=.55, y=.7, hover_settle=.15)
        raise TaskError("heist_camera_unreadable", "未读清粉爪所需镜头设置，未切队或进入副本")
    finally:
        # Close only a verified settings page, then the verified phone menu.
        if await game.find("控制", HEADER, fresh=True):
            await game.press("Escape")
            game.current = None
            # Settings may return directly to the world, rather than the phone.
            # Never wait for or reopen the phone after the world is confirmed.
            if not await game.map_ready():
                await game.wait_text("环期赏令", (.7, .2, .28, .5), timeout=5)
                await game.press("Escape")
            await game.wait_map(timeout=8)
