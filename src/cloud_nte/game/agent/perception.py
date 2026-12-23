"""Read the decoded game video only. Do not upload page or viewer screenshots."""

import asyncio
import re
import time
from dataclasses import dataclass, field, replace

import cv2
import numpy as np

from cloud_nte.game.agent.model import AgentError
from cloud_nte.game.common.account_guard import NOTICE_REGION, stop_if_account_in_use
from cloud_nte.game.common.visual import GameFrame, normalized_text
from cloud_nte.orchestration.tasks import map_hud_ready
from cloud_nte.runtime.browser import TaskError

DIALOGUE_BODY = (0.10, 0.78, 0.80, 0.11)
DIALOGUE_OPTIONS = (0.68, 0.48, 0.30, 0.32)
INTERACTION = (0.56, 0.46, 0.28, 0.17)
RISK = re.compile(
    "是否|支付|缴纳|购买|充值|确认|确定|取消|领取|赠送|赠礼|消耗|扣除|剩余次数|"
    "退出|重连|登录|登陆|验证码|罚款|创建图钉|放弃|抽取|兑换|订购|方斯|"
    "付费|付款|抽卡|抽奖|招募|十连|删除|销毁|丢弃|分解|使用道具|覆盖|确认框|"
    r"\b(?:confirm|buy|purchase|delete|spend|pay|redeem|discard)\b",
    re.I,
)
SCENE_LABELS = {
    "world": "大世界",
    "talk": "对话提示",
    "dialogue": "普通对白",
    "phone": "手机菜单",
    "guide": "探索指南",
    "map": "地图追踪",
    "input": "输入框",
    "unknown": "未识别界面",
    "menu": "菜单",
    "combat": "战斗",
}


@dataclass(frozen=True)
class Observation:
    scene: str
    frame: GameFrame = field(repr=False)
    line: str = field(default="", repr=False)
    capture_ms: int = 0
    recognize_ms: int = 0


def mask_private(pixels):
    """Always mask native pixels *before* OCR, cropping, drawing or resampling."""
    height, width = pixels.shape[:2]
    masked = pixels.copy()
    masked[round(height * 0.95) :] = 0
    masked[round(height * 0.79) :, : round(width * 0.23)] = 0
    return masked


def model_pixels(pixels):
    masked = mask_private(pixels)
    height, width = masked.shape[:2]
    if width > 1280:
        return cv2.resize(
            masked, (1280, round(height * 1280 / width)), interpolation=cv2.INTER_AREA
        )
    return masked


def model_image(pixels) -> bytes:
    return encode_jpeg(model_pixels(pixels))


def full_frame_image(pixels) -> bytes:
    """One native game frame for direct vision, retaining small menu labels."""
    return encode_jpeg(mask_private(pixels), quality=88)


def encode_jpeg(pixels, quality=82):
    ok, data = cv2.imencode(".jpg", pixels, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise AgentError("无法编码游戏画面")
    return data.tobytes()


def visual_delta(left, right):
    def sample(image):
        return cv2.resize(image, (96, 54), interpolation=cv2.INTER_AREA)

    return float(np.mean(cv2.absdiff(sample(left.pixels), sample(right.pixels))))


def visual_transition(before, latest, point=None):
    """A full scene cut or replaced pointer target needs a new decision.

    Animated characters, timers and moving HUD artwork are ordinary video.
    Compare the intended click locally instead of matching unrelated text.
    """
    if before.pixels.shape != latest.pixels.shape:
        return "视频尺寸已改变"
    if latest.pixels[::12, ::12].mean() < 5:
        return "画面正在加载"
    if visual_delta(before, latest) > 42:
        return "画面已切换"
    if point:
        x, y = point
        area = np.s_[
            max(0, round((y - 0.026) * before.height)) : round((y + 0.026) * before.height),
            max(0, round((x - 0.035) * before.width)) : round((x + 0.035) * before.width),
        ]
        diff = cv2.absdiff(before.pixels[area], latest.pixels[area])
        if np.mean(diff > 64) > 0.50:
            return "点击位置的内容已切换"
    return ""


def background_motion(left, right):
    """Use only the two decision frames. Do not treat flow as arrival or distance."""
    if left.pixels.shape != right.pixels.shape:
        return ""

    def sample(frame):
        pixels = cv2.resize(frame.pixels, (640, 360), interpolation=cv2.INTER_AREA)
        return cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY)

    a, b = sample(left), sample(right)
    # Exclude the character, mini-map, quest tracker, party and bottom HUD.
    mask = np.zeros_like(a)
    mask[82:275, 108:228] = mask[82:275, 397:540] = 255
    still = "两侧背景基本没动，暂未确认位移。"
    # A changing avatar can leak into coarse flow pyramids even when the
    # backgrounds themselves are identical.
    if cv2.mean(cv2.absdiff(a, b), mask=mask)[0] < 0.5:
        # Flat fades carry no usable geometry. A stationary wall can have
        # clear edges without enough trackable corners for optical flow.
        return still if cv2.meanStdDev(a, mask=mask)[1][0, 0] > 6 else ""
    points = cv2.goodFeaturesToTrack(a, 180, 0.015, 8, mask=mask)
    if points is None or len(points) < 24:
        return ""
    end, found, error = cv2.calcOpticalFlowPyrLK(a, b, points, None)
    back, tracked, _ = cv2.calcOpticalFlowPyrLK(b, a, end, None)
    valid = (found & tracked).ravel().astype(bool) & (error.ravel() < 18)
    valid &= np.linalg.norm((back - points).reshape(-1, 2), axis=1) < 1.5
    x = points[valid, 0, 0]
    if len(x) < max(24, 0.35 * len(points)) or min(sum(x < 320), sum(x > 320)) < 8:
        return ""
    shifts = np.linalg.norm((end - points)[valid, 0], axis=1)
    if len(x) >= 0.70 * len(points) and np.mean(shifts < 0.65) > 0.85:
        return still
    if all(np.mean(shifts[side] > 2) > 0.65 for side in (x < 320, x > 320)):
        return "两侧背景已变化，位置和方向以新画面为准。"
    return ""


def text(hits):
    return "".join(normalized_text(hit.text) for hit in hits if hit.score >= 0.8)


async def strip_texts(game, region):
    """Only use native-size OCR for strips with legible native text."""
    if callable(getattr(getattr(game, "vision", None), "text_strip", None)) and hasattr(
        game, "strip_texts"
    ):
        return await game.strip_texts(region)
    return await game.texts(region)


async def check_notice(game):
    hits = await strip_texts(game, NOTICE_REGION)
    await stop_if_account_in_use(game, hits)
    return hits


def world_hud(vision, frame):
    # Pack just the two label strips. Including the icons shrinks the F-key
    # labels during detection. Callers fall back to map_ready on a miss.
    w, h = frame.width, frame.height
    top = frame.pixels[round(0.045 * h) : round(0.115 * h), 2 * w // 3 : 2 * w // 3 + w // 3]
    bottom = frame.pixels[round(0.9 * h) : round(0.98 * h), w // 3 : 2 * (w // 3)]
    gap = np.zeros((10, w // 3, 3), dtype=top.dtype)
    reading = vision.text(np.vstack((top, gap, bottom)))
    hotkeys, health = [], []
    for label, box in zip(reading["texts"], reading["boxes"]):
        if max(p[1] for p in box) <= len(top):
            hotkeys.append(label)
        elif min(p[1] for p in box) >= len(top) + len(gap):
            health.append(label)
    return map_hud_ready({"texts": hotkeys}, {"texts": health})


async def recognize(game, frame):
    await stop_if_account_in_use(game, await game.texts(NOTICE_REGION))
    center = text(await game.texts((0.24, 0.31, 0.55, 0.4)))
    if RISK.search(center):
        raise AgentError("发现确认框或敏感操作，请人工核对")
    if len(await game.markers("dialog_skip", (0.93, 0.02, 0.06, 0.075))) == 1:
        if text(await game.texts(DIALOGUE_OPTIONS)):
            raise AgentError("可能出现对话选项，请人工选择")
        speaker = text(await game.texts((0.42, 0.70, 0.16, 0.10)))
        body = text(await game.texts(DIALOGUE_BODY))
        if not speaker or not body or RISK.search(speaker + body):
            raise AgentError("无法确认普通对白，请人工核对")
        return Observation("dialogue", frame, speaker + "\n" + body)
    if not await asyncio.to_thread(world_hud, game.vision, frame) and not await game.map_ready():
        raise AgentError("未确认大世界或普通对白，请接管核对场景")
    prompt = text(await game.texts(INTERACTION))
    if RISK.search(prompt):
        raise AgentError("交互可能消耗资源，请人工核对")
    # Never press a generic F prompt. Other interactions can spend resources.
    scene = "talk" if re.fullmatch(r"[Ff](?:对话|交谈)", prompt) else "world"
    return Observation(scene, frame)


class Observer:
    def __init__(self, game):
        self.game = game
        self.last_id = 0

    async def read(self):
        game = self.game
        async with asyncio.timeout(2):
            while True:
                frame = await game.frame(fresh=True)
                source = game.browser.frames
                if (
                    source.last_capture_source != "video_canvas"
                    or source.last_game_video_frames is None
                    or frame.stale
                    or frame.video_frames is None
                    or frame.width < 640
                    or abs(frame.width / frame.height - 16 / 9) > 0.04
                ):
                    raise AgentError("未取得可核对的 16:9 游戏视频帧，已禁止上传和输入")
                if await game.browser.page.locator(".remind-popup:visible").count():
                    raise TaskError("provider_notice", "出现云服务提示，已停止操作")
                if frame.video_frames > self.last_id:
                    self.last_id = frame.video_frames
                    return frame
                await asyncio.sleep(0.04)

    async def observe(self):
        start = time.monotonic()
        frame = await self.read()
        captured = time.monotonic()
        observation = await recognize(self.game, frame)
        recognized = time.monotonic()
        # OCR can take longer than a provider round trip. Check the video again
        # after recognition, including on the very first request of the session.
        latest = await self.read()
        if time.monotonic() - frame.captured_at > 5 or changed(observation, latest):
            raise AgentError("识别期间画面变化或超时，请核对现场")
        return Observation(
            observation.scene,
            latest,
            observation.line,
            round(((captured - start) + (time.monotonic() - recognized)) * 1000),
            round((recognized - captured) * 1000),
        )


class WatchdogTrip(AgentError):
    """A local interruption, never a request to repeat an input."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def cancel_requested(game, control):
    cancel = getattr(getattr(game, "ctx", None), "cancel_requested", None)
    return (
        getattr(control, "quit_requested", False) is True
        or getattr(control, "active", False) is True
        or (callable(cancel) and cancel() is True)
    )


class FrameWatchdog:
    """Check boundaries synchronously; monitor long holds without extending their duration."""

    def __init__(self, ctx, *, stop_on_scene_change=True):
        self.ctx = ctx
        self.stop_on_scene_change = stop_on_scene_change

    def check_control(self):
        ctl = self.ctx.control
        queue = getattr(ctl, "steer_queue", None)
        if queue is not None and queue.empty() is False:
            raise WatchdogTrip("收到人工纠偏，已中止剩余动作")
        if cancel_requested(self.ctx.game, ctl):
            raise WatchdogTrip("已取消或人工接管")

    async def check(self, *, monitoring=False):
        from .tools.vision_tools import scan_hud

        ctx = self.ctx
        try:
            self.check_control()
            before = ctx.hud
            frame = await ctx.next_frame()
            if frame.stale or frame.pixels.shape != before.frame.pixels.shape:
                raise WatchdogTrip("视频帧失效或尺寸变化")
            # Walking and turning can replace the entire background. The live
            # video, account, cancellation and blackout checks still apply.
            if (
                before.scene != "visual" or (not monitoring and self.stop_on_scene_change)
            ) and visual_delta(before.frame, frame) > 42:
                raise WatchdogTrip("画面突变，可能正在转场")
            if frame.pixels[::12, ::12].mean() < 5 and before.frame.pixels[::12, ::12].mean() >= 5:
                raise WatchdogTrip("画面变黑，可能正在加载")
            if before.scene == "visual":
                await check_notice(ctx.game)
                self.check_control()
                return replace(before, frame=frame)
            current = await scan_hud(ctx.game, frame)
            self.check_control()
            if current.risk:
                raise WatchdogTrip(current.risk)
            if current.scene == "unknown" or (
                current.scene != before.scene
                and (self.stop_on_scene_change or current.scene in {"combat", "dialogue", "input"})
            ):
                raise WatchdogTrip(f"场景变化：{before.scene} → {current.scene}")
            return current
        except (TaskError, AgentError, TimeoutError) as exc:
            # The parallel monitor must cancel the active sender before releasing keys.
            if not monitoring:
                await ctx.game.browser.input.release()
            if isinstance(exc, WatchdogTrip):
                raise
            raise WatchdogTrip("账号或云服务异常，或无法确认新画面") from exc

    async def guard(self, operation, *, frames=False):
        """Mature modules own frame capture; only poll control while they are active."""

        async def monitor():
            while True:
                await asyncio.sleep(0.25)
                await self.check(monitoring=True)

        tasks = []
        tripped = False
        try:
            self.check_control()
            task = asyncio.create_task(operation())
            tasks.append(task)
            if frames:
                tasks.append(asyncio.create_task(monitor()))
            # Steering must also interrupt a slow capture/OCR or an approval wait.
            while True:
                done, _ = await asyncio.wait(
                    tasks, timeout=0.05, return_when=asyncio.FIRST_COMPLETED
                )
                if done:
                    for watcher in done - {task}:
                        await watcher
                    return await task
                self.check_control()
        except WatchdogTrip:
            tripped = True
            raise
        finally:
            for pending in tasks:
                pending.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if tripped:
                await self.ctx.game.browser.input.release()


def phone_panel_changed(frame, latest):
    """Compare each icon cell, excluding the clock and animated character."""
    h, w = frame.height, frame.width
    for row in range(3):
        for col in range(4):
            roi = np.s_[
                round((0.38 + 0.14 * row) * h) : round((0.51 + 0.14 * row) * h),
                round((0.72 + 0.06 * col) * w) : round((0.78 + 0.06 * col) * w),
            ]
            diff = cv2.absdiff(frame.pixels[roi], latest.pixels[roi])
            if np.mean(diff) > 10 or np.mean(diff > 48) > 0.075:
                return True
    return False


def avatar_motion_only(hud, latest):
    """Candidate for a fresh notice check, never authority to click."""
    frame = hud.frame
    phone = hud.menu == "phone" and hud.scene == "menu"
    if (
        (hud.scene != "world" and not phone)
        or hud.risk
        or hud.prompt
        or hud.input_ready
        or frame.pixels.shape != latest.pixels.shape
        or visual_delta(frame, latest) > (14 if phone else 8)
    ):
        return False
    h, w = frame.height, frame.width
    delta = cv2.absdiff(frame.pixels, latest.pixels)
    # The camera-facing character extends above and below the notice strip.
    # A change confined to a small central dialog is not an idle animation.
    left, right = (
        (round(0.15 * w), round(0.70 * w)) if phone else (round(0.38 * w), round(0.60 * w))
    )
    outside_notice = max(
        np.mean(delta[round(y1 * h) : round(y2 * h), left:right] > 48)
        for y1, y2 in ((0.22, 0.40), (0.63, 0.84))
    )
    if outside_notice < 0.015:
        return False
    if phone:
        return not phone_panel_changed(frame, latest)
    # The interaction area and shortcut bar must remain independently stable.
    for x, y, width, height in (INTERACTION, (0.68, 0.01, 0.31, 0.10)):
        area = delta[int(y * h) : int((y + height) * h), int(x * w) : int((x + width) * w)]
        if np.mean(area > 48) > 0.075:
            return False
    delta[round(0.20 * h) : round(0.88 * h), left:right] = 0
    return np.mean(delta > 48) < 0.002


def change_reason(observation, latest):
    frame = observation.frame
    if frame.pixels.shape != latest.pixels.shape:
        return "视频尺寸已改变"
    if getattr(observation, "menu", "") == "phone" and phone_panel_changed(frame, latest):
        return "手机菜单已关闭或图标发生变化"
    if visual_delta(frame, latest) > 14:
        return "画面整体变化较大，可能正在转场"
    # A small confirmation dialog, new line, or choice may barely affect
    # the whole-frame average. Also check the relevant UI regions locally.
    regions = [(NOTICE_REGION, "中央提示区"), (INTERACTION, "交互提示区")]
    if observation.scene == "dialogue":
        regions.extend(
            [
                (DIALOGUE_BODY, "对白"),
                (DIALOGUE_OPTIONS, "对话选项"),
                ((0.93, 0.02, 0.06, 0.075), "剧情按钮"),
            ]
        )
    else:
        regions.append(((0.68, 0.01, 0.31, 0.10), "快捷栏"))
    for (x, y, w, h), label in regions:
        roi = np.s_[
            int(y * frame.height) : int((y + h) * frame.height),
            int(x * frame.width) : int((x + w) * frame.width),
        ]
        diff = cv2.absdiff(frame.pixels[roi], latest.pixels[roi])
        if np.mean(diff > 48) > 0.075:
            return f"{label}发生变化"
    return ""


def changed(observation, latest):
    return bool(change_reason(observation, latest))
