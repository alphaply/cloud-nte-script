"""Read-only observation and the separate, explicitly admitted execution path."""

import asyncio
import hashlib
import json
import time
from dataclasses import asdict

from cloud_nte.game.common.account_guard import stop_if_account_in_use
from cloud_nte.game.common.results import complete, skip
from cloud_nte.game.common.visual import TextHit, normalized_text, pixel_roi
from cloud_nte.game.modules.auction.config import HALLS, AuctionConfig
from cloud_nte.game.modules.auction.ledger import Entry, Ledger, require
from cloud_nte.game.modules.auction.strategy import Decision, base_price
from cloud_nte.game.modules.auction.submission import BidIO, Executor, Permission
from cloud_nte.game.modules.auction.vision import Sample, classify_pair, highlighted_seat
from cloud_nte.game.modules.daily.leisure import open_leisure
from cloud_nte.game.modules.daily.pearls import TITLE
from cloud_nte.runtime.browser import TaskError


async def read_reward_line(game, frame, hits):
    """The detector can omit a standalone zero. Re-read the entire labelled line."""
    words = [normalized_text(h.text) for h in hits]
    if (
        "竞拍结束" not in words
        or words.count("奖励金获取:") != 1
        or any(
            0.36 < hit.x < 0.64 and 0.90 < hit.y < 0.97 and any(c.isdigit() for c in hit.text)
            for hit in hits
        )
    ):
        return hits
    region = (800 / 1920, 991 / 1080, 312 / 1920, 43 / 1080)
    x, y, w, h = pixel_roi(region, frame.width, frame.height)
    text, score = await asyncio.to_thread(game.vision.text_line, frame.pixels[y : y + h, x : x + w])
    if normalized_text(text) != "奖励金获取:0" or score < 0.94:
        return hits
    return [
        TextHit(text, score, 0.5, 0.9375, region[2], region[3])
        if word == "奖励金获取:" and 0.45 < hit.x < 0.52 and 0.91 < hit.y < 0.96
        else hit
        for hit, word in zip(hits, words)
    ]


async def read_pair(game, *, save_trace=False):
    """Keep each OCR result with the exact capture used by the observer and replay."""
    samples = []
    trace = []
    stamp = time.time_ns()
    for index in range(2):
        if index:
            await asyncio.sleep(0.35)
        frame = await game.frame(fresh=True)
        hits = await game.texts()
        await stop_if_account_in_use(game, hits)
        hits = await read_reward_line(game, frame, hits)
        sample = Sample(
            frame.video_frames,
            frame.captured_at,
            hashlib.sha256(frame.data).hexdigest(),
            hits,
            highlighted_seat(frame) if any("竞拍第" in h.text for h in hits) else None,
        )
        samples.append(sample)
        if save_trace:
            filename = await game.capture_evidence(
                f"auction_{stamp}_{index}", required=True, frame=frame
            )
            trace.append(
                {
                    **asdict(sample),
                    "width": frame.width,
                    "height": frame.height,
                    "image": filename,
                }
            )
    path = None
    if save_trace:
        path = game.ctx.artifact_dir / f"auction_{stamp}.json"
        path.write_text(json.dumps(trace, ensure_ascii=False), encoding="utf-8")
    return classify_pair(*samples), samples, path


async def observe(game, settings: AuctionConfig, *, save_trace=False) -> dict:
    """Sample the current panel in place. Optional traces are local to inspection."""
    screen, _, path = await read_pair(game, save_trace=save_trace)
    limit = settings.spend_limit or 0
    details = {
        "observed_only": True,
        "spend_limit": limit,
        "matches": 0,
        "submitted": False,
        "observation": asdict(screen),
    }
    if screen.venue:
        details["entry_fee"] = HALLS[screen.venue].entry_fee
    if (
        screen.phase == "bidding"
        and screen.estimate is not None
        and screen.round_no != 6
        and screen.seconds > 2
    ):
        # This is a non-actionable preview. No verified seat, price grid or live fee ledger yet.
        base = base_price(screen.estimate)
        if screen.balance is not None:
            base = min(base, screen.balance)
        if screen.assets is not None:
            base = min(base, screen.assets)
        if base:
            details["suggested_bid"] = min(base, limit) if limit else base
        details["reason"] = "仅按可见估价试算，资格、费用及合法价格区间尚未标定，不提交"
    if path:
        details["trace"] = path.name
    game.ctx.emit(
        {
            "type": "task_phase",
            "message": details.get("reason", screen.reason),
            "details": {"phase": "auction_observe", "step": "auction", **details},
        }
    )
    return details


async def run_admitted(game, entry: Entry, io: BidIO, permission: Permission):
    """One match, from verified admission through a reconciled closing balance."""
    ctx = game.ctx
    require(
        ctx.expected_uid == entry.match.account and ctx.run_id == entry.run_id and ctx.artifact_dir,
        "账号、运行标识或持久目录不符",
    )
    ledger = Ledger(ctx.artifact_dir.parent / "auction.sqlite3", entry)
    executor = Executor(ledger, io, permission)
    try:
        async with asyncio.timeout(600):
            # A driver waits for meaningful changes, not repeated video refreshes.
            for _ in range(32):
                settled = ledger.state().get("settlement")
                if settled:
                    return complete(
                        "已核对竞拍结算和余额",
                        matches=1,
                        **{k: v for k, v in settled.items() if k != "receipt"},
                    )
                frame = await io.read()
                decision = await executor.handle(frame)
                if isinstance(decision, Decision):
                    ctx.emit(
                        {
                            "type": "task_phase",
                            "message": f"{frame.match.venue} · 第 {frame.round_no} 轮 · {decision.reason}",
                            "details": {
                                "step": "auction",
                                "phase": "auction_decision",
                                "round_no": frame.round_no,
                                "estimate": frame.estimate,
                                "committed": ledger.frozen,
                                "ev": frame.ev,
                                **asdict(decision),
                            },
                        }
                    )
                    if decision.action == "pause":
                        if (
                            ledger.frozen
                            and frame.phase == "bidding"
                            and not frame.history
                            and frame.round_no == ledger.state().get("round", 0) + 1
                        ):
                            # Wait for late own history. Never convert a new button
                            # or a fresh countdown into a positive acknowledgement.
                            continue
                        raise TaskError("auction_paused", decision.reason)
            raise TaskError("auction_unsettled", "未确认结算，停止后续对局")
    except TimeoutError as exc:
        raise TaskError(
            "auction_unsettled", "等待回执超时，不重试", details={"committed": ledger.frozen}
        ) from exc
    except TaskError as exc:
        exc.details.update(committed=ledger.frozen)
        raise
    finally:
        await io.release()


async def auction(game, config, *, entry=None, io=None, permission=Permission()):
    """Only offline tests supply a verified driver. The stock UI ends at the hall."""
    settings = config.auction
    if entry and io and settings.spend_limit and permission.ready:
        require(entry.limit == settings.spend_limit, "本次累计预算与账本不符")
        return await run_admitted(game, entry, io, permission)
    await game.frame(fresh=True)
    if await game.map_ready():
        await open_leisure(game, "即刻落槌")
        await game.wait_text("即刻落槌", TITLE)
    details = await observe(game, settings)
    screen = details["observation"]
    if screen["phase"] != "lobby":
        raise TaskError(
            "auction_state_unknown",
            f"未确认安全大厅，停止后续模块。{screen['reason']}",
            details=details,
        )
    return skip("已核对即刻落槌大厅。仅观察，未匹配、未出价", verified=True, **details)
