"""Single-use transactions on verified UI observations. No coordinates in this layer."""

import asyncio
import time
from dataclasses import dataclass, replace
from typing import Protocol

from cloud_nte.game.modules.auction.config import VERSION
from cloud_nte.game.modules.auction.controls import MAX_FRAME_AGE
from cloud_nte.game.modules.auction.ledger import Ledger, Settlement, require
from cloud_nte.game.modules.auction.strategy import (
    Decision,
    Snapshot,
    decide,
    instrument_plan,
    money,
    valid_time,
)
from cloud_nte.runtime.browser import TaskError


class BidIO(Protocol):
    """Every input must also check the session/stop flag within the driver."""

    async def checkpoint(self) -> None: ...
    async def read(self) -> Snapshot | Settlement: ...
    async def clear(self) -> None: ...
    async def enter(self, amount: int) -> None: ...
    async def submit(self) -> None: ...
    async def confirm(self) -> None: ...
    async def withdraw(self) -> None: ...
    async def use_instrument(self) -> None: ...
    async def release(self) -> None: ...


@dataclass(frozen=True)
class Permission:
    authorized: bool = False
    calibrated_version: str | None = None
    latency_p99: float | None = None
    withdrawal_verified: bool = False
    timeout_exception_verified: bool = False
    owned_instrument_authorized: bool = False

    @property
    def ready(self) -> bool:
        return (
            self.authorized is True
            and self.calibrated_version == VERSION
            and valid_time(self.latency_p99)
            and self.latency_p99 > 0
        )


class Executor:
    """Drive a single admitted match. Reopening the ledger never retries a write."""

    def __init__(self, ledger: Ledger, io: BidIO, permission: Permission, *, clock=time.monotonic):
        self.ledger, self.io, self.permission = ledger, io, permission
        self.clock = clock
        self.paused = False
        self.last_frame = -1
        self.last_capture = -1

    def _current(self, snap: Snapshot):
        require(
            snap.match == self.ledger.entry.match and snap.verified is True,
            "对局、席位或画面未核实",
        )
        require(
            type(snap.frame_id) is int
            and snap.frame_id > self.last_frame
            and valid_time(snap.captured_at)
            and snap.captured_at > self.last_capture
            and 0 <= self.clock() - snap.captured_at < MAX_FRAME_AGE,
            "画面重复、过期或时钟异常",
        )
        self.last_frame = snap.frame_id
        self.last_capture = snap.captured_at

    async def handle(self, snap: Snapshot | Settlement) -> Decision | dict:
        """Process positive evidence even when paused, without starting another action."""
        if isinstance(snap, Settlement):
            return self.ledger.settle(snap)
        self._current(snap)
        if snap.phase == "instrument_used":
            self.ledger.confirm_instrument(snap)
            return Decision("observe", "已核实原轮仪器消耗，等待新盘面")
        if snap.phase in {"locked", "timeout", "out"}:
            self.ledger.record(snap, timeout_exception=self.permission.timeout_exception_verified)
            return Decision(
                "observe",
                {
                    "locked": "本人锁价已记录，等待结果",
                    "timeout": "已确认本轮未报超时，禁止补交",
                    "out": "已放弃或淘汰，等待结算",
                }[snap.phase],
            )
        p = self.permission
        if self.paused or not p.ready:
            return Decision("observe", "未授权、已暂停或没有当前版本的实机标定，不执行")
        plan = decide(
            snap,
            self.ledger.funds,
            now=self.clock(),
            latency=p.latency_p99,
            previous_value=self.ledger.last_value(snap),
        )
        if plan.action not in {"bid", "withdraw"}:
            return plan
        if p.owned_instrument_authorized is True:
            candidate = instrument_plan(snap, plan, now=self.clock(), latency=p.latency_p99)
            if candidate.action == "use_instrument" and self.ledger.reserve_instrument(
                snap, timeout_exception=p.timeout_exception_verified
            ):
                plan = candidate
        if plan.action != "use_instrument":
            self.ledger.reserve(snap, plan, timeout_exception=p.timeout_exception_verified)
        if plan.action == "withdraw" and p.withdrawal_verified is not True:
            return replace(plan, action="pause", reason="放弃控件未标定，本地锁局，未发出弃权")
        try:
            async with asyncio.timeout(max(0, plan.expires - self.clock())):
                await self._send(snap, plan)
            return plan
        except TimeoutError as exc:
            raise TaskError(
                "auction_io_timeout",
                "操作超时，停止且不重试",
                details={"committed": self.ledger.frozen},
            ) from exc
        finally:
            await self.io.release()

    async def _send(self, start: Snapshot, plan: Decision):
        current = start

        async def guard():
            await self.io.checkpoint()
            require(
                not self.paused
                and self.clock() < plan.expires
                and self.clock() - current.captured_at < MAX_FRAME_AGE
                and self.clock()
                < current.captured_at + current.seconds - self.permission.latency_p99 - 2,
                "已暂停、画面过期或剩余时间不足，取消后续输入",
            )

        async def read(phase, amount):
            nonlocal current
            new = await self.io.read()
            require(isinstance(new, Snapshot), "输入时已转场，停止报价")
            self._current(new)
            require(
                new.captured_at > current.captured_at
                and new.seconds <= current.seconds
                and new.phase == phase
                and new.amount == amount
                and (amount is None or money(new.amount))
                and replace(
                    new,
                    phase=start.phase,
                    amount=start.amount,
                    frame_id=start.frame_id,
                    captured_at=start.captured_at,
                    seconds=start.seconds,
                )
                == start,
                "轮次、资格、金额回读或盘面已变，停止操作",
            )
            current = new

        await guard()
        if plan.action == "use_instrument":
            await self.io.use_instrument()
            receipt = await self.io.read()
            require(
                isinstance(receipt, Snapshot) and receipt.round_no == start.round_no,
                "仪器回执缺失或已跨轮，禁止重用",
            )
            self._current(receipt)
            self.ledger.confirm_instrument(receipt)
            return
        if plan.action == "withdraw":
            self.ledger.mark(start.round_no, "reserved", "sent")
            await guard()
            await self.io.withdraw()
        else:
            await self.io.clear()
            await read("cleared", None)
            await guard()
            await self.io.enter(plan.bid)
            await read("editing", plan.bid)
            await guard()
            self.ledger.mark(start.round_no, "reserved", "sent")
            await guard()
            await self.io.submit()
        receipt = await self.io.read()
        if isinstance(receipt, Settlement):
            self.ledger.settle(receipt)
            return
        if receipt.phase == "confirmation" and plan.action == "bid":
            self._current(receipt)
            require(
                receipt.captured_at > current.captured_at
                and receipt.seconds <= current.seconds
                and money(receipt.amount)
                and receipt.amount == plan.bid
                and replace(
                    receipt,
                    phase=start.phase,
                    amount=start.amount,
                    frame_id=start.frame_id,
                    captured_at=start.captured_at,
                    seconds=start.seconds,
                )
                == start,
                "二次确认弹窗不匹配，停止操作",
            )
            current = receipt
            self.ledger.mark(start.round_no, "sent", "dialog")
            await guard()
            await self.io.confirm()
            receipt = await self.io.read()
            if isinstance(receipt, Settlement):
                self.ledger.settle(receipt)
                return
        if (
            plan.action == "bid"
            and receipt.phase == "bidding"
            and receipt.round_no == start.round_no + 1
            and receipt.match == start.match
        ):
            # A new board is not a receipt. Re-read it after releasing the old inputs.
            self._current(receipt)
            return
        self._current(receipt)
        require(
            receipt.round_no == start.round_no
            and receipt.captured_at > current.captured_at
            and receipt.phase == ("locked" if plan.action == "bid" else "out"),
            "未读到本轮本人回执，保留占位，禁止重发",
        )
        self.ledger.record(receipt)
