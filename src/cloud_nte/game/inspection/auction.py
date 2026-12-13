"""Supervised auction diagnostics. No matching, confirmation or withdrawal."""

import asyncio
import time
from dataclasses import asdict

from cloud_nte.game.modules.auction.config import AuctionConfig
from cloud_nte.game.modules.auction.ledger import require
from cloud_nte.game.modules.auction.strategy import base_price
from cloud_nte.game.modules.auction.task import observe, read_pair
from cloud_nte.game.modules.auction.vision import unique_hit
from cloud_nte.runtime.browser import TaskError

MAX_FRAME_AGE = 6
MAX_PREFILL = 10_000


def paired_button(pair, region, label):
    a, b = (unique_hit(sample.hits, region, label) for sample in pair)
    require(
        a and b and abs(a.x - b.x) < 0.01 and abs(a.y - b.y) < 0.01, f"未确认稳定的「{label}」入口"
    )
    require(0 <= time.monotonic() - pair[-1].captured_at < MAX_FRAME_AGE, "控件画面过期")
    return b


async def history(game, command):
    """Open the visible records from the lobby and verify the return path."""
    lobby, pair, _ = await read_pair(game)
    require(lobby.phase == "lobby" and lobby.assets is not None and lobby.venue, "未核对当前大厅")
    info = paired_button(pair, (0.43, 0.03, 0.10, 0.06), "我的信息")
    await game.tap(info.x, info.y)
    profile, pair, _ = await read_pair(game)
    require(profile.phase == "profile" and profile.assets == lobby.assets, "个人信息或资产不一致")
    button = paired_button(pair, (0.81, 0.84, 0.13, 0.075), "竞拍历史")
    await game.tap(button.x, button.y)
    details = await observe(game, AuctionConfig(), save_trace=command.get("save_trace") is True)
    require(details["observation"]["phase"] == "history", "未读到完整历史，停在当前页")
    await game.press("Escape", settle=1.2)
    profile_after, _, _ = await read_pair(game)
    require(profile_after == profile, "未恢复竞拍个人信息，停止返回")
    await game.press("Escape", settle=1.5)
    lobby_after, _, _ = await read_pair(game)
    if lobby_after.phase == "unknown":
        # A lobby transition can briefly hide the venue label. Never repeat Escape.
        lobby_after, _, _ = await read_pair(game)
    if lobby_after != lobby:
        raise TaskError(
            "auction_unconfirmed",
            f"返回大厅后未能核对原会场和资产。{lobby_after.reason}",
            details={**details, "lobby_restored": False, "after": asdict(lobby_after)},
        )
    return dict(details, venue=lobby.venue, assets=lobby.assets, lobby_restored=True)


def digit_center(digit: str) -> tuple[float, float]:
    # Only the left three columns. Use single digits, never 2x or a previous bid.
    row, column = divmod(int(digit) - 1, 3) if digit != "0" else (3, 0)
    return (0.240, 0.327, 0.414)[column], (0.535, 0.654, 0.773, 0.891)[row]


async def prefill(game, command):
    limit = AuctionConfig.model_validate(command.get("auction", {})).spend_limit
    require(limit and limit > 0, "需明确本次试填上限，未操作")
    traces = []
    last_frame = previous = None
    last_input_frame = 0
    deadline = None

    async def read(phase):
        nonlocal last_frame, previous, deadline
        screen, samples, path = await read_pair(game, save_trace=True)
        traces.append(path.name)
        require(
            screen.phase == phase
            and screen.round_no == 1
            and screen.assets
            and screen.estimate
            and screen.seat_no is not None,
            f"未核对首轮试填阶段 {phase}，当前画面 {screen.phase}。{screen.reason}",
        )
        if last_frame:
            require(
                samples[0].video_frames > max(last_frame.video_frames, last_input_frame)
                and samples[0].captured_at > last_frame.captured_at
                and samples[0].digest != last_frame.digest
                and screen.seconds <= previous.seconds
                and (screen.assets, screen.estimate, screen.seat_no)
                == (previous.assets, previous.estimate, previous.seat_no),
                "试填过程中画面、时间或金额不一致",
            )
        last_frame, previous = samples[-1], screen
        expires = last_frame.captured_at + screen.seconds - 4
        deadline = min(deadline, expires) if deadline is not None else expires
        return screen, samples

    async def tap(x, y, *, remaining, settle):
        nonlocal last_input_frame
        cutoff = min(last_frame.captured_at + MAX_FRAME_AGE, deadline - remaining)
        require(
            last_frame.captured_at <= time.monotonic() < cutoff,
            "试填画面过期或剩余时间不足，不再操作",
        )
        try:
            # The browser can lose its video between OCR and locating the canvas.
            # Bound the whole input including the locator wait. Never retry a tap.
            async with asyncio.timeout(cutoff - time.monotonic()):
                await game.checkpoint()
                require(
                    game.last_video
                    and game.last_video[1] > max(last_frame.video_frames, last_input_frame),
                    "视频未推进，停止试填",
                )
                last_input_frame = game.last_video[1]
                await game.tap(x, y, settle=settle)
        except TimeoutError as exc:
            raise TaskError("auction_unconfirmed", "试填输入超时，停止操作") from exc

    try:
        board, pair = await read("bidding")
        require(board.lot and board.field, "未核对实机拍品和场地")
        button = paired_button(pair, (0.85, 0.90, 0.12, 0.065), "出价")
        value = min(limit, MAX_PREFILL, board.assets, base_price(board.estimate))
        require(value > 0, "无正数试填金额")
        await tap(button.x, button.y, remaining=16, settle=0.55)
        _, pair = await read("cleared")
        for sample in pair:
            require(
                unique_hit(sample.hits, (0.295, 0.50, 0.06, 0.08), "2")
                and unique_hit(sample.hits, (0.295, 0.85, 0.06, 0.08), "00")
                and unique_hit(sample.hits, (0.37, 0.85, 0.08, 0.08), "0000"),
                "未确认数字键盘布局",
            )
        for digit in str(value):
            await tap(*digit_center(digit), remaining=8, settle=0.12)
        echo, _ = await read("editing")
        require(
            echo.entered == value
            and time.monotonic() < min(deadline, last_frame.captured_at + MAX_FRAME_AGE),
            "试填金额或剩余时间未核对",
        )
        result = {"observation": asdict(echo), "submitted": False, "traces": traces}
        game.ctx.log(f"首轮试填 {value:,}，两帧回读一致，未提交。请核对当前回合和倒计时")
        return result
    except TaskError as error:
        error.details.update(traces=traces, submitted=False)
        raise
    finally:
        await game.browser.input.release()
