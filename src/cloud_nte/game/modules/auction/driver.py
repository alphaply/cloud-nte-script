"""VisualGame adapter. A version-specific panel reader must supply verified anchors.

There is deliberately no default reader or fallback coordinate. Public OCR
labels in vision.py are observation hints and cannot authorize an input.
"""

import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from cloud_nte.game.common.account_guard import stop_if_account_in_use
from cloud_nte.game.common.visual import GameFrame, TextHit, normalized_text
from cloud_nte.game.modules.auction.controls import MAX_FRAME_AGE
from cloud_nte.game.modules.auction.ledger import Settlement, require
from cloud_nte.game.modules.auction.strategy import Snapshot, money
from cloud_nte.game.modules.auction.vision import BLOCKED, MONEY_SCORE, SETTLEMENT, amount, reliable


@dataclass(frozen=True)
class Panel:
    reading: Snapshot | Settlement
    controls: dict[str, TextHit] = field(default_factory=dict)
    echo: TextHit | None = None
    numeric_focus: bool = False


PanelReader = Callable[[GameFrame, list[TextHit]], Panel | None]


class VisualBidIO:
    """One-use targets from the most recent pair of agreeing captures."""

    def __init__(self, game, reader: PanelReader):
        self.game, self.reader = game, reader
        self.panel = None
        self.last_id = -1
        self.last_capture = -1
        self.last_digest = None

    async def _sample(self) -> Panel:
        frame = await self.game.frame(fresh=True)
        digest = hashlib.sha256(frame.data).digest()
        require(
            type(frame.video_frames) is int
            and frame.video_frames > self.last_id
            and frame.captured_at > self.last_capture
            and digest != self.last_digest,
            "视频未推进或重复帧，取消输入",
        )
        self.last_id, self.last_capture, self.last_digest = (
            frame.video_frames,
            frame.captured_at,
            digest,
        )
        hits = await self.game.texts()
        await stop_if_account_in_use(self.game, hits)
        panel = self.reader(frame, hits)
        require(panel and panel.reading.verified is True, "读不到已标定的竞拍画面")
        words = [normalized_text(h.text) for h in hits]
        require(not any(BLOCKED.search(w) for w in words), "出现遮挡、交易或断线提示")
        item = panel.reading
        if isinstance(item, Settlement):
            return panel
        require(not any(SETTLEMENT.search(w) for w in words), "结算信号与竞价冲突")
        require(
            not any(term in w for w in words for term in ("购买", "补全", "兑换", "出售")),
            "存在额外交易控件，停止操作",
        )
        require(
            len(set(panel.controls.values())) == len(panel.controls)
            and panel.echo not in panel.controls.values(),
            "控件与金额识别区域冲突",
        )
        for hit in panel.controls.values():
            require(hit in hits and reliable(hit), "按钮不是本帧可信控件")
        if item.phase in {"editing", "confirmation", "locked"}:
            require(
                (item.phase != "editing" or panel.numeric_focus is True)
                and panel.echo in hits
                and reliable(panel.echo, minimum=MONEY_SCORE)
                and money(item.amount)
                and amount(panel.echo.text, exact_digits=True) == item.amount,
                "本人金额不是当前输入框或回执中的完整数字",
            )
        if item.phase == "cleared":
            require(
                panel.numeric_focus is True and item.amount is None and panel.echo is None,
                "未确认清空和数字输入焦点",
            )
        return replace(
            panel, reading=replace(item, frame_id=frame.video_frames, captured_at=frame.captured_at)
        )

    async def read(self) -> Snapshot | Settlement:
        self.panel = None
        first, last = await self._sample(), await self._sample()
        before, after = first.reading, last.reading
        if isinstance(after, Settlement):
            require(before == after, "结算明细跨帧不一致")
            return after
        require(
            isinstance(before, Snapshot)
            and after.seconds <= before.seconds
            and replace(
                after,
                seconds=before.seconds,
                frame_id=before.frame_id,
                captured_at=before.captured_at,
            )
            == before
            and first.numeric_focus == last.numeric_focus
            and first.controls.keys() == last.controls.keys(),
            "关键金额、轮次、焦点或控件跨帧不一致",
        )
        for name, hit in last.controls.items():
            previous = first.controls[name]
            require(
                hit.text == previous.text
                and abs(hit.x - previous.x) < hit.width / 2
                and abs(hit.y - previous.y) < hit.height / 2,
                "控件位置或文字变化",
            )
        self.panel = last
        return after

    async def checkpoint(self):
        await self.game.checkpoint()
        require(0 <= time.monotonic() - self.last_capture < MAX_FRAME_AGE, "控件画面已过期")

    async def _tap(self, name: str, phase: str):
        panel, self.panel = self.panel, None
        require(
            panel and panel.reading.phase == phase and name in panel.controls, "本帧缺少已标定控件"
        )
        hit = panel.controls[name]
        await self.checkpoint()
        await self.game.tap(hit.x, hit.y, settle=0)

    async def clear(self):
        await self._tap("clear", "bidding")

    async def enter(self, value: int):
        panel, self.panel = self.panel, None
        require(
            panel
            and panel.reading.phase == "cleared"
            and panel.numeric_focus is True
            and money(value)
            and value > 0,
            "数字输入焦点或金额未核对",
        )
        for digit in str(value):
            await self.checkpoint()
            await self.game.press(digit, settle=0)

    async def submit(self):
        await self._tap("submit", "editing")

    async def confirm(self):
        await self._tap("confirm", "confirmation")

    async def withdraw(self):
        await self._tap("withdraw", "bidding")

    async def use_instrument(self):
        await self._tap("instrument", "bidding")

    async def release(self):
        self.panel = None
        await self.game.browser.input.release()
