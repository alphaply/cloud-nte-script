"""Read the decoded game video only. Do not upload page or viewer screenshots."""

import asyncio
import re
import time
from dataclasses import dataclass, field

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
SCENE_LABELS = {"world": "大世界", "talk": "对话提示", "dialogue": "普通对白"}


@dataclass(frozen=True)
class Observation:
    scene: str
    frame: GameFrame = field(repr=False)
    line: str = field(default="", repr=False)
    capture_ms: int = 0
    recognize_ms: int = 0


def model_image(pixels) -> bytes:
    # Mask before scaling so resampling cannot leak the bottom UID / chat strip.
    height, width = pixels.shape[:2]
    masked = pixels.copy()
    masked[round(height * 0.95) :] = 0
    masked[round(height * 0.79) :, : round(width * 0.23)] = 0
    if width > 1280:
        masked = cv2.resize(
            masked, (1280, round(height * 1280 / width)), interpolation=cv2.INTER_AREA
        )
    ok, data = cv2.imencode(".jpg", masked, [cv2.IMWRITE_JPEG_QUALITY, 82])
    if not ok:
        raise AgentError("无法编码游戏画面")
    return data.tobytes()


def visual_delta(left, right):
    def sample(image):
        return cv2.resize(image, (96, 54), interpolation=cv2.INTER_AREA)

    return float(np.mean(cv2.absdiff(sample(left.pixels), sample(right.pixels))))


def text(hits):
    return "".join(normalized_text(hit.text) for hit in hits if hit.score >= 0.8)


def world_hud(vision, frame):
    # Read the same two regions as VisualGame.map_ready in a single OCR pass.
    # Packing the much larger centre of the screen here loses small F-key labels.
    w, h = frame.width, frame.height
    top = frame.pixels[: h // 6, 2 * w // 3 : 2 * w // 3 + w // 3]
    bottom = frame.pixels[int(0.9 * h) : int(0.9 * h) + int(0.08 * h), w // 3 : 2 * (w // 3)]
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


def changed(observation, latest):
    frame = observation.frame
    if frame.pixels.shape != latest.pixels.shape or visual_delta(frame, latest) > 14:
        return True
    # A small confirmation dialog, new line, or choice may barely affect
    # the whole-frame average. Also check the relevant UI regions locally.
    regions = [NOTICE_REGION, INTERACTION]
    if observation.scene == "dialogue":
        regions.extend([DIALOGUE_BODY, DIALOGUE_OPTIONS, (0.93, 0.02, 0.06, 0.075)])
    else:
        regions.append((0.68, 0.01, 0.31, 0.10))
    for x, y, w, h in regions:
        roi = np.s_[
            int(y * frame.height) : int((y + h) * frame.height),
            int(x * frame.width) : int((x + w) * frame.width),
        ]
        diff = cv2.absdiff(frame.pixels[roi], latest.pixels[roi])
        if np.mean(diff > 48) > 0.075:
            return True
    return False
