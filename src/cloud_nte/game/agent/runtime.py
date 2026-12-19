"""A single in-process owner for the model loop and local game skills."""

import asyncio
import time

import httpx

from cloud_nte.game.agent.model import (
    Advance,
    AgentError,
    Stop,
    Talk,
    Turn,
    Wait,
    Walk,
    decide,
)
from cloud_nte.game.agent.perception import (
    SCENE_LABELS,
    Observer,
    changed,
    model_image,
    visual_delta,
)

REASONS = {
    "done": "模型判断已到目标，请核对",
    "choice": "剧情分支",
    "risk": "敏感操作",
    "combat": "进入战斗",
    "stuck": "未能推进",
    "unclear": "画面不明确",
}
MAX_AGE = 8.0


def describe(action):
    if isinstance(action, Walk):
        return f"步行 {action.key.upper()} {action.ms} ms"
    if isinstance(action, Turn):
        return f"转镜头 ({action.dx}, {action.dy})"
    if isinstance(action, Talk):
        return "发起对话"
    if isinstance(action, Advance):
        return f"推进最多 {action.lines} 句对白"
    if isinstance(action, Wait):
        return f"原地等待 {action.ms} ms"
    if isinstance(action, Stop):
        return REASONS[action.reason]
    raise AgentError("未知工具")


async def perform(observer, action, current, log):
    game = observer.game
    io = game.browser.input
    if isinstance(action, Advance):
        for i in range(action.lines):
            # Same dialogue-body location as the existing NPC interaction.
            # No click on the skip icon, choice region or confirmation button.
            await game.tap(0.50, 0.84, settle=0.65)
            log(f"已发送第 {i + 1} 次对白点击，等待新画面")
            following = await observer.observe()
            if following.scene != "dialogue":
                return following
            if following.line == current.line:
                raise AgentError("对白未变化，不重复点击")
            current = following
        return current
    if isinstance(action, Walk):
        await io.hold(action.key, action.ms / 1000)
    elif isinstance(action, Turn):
        await io.move_relative(action.dx, action.dy)
    elif isinstance(action, Talk):
        await io.hold("f", 0.12)
    else:
        raise AgentError("未知输入")
    log("输入已发送，等待新画面")
    await asyncio.sleep(0.65 if isinstance(action, Talk) else 0.3)
    return await observer.observe()


async def run_loop(observer, client, provider, request, log):
    history = []
    before = await observer.observe()
    for index in range(1, request.steps + 1):
        jpeg = await asyncio.to_thread(model_image, before.frame.pixels)
        start = time.monotonic()
        log(
            f"第 {index} 步 · {SCENE_LABELS[before.scene]} · 取帧 {before.capture_ms} ms"
            f" · 识别 {before.recognize_ms} ms · 发送 {len(jpeg) // 1024} KiB"
        )
        try:
            async with asyncio.timeout(provider.timeout):
                action = await decide(client, provider, request.goal, before.scene, jpeg, history)
        except TimeoutError:
            raise AgentError("等待模型超时，未重试") from None
        label = describe(action)
        log(f"模型建议 · {label} · 模型往返 {round((time.monotonic() - start) * 1000)} ms")
        if not request.execute:
            return "仅建议，未发送输入"
        if isinstance(action, Stop):
            return label
        if isinstance(action, Wait):
            await asyncio.sleep(action.ms / 1000)
            after = await observer.observe()
        else:
            current = await observer.observe()
            if (
                current.scene != before.scene
                or current.line != before.line
                or changed(before, current.frame)
                or time.monotonic() - before.frame.captured_at > MAX_AGE
            ):
                raise AgentError("旧建议已丢弃，场景、对白或时效不再匹配")
            after = await perform(observer, action, current, log)
            if isinstance(action, Talk) and after.scene != "dialogue":
                raise AgentError("未确认进入对话，不重复交互")
            if isinstance(action, (Walk, Turn)) and visual_delta(current.frame, after.frame) < 2:
                raise AgentError("未观察到移动效果，不重复输入")
        receipt = f"{label} → 新帧为{SCENE_LABELS[after.scene]}"
        log(receipt)
        history.append(receipt)
        before = after
    return "达到本轮步数上限，请核对进度"


async def run_agent(game, provider, request, log):
    source = game.browser.frames
    previous = source.fast_game_capture
    source.fast_game_capture = True
    try:
        async with (
            asyncio.timeout(180),
            httpx.AsyncClient(timeout=provider.timeout, trust_env=False) as client,
        ):
            return await run_loop(Observer(game), client, provider, request, log)
    except AgentError as exc:
        return str(exc)
    except TimeoutError:
        return "等待新帧或本轮执行超时，未重试"
    finally:
        source.fast_game_capture = previous
        game.current = None
        if request.execute:
            await game.browser.input.release()
