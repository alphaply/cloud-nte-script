"""Road and map checkpoints for the northern training-ground route."""

import asyncio
import time
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from cloud_nte.game.common.map_icons import (
    cancel_pin_editor,
    landmark_icon,
    selected_camp_icon,
    tap_landmark,
)
from cloud_nte.game.common.minimap import minimap_patch
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.runtime.browser import TaskError

PANEL = (.722, .04, .27, .16)
BUTTON = (.725, .835, .26, .105)
MAP_LABEL = (.03, .84, .18, .15)
INTERACT = (.57, .47, .27, .17)
DRIVE_HELP = (.85, .49, .147, .405)


def reference(frame):
    pixels = frame.pixels
    if pixels.shape[:2] != (1080, 1920):
        pixels = cv2.resize(pixels, (1920, 1080))
    return pixels


@lru_cache(maxsize=12)
def template(name):
    path = Path(__file__).resolve().parents[2] / "assets" / f"overworld_{name}.png"
    result = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if result is None:
        raise TaskError("resource_missing", f"锄地识别素材缺失：{name}")
    return result


def locate(pixels, name, bounds, *, minimum=.85):
    x1, y1, x2, y2 = bounds
    target = template(name)
    area = cv2.cvtColor(pixels[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
    if name in {"low_roads", "mid_terrain", "south_gate_road", "center", "southwest", "southeast", "northwest"}:
        # The map draws custom pins much brighter than the terrain. Cap their
        # contrast at the brightest road tone before correlating road shapes.
        ceiling = int(np.percentile(target, 99))
        area = np.minimum(area, ceiling)
        target = np.minimum(target, ceiling)
    scores = cv2.matchTemplate(area, target, cv2.TM_CCOEFF_NORMED)
    _, score, _, (x, y) = cv2.minMaxLoc(scores)
    if score < minimum:
        return None
    return (x1 + x + target.shape[1] / 2, y1 + y + target.shape[0] / 2)


def route_color(pixels):
    hsv = cv2.cvtColor(pixels, cv2.COLOR_BGR2HSV)
    return cv2.inRange(hsv, (84, 145, 135), (102, 255, 255))


def north_booth(pixels):
    road = locate(pixels, "low_roads", (0, 65, 1880, 1030), minimum=.79)
    if road is None:
        return None
    return road[0] - 85, road[1] + 118


def road_arrival(pixels):
    # At the verified parking spot the solid guide line gives way to the dashed
    # northbound footpath. The race flag lies west of the rider on the same road.
    strip = route_color(minimap_patch(pixels, 143, 63, 177, 126))
    rows = np.any(strip > 0, axis=1)
    runs = np.count_nonzero(rows[1:] & ~rows[:-1])
    west = cv2.cvtColor(minimap_patch(pixels, 56, 97, 137, 167), cv2.COLOR_BGR2HSV)
    flag = cv2.inRange(west, (145, 145, 140), (174, 255, 255))
    return runs >= 1 and rows.sum() > 9 and cv2.countNonZero(flag) > 22


def quick_slots(pixels):
    gray = cv2.cvtColor(pixels[882:950, 675:1620], cv2.COLOR_BGR2GRAY)
    rings = cv2.HoughCircles(gray, cv2.HOUGH_GRADIENT, 1, 54, param1=95, param2=30,
                             minRadius=24, maxRadius=34)
    if rings is None:
        return []
    centers = sorted((round(x + 675), round(y + 882)) for x, y, _ in rings[0] if 27 <= y <= 41)
    if not centers or any(not 65 <= b[0] - a[0] <= 86 for a, b in zip(centers, centers[1:])):
        return []
    return centers


async def alt_click(game, x, y):
    await game.browser.input.key_down("Alt")
    try:
        await game.tap(x, y)
    finally:
        await game.browser.input.key_up("Alt")


def map_zoom_controls(pixels):
    # The map has a dark plus and minus on two white circles on its left edge.
    gray = cv2.cvtColor(pixels[345:790, 76:116], cv2.COLOR_BGR2GRAY)
    for cy, plus in ((364, True), (772, False)):
        y, x = cy - 345, 20
        corners = [int(gray[y+dy, x+dx]) for dy in (-6, 6) for dx in (-6, 6)]
        background = min(corners)
        if background < 140 or background - int(gray[y-1:y+2, x-6:x+7].mean()) < 55:
            return False
        if plus != (background - int(gray[y-6:y-3, x-1:x+2].mean()) > 55):
            return False
    return True


async def open_map(game):
    await game.ensure_map()
    await game.press("m", settle=.65)
    for _ in range(3):
        if map_zoom_controls(reference(await game.frame(fresh=True))):
            return
        await asyncio.sleep(.2)
    if await game.find("都市闲趣", MAP_LABEL, contains=True, fresh=True):
        return
    if await game.map_ready():
        await game.press("m", settle=.65)
        if map_zoom_controls(reference(await game.frame(fresh=True))):
            return
    await game.wait_text("都市闲趣", MAP_LABEL, contains=True, timeout=7)


def camp_map_marker(pixels):
    marker = locate(pixels, "mid_gate_mark", (85, 72, 1860, 1005), minimum=.80)
    if marker is not None:
        return marker
    selected = selected_camp_icon(pixels[72:1005, 85:1860])
    if selected is not None:
        return selected[0] + 85, selected[1] + 72


async def find_north(game, *, booth):
    await game.tap(.05, .670 if booth else .526)
    for attempt in range(6):
        pixels = reference(await game.frame(fresh=True))
        hit = north_booth(pixels) if booth else camp_map_marker(pixels)
        if not booth and hit is None:
            terrain = locate(pixels, "mid_terrain", (65, 52, 1860, 1012), minimum=.87)
            if terrain:
                hit = terrain[0] + 55, terrain[1] + 109
        if hit and 103 < hit[0] < 1820 and 75 < hit[1] < 985:
            kind = "phone" if booth else "camp"
            icon = landmark_icon(pixels, hit, kind)
            if icon:
                await asyncio.sleep(.15)
                fresh = reference(await game.frame(fresh=True))
                confirmed = landmark_icon(fresh, hit, kind)
                if confirmed and np.linalg.norm(np.subtract(icon, confirmed)) <= 2:
                    return confirmed
        if attempt < 5:
            await game.drag((.18, .18), (.80, .84), settle=.55)
    raise TaskError("overworld_map_location", "未在北部路网中定位到指定地点")


def phone_state(words, can_teleport):
    words = [normalized_text(word) for word in words]
    if any(any(lock in text for lock in ("未激活", "尚未激活", "未解锁", "尚未解锁"))
           for text in words):
        return "locked"
    if can_teleport:
        return "active"
    return "unknown"


async def phone_teleport_button(game):
    frame = await game.frame(fresh=True)
    button = await game.find("传送", BUTTON, score=.85)
    if button:
        # The enabled control has a light fill and dark text.
        px, py = int(button.x * frame.width), int(button.y * frame.height)
        patch = frame.pixels[py-3:py+4, px+int(.035*frame.width):px+int(.055*frame.width)]
        if patch.size and np.mean(patch) > 145:
            return button
    return None


async def tap_phone_teleport(game, button):
    for attempt in range(3):
        await game.tap(button.x, button.y)
        # tap already waits .8 s. Only a fresh, still-enabled phone panel
        # warrants another click. Loading and confirmation dialogs end retries.
        await asyncio.sleep(.6)
        button = await phone_teleport_button(game)
        if not button or not await game.find("电话亭", PANEL, contains=True):
            return
        if attempt < 2:
            game.ctx.log(f"电话亭传送按钮仍可用，重新点击 {attempt + 2}/3")
    await game.capture_evidence("overworld_phone_teleport_stalled", fresh=False, required=True)
    raise TaskError("overworld_phone_teleport_stalled", "三次点击后仍停留在电话亭传送页")


async def select_map_point(game, x, y, title, *, allow_map_label=True):
    if not await tap_landmark(game, (x, y), "phone" if title == "电话亭" else "camp"):
        raise TaskError("overworld_map_location", f"请重新定位{title}图标")
    if not await game.find(title, PANEL, contains=True, fresh=True):
        if await cancel_pin_editor(game):
            raise TaskError("overworld_map_location", f"未确认{title}图标")
        # Stacked points (including a user pin) can open a list at the click.
        choice = await game.find(title, (.09, .10, .62, .76)) if allow_map_label else None
        if choice:
            await game.tap(choice.x, choice.y)
    await game.wait_text(title, PANEL, contains=True, timeout=6)


async def phone_gate(game, *, teleport=True, depart_if_here=False, map_open=False, after_teleport=None):
    from cloud_nte.game.modules.overworld.overworld_patrol import arrow

    game.overworld_phone_spawn = False
    if map_open:
        await game.wait_text("都市闲趣", MAP_LABEL, contains=True, timeout=6)
    else:
        await open_map(game)
    try:
        x, y = await find_north(game, booth=True)
        here = depart_if_here and arrow(reference(await game.frame(fresh=True)), (round(x), round(y))) is not None
        await select_map_point(game, x, y, "电话亭")
    except TaskError as error:
        if error.code not in {"overworld_map_location", "game_page_not_recognized"}:
            raise
        await game.capture_evidence("overworld_phone_unknown", required=True)
        raise TaskError("overworld_phone_unknown", "电话亭状态未确认", details=error.details) from error
    button = await phone_teleport_button(game)
    labels = await game.texts((.715, .16, .277, .77))
    state = phone_state([h.text for h in labels if h.score >= .78], button is not None)
    if state == "unknown":
        await game.capture_evidence("overworld_phone_unknown", required=True)
        raise TaskError("overworld_phone_unknown", "电话亭状态未确认")
    if state == "active" and (teleport or here):
        await tap_phone_teleport(game, button)
        if after_teleport is not None:
            await after_teleport()
        await game.wait_map()
        game.overworld_phone_spawn = True
    else:
        await game.tap(.971, .052)
        await game.tap(.955, .056)
        await game.wait_map()
    return state


def tracked_quest_row(strip):
    orange = cv2.inRange(cv2.cvtColor(strip, cv2.COLOR_BGR2HSV), (6, 200, 210), (23, 255, 255))
    markers = []
    for c in cv2.findContours(orange, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, w, h = cv2.boundingRect(c)
        if 35 <= w <= 50 and 35 <= h <= 50 and cv2.contourArea(c) > w*h*.62:
            markers.append((x + w/2, y + h/2))
    return markers[0] if len(markers) == 1 else None


async def clear_quest(game):
    await game.ensure_map()
    title = (.035, .012, .12, .10)
    await game.press("j", settle=1.2)
    if not await game.find("全部", title, fresh=True):
        if await game.map_ready():
            await alt_click(game, .022, .184)
        await game.wait_text("全部", title, timeout=7)
    region = (.75, .86, .205, .12)
    pixels = reference(await game.frame(fresh=True))
    marker = tracked_quest_row(pixels[180:930, 734:819])
    if marker and not await game.find("取消追踪", region):
        await game.tap(.28, (180 + marker[1])/1080)
        try:
            await game.wait_text("取消追踪", region, timeout=5)
        except TaskError as error:
            if error.code != "game_page_not_recognized":
                raise
    if await game.find("取消追踪", region, fresh=True):
        await game.click_text("取消追踪", region)
        try:
            await game.wait_text(["任务追踪", "追踪"], region, timeout=6)
        except TaskError as error:
            if error.code != "game_page_not_recognized":
                raise
            # A loaded quest page can keep the old button after a dropped click.
            # Only close and reopen it when both page markers are freshly visible.
            menu = await game.find("全部", title, fresh=True)
            active = await game.find("取消追踪", region, fresh=True)
            if not (menu and active):
                raise
            await game.press("Escape")
            await game.wait_map()
            await game.press("j", settle=1.2)
            await game.wait_text("全部", title, timeout=7)
            await game.click_text("取消追踪", region)
            await game.wait_text(["任务追踪", "追踪"], region, timeout=6)
    await game.press("Escape")
    await game.wait_map()


def camp_guidance_visible(pixels):
    center = camp_map_marker(pixels)
    if center is None:
        return False
    x, y = map(round, center)
    path = route_color(pixels[y+20:y+126, x-10:x+11])
    rows = np.count_nonzero(path, axis=1) >= 3
    edges = np.diff(np.r_[False, rows, False].astype(int))
    runs = np.flatnonzero(edges == -1) - np.flatnonzero(edges == 1)
    return sum(7 <= length <= 38 for length in runs) >= 2


async def close_guidance_map(game):
    # The first Escape can dismiss only the destination panel. Do not send
    # another once the zoom controls disappear, or it can open the phone.
    await game.press("Escape", settle=.8)
    for _ in range(2):
        if not map_zoom_controls(reference(await game.frame(fresh=True))):
            break
        await game.press("Escape", settle=.8)
    await game.wait_map(timeout=10)


async def track_ground(game, *, reuse_guidance=False):
    await open_map(game)
    try:
        async def resume_guidance():
            if reuse_guidance:
                for _ in range(2):
                    if camp_guidance_visible(reference(await game.frame(fresh=True))):
                        await close_guidance_map(game)
                        return True
                    await asyncio.sleep(.18)
            return False

        if reuse_guidance:
            for attempt in range(2):
                if await resume_guidance():
                    return
                x, y = await find_north(game, booth=False)
                if await resume_guidance():
                    return
                try:
                    await select_map_point(game, x, y, "废弃演训场", allow_map_label=False)
                    break
                except TaskError as error:
                    if error.code not in {"overworld_map_location", "game_page_not_recognized"}:
                        raise
                    # The pin editor can animate in after the first title read.
                    # Cancel it and drop the old map coordinates before looking again.
                    for _ in range(2):
                        if await cancel_pin_editor(game):
                            break
                        await asyncio.sleep(.18)
                    if await resume_guidance():
                        return
                    if attempt == 1:
                        raise
        else:
            x, y = await find_north(game, booth=False)
            await select_map_point(game, x, y, "废弃演训场")
        if not await game.find("取消追踪", BUTTON, fresh=True):
            await game.click_text("追踪", BUTTON)
        await game.wait_text("取消追踪", BUTTON)
        await close_guidance_map(game)
    except TaskError:
        await game.capture_evidence("overworld_track_failed", required=True)
        raise


async def untrack_ground(game):
    title = "废弃演训场"

    async def wait_camp_panel():
        try:
            await game.wait_text(title, PANEL, contains=True, timeout=3)
        except TaskError as error:
            if error.code != "game_page_not_recognized":
                raise
            return False
        return True

    async def select_visible_camp(point):
        if not await tap_landmark(game, point, "camp"):
            return False
        if await wait_camp_panel():
            return True
        if await cancel_pin_editor(game):
            return False
        # A stacked icon can bring up a list before the location panel.
        choice = await game.find(title, (.09, .10, .62, .76), fresh=True)
        if choice is None:
            return False
        await game.tap(choice.x, choice.y, settle=.65)
        if await wait_camp_panel():
            return True
        await cancel_pin_editor(game)
        return False

    async def select_camp(*, reopened=False):
        if await game.find(title, PANEL, contains=True, fresh=True):
            return
        # The tracking ring pulses over the symbol. Sample a different phase
        # before changing zoom or panning away from the parking position.
        for attempt in range(3):
            pixels = reference(await game.frame(fresh=True))
            projected = camp_map_marker(pixels)
            visible = landmark_icon(pixels, projected, "camp") if projected is not None else None
            if visible is not None:
                if await select_visible_camp(visible):
                    return
                break
            if not map_zoom_controls(pixels) or attempt == 2:
                break
            await asyncio.sleep(.24)
        for attempt in range(1 if reopened else 2):
            if await game.find(title, PANEL, contains=True, fresh=True):
                return
            try:
                point = await find_north(game, booth=False)
            except TaskError as error:
                if error.code != "overworld_map_location":
                    raise
            else:
                if await select_visible_camp(point):
                    return
            if attempt == 0 and not reopened:
                game.ctx.log("演训场面板尚未打开，按新画面重新查找营地图标")
        raise TaskError("overworld_map_location", "重新选择演训场后仍未打开地点面板")

    reopened = False

    async def confirm_panel():
        nonlocal reopened
        try:
            await select_camp(reopened=reopened)
        except TaskError as error:
            if reopened or error.code != "overworld_map_location":
                raise
            await cancel_pin_editor(game)
            if await game.find(title, PANEL, contains=True, fresh=True):
                return
            # Never send Escape into the field or another unrecognized page.
            if map_zoom_controls(reference(await game.frame(fresh=True))):
                await close_guidance_map(game)
            elif not await game.map_ready():
                raise
            reopened = True
            game.ctx.log("重新打开地图，按新图标核对演训场追踪状态")
            await open_map(game)
            await select_camp(reopened=True)

    await open_map(game)
    try:
        await confirm_panel()
        button = await game.wait_text(["取消追踪", "追踪"], BUTTON)
        if normalized_text(button.text) == "取消追踪":
            await game.tap(button.x, button.y, settle=.65)
            try:
                await game.wait_text("追踪", BUTTON, timeout=3)
            except TaskError as error:
                if error.code != "game_page_not_recognized":
                    raise
                # The title can stay visible while the button is still changing.
                # Reuse the panel when present and only reread the result.
                await confirm_panel()
                await game.wait_text("追踪", BUTTON)
    except TaskError as error:
        if error.code in {"overworld_map_location", "game_page_not_recognized"}:
            evidence = await game.capture_evidence("overworld_untrack_failed", fresh=False, required=True)
            if evidence:
                error.details.setdefault("untrack_evidence", evidence)
        raise
    # Closing the verified destination panel only needs the same two-stage
    # Escape as tracking. Keep generic recovery for an unrecognized screen.
    frame = getattr(game, "current", None)
    if frame is not None and not frame.stale and map_zoom_controls(reference(frame)):
        await close_guidance_map(game)
    else:
        await game.ensure_map()


async def select_first(game):
    # The wheel remains open after releasing T. Detect slot geometry, independent
    # of the bike artwork and the previously selected item.
    await game.browser.input.hold("t", 1.2)
    for _ in range(5):
        slots = quick_slots(reference(await game.frame(fresh=True)))
        if slots:
            x, y = slots[0]
            await alt_click(game, x / 1920, y / 1080)
            if not quick_slots(reference(await game.frame(fresh=True))):
                return
            break
        await asyncio.sleep(.3)
    raise TaskError("overworld_quick_slot_unknown", "请确认快捷栏第一格已装备支持智能驾驶的摩托车")


async def first_vehicle(game):
    """Check the slot number and the inventory category across vehicle skins."""
    await game.ensure_map()
    await game.press("b")
    await game.wait_text("背包", (.025, .008, .14, .11), timeout=6)
    try:
        await game.tap(.47, .059)
        await game.wait_text("重要物品", (.04, .10, .15, .06), contains=True, timeout=6)
        # Fresh inventory pages hide the shortcut numbers until the editor opens.
        # Read the badge there, then leave the editor before selecting the item;
        # clicking a card inside the editor would change the user's shortcuts.
        await game.tap(.578, .932)
        confirm = (.8, .86, .18, .12)
        await game.wait_text("确认", confirm, timeout=5)
        digit = None
        for page in range(7):
            pixels = reference(await game.frame(fresh=True))
            digit = locate(pixels, "slot_one", (85, 151, 1270, 931), minimum=.90)
            if digit:
                break
            await game.scroll(1150, x=.56, y=.73, settle=.35)
        await game.click_text("确认", confirm)
        if not digit:
            return False
        # Match the actual icon from this frame so scrolling after confirmation
        # cannot silently change the inspected item. The icon is account-specific.
        px, py = int(digit[0] + 46), int(digit[1] + 45)
        icon = pixels[py-22:py+22, px-22:px+22]
        normal = reference(await game.frame(fresh=True))
        area = normal[151:931, 85:1270]
        _, score, _, (ix, iy) = cv2.minMaxLoc(cv2.matchTemplate(area, icon, cv2.TM_CCOEFF_NORMED))
        if score < .82:
            raise TaskError("overworld_vehicle_unknown", "快捷栏第一格的物品未能在背包中核对")
        await game.tap((85 + ix + 22)/1920, (151 + iy + 22)/1080)
        await game.capture_evidence("overworld_first_vehicle")
        if not await game.find("车钥匙", (.68, .41, .28, .08), contains=True):
            return False
        return True
    finally:
        await game.press("Escape")
        await game.wait_map()


async def mount(game, *, recover_spawn=False, booth_strafe_seconds=1.30):
    await game.tap(.5, .5, button="middle")
    control = game.browser.input
    from_booth = recover_spawn and getattr(game, "overworld_phone_spawn", False)
    # From the south booth, A crosses the red shoulder and W faces uphill.
    # Bikes summoned too close to the curb can be boarded but cannot start auto-drive.
    await control.hold("a", booth_strafe_seconds if from_booth else .9)
    await control.hold("w", .85)
    for attempt in range(2):
        await game.press("t")
        try:
            await game.wait_text("驾驶", INTERACT, timeout=7)
            break
        except TaskError as error:
            if error.code != "game_page_not_recognized":
                raise
            if attempt == 0 and from_booth:
                from .overworld_field import field_hud

                if field_hud(reference(await game.frame(fresh=True))):
                    game.ctx.log("电话亭旁未出现驾驶提示，后退离开建筑后重新召唤一次")
                    await control.hold("s", .85)
                    continue
            await game.capture_evidence("overworld_mount_missing", required=True)
            trigger_state = {
                "map_ready": await game.map_ready(),
                "interact_texts": [h.text for h in await game.texts(INTERACT, fresh=False)],
                "drive_help_texts": [h.text for h in await game.texts(DRIVE_HELP, fresh=False)],
            }
            raise TaskError(
                "overworld_bike_missing",
                "未看到驾驶提示，请确认已配置支持智能驾驶的当前载具",
                details={"trigger_state": trigger_state},
            ) from error
    await game.press("f", settle=1.5)
    await game.wait_text("下车", DRIVE_HELP, contains=True, timeout=10)


async def restart_ride(game, on_arrival=None):
    # Only dismount after confirming the vehicle is parked with auto-drive off.
    if not await game.find("开启智能驾驶", DRIVE_HELP, contains=True, fresh=True):
        raise TaskError("overworld_drive_unconfirmed", "校正方向前未确认智能驾驶已关闭")
    game.ctx.log("智能驾驶已关闭，回电话亭向车道内多走一步再出发")
    await game.press("f")
    await game.wait_map()
    if await phone_gate(game) != "active":
        raise TaskError("overworld_drive_unconfirmed", "校正朝向时未确认原电话亭")
    await track_ground(game, reuse_guidance=True)
    await mount(game, recover_spawn=True, booth_strafe_seconds=1.55)
    await autodrive(game, retry=False, on_arrival=on_arrival)


async def wait_smart_drive_off(game, timeout):
    try:
        await game.wait_text("开启智能驾驶", DRIVE_HELP, contains=True, timeout=timeout)
    except TaskError as error:
        if error.code != "game_page_not_recognized" or not await game.dismiss_reward():
            raise
        await game.wait_text("开启智能驾驶", DRIVE_HELP, contains=True, timeout=timeout)


async def autodrive(game, *, retry=True, on_arrival=None):
    await wait_smart_drive_off(game, 8)
    await game.press("t", settle=1.3)
    try:
        await game.wait_text("退出智能驾驶", DRIVE_HELP, contains=True, timeout=9)
    except TaskError as error:
        if (error.code != "game_page_not_recognized" or
                not await game.find("开启智能驾驶", DRIVE_HELP, contains=True, fresh=True)):
            raise
        if not retry:
            await game.capture_evidence("overworld_bike_smart_drive_off", required=True)
            raise TaskError("overworld_drive_unconfirmed", "重新召唤摩托后智能驾驶仍未开启",
                            details=error.details) from error
        # Still parked with smart driving OFF. Reset via the same verified spawn
        # rather than toggling T while a driving request may already be active.
        return await restart_ride(game, on_arrival)
    until = time.monotonic() + 135
    previous, still, off_route, travelled = None, 0, 0, False
    for _ in range(70):
        frame = reference(await game.frame(fresh=True))
        mini = cv2.cvtColor(minimap_patch(frame, 58, 46, 234, 212), cv2.COLOR_BGR2GRAY)
        if previous is not None:
            delta = cv2.absdiff(mini, previous)
            changed = np.mean(delta > 22) > .045
            travelled |= changed
            still = 0 if changed else still + 1
        previous = mini
        guidance = route_color(minimap_patch(frame, 60, 43, 244, 221))
        off_route = 0 if cv2.countNonZero(guidance) >= 24 else off_route + 1
        if travelled and road_arrival(frame) and await game.find("开启智能驾驶", DRIVE_HELP, contains=True):
            if on_arrival:
                await on_arrival()
            await leave_parked_bike(game)
            return
        if still >= 7 or off_route >= 6 or time.monotonic() >= until:
            break
        await asyncio.sleep(1.8)
    if retry:
        if await game.dismiss_reward() and await resume_parking(game):
            if on_arrival:
                await on_arrival()
            return
        if await game.find("退出智能驾驶", DRIVE_HELP, contains=True, fresh=True):
            await game.press("t")
        await wait_smart_drive_off(game, 6)
        await game.browser.input.hold("Space", 1.8)
        return await restart_ride(game, on_arrival)
    raise TaskError("overworld_drive_unconfirmed", "重新对正后仍未确认公路停车点")


def stopped_meter(crop):
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    return cv2.matchTemplate(gray, template("zero_speed"), cv2.TM_CCOEFF_NORMED).max() >= .93


async def resume_parking(game):
    from cloud_nte.game.modules.overworld.overworld_field import field_hud

    pixels = reference(await game.frame(fresh=True))
    if not road_arrival(pixels):
        return False
    if field_hud(pixels):
        return True
    if stopped_meter(pixels[935:1007,890:1010]):
        await leave_parked_bike(game)
        return True
    return False


async def leave_parked_bike(game):
    from cloud_nte.game.modules.overworld.overworld_field import field_hud

    # The completion prompt appears while the speedometer can still read 007.
    # A parked frame can also have unreadable white driving hints in sunlight.
    deadline = time.monotonic() + 18
    stable = attempts = 0
    previous = None
    while time.monotonic() < deadline:
        pixels = reference(await game.frame(fresh=True))
        if field_hud(pixels):
            return
        if not road_arrival(pixels):
            await asyncio.sleep(.4)
            continue
        at_zero = stopped_meter(pixels[935:1007,890:1010])
        road = cv2.resize(pixels[432:730,320:790], (70,45))
        static = previous is not None and np.mean(cv2.absdiff(road, previous)) < 2.4
        previous = road
        stable = stable + 1 if static else 0
        # Alternate dashboards can use the stable road and native dismount hint.
        parked = at_zero or (stable >= 4 and await game.find("下车", DRIVE_HELP, contains=True))
        if parked and attempts < 3:
            attempts += 1
            game.ctx.log(f"停车点已确认停稳，第 {attempts} 次下车")
            await game.browser.input.hold("f", .23)
            await asyncio.sleep(1.2)
        else:
            await asyncio.sleep(.45)
    await game.capture_evidence("overworld_dismount_unconfirmed")
    raise TaskError("overworld_dismount_unconfirmed", "到达停车点后未确认下车")


async def walk_to_gate(game):
    control = game.browser.input
    await control.hold("d", 1.5)
    await game.tap(.5, .5, button="middle")
    await control.hold("d", .85)
    # From the stopped bike the verified route crosses the field north, then
    # shifts left into the gap between the two south-gate towers.
    await control.hold("w", 36.5)
    await control.hold("a", 1.3)
    await control.hold("w", 6.2)


async def scout(game, command):
    stage = command.get("stage")
    if stage == "phone":
        return {"phone": await phone_gate(game, teleport=command.get("teleport") is True)}
    if stage == "inventory":
        return {"first_vehicle": await first_vehicle(game)}
    if stage == "position":
        from importlib import import_module, reload
        patrol = reload(import_module("cloud_nte.game.modules.overworld.overworld_patrol"))
        return {"camp_position": await patrol.position(game)}
    if stage == "road_to_gate":
        from importlib import import_module, reload
        await game.ensure_map()
        await game.wait_text("驾驶", INTERACT, timeout=5)
        pixels = reference(await game.frame(fresh=True))
        rows = np.any(route_color(minimap_patch(pixels, 142, 56, 174, 127)), axis=1)
        if rows.sum() < 9 or np.count_nonzero(rows[1:] & ~rows[:-1]) < 1:
            raise TaskError("overworld_parking_unknown", "尚未在摩托车旁确认北向虚线")
        await walk_to_gate(game)
        patrol = reload(import_module("cloud_nte.game.modules.overworld.overworld_patrol"))
        return {"camp_position": await patrol.approach_gate(game, await patrol.position(game))}
    if stage == "track":
        await clear_quest(game)
        await track_ground(game)
    elif stage == "bike":
        await mount(game)
        await autodrive(game)
    else:
        raise ValueError("未知的演训场路线检查点")
    return {"completed": stage}
