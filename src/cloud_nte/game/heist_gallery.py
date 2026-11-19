"""Follow the moving patrol disk in the gallery without stopping recorded movement."""

import time

import cv2
import numpy as np

from cloud_nte.browser import TaskError
from cloud_nte.game.combat_capture import VideoTileSource
from cloud_nte.game.heist_minimap import features


def patrol_disk(scene):
    """Return the nearest ellipse on the floor, excluding carpet stripes and lasers."""
    b, g, r = cv2.split(scene[205:312, 120:520].astype(np.int16))
    mask = ((r > 48) & (r-g > 42) & (r-b > 31) & (g < 42)).astype(np.uint8)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    candidates = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if not (32 <= w <= 195 and 6 <= h <= 48 and 2.5 <= w/h <= 10):
            continue
        area = cv2.contourArea(contour)
        if area < .56*w*h or area > .90*w*h or len(contour) < 5:
            continue
        (_, _), (a, b_axis), _ = cv2.fitEllipse(contour)
        if not (.73 < area / max(1., np.pi*a*b_axis/4) < 1.18):
            continue
        dx, dy = (x + w/2 + 120 - 320)/(w/2), (y + h/2 + 205 - 262)/(h/2 + 9)
        distance = float(np.hypot(dx, dy))
        candidates.append((distance, x + w/2, y + h/2))
    return min(candidates, default=None)


def guard_bars(scene):
    """Guards have parallel red HP and gray stagger bars, separated by a dark line."""
    b, g, r = cv2.split(scene[15:251, 105:566].astype(np.int16))
    red = ((r > 95) & (r-g > 58) & (r-b > 48)).astype(np.uint8)
    light = (g > 90) & (np.abs(r-g) < 28) & (np.abs(b-g) < 30)
    contours, _ = cv2.findContours(red, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if 20 <= w <= 56 and 2 <= h <= 5 and w >= 4*h:
            strip = light[y+h:y+h+4, x+1:x+w-1]
            if strip.size and strip.mean(axis=1).max() >= .68:
                return True
    return False


def map_offset(reference, scene):
    def minimap(frame):
        return features(cv2.resize(frame[21:72, 27:78], (76, 76)))[1]

    ref, live = minimap(reference), minimap(scene)
    match = cv2.matchTemplate(live, ref[12:-12, 12:-12], cv2.TM_CCOEFF_NORMED)
    _, score, _, (x, y) = cv2.minMaxLoc(match)
    return np.array([x-12, y-12], dtype=float) if score >= .55 else None


def scene_offset(reference, scene):
    # Use fixed scenery on either side of the runner; her outfit and moving
    # guards must not determine camera alignment after an ultimate.
    orb = cv2.ORB_create(nfeatures=500, edgeThreshold=10)
    mask = np.zeros(reference.shape[:2], np.uint8)
    mask[36:232, 105:273] = mask[36:232, 370:555] = 255
    k1, d1 = orb.detectAndCompute(reference, mask)
    k2, d2 = orb.detectAndCompute(scene, mask)
    if d1 is None or d2 is None or len(d2) < 2:
        return None
    pairs = [a for a, b in cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(d1, d2, k=2)
             if a.distance < .75*b.distance]
    if len(pairs) < 8:
        return None
    src = np.float32([k1[m.queryIdx].pt for m in pairs])
    dst = np.float32([k2[m.trainIdx].pt for m in pairs])
    transform, support = cv2.estimateAffinePartial2D(src, dst, ransacReprojThreshold=4)
    if transform is None or support.sum() < 7 or not .75 < transform[0, 0] < 1.30:
        return None
    return float((transform @ np.array([320., 150., 1.]))[0] - 320)


class GalleryPatrol:
    def __init__(self, route):
        self.source = VideoTileSource(route.game)
        self.source.layout = {"gallery": (0, 0, 1920, 1080, 0, 0, 640, 360)}
        self.source.size = (640, 360)
        self.source.jpeg = True
        self.last_disk = None
        self.last_light = None
        self.last_enemies = None
        self.pending = None
        self.last_dash = -10.

    async def observe(self):
        if self.pending or self.source.fallback:
            return
        frame = await self.source.capture()
        if frame is None or frame.source != "video_tiles" or time.monotonic()-frame.captured_at > .32:
            return
        scene, now = frame.pixels, frame.captured_at
        if guard_bars(scene):
            if self.last_enemies is not None and 0 < now-self.last_enemies < .45:
                self.pending = ("fight", now, scene)
            self.last_enemies = now
        else:
            self.last_enemies = None
        disk = patrol_disk(scene)
        # A rug can hide the edge of the floor disk. Its moving light still
        # sweeps across both sides of the runner above the patterned floor.
        b, g, r = cv2.split(scene[158:222, 250:390].astype(np.int16))
        red = np.minimum(r-g, r-b)
        sides = [float(np.percentile(lane, 65)) for lane in (red[:, :42], red[:, -42:])]
        light = max(sides)
        if self.last_light is not None and self.pending is None and now-self.last_dash > 1.4:
            old_light, then = self.last_light
            if .02 < now-then < .42 and min(sides) >= 13 and light >= 43 and light-old_light >= 5:
                self.pending = ("dodge", now, None)
        self.last_light = light, now
        if disk and self.last_disk and self.pending is None and now-self.last_dash > 1.4:
            previous, then = self.last_disk
            dt = now-then
            if .02 < dt < .42 and np.hypot(disk[1]-previous[1], disk[2]-previous[2]) < 85:
                closing = (previous[0]-disk[0])/dt
                lead = min(.36, .18+time.monotonic()-now)
                if closing > .45 and disk[0] < 2.2 and disk[0]-lead*closing < 1.05:
                    self.pending = ("dodge", now, None)
        self.last_disk = (disk, now) if disk else None

    async def handle(self, route):
        from cloud_nte.game.heist_combat import clear_door_combat

        action, timestamp, reference = self.pending
        self.pending = None
        if action == "dodge":
            if (time.monotonic()-timestamp <= .32 and route.held & {"a", "d", "w", "s"}
                    and "Shift" not in route.held):
                self.last_dash = time.monotonic()
                await route.controls.hold("Shift", .04)
                route.game.ctx.log(f"粉爪：藏品层红圈接近，沿行进方向闪避（帧至发键 {int((self.last_dash-timestamp)*1000)} ms）")
            return
        held, picking = set(route.held), route.pick
        route.pick = False
        async with route.f_lock:
            await route.controls.release()
        route.held.clear()
        route.game.ctx.log("粉爪：藏品层连续看到守卫血条，暂停跑图，切配置战斗位清场")
        await clear_door_combat(route, gallery=True)
        await self.realign(route, reference)
        self.last_enemies = self.last_disk = self.last_light = None
        for key in held:
            await route.send_key_down(key)
        if picking:
            await route.send_key_down("f")
        route.game.ctx.log("粉爪：已核对战前小地图位置和镜头，继续剩余按键时长")

    @staticmethod
    async def realign(route, reference):
        async def read():
            frame = await route.game.frame(fresh=True)
            return cv2.resize(frame.pixels, (640, 360), interpolation=cv2.INTER_AREA)

        async def face():
            for _ in range(16):
                scene = await read()
                delta = scene_offset(reference, scene)
                if delta is not None and abs(delta) <= 16:
                    return scene
                await route.controls.move_relative(195 if delta is None else round(np.clip(delta, -120, 120)), 0)
                await route.sleep(.14)
            raise TaskError("heist_gallery_heading_unconfirmed", "藏品层清场后未对齐战前镜头")

        scene = await face()
        offset = map_offset(reference, scene)
        if offset is not None and np.linalg.norm(offset) <= 2:
            return
        # Measure the actual map displacement of each movement axis in this
        # camera orientation, then undo the combat displacement.
        basis = []
        for key in ("d", "w"):
            if offset is None:
                break
            await route.send_key(key, down_time=.36)
            await route.sleep(.15)
            current = map_offset(reference, await read())
            if current is None:
                break
            basis.append((current-offset)/.36)
            offset = current
        if len(basis) == 2 and abs(np.linalg.det(basis)) > 2:
            durations = np.linalg.solve(np.array(basis).T, -offset)
            for dt, positive, negative in zip(durations, ("d","w"), ("a","s")):
                if abs(dt) > .04:
                    await route.send_key(positive if dt > 0 else negative, down_time=min(1.5, abs(dt)))
            await route.sleep(.2)
            offset = map_offset(reference, await face())
            if offset is not None and np.linalg.norm(offset) <= 2:
                return
        raise TaskError("heist_gallery_position_unconfirmed", "藏品层清场后未能对齐战前小地图位置")
