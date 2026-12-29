"""Admission, round execution, settlement and accounting for the three CN halls."""

import asyncio
import re
import time
from dataclasses import asdict
from itertools import count, islice
from types import SimpleNamespace

from cloud_nte.game.common.account_guard import NOTICE_REGION
from cloud_nte.game.common.results import complete, skip
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.game.modules.auction.config import (
    HALLS,
    LIVE_MODES,
    STRATEGY_FIELDS,
    VERSION,
    AuctionConfig,
)
from cloud_nte.game.modules.auction.controls import (
    PAID_BID_MARGIN,
    Controls,
    fill_price,
    fresh_pair,
    paid_bid_budget,
    paired_button,
)
from cloud_nte.game.modules.auction.evidence import (
    TARGET_PRICES,
    AuctionLog,
    confirmed_targets,
    settlement_targets,
    visible_gold,
    visible_red,
)
from cloud_nte.game.modules.auction.history import history_result, read_history
from cloud_nte.game.modules.auction.items import retained_tier_seven
from cloud_nte.game.modules.auction.ledger import STORAGE_WARNING, SessionBook, require
from cloud_nte.game.modules.auction.loadout import (
    TOOLS,
    choose_helper,
    choose_tool,
    prepare_kit,
    use_tool,
)
from cloud_nte.game.modules.auction.policy import fixed_offer, ruleset_for, spendable, stop_reason
from cloud_nte.game.modules.auction.sale import (
    EXIT,
    EXIT_LABEL,
    exit_seconds,
    inspect_loss,
    return_credit,
    sell_lot,
)
from cloud_nte.game.modules.auction.scan import BidTiming, inspect_bid, reset_grid
from cloud_nte.game.modules.auction.strategy import SEA_RATES
from cloud_nte.game.modules.auction.task import (
    check_notice,
    read_pair,
    unchanged,
    watch_dark_rank,
    watch_reveal,
)
from cloud_nte.game.modules.auction.templates import (
    board_controls_visible,
    read_crop,
    skip_animation_visible,
)
from cloud_nte.game.modules.auction.vision import (
    BLOCKED,
    can_skip_animation,
    classify,
    classify_pair,
    high_bid_amount,
    loss_wallet,
    matching_badge,
    modal_only,
    partial_admission,
    revealed_rivals,
    same_admission,
    unique_hit,
)
from cloud_nte.game.modules.auction.warehouse import (
    CLOSE_WAREHOUSE,
    MAX_CLOSE_RETRIES,
    WarehouseFrameWait,
    ensure_space,
)
from cloud_nte.game.modules.auction.xiaozhi import XiaozhiMarket
from cloud_nte.game.modules.daily.pearls import ASSETS, claim_lobby_income
from cloud_nte.runtime.browser import TaskError
from cloud_nte.runtime.vision import Vision

CONFIRM = (0.55, 0.63, 0.11, 0.06)
CANCEL = (0.34, 0.63, 0.11, 0.06)
WAREHOUSE_CHECK_WINS = 3
MAX_HIGH_BID_CLICKS = 3
MAX_ADMISSION_CLICKS = 3


def _blocked_labels(pair):
    labels = []
    for sample in pair:
        matches = [m[0] for h in sample.hits for m in BLOCKED.finditer(normalized_text(h.text))]
        if matches and classify(sample.hits).phase != "withdrawal":
            labels.extend(matches)
    return labels


def _warning_ready(pair):
    """Both labels must have settled on the active right-hand button row."""
    if not all(sample.warning_button for sample in pair):
        return False
    for label, x in (("取消", 0.396), ("确认", 0.604)):
        region = (x - 0.02, 0.650, 0.04, 0.018)
        a, b = (unique_hit(s.hits, region, label, minimum=0.90) for s in pair)
        if not a or not b or abs(a.x - b.x) >= 0.006 or abs(a.y - b.y) >= 0.006:
            return False
    return True


def _settlement_intro(pair, pending):
    """Identify an early transition for passive waiting only."""
    first, second = pair
    if (
        first.cropped
        and not second.cropped
        and second.numbers == {}
        and matching_badge(first.hits, pending)
    ):
        return "badge_to_card"
    if all(unique_hit(s.hits, (0.46, 0.48, 0.12, 0.065), "最终成交价") for s in pair):
        return "center_price"
    return None


class AuctionSession:
    def __init__(self, game, settings: AuctionConfig):
        self.game, self.settings = game, settings
        self.controls = Controls(game)
        self.book = SessionBook(game.ctx)
        self.market = None
        self.log = AuctionLog(game.ctx, settings)
        self.grid_dir = None
        self.bid_grids = ()
        self.settlement_grids = ()
        self.bid_scroll = 0
        self.bid_timing = BidTiming()
        self.inspect_hidden = False
        self.end_panel = None
        self.animation_skipped = False
        self.receipts = []
        self.spent = 0
        self.warehouse_credit = 0
        self.showcase_credit = 0
        self.income_paused = False
        self.started = time.monotonic()
        self.wins = self.match_cash = self.income = 0
        self.storage_notice = False
        self.submitted = False
        self.pending = 0
        self.paid = settings.mode in LIVE_MODES
        self.venue = settings.hall
        self.ticket = HALLS[self.venue].entry_fee
        self.refill = self.reds = 0
        self.consumed = []
        self.pending_tool = None
        self.available = set()
        self.last_phase = None
        self.entered_at = None

    @property
    def bidding(self):
        """Use the verified keypad and sale path for opt-in free-hall bids too."""
        return self.paid or bool(self.settings.dividend_bid)

    def report(self, message, **details):
        self.game.ctx.emit(
            {
                "type": "task_phase",
                "message": message,
                "details": {
                    "step": "auction",
                    "phase": "auction_session",
                    "mode": self.settings.mode,
                    "matches": len(self.receipts),
                    **details,
                },
            }
        )

    async def read(
        self,
        *,
        keypad=False,
        settling=False,
        scene=None,
        retries=None,
        fee_preview=False,
        warehouse_wait=None,
    ):
        started = time.monotonic()
        grids = [] if self.grid_dir is not None or self.bidding else None
        # Passive transitions share their outer poll budget. Settlement is
        # bounded by the enclosing timeout and six consecutive reads.
        # Allow four passive rechecks by default. Amount echoes never retry.
        if retries is None:
            retries = iter(range(5 if settling else 4))
        discarded = 0
        pause = 0.4
        notice_pair = None
        while True:
            screen, pair, _ = await read_pair(
                self.game, keypad=keypad, scene=None if notice_pair else scene, grids=grids
            )
            if warehouse_wait is not None:
                warehouse_wait.check_lobby(pair)
            if labels := _blocked_labels(pair):
                # Record only matched veto words, never player names or message contents.
                self.log.write("blocked_read", stage=scene or screen.phase, labels=labels)
                require(
                    not notice_pair
                    and scene in {"reveal", "dark"}
                    and self.last_phase == "waiting"
                    and self.pending
                    and len(labels) == 1
                    and not labels[0].startswith("确认"),
                    "检测到网络提示或消费、确认弹窗，停止操作",
                )
                # After submission only, discard a one-frame network hint. A
                # clean new full pair may resume observation, never a modal.
                self.controls.accept(pair)
                notice_pair = pair
                if grids is not None:
                    grids.clear()
                await asyncio.sleep(0.4)
                continue
            if notice_pair:
                require(
                    screen.phase in {"waiting", "revealed", "ranked", "settlement", "lobby"}
                    and all(type(s.video_frames) is int for s in pair)
                    and fresh_pair(notice_pair, pair),
                    "网络提示后未重新核实揭价或结算，停止操作",
                )
            if fee_preview:
                first, last = (s.video_frames for s in pair)
                previous = self.controls.last_sample
                floor = max(
                    discarded, self.controls.last_input, previous.video_frames if previous else 0
                )
                counts = f"门票预览帧 {first} → {last}，下限 {floor}"
                require(
                    type(first) is int
                    and type(last) is int
                    and 0 < first <= last
                    and first >= floor,
                    f"{counts}，视频帧计数缺失或倒退，未确认扣款",
                )
                self.report(counts, preview_frames=[first, last], frame_floor=floor)
            if discarded:
                require(
                    (pair[0].video_frames or 0) >= discarded,
                    "视频帧计数倒退，停止操作",
                )
            if (
                scene == "echo"
                or (
                    pair[0].video_frames == pair[1].video_frames
                    and pair[0].digest == pair[1].digest
                    and type(pair[0].video_frames) is int
                    and pair[0].video_frames > max(self.controls.last_input, discarded)
                    and (
                        not self.controls.last_sample
                        or pair[0].video_frames > self.controls.last_sample.video_frames
                    )
                    and screen.phase
                    in {
                        "lobby",
                        "venues",
                        "admission",
                        "bid_warning",
                        "settlement",
                        "withdrawal",
                        "intro",
                    }
                )
                or screen.phase == "blocked"
                or not self.controls.stalled(
                    pair, warehouse_wait.floor if warehouse_wait is not None else discarded
                )
            ):
                break
            for sample in pair:
                panel = classify(sample.hits)
                require(panel.phase != "blocked", panel.reason)
            if warehouse_wait is not None:
                reason = (
                    "双帧计数持平"
                    if pair[0].video_frames == pair[1].video_frames
                    else "首帧与上次输入或采样持平"
                )
                await warehouse_wait.pause(pair, reason)
                if grids is not None:
                    grids.clear()
                continue
            if fee_preview:
                attempt = next(retries, None)
                require(attempt is not None, f"{counts}，视频未连续推进，停止操作")
                self.report(f"{counts}，计数持平，仅被动复读第 {attempt} 次")
            else:
                require(next(retries, None) is not None, "视频未连续推进，停止操作")
            discarded = pair[-1].video_frames
            self.log.write(
                "stalled_pair",
                stage=scene or screen.phase,
                frames=[s.video_frames for s in pair],
                last_input=self.controls.last_input,
            )
            await asyncio.sleep(pause)
            pause = min(1.2, pause * 2)
            if grids is not None:
                grids.clear()
        self.controls.accept(pair)
        if screen.phase == "bidding":
            self.bid_timing.observe_board(time.monotonic() - started)
        self.bid_grids = tuple(grids) if self.paid and screen.phase == "bidding" else ()
        self.settlement_grids = (
            tuple(grids) if self.bidding and screen.phase == "settlement" else ()
        )
        if self.grid_dir is not None:
            self.log.save_grids(self.grid_dir, screen, pair, grids)
        self.log.panel(screen, pair)
        if self.log.debug:
            stage = "keypad" if keypad else "settlement" if settling else scene or screen.phase
            self.log.timing(stage, screen, pair, time.monotonic() - started)
            if self.log.index and stage in (
                "effect",
                "keypad",
                "instrument",
                "board",
                "dark",
                "reveal",
            ):
                self.log.write(
                    "paired_read",
                    stage=stage,
                    phase=screen.phase,
                    round_no=screen.round_no,
                    reason=screen.reason if screen.phase == "unknown" else None,
                    seconds=screen.seconds,
                    age_ms=round((time.monotonic() - pair[-1].captured_at) * 1000),
                    elapsed_ms=round((time.monotonic() - started) * 1000),
                    cropped=[s.cropped for s in pair],
                    digits=[s.numbers for s in pair],
                    badge_matches=(
                        [matching_badge(s.hits, self.pending) for s in pair]
                        if self.pending and stage in {"reveal", "dark"}
                        else None
                    ),
                )
        self.last_phase = screen.phase
        return screen, pair

    async def read_keypad(self):
        echo = self.last_phase == "cleared"
        screen, pair = await self.read(keypad=True, scene="echo" if echo else None)
        # read_pair discards a local echo without independent amount glyphs.
        # Read one new local pair, keeping any actual prior reading as a veto.
        if (
            echo
            and screen.phase == "unknown"
            and all(
                s.cropped
                and s.numbers
                and s.numbers.get("wallet")
                and s.numbers.get("estimate") is not None
                for s in pair
            )
            and any(not s.hits and not s.numbers.get("amount") for s in pair)
        ):
            previous = pair
            self.log.write("keypad_echo_recheck", frames=[s.video_frames for s in previous])
            screen, pair = await self.read(keypad=True, scene="echo")
            require(
                screen.phase == "editing"
                and fresh_pair(previous, pair)
                and all(
                    s.cropped and (s.numbers or {}).get("amount") == screen.entered for s in pair
                )
                and all(
                    s.numbers["wallet"] == screen.assets
                    and s.numbers.get("estimate") == screen.estimate
                    and s.numbers.get("amount", screen.entered) == screen.entered
                    and (not s.hits or classify_pair(s, pair[-1]) == screen)
                    for s in previous
                ),
                "键盘金额字形缺读后未核实同一报价，未重复输入",
            )
        if screen.phase == "bidding":
            left = max(0, screen.seconds + pair[-1].captured_at - time.monotonic())
            self.report(f"第 {screen.round_no} 轮 · 仍在竞拍盘面，键盘未打开，剩余约 {left:.0f} 秒")
        return screen, pair

    async def _probe_loading_footer(self):
        """An early loading mark can save a full pair on a near-static stream."""
        await asyncio.sleep(0.45)
        frame = await self.game.frame(fresh=True)
        if (
            frame.stale
            or frame.after_interruption
            or frame.pixels is None
            or not frame.video_frames
        ):
            return False
        require(
            frame.video_frames >= self.controls.last_input, "返厅加载期间视频帧计数倒退，停止操作"
        )
        # Wide margins around 0% decode as spaces on dark illustrations.
        # Keep the entire 100% label at the calibrated 540p scale.
        text, score = await asyncio.to_thread(
            read_crop, frame, self.game.vision, (874, 489, 929, 515), canonical=True
        )
        return bool(
            score >= 0.90
            and re.fullmatch(r"(?:100|\d{1,2})%", normalized_text(text))
            and await check_notice(self.game, frame, None)
        )

    async def _wait_return_loading(self, *, early=False):
        """Watch the static loading illustration. Only a new full pair can close a lot."""
        first = self.game.current
        started = time.monotonic()
        previous = first.video_frames
        repeats = 0
        # The progress mark can stay at 100% for several seconds. Ignore the
        # animated footer, but leave immediately on a notice or scene change.
        for probe in range(1, 11):
            await asyncio.sleep(1.4 if probe <= 4 else 0.6)
            frame = await self.game.frame(fresh=True)
            if (
                frame.stale
                or frame.after_interruption
                or frame.pixels is None
                or frame.video_frames is None
            ):
                break
            require(
                frame.video_frames >= previous,
                "返厅加载期间视频帧计数倒退，停止操作",
            )
            repeats += frame.video_frames == previous
            previous = frame.video_frames
            if not await check_notice(self.game, frame, first) or not unchanged(
                frame, first, (0.04, 0.08, 0.88, 0.65)
            ):
                break
        self.log.write(
            "return_loading",
            early=early,
            probes=probe,
            repeated_frames=repeats,
            elapsed_ms=round((time.monotonic() - started) * 1000),
        )

    async def lobby(
        self,
        *,
        venue=None,
        assets=None,
        attempts=3,
        after_exit=False,
        exit_card=None,
        sale=None,
        warehouse_return=False,
        observed=None,
        selected_card=None,
    ):
        transient = after_exit
        watch_loading = after_exit and assets is not None
        if (
            watch_loading
            and exit_card is not None
            and observed is None
            and isinstance(getattr(self.game, "vision", None), Vision)
            and await self._probe_loading_footer()
        ):
            watch_loading = False
            await self._wait_return_loading(early=True)
        previous_card = None
        credit = 0
        # Keep the passive transition budget even if a close click is lost.
        close_retries = MAX_CLOSE_RETRIES if warehouse_return else 0
        polls = iter(range(attempts + (2 if exit_card else 0) + close_retries))
        # Stalls share a separate finite allowance only on a warehouse exit.
        wait = WarehouseFrameWait(self, "返厅") if warehouse_return else None
        for _ in polls:
            if observed is None:
                hall, pair = await self.read(retries=polls, warehouse_wait=wait)
            else:
                # Reuse the first post-confirmation pair, including any balance conflict.
                (hall, pair), observed = observed, None
            if warehouse_return and hall.phase == "warehouse":
                # read() rejects notices, stale pairs and frame resets. Only
                # the X can be repeated, never the last sale or income claim.
                if hall.assets is not None and assets is not None:
                    require(hall.assets == assets, "仓库返厅前资产发生变化，停止操作")
                    if close_retries:
                        close_retries -= 1
                        self.report(
                            f"仓库主页仍在，补点关闭第 {MAX_CLOSE_RETRIES - close_retries} 次"
                        )
                        await self.controls.tap(*CLOSE_WAREHOUSE, deliberate=True, settle=1.1)
                        continue
                await asyncio.sleep(0.4)
                continue
            if selected_card is not None:
                original, region = selected_card
                selected_card = None
                if hall.phase == "venues" and fresh_pair(
                    original, pair, after_input=self.controls.last_input
                ):
                    self.report(f"会场选择页仍在，补点一次{venue}")
                    await self.controls.button(pair, region, venue, deliberate=True, settle=1.3)
                    continue
            if hall != exit_card:
                exit_card = None
            if hall.phase == "storage_notice":
                self.storage_notice = True
                self.report(hall.reason)
                await asyncio.sleep(0.6)
                continue
            if hall.phase == "lobby":
                # A wallet drop can change the selected venue on exit. Reconcile
                # this lot at its original venue before choosing the next one.
                settling = after_exit and assets is not None
                require(
                    hall.venue in HALLS
                    and hall.assets is not None
                    and (settling or venue is None or hall.venue == venue)
                    and (assets is None or hall.assets == assets),
                    "未核对会场和资产，停止匹配",
                )
                if settling and hall.venue != self.venue:
                    self.report(
                        f"退厅已切至{hall.venue}，余额 {hall.assets:,} 对平，按{self.venue}核账"
                    )
                if credit:
                    # A receipt gives a value, not the identities or count of retained pieces.
                    partial = credit < sale["red_value"]
                    sale.update(
                        return_credit=credit,
                        sold=sale["sold"] + credit,
                        sale_policy="partial_red" if partial else "converted_all",
                        red_acquired=None if partial else 0,
                        red_minimum=0,
                    )
                return hall, pair
            if after_exit and hall.phase == "unknown" and (extra := return_credit(pair)):
                self.log.write("return_credit", amount=extra, expected=assets)
                require(
                    not credit
                    and venue == self.venue
                    and assets is not None
                    and sale
                    and sale["sale_policy"] == "keep_red"
                    and extra <= sale["red_value"]
                    and self.book.pending_sale_balance(
                        self.game.ctx.run_id, extra, ordinal=self.log.index
                    )
                    == assets + extra,
                    f"退厅额外回款 {extra:,} 未能对应本局留红，停止匹配并保留待核账记录",
                )
                # Only dismiss a new isolated receipt once. Verify its exact effect
                # on a fresh pair of lobby frames before changing sale or inventory.
                credit = extra
                assets += credit
                await self.controls.tap(0.5, 0.76, settle=1.3)
                continue
            # A fading sale label or moving exchange shortcut can survive the
            # first pair after Exit. Observe once more, never repeat Exit or sale.
            if (
                transient
                and venue is not None
                and assets is not None
                and hall.phase == "blocked"
                and hall.reason == "存在额外交易控件，停止操作"
            ):
                transient = False
                await asyncio.sleep(0.6)
                continue
            # The bottom bar is drawn before hall/asset labels during return.
            # No input until a new pair confirms the full lobby.
            require(
                hall.phase in {"unknown", "settlement"}
                or hall.reason == "未确认大厅，存在兑换入口，停止操作",
                f"未返回安全大厅。{hall.reason}",
            )
            if (
                watch_loading
                and hall.phase == "unknown"
                and isinstance(getattr(self.game, "vision", None), Vision)
                and unique_hit(pair[-1].hits, (0.90, 0.90, 0.08, 0.06), r"(?:100|\d{1,2})%")
            ):
                watch_loading = False
                await self._wait_return_loading()
                continue
            # Exit can miss. Only two consecutive fresh reads of the exact
            # card that was clicked may authorize a second timed Exit.
            pause = 0.38
            if (
                after_exit
                and hall.phase == "settlement"
                and hall == previous_card
                and hall.sale_price is not None
                and hall.actual_value
                and hall.assets == assets
                and assets is not None
            ):
                try:
                    remaining = exit_seconds(pair)
                except TaskError:
                    pass  # Missing/short timer gives no authority for extra input.
                else:
                    if exit_card is not None:
                        exit_card = None
                        await self.controls.leave_card()
                        await self.controls.button(
                            pair, EXIT, EXIT_LABEL, minimum=0.90, deliberate=True
                        )
                        self.report(f"原结算卡仍在，剩余 {remaining} 秒，已补点一次退出")
                        previous_card = None
                        continue
                    pause = min(15, remaining - 3)
            previous_card = hall if hall.phase == "settlement" else None
            await asyncio.sleep(pause)
        raise TaskError("auction_state_unknown", "等待大厅超时，停止操作，不重新匹配")

    async def collect_income(self, hall):
        """Keep exhibition income separate from both auction results and stock sales."""
        self.report(f"开局前余额 {hall.assets:,}，正在核对展览柜收益")
        try:
            result = await claim_lobby_income(self.game, expected_assets=hall.assets)
        except TaskError as error:
            if error.code not in {
                "pearl_amount_unreadable",
                "pearl_balance_unconfirmed",
                "pearl_panel_unconfirmed",
                "pearl_reward_unconfirmed",
                "game_page_not_recognized",
                "reward_popup_not_closed",
            }:
                raise
            # Never replay an uncertain claim. Only a fresh paired lobby read
            # may resume the auction; unknown screens and debits still stop it.
            submitted = bool(error.details.get("claim_submitted"))
            current, pair = await self.lobby(assets=None if submitted else hall.assets)
            change = current.assets - hall.assets
            require(change >= 0, "展柜领取后余额减少，停止匹配并保留现场")
            self.income_paused = submitted
            self.showcase_credit += change
            self.report(
                f"展柜回执未核实，已复核大厅余额 {current.assets:,}（{change:+,}），继续检查入场条件",
                claim_submitted=submitted,
                balance_change=change,
                assets=current.assets,
            )
            return current, pair
        credit = result.details.get("pearls_claimed", 0)
        hall, pair = await self.lobby(assets=hall.assets + credit)
        self.showcase_credit += credit
        self.report(
            f"展览柜到账 +{credit:,}，已核对大厅余额 {hall.assets:,}" if credit else result.message,
            pearls_claimed=credit,
            verified_by=result.details.get("verified_by"),
            assets=hall.assets,
        )
        return hall, pair

    async def select(self, hall, pair, venue):
        if hall.venue == venue:
            return hall, pair
        selector = (0.87, 0.60, 0.09, 0.07)
        await self.controls.button(pair, selector, "选择会场", deliberate=True)
        previous = None
        reopened = False
        # After a warehouse return one pair may still show the transition.
        # Reopen once only after two consecutive unchanged full lobbies.
        for attempt in range(5):
            cards, pair = await self.read()
            if cards.phase != "unknown" and cards != hall:
                break
            if not reopened and attempt < 4 and hall.phase == "lobby" and previous == cards == hall:
                await self.controls.button(pair, selector, "选择会场", deliberate=True)
                reopened = True
            elif attempt < 4:
                await asyncio.sleep(0.4)
            previous = cards
        require(cards.phase == "venues", "未确认三张会场卡片")
        x = {"海贝场": 0.24, "珊瑚场": 0.50, "真珠场": 0.76}[venue]
        region = (x - 0.05, 0.71, 0.10, 0.06)
        await self.controls.button(pair, region, venue, settle=1.3)
        return await self.lobby(venue=venue, assets=hall.assets, selected_card=(pair, region))

    async def cancel_unpaid_prompt(self, recovery, started):
        """Cancel only the same unaccepted fee prompt. Never press confirm here."""
        from datetime import datetime, timedelta, timezone

        index, opening, actions, evidence = recovery
        require(
            self.paid
            and actions.keys() <= {"refill", "admission"}
            and evidence == {"amount": self.ticket, "venue": self.venue}
            and 0 < time.time() - started < 420,
            "原门票或诊断时间未核对",
        )
        for _ in range(2):
            prompt, pair = await self.read()
            require(
                prompt.phase == "admission"
                and prompt.quoted_fee == self.ticket
                and all(modal_only(s.hits) for s in pair),
                "原入场提示未持续显示，不操作",
            )
        require(self.book.pending_unbid() == recovery, "入场操作已变化")
        self.log.write("cancel_prompt_intent", entry_fee=self.ticket)
        await self.controls.button(pair, (0.34, 0.63, 0.11, 0.06), "取消", deliberate=True)
        wallet = opening - actions.get("refill", 0)
        hall, pair = await self.lobby(venue=self.venue, assets=wallet)
        details = await read_history(self.game, confirmed=(hall, pair))
        records = details["observation"]["records"]
        require(
            details["lobby_restored"]
            and details["venue"] == self.venue
            and details["assets"] == wallet
            and records,
            "取消后未核实原会场和余额",
        )
        latest = datetime.strptime(records[0]["record_time"], "%Y-%m-%d %H:%M:%S")
        require(
            latest.replace(tzinfo=timezone(timedelta(hours=8))).timestamp() < started - 3,
            "取消后存在新战绩，保留原记录",
        )
        self.book.cancel_admission(recovery, self.venue, wallet)
        self.log.write("admission_cancelled", assets=wallet, latest=records[0]["record_time"])
        return {"cancelled": True, "assets": wallet, "ordinal": index}

    async def _probe_opening_board(self, preview=None):
        """Watch lightweight template probes until Round 1 controls render.

        Avoids stalling low-CPU hosts in 8-14s full-screen OCR loops during
        matching and opening animations. Never authorizes an input directly;
        join() still performs the full paired board read afterward. Only the
        very first probe can report a lingering fee dialog. Once the background
        starts changing we can wait for a board, never confirm a fee again.
        """
        if not isinstance(getattr(self.game, "vision", None), Vision):
            return
        started = time.monotonic()
        last_notice = None
        last_title_check = started
        last_vf = None
        last_vf_at = started
        while time.monotonic() - started < 20:
            frame = await self.game.frame(fresh=True)
            if frame.pixels is None:
                return
            if board_controls_visible(frame):
                return
            if (
                preview is not None
                and last_vf is None
                and unchanged(frame, preview, (0.32, 0.475, 0.36, 0.055))
            ):
                return "admission"
            now = time.monotonic()
            if frame.video_frames != last_vf:
                last_vf, last_vf_at = frame.video_frames, now
            elif now - last_vf_at >= 6:
                return
            if last_notice is None or not unchanged(frame, last_notice, NOTICE_REGION):
                if not await check_notice(self.game, frame, None):
                    return
                last_notice = frame
            if now - last_title_check >= 3:
                last_title_check = now
                text, score = await asyncio.to_thread(
                    read_crop, frame, self.game.vision, (432, 448, 528, 482)
                )
                if score >= 0.85 and normalized_text(text) == "进入游戏":
                    return
            await asyncio.sleep(0.35)

    async def _probe_post_reveal(self, round_no=None, *, limit=5.0):
        """Wait for the next board or skip button, never authorize input from a probe."""
        if not (self.bidding and isinstance(getattr(self.game, "vision", None), Vision)):
            return None
        if round_no is not None and round_no >= 5:
            limit = min(limit, 3.5)
        started = time.monotonic()
        last_notice = None
        last_vf = None
        last_vf_at = started
        while time.monotonic() - started < limit:
            frame = await self.game.frame(fresh=True)
            if frame.stale or frame.pixels is None:
                return None
            if round_no is not None and board_controls_visible(frame):
                return "board"
            if skip_animation_visible(frame):
                return "reveal"
            now = time.monotonic()
            if frame.video_frames != last_vf:
                last_vf, last_vf_at = frame.video_frames, now
            elif now - last_vf_at >= 3:
                return None
            if last_notice is None or not unchanged(frame, last_notice, NOTICE_REGION):
                if not await check_notice(self.game, frame, None):
                    return "reveal"
                last_notice = frame
            await asyncio.sleep(0.35)
        return None

    async def join(self, hall, pair, index):
        require(
            hall.venue == self.venue and hall.assets >= HALLS[self.venue].minimum_assets,
            "未确认所选会场或资产不足",
        )
        if self.paid:
            require(
                spendable(self.settings, hall.assets, self.spent) > self.ticket,
                "付款后余额或支出额度不足",
            )
        start = (0.76, 0.89, 0.21, 0.065)
        await self.controls.button(pair, start, "开始匹配", deliberate=self.bidding)
        # Share a single passive budget across the paid preview, including
        # any button-motion recheck. Never extend it past the reservation.
        preview_retries = iter(range(1, 4))

        async def read_preview():
            for attempt in range(3):
                if self.paid:
                    view, samples = await self.read(fee_preview=True, retries=preview_retries)
                else:
                    view, samples = await self.read()
                loading = (
                    self.paid
                    and view.phase == "blocked"
                    and all(partial_admission(s.hits, self.ticket) for s in samples)
                )
                if (view.phase != "unknown" and not loading) or attempt == 2:
                    return view, samples
                await asyncio.sleep(0.4)

        prompt, pair = await read_preview()
        if self.bidding and prompt == hall:
            # Only reopen the fee preview after two new, identical lobby pairs.
            # No admission has been reserved or confirmed at this point.
            prompt, pair = await read_preview()
            if prompt == hall:
                self.log.write("preview_retry", venue=hall.venue, assets=hall.assets)
                await self.controls.button(pair, start, "开始匹配", deliberate=True)
                prompt, pair = await read_preview()
        # A fee preview can still be moving. Re-read once before reserving.
        for retry in (False, True):
            require(
                prompt.phase == "admission"
                and prompt.quoted_fee == self.ticket
                and len(pair) == 2
                and all(modal_only(sample.hits) for sample in pair),
                "未核实入场提示和所选会场的门票，未确认扣款",
            )
            if paired_button(pair, CONFIRM, "确认", allow_motion=self.paid and not retry):
                break
            prompt, pair = await read_preview()
        self.book.admit(index, hall.assets, self.ticket)
        if self.paid:
            self.book.action(index, "admission", hall.assets, self.ticket, venue=self.venue)
        self.log.write(
            "admission", venue=hall.venue, assets=hall.assets, entry_fee=prompt.quoted_fee
        )
        self.end_panel = None
        self.animation_skipped = False
        self.bid_scroll = 0
        self.entered_at = time.time()
        self.report(f"{self.venue} · 第 {index} 局 · 入场费 {self.ticket:,}")
        # Reserve once, outside the loop. Never click 开始匹配 again after this point.
        # The free hall can miss the same confirm tap as a paid hall. Only
        # the first probe may identify the original, still-unpaid prompt.
        preview = getattr(self.game, "current", None)
        if self.paid:
            await asyncio.sleep(0.25)  # Let the newly rendered confirm row settle.
        clicks = 0
        confirm = True
        polls = iter(range(30))
        for _ in polls:
            check_fee = False
            if confirm:
                previous = pair
                await self.controls.button(pair, CONFIRM, "确认", deliberate=True)
                clicks += 1
                await asyncio.sleep(3.5 if self.paid else 4)
                probe = await self._probe_opening_board(preview)
                check_fee = preview is None or probe == "admission"
                confirm = False
            board, pair = await self.read(
                scene=None if check_fee and preview is not None else "board",
                retries=islice(polls, 5),
            )
            if check_fee and board.phase == "admission":
                # The wallet is blurred behind the modal. Compare it to the original
                # preview as well as checking any readable amounts on both frames.
                require(
                    board.quoted_fee == self.ticket
                    and all(same_admission(s, self.ticket, hall.venue, hall.assets) for s in pair)
                    and (preview is None or unchanged(self.game.current, preview, ASSETS))
                    and fresh_pair(previous, pair, after_input=self.controls.last_input),
                    "原门票提示、会场或余额已变化，不重复确认",
                )
                require(clicks < MAX_ADMISSION_CLICKS, "原门票提示持续未退出，保留待核账记录")
                paired_button(pair, (0.34, 0.63, 0.11, 0.06), "取消")
                paired_button(pair, CONFIRM, "确认")
                self.report(f"原入场费提示仍在，金额 {self.ticket:,}，补点确认第 {clicks} 次")
                confirm = True
                continue
            if board.phase == "bidding":
                require(
                    board.round_no == 1
                    and board.lot
                    and board.field
                    and board.seat_no
                    and board.assets == hall.assets - self.ticket,
                    "未核对首轮拍品、席位或资产",
                )
                self.spent += self.ticket
                return board, pair
            require(
                board.phase in {"matching", "unknown", "lobby", "intro"},
                f"未确认首轮，不重复匹配。{board.reason}",
            )
            await asyncio.sleep(0.45)
        raise TaskError("auction_unconfirmed", "未等到首轮，不重复匹配")

    async def withdraw(self, board, pair):
        deadline = pair[-1].captured_at + board.seconds - 4
        self.report(f"第 {board.round_no} 轮 · 放弃本局，留场核对结算")
        await self.controls.button(pair, (0.69, 0.90, 0.13, 0.065), "放弃", deadline=deadline - 7)
        prompt, pair = await self.read()
        require(prompt.phase == "withdrawal", "未确认放弃本局的专用提示，不点确认")
        await self.controls.button(pair, CONFIRM, "确认", deadline=deadline)
        self.log.rounds[board.round_no]["withdraw_sent"] = True
        self.log.write("withdraw_sent", round_no=board.round_no)

    async def wait_for_intel(self, board, pair):
        """The CN round header changes before the assistant's reveal updates the price."""
        now = time.monotonic()
        remaining = pair[-1].captured_at + board.seconds - now
        if board.field == "紧迫危机":
            # In two short R3s the estimate rose twice, first on the empty
            # keypad and again while typing. Let the first reveal land here.
            previous = self.log.rounds.get(2, {})
            if not (
                self.settings.xiaozhi_red
                and board.round_no == 3
                and previous.get("verified")
                and not previous.get("late_verified")
                and previous.get("estimate") == board.estimate
                and 17 <= remaining <= 20
                and 0 < now - pair[0].captured_at <= 2
                and all(s.cropped for s in pair)
            ):
                return board, pair
            delay = min(3, remaining - 15)
        elif board.seconds > 40:
            # A normal round starts with 47–50s and can still be animating
            # at 42s. Even a slow first read needs a post-animation pair.
            delay = max(0, min(8, remaining - 39))
        else:
            return board, pair
        await asyncio.sleep(delay)
        for _ in range(3):
            current, fresh = await self.read(scene="board")
            if current.phase == "unknown":
                continue
            if current.phase == "settlement":
                self.end_panel = current, fresh
                break
            if current.phase != "bidding":
                break
            require(
                (current.round_no, current.assets, current.seat_no, current.lot, current.field)
                == (board.round_no, board.assets, board.seat_no, board.lot, board.field)
                and current.seconds <= board.seconds,
                "等待情报时席位、轮次或资产变化，停止出价",
            )
            if current.seconds <= 40:
                return current, fresh
        return None

    def timed_tool(self, board, pair, reds):
        if self.pending_tool:
            return None
        if board.round_no == 2 and self.settings.red_scout:
            first = self.log.rounds.get(1, {})
            if not first.get("verified") or not first.get("bid") or first.get("targets"):
                return None
            # Round two starts at the top. A verified red lower down can
            # justify scouting, but never add it to the new round's count.
            if reds == 0 and first.get("scanned_rows") and first.get("visible_red"):
                reds = first["visible_red"]
        tool = choose_tool(self.settings, board, reds, self.available, consumed=self.consumed)
        if tool:
            now = time.monotonic()
            elapsed = now - pair[0].captured_at
            left = board.seconds - (now - pair[1].captured_at)
            # Two list reads and the resulting board. use_tool rechecks the
            # actual clock before consuming anything. Never borrow bid time.
            need = self.bid_timing.tool_need(elapsed)
            if left < need:
                if board.seconds <= 40:  # Earlier panels will be updated after the reveal.
                    self.report(
                        f"第 {board.round_no} 轮 · 剩余 {left:.1f} 秒，仪器和报价需 {need:.1f} 秒，"
                        "保留仪器，优先报价"
                    )
                return None
        return tool

    async def play(self, index, opening, pair, starting):
        """Advance only on our exact revealed bid followed by the next live panel."""
        board = opening
        bids = []
        while True:
            # Use the first actionable pair, never a wall clock or a game timer
            # tick, as the origin for per-round processing latency.
            began = pair[0].captured_at
            ready_at = time.monotonic()
            timing = {"read": round(1000 * max(0, ready_at - began))}
            if self.bidding:
                self.log.rounds[board.round_no]["timing_ms"] = timing
            reds = visible_red(pair)
            tool = self.timed_tool(board, pair, reds)
            if not tool and self.paid and (
                board.seconds > 40 or (board.field == "紧迫危机" and board.round_no == 3)
            ):
                ready = await self.wait_for_intel(board, pair)
                timing["intel"] = round(1000 * (time.monotonic() - ready_at))
                if not ready:
                    self.log.rounds[board.round_no]["reason"] = "等待情报后未核实该轮盘面"
                    break
                board, pair = ready
                reds = visible_red(pair)
                # The assistant may have uncovered the first red since the
                # initial zero count. No list was opened on this path.
                tool = self.timed_tool(board, pair, reds)
            if tool:
                if self.settings.red_scout:
                    if board.round_no == 2 and reds == 0:
                        self.report("第 2 轮 · 首屏未见红品，依据首轮滚动结果选择品鉴仪")
                    self.log.rounds[board.round_no].update(
                        before_tool_red=reds, before_tool_estimate=board.estimate
                    )
                tool_start = time.monotonic()
                used = await use_tool(self, index, board, pair, tool)
                timing["tool"] = round(1000 * (time.monotonic() - tool_start))
                if not used:
                    self.log.rounds[board.round_no]["reason"] = "仪器操作后未及时确认盘面"
                    self.report("仪器操作后未核实原轮盘面，停止本局出价，等待结算核对库存")
                    break
                board, pair = used
                if tool in self.consumed:
                    self.bid_timing.tools.append(timing["tool"] / 1000)
                reds = visible_red(pair)
            turn = self.log.rounds[board.round_no]
            if self.paid:
                if tool:
                    turn["after_tool_red"] = reds
                scan_start = time.monotonic()
                inspected = await inspect_bid(
                    self, board, pair, keepsakes=self.settings.xiaozhi_red
                )
                timing["scan"] = round(1000 * (time.monotonic() - scan_start))
                if inspected is None:
                    turn["reason"] = "滚动后未核实原轮次和盘面位置"
                    self.report("滚动后未核实原轮次和盘面位置，本局不再出价")
                    break
                board, pair = inspected
                reds = visible_red(pair)
            instrument_cost = sum(TOOLS[t] for t in self.consumed)
            if self.pending_tool:
                instrument_cost += TOOLS[self.pending_tool[0]]
            if instrument_cost:
                turn["instrument_cost"] = instrument_cost
            if self.bidding:
                turn["available"] = spendable(self.settings, board.assets, self.spent)
            gold = visible_gold(pair)
            if turn.get("scanned_rows") or self.settings.red_scout or self.market is not None:
                turn.update(visible_red=reds, visible_gold=gold)
            targets = (
                confirmed_targets(pair, board.estimate, keepsakes=self.settings.xiaozhi_red)
                if self.paid
                else ()
            )
            if targets:
                turn["targets"] = targets

            def quote(board):
                # Closed-lot statistics are retained for analysis only. Live
                # Xiaozhi pricing uses this lot's own board evidence.
                reference = None
                offer = fixed_offer(
                    self.settings,
                    board,
                    reds=reds,
                    gold=gold,
                    targets=targets,
                    scanned_rows=turn.get("scanned_rows"),
                    reference=reference,
                    history=bids,
                    instruments=instrument_cost,
                    starting=starting,
                    spent=self.spent,
                )
                self.log.write(
                    "decision",
                    round_no=board.round_no,
                    estimate=board.estimate,
                    visible_red=reds,
                    visible_gold=gold,
                    targets=targets,
                    ruleset=ruleset_for(self.settings),
                    **asdict(offer),
                )
                self.log.rounds[board.round_no].update(
                    ceiling=offer.ceiling,
                    reason=offer.reason,
                    valuation=offer.value,
                    planned=offer.amount,
                    estimate=board.estimate,
                )
                if self.paid:
                    if offer.rival is not None:
                        turn["rival"] = offer.rival
                        turn["target"] = offer.target
                return offer

            offer = quote(board)
            price = offer.amount
            # With a positive fixed offer the exact elapsed time and two-key
            # budget below decide whether the short round can still fit.
            if board.seconds < (12 if self.bidding else 16) and not (
                self.settings.dividend_bid and price
            ):
                turn["reason"] = "倒计时不足，未操作"
                self.log.write("wait", round_no=board.round_no, reason="倒计时不足")
                self.report("倒计时不足，不操作键盘或确认框，只等待结算")
                break
            if not price or (
                not self.bidding and (board.field == "紧迫危机" or board.seconds < 26)
            ):
                self.log.write("withdraw_intent", round_no=board.round_no, estimate=board.estimate)
                self.book.reserve(index, board.round_no, 0)
                self.pending = 0
                await self.withdraw(board, pair)
                break
            detail = ""
            if self.bidding:
                r = reds if reds is not None else "?"
                g = gold if gold is not None else "?"
                board_end = pair[-1].captured_at + board.seconds
                timing["plan_left"] = max(0, round(1000 * (board_end - time.monotonic())))
                detail = (
                    f" · 可见 {r} 红 {g} 金 · 上限 {offer.ceiling:,}"
                    f" · 余约 {timing['plan_left'] / 1000:.1f} 秒"
                )
                if targets:
                    detail += f" · 双帧确认{'、'.join(targets)}"
            self.report(
                f"第 {board.round_no} 轮 · 估价 {board.estimate:,}，计划出价 {price:,} · {offer.reason}{detail}",
                estimate=board.estimate,
                round_no=board.round_no,
                suggested_bid=price,
            )
            if self.bidding:
                require(
                    price <= spendable(self.settings, board.assets, self.spent),
                    "出价超过实际可用额度",
                )
                now = time.monotonic()
                needed = paid_bid_budget(
                    board, pair, price, now, fixed_dividend=bool(self.settings.dividend_bid)
                )
                left = board_end - now
                if left < needed:
                    turn["reason"] = "剩余时间不足以核实报价"
                    self.report(
                        f"{board.field}剩余 {left:.1f} 秒，核实完整报价需预留 {needed:.1f} 秒，等待结算"
                    )
                    break

            def reprice(current):
                nonlocal board, price
                old_estimate = board.estimate
                updated = quote(current)
                require(
                    0
                    < updated.amount
                    <= updated.ceiling
                    <= spendable(self.settings, current.assets, self.spent),
                    "重算后报价超过本局预算或无法出价",
                )
                board, price = current, updated.amount
                self.report(
                    f"第 {board.round_no} 轮 · 估价从 {old_estimate:,} 更新至 {board.estimate:,}，在空键盘重算为 {price:,}",
                    estimate=board.estimate,
                    round_no=board.round_no,
                    suggested_bid=price,
                )
                return price

            bid_started = time.monotonic()
            rechecks = self.controls.frame_rechecks
            try:
                echo, pair, deadline = await fill_price(
                    self.controls,
                    self.read_keypad,
                    board,
                    pair,
                    price,
                    compact=self.bidding,
                    reprice=reprice if self.bidding else None,
                    fixed_dividend=bool(self.settings.dividend_bid),
                )
                if self.settings.dividend_bid and (echo.estimate or 0) > board.estimate:
                    turn["echo_estimate"] = echo.estimate
                    self.log.write(
                        "fixed_echo_reveal", round_no=board.round_no, estimate=echo.estimate
                    )
            except TaskError as error:
                if (
                    not self.bidding
                    or error.code != "auction_unconfirmed"
                    or self.last_phase == "blocked"
                ):
                    raise
                # No confirmation is possible here. Await settlement without
                # any further keyboard events or replaying an earlier offer.
                turn.update(
                    reason="输入未核实，未提交",
                    input_failure=error.message,
                    frame_rechecks=self.controls.frame_rechecks - rechecks,
                )
                elapsed = time.monotonic() - bid_started
                timing["keypad"] = round(1000 * elapsed)
                self.bid_timing.submit = max(self.bid_timing.submit, elapsed)
                self.log.write("unconfirmed_input", round_no=board.round_no, reason=error.message)
                self.report(
                    f"键盘用时 {elapsed:.1f} 秒，未提交报价，等待结算核对余额。" + error.message
                )
                break
            self.log.write(
                "bid_intent",
                round_no=board.round_no,
                estimate=board.estimate,
                bid=price,
                remaining=spendable(self.settings, board.assets, self.spent),
            )
            self.book.reserve(index, board.round_no, price)
            self.pending = price
            self.submitted = True
            await self.controls.button(
                pair,
                (0.62, 0.86, 0.14, 0.065),
                "确认出价",
                deadline=deadline,
                settle=0.55 if self.bidding else 0.8,
                deliberate=self.bidding,
                # A highlighted button can remain over a zero reveal. Hold
                # this single confirmation longer, never send a second one.
                press_ms=220,
                # Both paid and fixed bids can leave the keypad open over a
                # zero reveal. Settle the cursor before this single tap.
                hover=0.48,
            )
            sent_at = time.monotonic()
            turn["frame_rechecks"] = self.controls.frame_rechecks - rechecks
            elapsed = sent_at - bid_started
            self.bid_timing.submit = max(self.bid_timing.submit, elapsed)
            detail = ""
            if self.bidding:
                # Include the earliest timer observed while editing the bid.
                left = max(0, min(board_end, deadline + PAID_BID_MARGIN) - sent_at)
                timing.update(
                    keypad=round(elapsed * 1000),
                    to_send=round((sent_at - began) * 1000),
                    sent_left=round(left * 1000),
                )
                detail = f" · 读盘至提交 {sent_at - began:.1f} 秒，含键盘 {elapsed:.1f} 秒，余约 {left:.1f} 秒"
            self.log.write(
                "bid_sent",
                round_no=board.round_no,
                bid=price,
                timing_ms=dict(timing) if self.bidding else None,
            )
            self.log.rounds[board.round_no].update(bid=price, verified=False)
            bids.append(
                {
                    "round_no": board.round_no,
                    "estimate": board.estimate,
                    "bid": price,
                    "verified": False,
                }
            )
            if self.paid:
                bids[-1].update(
                    visible_red=reds,
                    visible_gold=gold,
                    targets=targets,
                    scanned_rows=turn.get("scanned_rows"),
                )
            self.report(f"已发送 {price:,}，等待本方席位揭价{detail}", committed=price)
            follow = await self.next_board(board, bids[-1], deadline)
            timing["wait"] = round(1000 * (time.monotonic() - sent_at))
            if follow is None:
                break
            board, pair = follow
        return bids

    async def _cancel_high_bid(self, board, pair, value, deadline):
        """Decline only the original priced modal. Keep the intent until settlement."""
        turn = self.log.rounds[board.round_no]
        turn["high_bid_declined"] = True
        for attempt in range(2):
            if time.monotonic() + 2 >= deadline or not _warning_ready(pair):
                break
            if not all(high_bid_amount(s.hits) == value for s in pair):
                break
            await self.controls.button(
                pair, CANCEL, "取消", deadline=deadline, deliberate=True, settle=0.9
            )
            turn["high_bid_cancel_clicks"] = attempt + 1
            self.report(
                f"高价提示 {value:,} 与计划或预算不符，已点击取消，等待结算",
                high_bid_cancel_clicks=attempt + 1,
                warning_frames=[s.video_frames for s in pair],
            )
            if attempt:
                break
            current, new = await self.read(settling=True)
            if current.phase in {"settlement", "lobby"}:
                self.end_panel = current, new
                break
            if (
                current.phase != "bid_warning"
                or current.entered != value
                or not fresh_pair(pair, new, after_input=self.controls.last_input)
            ):
                break
            pair = new

    async def next_board(self, board, bid, deadline):
        # The keypad closes before the reveal appears. Use all adjacent pairs
        # for this short receipt, including the gap between two OCR batches.
        await asyncio.sleep(0.25)
        previous = None
        echoes = 0
        # Two full OCR passes on low_cpu can consume the old five-second window.
        # Keep the original round cutoff, including its keypad safety margin.
        warning_deadline = min(deadline, time.monotonic() + 12)
        stalled_warning = 0
        disputed_until = 0
        warning_clicks = 0
        warning_closed = False
        warning_floor = 0
        warning_settled_at = 0.0
        polls = iter(range(45))
        for _ in polls:
            # After a verified reveal a static scoreboard can last several seconds.
            # Only wait for fresh frames. Do not reopen the high-bid confirmation.
            scene = "dark" if board.field == "天黑了" else "reveal"
            need_rivals = (
                self.paid
                and board.field != "天黑了"
                and board.round_no == 5
                and len(bid.get("rivals", {})) < 3
            )
            if bid["verified"] and not need_rivals:
                probed = await self._probe_post_reveal(board.round_no)
                if probed:
                    scene = probed
            current, pair = await self.read(
                scene=scene,
                retries=islice(polls, 5) if bid["verified"] else None,
            )
            if self.bidding and current.phase == "lobby":
                # A missed reveal is not proof of a loss. Let settle verify history.
                self.end_panel = current, pair
                return None
            require(
                current.phase not in {"blocked", "admission", "withdrawal", "lobby", "venues"},
                "报价后出现未知页面，停止操作",
            )
            # Once the original modal vanishes or a mixed frame interrupts it,
            # no later prompt can authorize a second confirmation.
            if warning_clicks and current.phase != "bid_warning":
                warning_closed = True
            if current.phase == "bid_warning" or (
                current.phase == "unknown"
                and any("疑似异常过高" in h.text for sample in pair for h in sample.hits)
            ):
                turn = self.log.rounds[board.round_no]
                previous = None
                value = current.entered
                warning_closed |= any(
                    matching_badge(s.hits, bid["bid"])
                    or (s.numbers or {}).get(f"seat_{board.seat_no}") is not None
                    for s in pair
                )
                if warning_closed or bid["verified"] or turn.get("verified"):
                    reason = "原弹窗已中断或已揭价，不再确认"
                elif turn.get("high_bid_sent") and not warning_clicks:
                    reason = "已有其他确认记录，不重复点击"
                elif warning_clicks >= MAX_HIGH_BID_CLICKS:
                    reason = "同一提示已达确认次数上限"
                elif time.monotonic() + 2 >= warning_deadline:
                    reason = "已过本轮确认时限，不补点"
                elif (
                    current.phase == "unknown"
                    or pair[0].video_frames <= disputed_until
                    or not all(
                        high_bid_amount(s.hits) == value == (s.numbers or {}).get("warning")
                        for s in pair
                    )
                ):
                    # A mixed or misread frame cannot veto later, independently
                    # verified pairs. After a click, never reopen a broken chain.
                    if warning_clicks:
                        warning_closed = True
                    if any(
                        n is not None and n != bid["bid"]
                        for s in pair
                        for n in (high_bid_amount(s.hits), (s.numbers or {}).get("warning"))
                    ):
                        disputed_until = pair[-1].video_frames
                    if not turn.get("warning_recheck"):
                        turn["warning_recheck"] = True
                        self.report(f"高价提示待复读，{current.reason}，仅重新采样")
                    continue
                elif not self.bidding or board.round_no != bid["round_no"]:
                    warning_closed = True
                    reason = "轮次或会场不符，不确认"
                elif not _warning_ready(pair):
                    if warning_clicks:
                        warning_closed = True
                    if not turn.get("warning_motion_recheck"):
                        turn["warning_motion_recheck"] = True
                        self.report("高价提示按钮位置或外观未通过双帧核验，仅重新采样")
                    await asyncio.sleep(0.2)
                    continue
                elif not (
                    value == self.pending == turn["planned"] == bid["bid"]
                    and turn.get("bid", value) == value
                    and 0 < value <= turn["ceiling"]
                    and value <= spendable(self.settings, board.assets, self.spent)
                ):
                    if not warning_clicks:
                        await self._cancel_high_bid(board, pair, value, warning_deadline)
                        return None
                    warning_closed = True
                    reason = "确认后金额或预算变化，不再点击"
                elif warning_clicks and not (
                    warning_floor < pair[0].video_frames < pair[1].video_frames
                    and warning_settled_at < pair[0].captured_at < pair[1].captured_at
                    and 0 <= time.monotonic() - pair[1].captured_at < 1.5
                ):
                    reason = "未取得点击后的连续新帧，不补点"
                else:
                    # The price was already submitted. Only the still-visible
                    # modal can be clicked again, never the keypad or ledger.
                    if not warning_clicks:
                        self.book.action(
                            self.log.index, f"high_bid_{board.round_no}", board.assets, value
                        )
                        self.log.write("high_bid_intent", round_no=board.round_no, bid=value)
                    click_deadline = warning_deadline
                    if warning_clicks:
                        click_deadline = min(warning_deadline, pair[1].captured_at + 2.1)
                    await self.controls.button(
                        pair, CONFIRM, "确认", deadline=click_deadline, deliberate=True, settle=0.9
                    )
                    warning_settled_at = time.monotonic()
                    warning_floor = pair[-1].video_frames
                    warning_clicks += 1
                    turn["high_bid_sent"] = True
                    turn["high_bid_clicks"] = warning_clicks
                    action = (
                        "已点击确认"
                        if warning_clicks == 1
                        else f"原提示仍在，补点第 {warning_clicks - 1} 次"
                    )
                    self.report(
                        f"核对高价提示 {value:,}，{action}，等待揭价",
                        high_bid_clicks=warning_clicks,
                        warning_frames=[s.video_frames for s in pair],
                    )
                    continue
                stalled_warning += 1
                if stalled_warning == 1:
                    self.report(f"第 {board.round_no} 轮高价提示仍在，{reason}")
                if stalled_warning >= 3:
                    if not warning_clicks and not bid["verified"]:
                        turn["high_bid_declined"] = True
                    self.report("高价提示仍在，本局停止输入，等待结算核对余额")
                    return None
                continue
            stalled_warning = 0
            if (
                self.bidding
                and current.phase == "editing"
                and (current.round_no, current.seat_no, current.entered)
                == (board.round_no, board.seat_no, bid["bid"])
            ):
                echoes += 1
                if echoes == 2:
                    self.log.rounds[board.round_no]["confirmation_stalled"] = True
                    self.log.write("confirmation_stalled", round_no=board.round_no)
                    self.report("确认后仍停留在原金额键盘，不重复提交，等候揭价或结算")
            candidates = [(current, pair)]
            if previous is not None:
                candidates.insert(0, (classify_pair(previous, pair[0]), [previous, pair[0]]))
            previous = pair[-1]
            for reveal, samples in candidates:
                if reveal.phase not in ("revealed", "ranked") or reveal.round_no != board.round_no:
                    continue
                if reveal.phase == "ranked":
                    if board.field != "天黑了" or reveal.displayed_bid != bid["bid"]:
                        continue
                    bid["rank"] = reveal.rank
                    self.log.rounds[board.round_no]["rank"] = reveal.rank
                require(
                    reveal.seat_no == board.seat_no and reveal.displayed_bid == bid["bid"],
                    "本方揭价与输入不符，停止操作",
                )
                if not bid["verified"]:
                    bid["verified"] = True
                    self.log.rounds[board.round_no]["verified"] = True
                    self.log.write("reveal", **bid)
                    label = f"第 {reveal.rank} 名，报价" if reveal.rank else "揭价"
                    self.report(f"已核对本方第 {board.round_no} 轮{label} {bid['bid']:,}", **bid)
                if self.paid and board.field != "天黑了":
                    rivals = revealed_rivals(samples, board.seat_no)
                    if rivals:
                        bid.setdefault("rivals", {}).update(rivals)
                        self.log.rounds[board.round_no]["rivals"] = bid["rivals"]
                if reveal.assets != board.assets:
                    # Both the winning debit and losing dividend can arrive in
                    # the reveal. Only the final card and lobby close the charge.
                    self.report("揭价时余额已变化，等待结算卡和大厅对账")
                    if current.phase == "settlement":
                        self.end_panel = current, pair
                    else:
                        # The wallet moved 6–8.5 s before the skip label in
                        # live play. We are already settling, so ignore the
                        # lingering bid controls and stop at the first marker.
                        await self._probe_post_reveal(limit=9.5)
                    return None
            if (
                self.bidding
                and not bid["verified"]
                and current.phase == "waiting"
                and (current.round_no, current.seat_no, current.assets)
                == (board.round_no, board.seat_no, board.assets)
            ):
                if board.field == "天黑了":
                    rank = await watch_dark_rank(
                        self.game, board.seat_no, bid["bid"], pair, board.round_no
                    )
                    if rank:
                        bid.update(verified=True, rank=rank)
                        self.log.rounds[board.round_no].update(verified=True, rank=rank)
                        self.log.write("reveal", **bid, source="rank_crop")
                        self.report(
                            f"已核对本方第 {board.round_no} 轮第 {rank} 名，报价 {bid['bid']:,}",
                            **bid,
                        )
                    previous = None
                    continue
                # A full OCR pass can outlast the reveal on a four-core host.
                # Require the badge on both waiting frames and then two new,
                # identical full-price rows for all four seats on this round.
                prices = await watch_reveal(self.game, board.seat_no, bid["bid"], waiting=pair)
                if prices:
                    bid.update(verified=True, rivals=prices)
                    self.log.rounds[board.round_no].update(verified=True, rivals=prices)
                    self.log.write("reveal", **bid, source="seat_templates")
                    self.report(f"已核对本方第 {board.round_no} 轮揭价 {bid['bid']:,}", **bid)
            if (
                self.paid
                and current.phase == "revealed"
                and current.round_no == board.round_no
                and board.field != "天黑了"
                # Do not wait on three other seats for ordinary pricing.
                and board.round_no == 5
                and len(bid.get("rivals", {})) < 3
            ):
                prices = await watch_reveal(self.game, board.seat_no, bid["bid"])
                if prices and all(prices.get(k) == v for k, v in bid.get("rivals", {}).items()):
                    self.log.write("rivals", round_no=board.round_no, rival_bids=prices)
                    self.log.rounds[board.round_no]["rivals"] = bid["rivals"] = prices
            if current.phase == "settlement":
                self.end_panel = current, pair
                return None
            if current.phase == "bidding" and current.round_no != board.round_no:
                if not (
                    bid["verified"]
                    and current.round_no == board.round_no + 1
                    and (current.lot, current.field, current.seat_no, current.assets)
                    == (board.lot, board.field, board.seat_no, board.assets)
                ):
                    if not bid["verified"]:
                        same_match = current.round_no == board.round_no + 1 and (
                            current.lot,
                            current.field,
                            current.seat_no,
                            current.assets,
                        ) == (board.lot, board.field, board.seat_no, board.assets)
                        if same_match:
                            # Keep the verified board for the next decision.
                            # This transition alone cannot verify the amount.
                            bid["verified"] = True
                            bid["late_verified"] = True
                            self.log.rounds[board.round_no]["verified"] = True
                            self.log.rounds[board.round_no]["late_verified"] = True
                            self.log.write("late_reveal", **bid)
                            self.report(
                                f"已确认同局进入第 {current.round_no} 轮，"
                                f"上一轮已提交 {bid['bid']:,}，揭价未核实，继续竞价"
                            )
                        else:
                            self.report(
                                f"已发送 {bid['bid']:,}，进入下一轮时局面不一致，"
                                "停止后续报价并等待结算"
                            )
                    if not bid["verified"]:
                        return None
                    if bid.get("late_verified"):
                        self.pending = 0
                        return await reset_grid(self, current, pair)
                    else:
                        self.report("新回合与原局不符，本局不再出价，等待结算")
                        return None
                self.pending = 0
                return await reset_grid(self, current, pair)
            if current.phase == "unknown":
                await asyncio.sleep(0.6)
        return None

    async def check_loss_history(self, opening, hall, pair, red=None):
        """Reconcile a missed final card without replaying a bid, purchase or sale."""
        stopped = time.time()
        require(
            self.entered_at is not None
            and 0 < stopped - self.entered_at < 420
            and hall.phase == "lobby"
            and hall.venue in HALLS
            and hall.assets is not None
            and (hall.venue == self.venue or hall.assets < HALLS[self.venue].minimum_assets)
            and hall.assets >= opening.assets
            and not self.pending_tool,
            "结算卡未核实且大厅余额已扣款，保留原局待核账"
            if hall.assets is not None and hall.assets < opening.assets
            else "未核实本局退厅状态，保留原局待核账",
        )
        self.report("结算卡缺少完整数字，核对本局竞拍历史")
        details = await read_history(self.game, confirmed=(hall, pair))
        end, _, aborted = history_result(
            details, self.venue, self.entered_at, stopped, opening.assets, lobby_venue=hall.venue
        )
        declined = any(t.get("high_bid_declined") for t in self.log.rounds.values())
        require(
            (not aborted or declined) and end.assets == hall.assets,
            "竞拍记录与本局不一致，停止匹配",
        )
        hall, pair = await self.lobby(venue=hall.venue, assets=end.assets)
        self.log.write("history_verified", price=end.sale_price, reward=end.reward)
        sale = {"red_total": None, "history_verified": True}
        if aborted:
            sale["aborted"] = True
        return hall, pair, end, red, sale

    async def settle(self, opening):
        async with asyncio.timeout(420):
            uncertain_cards = 0
            skipped_pair = None
            while True:
                if self.end_panel:
                    end, pair = self.end_panel
                    self.end_panel = None
                else:
                    end, pair = await self.read(settling=True)
                if skipped_pair is not None and (
                    end.phase != "settlement" or end.sale_price or not can_skip_animation(pair)
                ):
                    skipped_pair = None
                if end.phase == "lobby":
                    # submitted is session-wide. Only this lot's sent bids count.
                    sent = self.bidding and any(t.get("bid") for t in self.log.rounds.values())
                    if (
                        uncertain_cards
                        or sent
                        or (
                            self.bidding
                            and any(t.get("withdraw_sent") for t in self.log.rounds.values())
                        )
                    ):
                        return await self.check_loss_history(opening, end, pair)
                require(
                    end.phase not in {"blocked", "lobby", "admission", "withdrawal", "venues"},
                    "未读到本局结算，停止后续匹配",
                )
                if end.phase != "settlement":
                    # Once bidding has ended for us, a live spectator board
                    # can span several more rounds. Keep fast reads near zero
                    # and through any transition to the final card.
                    spectating = end.phase in {"bidding", "waiting"} and (end.seconds or 0) > 10
                    await asyncio.sleep(3 if spectating else 0.75)
                    continue
                if end.sale_price is None or (
                    end.reward is None and end.assets is not None and end.assets >= opening.assets
                ):
                    uncertain_cards += 1
                    if self.log.debug and uncertain_cards == 3:
                        # Keep a single diagnostic of a persistent miss. No names
                        # or full screenshots are needed to check number crops.
                        self.log.write(
                            "card_uncertain",
                            reason=end.reason,
                            values=[s.numbers for s in pair],
                            labels=[
                                [
                                    (round(h.x * 960), round(h.y * 540), h.text, round(h.score, 3))
                                    for h in s.hits
                                    if (0.04 < h.x < 0.40 and 0.42 < h.y < 0.54)
                                    or (0.35 < h.x < 0.97 and 0.90 < h.y < 0.97)
                                ]
                                for s in pair
                            ],
                        )
                if end.sale_price is None:
                    if (
                        uncertain_cards == 1
                        and self.bidding
                        and not self.animation_skipped
                        and (intro := _settlement_intro(pair, self.pending))
                    ):
                        # A mixed reveal/card pair preceded the active skip by
                        # 3.4 s. Always re-read amounts and controls together.
                        self.log.write("settlement_intro", source=intro)
                        await self._probe_post_reveal(
                            limit=3.5 if intro == "badge_to_card" else 2.5
                        )
                        continue
                    if uncertain_cards >= 3 and self.entered_at and not self.pending_tool:
                        wallet = loss_wallet(pair, opening.assets)
                        if wallet is not None:
                            exit_seconds(pair)
                            reward = wallet - opening.assets
                            await self.controls.button(
                                pair, EXIT, EXIT_LABEL, minimum=0.90, deliberate=True
                            )
                            hall, fresh = await self.lobby(
                                venue=self.venue, assets=wallet, attempts=10, after_exit=True
                            )
                            settled = SimpleNamespace(
                                assets=hall.assets,
                                reward=reward,
                                actual_value=None,
                                sale_price=None,
                            )
                            self.report(
                                f"结算卡已核对败局分红 {reward:,} 与大厅余额 {hall.assets:,}，跳过竞拍历史核对"
                            )
                            return hall, fresh, settled, visible_red(pair), {"red_total": None}
                    # A missed skip costs 26–32 s. Allow one new skip only
                    # while the exact same animation is still counting up.
                    retry = (
                        skipped_pair is not None
                        and pair[0].captured_at - skipped_pair[-1].captured_at >= 3
                        and fresh_pair(skipped_pair, pair, after_input=self.controls.last_input)
                        and can_skip_animation(pair, previous=skipped_pair)
                    )
                    if retry or (not self.animation_skipped and can_skip_animation(pair)):
                        await self.controls.button(
                            pair, (0.69, 0.89, 0.13, 0.075), "跳过动画", deliberate=True
                        )
                        skipped_pair = None if retry else pair
                        self.animation_skipped = True
                        self.log.write("skip_retry" if retry else "skip_sent")
                        self.report(
                            "同一结算动画仍在计数，补点一次跳过"
                            if retry
                            else "已点击跳过动画，等待最终结算"
                        )
                    else:
                        await asyncio.sleep(0.5)
                    continue
                aligned = await reset_grid(self, end, pair)
                require(aligned is not None, "未核实结算首屏，停止操作")
                end, pair = aligned
                final_red = visible_red(pair)
                complete_grid = all(s.full_grid for s in pair)
                debit = opening.assets - end.assets
                if debit <= 0 and end.reward is None:
                    # A malformed dividend label can persist through the
                    # entire exit countdown. Never book the wallet delta alone.
                    if (
                        uncertain_cards >= 3
                        and self.entered_at
                        and not self.pending_tool
                        and loss_wallet(pair, opening.assets, for_history=True) == end.assets
                    ):
                        exit_seconds(pair)
                        await self.controls.button(
                            pair, EXIT, EXIT_LABEL, minimum=0.90, deliberate=True
                        )
                        hall, fresh = await self.lobby(
                            venue=self.venue, assets=end.assets, attempts=10, after_exit=True
                        )
                        result = await self.check_loss_history(opening, hall, fresh, final_red)
                        require(
                            result[2].sale_price == end.sale_price
                            and result[2].actual_value == end.actual_value,
                            "战绩与结算卡金额不符，保留原局待核账",
                        )
                        return result
                    continue
                # Save the first page before sell_lot or inspect_loss changes it.
                # This evidence is never passed to the bidder or used to authorize a sale.
                observation = {}
                if self.settings.mode == "red" and self.venue == "真珠场":
                    names = settlement_targets(pair, self.settlement_grids, end.actual_value)
                    observation["settlement_targets"] = names
                    if self.log.rounds:
                        self.log.rounds[max(self.log.rounds)]["settlement_targets"] = names
                auto_exit = False
                if debit > 0:
                    require(
                        debit == self.pending == end.sale_price
                        and not end.reward
                        and debit <= spendable(self.settings, opening.assets, self.spent),
                        "成交扣款与本方报价或预算不一致",
                    )
                    if self.bidding:
                        self.report(f"已核对成交价 {debit:,}，正在核对筛选和出售报价")
                        self.book.action(
                            self.log.index,
                            "won",
                            opening.assets,
                            debit,
                            value=end.actual_value,
                            wallet=end.assets,
                        )
                        hall, pair, sale = await sell_lot(self, end, pair)
                        return hall, pair, end, final_red, {**sale, **observation}
                else:
                    # The final-card wallet OCR can differ from the opening
                    # wallet by a unit or two even when the visible reward
                    # and loss card are unambiguous. Keep the safety stop for
                    # material mismatches, while allowing this small OCR
                    # rounding error to continue with an explicit audit log.
                    reward_delta_error = abs((-debit) - end.reward)
                    if reward_delta_error:
                        self.report(
                            f"败局余额 OCR 差异 {reward_delta_error:,}，"
                            f"按奖励 {end.reward:,} 继续核对"
                        )
                    require(reward_delta_error <= 2, "结算奖励与资产变化不符")
                    if self.paid and self.inspect_hidden:
                        try:
                            pair = await inspect_loss(self, end, pair)
                        except TaskError as error:
                            if error.code != "auction_unconfirmed":
                                raise
                            self.report(f"败局隐藏格统计已跳过。{error.message}")
                            # Scrolling invalidates the old exit coordinates.
                            current, pair = await self.read(settling=True)
                            require(
                                current.phase in {"settlement", "lobby", "unknown"},
                                "未核实败局退出页面",
                            )
                            if current.phase == "lobby":
                                require(
                                    current.venue in HALLS and current.assets == end.assets,
                                    "败局自动退厅后会场或余额不符",
                                )
                            auto_exit = current.phase != "settlement"
                if not auto_exit:
                    try:
                        exit_seconds(pair)
                    except TaskError:
                        if debit > 0:
                            raise
                        auto_exit = True
                        self.report("败局退出倒计时未核实，等待自动返回大厅")
                self.report(
                    f"本局支出 {max(0, debit):,}，奖励 {end.reward or 0:,}，正在核对大厅余额"
                )
                if not auto_exit:
                    await self.controls.button(
                        pair, EXIT, EXIT_LABEL, minimum=0.90, deliberate=True
                    )
                hall, pair = await self.lobby(
                    venue=self.venue,
                    assets=end.assets,
                    attempts=10,
                    after_exit=True,
                    exit_card=None if auto_exit else end,
                )
                return (
                    hall,
                    pair,
                    end,
                    final_red,
                    {"red_total": final_red if complete_grid else None, **observation},
                )

    def close_match(
        self, index, opening, board, bids, result, now, *, recovered_at=None, recovery=None
    ):
        hall, pair, end, final_red, sale = result
        price = max(0, board.assets - end.assets)
        if price and bids:
            bids[-1]["verified"] = True
            self.log.rounds[bids[-1]["round_no"]]["verified"] = True
        if self.bidding and bids and not bids[-1].get("verified"):
            self.log.rounds[bids[-1]["round_no"]]["submission_unknown"] = True
        sold = sale.get("sold", 0)
        red = sale.get("red_acquired", 0)
        reward = end.reward or 0
        cost = sum(TOOLS[t] for t in self.consumed)
        inventory = end.actual_value - sold if price else 0
        cash = hall.assets - opening
        spent = self.ticket + price + self.refill
        require(cash == reward + sold - spent, "入场费、实付、出售与余额变化未对平")
        receipt = {
            "version": VERSION,
            "ruleset": ruleset_for(self.settings),
            "venue": self.venue,
            "mode": self.settings.mode,
            "dividend_bid": self.settings.dividend_bid,
            "assistant": self.settings.helper if self.paid else None,
            "instrument_policy": self.settings.instruments,
            **self.settings.model_dump(include=STRATEGY_FIELDS, exclude_none=True),
            "red_policy": self.settings.red_policy if self.bidding else None,
            "protected": sale.get("protected"),
            "instruments": self.consumed,
            "instrument_cost": cost,
            "refill": self.refill,
            "duration": round(time.monotonic() - now, 2),
            "ended": recovered_at if recovered_at is not None else time.time(),
            "rounds": list(self.log.rounds.values()),
            "visible_red": final_red,
            "red_total": sale.get("red_total"),
            "clean_full_warehouse": self.settings.clean_full_warehouse,
            "warehouse_on_demand": self.settings.warehouse_on_demand,
            "warehouse_nonred_first": self.settings.warehouse_nonred_first,
            "warehouse_clean_every": self.settings.warehouse_clean_every,
            "warehouse_clean_at_start": self.settings.warehouse_clean_at_start,
            "warehouse_clean_at_end": self.settings.warehouse_clean_at_end,
            "collect_showcase": self.settings.collect_showcase,
            "direct_sale_limit": self.settings.direct_sale_limit,
            "warehouse_min_free": self.settings.warehouse_min_free
            if self.settings.clean_full_warehouse
            else None,
            "red_sell_below": self.settings.red_sell_below
            if self.settings.clean_full_warehouse
            else None,
            "red_acquired": red,
            "red_minimum": sale.get("red_minimum", 0),
            "sale_policy": sale.get("sale_policy"),
            "red_value": sale.get("red_value"),
            "skip_sent": self.animation_skipped,
            "won": bool(price),
            "spent": spent,
            "paid": price,
            "ticket": self.ticket,
            "winning_round": bids[-1]["round_no"] if price and bids else None,
            "sold": sold,
            "return_credit": sale.get("return_credit", 0),
            "cash_change": cash,
            "inventory_value": inventory,
            "net_income": cash + inventory + self.refill - cost,
            "match_index": index,
            "lot": board.lot,
            "field": board.field,
            "reward": reward,
            "assets": hall.assets,
            "sale_price": end.sale_price,
            "actual_value": end.actual_value,
        }
        if recovered_at is not None:
            receipt["reconciled"] = True
        if sale.get("aborted"):
            receipt["aborted"] = True
        if sale.get("history_verified"):
            receipt["history_verified"] = True
        target_note = ""
        if self.settings.mode == "red" and self.venue == "真珠场":
            names = sale.get("settlement_targets")
            gaps = {name: max(0, price - hall.assets) for name, price in TARGET_PRICES.items()}
            receipt.update(settlement_targets=names, target_funding_gaps=gaps)
            if names:
                target_note = f" · 结算首屏确认{'、'.join(names)}"
            for name, gap in gaps.items():
                if gap and (name == "碧波天垂" or name in (names or ())):
                    target_note += f" · {name}参考价 {TARGET_PRICES[name]:,}，资金缺口 {gap:,}"
        if price and (kept := retained_tier_seven(receipt)):
            receipt["retained_tier_seven"] = kept
            target_note += f" · 已留仓 7 档{'、'.join(kept)}"
        self.book.close(index, receipt, recovery=recovery)
        if self.market is not None:
            self.market.observe(receipt)
        self.log.write("closed", receipt=receipt)
        self.receipts.append({**receipt, "bids": bids})
        self.pending = 0
        self.reds += red if red is not None else receipt["red_minimum"]
        self.spent += price
        retained = f"获得红品 {red} 件" if red is not None else "留红件数未核实"
        if red is None and receipt["red_minimum"]:
            retained = f"至少留红 {receipt['red_minimum']} 件，未核实总数"
        self.wins += int(bool(price))
        self.match_cash += cash
        self.income += receipt["net_income"]
        matches = len(self.receipts)
        limit = self.settings.max_matches if self.settings.run_by == "matches" else None
        elapsed = time.monotonic() - self.started
        average = elapsed / matches
        remaining = max(0, limit - matches) * average if limit else None
        progress = f"{matches}/{limit}" if limit else str(matches)
        eta = f"，预计剩余 {remaining:.0f} 秒" if limit else ""
        rate = self.wins / matches
        total_cash = self.match_cash + self.warehouse_credit + self.showcase_credit
        credit = f"（含清仓 +{self.warehouse_credit:,}）" if self.warehouse_credit else ""
        if self.showcase_credit:
            credit += f"（含展柜 +{self.showcase_credit:,}）"
        # Reuse the settlement event. No extra reads, writes or history scans.
        self.report(
            f"第 {index} 局 · {'中标' if price else '未中标'} · 余额 {cash:+,} · {retained}｜"
            f"阶段性汇报 {progress} 局，耗时 {elapsed:.0f} 秒，均局 {average:.1f} 秒{eta} · "
            f"中标 {self.wins} 局（{rate:.1%}），核实留红 {self.reds} 件 · "
            f"余额 {hall.assets:,}，累计现金 {total_cash:+,}{credit}，经济净收益 {self.income:+,}"
            f"{target_note}",
            match_limit=limit,
            elapsed_seconds=round(elapsed, 3),
            average_seconds=round(average, 3),
            remaining_seconds=round(remaining, 3) if limit else None,
            won_matches=self.wins,
            win_rate=rate,
            cumulative_reds=self.reds,
            cumulative_cash_change=total_cash,
            warehouse_credit=self.warehouse_credit,
            showcase_credit=self.showcase_credit,
            cumulative_net_income=self.income,
            **{k: v for k, v in receipt.items() if k != "rounds"},
        )
        if self.log.debug:
            self.log.prune()
        return hall, pair

    async def run(self):
        require(self.paid or self.settings.mode in SEA_RATES, "未选择竞拍模式")
        self.started = started = time.monotonic()
        hall, pair = await self.lobby()
        original, starting = hall.venue, hall.assets
        minimum = HALLS[self.venue].minimum_assets
        self.book.begin(retaining=self.bidding)
        if self.settings.xiaozhi_red:
            self.market = XiaozhiMarket(reversed(self.book.recent(limit=1000)))
        self.log.write(
            "start", venue=original, assets=starting, settings=self.settings.model_dump()
        )

        def stop_before(index, *, recover_cash=False):
            now = time.monotonic()
            deadline = getattr(self.game, "session_deadline", None)
            return stop_reason(
                self.settings,
                matches=index - 1,
                elapsed=now - started,
                reds=self.reds,
                assets=hall.assets,
                spent=self.spent,
                remaining=deadline - asyncio.get_running_loop().time() if deadline else None,
                recover_cash=recover_cash,
            )

        def cancelled():
            requested = getattr(self.game.ctx, "cancel_requested", None)
            return callable(requested) and requested()

        retained_wins = 0
        notice_checked = cash_exhausted = False
        for index in count(1):
            if cancelled():
                reason = "收到取消请求，已在当前竞拍结算后停止"
                self.report(reason)
                break
            # A loss cannot add sellable stock. Do not rescan an exhausted
            # warehouse after every low-cash round or repeated storage notice.
            recover = not cash_exhausted and bool(self.settings.warehouse_cash_goal(hall.assets))
            # Explicit opening sales can restore entry even after a previous
            # batch ended below the hall minimum. The gross budget still binds.
            opening_cleanup = index == 1 and self.settings.warehouse_clean_at_start
            collect = not self.income_paused and (
                (index == 1 and self.settings.collect_showcase)
                or (self.venue == "真珠场" and (hall.assets < minimum or recover))
            )
            reason = stop_before(index, recover_cash=recover or collect or opening_cleanup)
            if not reason and collect:
                hall, pair = await self.collect_income(hall)
                recover = not cash_exhausted and bool(
                    self.settings.warehouse_cash_goal(hall.assets)
                )
                reason = stop_before(index, recover_cash=recover or opening_cleanup)
            if self.settings.warehouse_on_demand:
                due = recover or (self.storage_notice and not notice_checked)
            else:
                due = (
                    not self.receipts
                    or self.storage_notice
                    or retained_wins >= WAREHOUSE_CHECK_WINS
                )
            if not reason and self.settings.clean_full_warehouse and due:
                previous = hall.assets
                credited = self.warehouse_credit
                hall, pair = await ensure_space(self, index, hall, pair)
                notice_checked |= self.storage_notice
                cash_exhausted = bool(self.settings.warehouse_cash_goal(hall.assets))
                self.storage_notice = False
                retained_wins = 0
                require(
                    self.warehouse_credit - credited == hall.assets - previous,
                    "仓库回款与大厅余额不符",
                )
                reason = stop_before(index)
            if (
                reason
                and self.settings.warehouse_clean_at_end
                and self.receipts
                and "periodic_warehouse_credit" not in self.receipts[-1]
                and not cancelled()
            ):
                deadline = getattr(self.game, "session_deadline", None)
                if deadline and deadline - asyncio.get_running_loop().time() < 360:
                    self.report("任务剩余不足 6 分钟，跳过收尾清理")
                else:
                    recover_entry = (
                        reason == "资产低于所选会场门槛" and self.settings.auto_sell_low_red
                    )
                    self.report(
                        f"余额 {hall.assets:,} 低于{self.venue}门槛，清理低价红品后复核"
                        if recover_entry
                        else "末局已核账，开始收尾清理低价红品"
                    )
                    previous, credited = hall.assets, self.warehouse_credit
                    hall, pair = await ensure_space(self, index - 1, hall, pair, finishing=True)
                    require(
                        self.warehouse_credit - credited == hall.assets - previous,
                        "收尾清理回款与大厅余额不符",
                    )
                    # A verified sale can restore admission after a demotion.
                    # Recheck every stop condition before selecting the original hall.
                    if recover_entry:
                        self.storage_notice = False
                        retained_wins = 0
                        reason = stop_before(index)
                        if cancelled():
                            reason = "收到取消请求，已在清仓后停止"
                        if not reason:
                            self.report(f"清仓后已核实余额 {hall.assets:,}，继续{self.venue}匹配")
            if reason:
                if reason == "资产低于所选会场门槛":
                    reason = (
                        f"余额 {hall.assets:,} 仍低于{self.venue}门槛 {minimum:,}，"
                        f"还差 {minimum - hall.assets:,}，停止匹配"
                    )
                self.report(reason)
                break
            now = time.monotonic()
            self.log.begin_match(index)
            opening = hall.assets
            self.consumed, self.refill = [], 0
            if index == 1 or hall.venue != self.venue:
                switching = hall.venue != self.venue
                hall, pair = await self.select(hall, pair, self.venue)
                if switching:
                    self.report(f"已切回并核对{hall.venue}，余额 {hall.assets:,}")
                if self.paid:
                    hall, pair = await choose_helper(self, hall, pair)
            if self.paid:
                hall, pair = await prepare_kit(self, hall, pair, index)
            board, pair = await self.join(hall, pair, index)
            bids = await self.play(index, board, pair, starting)
            result = await self.settle(board)
            if self.pending_tool:
                from cloud_nte.game.modules.auction.loadout import reconcile_consumption

                hall, fresh = await reconcile_consumption(self, result[0], result[1])
                result = (hall, fresh, *result[2:])
            hall, pair = self.close_match(index, opening, board, bids, result, now)
            if credit := self.receipts[-1]["return_credit"]:
                reason = f"退厅额外回款 {credit:,} 已核账。{STORAGE_WARNING}"
                self.report(reason, return_credit=credit)
                break
            if self.receipts[-1]["inventory_value"] > 0:
                retained_wins += 1
                notice_checked = cash_exhausted = False
            every = self.settings.warehouse_clean_every
            if every and index % every == 0:
                self.report(f"第 {index} 局已核账，开始定期清理低价红品")
                previous = hall.assets
                credited = self.warehouse_credit
                hall, pair = await ensure_space(self, index, hall, pair, periodic=True)
                self.storage_notice = False
                retained_wins = 0
                require(
                    self.warehouse_credit - credited == hall.assets - previous,
                    "仓库回款与大厅余额不符",
                )
                self.receipts[-1]["periodic_warehouse_credit"] = hall.assets - previous
        if not self.receipts:
            return skip(
                reason,
                verified=True,
                matches=0,
                stop_reason=reason,
                warehouse_credit=self.warehouse_credit,
                showcase_credit=self.showcase_credit,
            )
        can_restore = not self.paid or (
            starting >= minimum and hall.assets >= HALLS[original].minimum_assets
        )
        if not self.receipts[-1]["return_credit"] and can_restore and not cancelled():
            hall, pair = await self.select(hall, pair, original)

        def total(key):
            return sum(r[key] for r in self.receipts)

        details = dict(
            matches=len(self.receipts),
            mode=self.settings.mode,
            won_matches=total("won"),
            red_policy=self.settings.red_policy if self.bidding else None,
            red_acquired=self.reds,
            stop_reason=reason,
            net_income=total("net_income"),
            cash_change=total("cash_change"),
            warehouse_credit=self.warehouse_credit,
            showcase_credit=self.showcase_credit,
            inventory_value=total("inventory_value"),
            sold=total("sold"),
            spent=self.spent,
            reward=total("reward"),
            ticket=total("ticket"),
            instrument_cost=total("instrument_cost"),
            refill=total("refill"),
            spend_limit=self.settings.spend_limit,
            submitted=self.submitted,
            venue=self.venue,
            restored_venue=hall.venue,
            return_credit=total("return_credit"),
            assets=hall.assets,
        )
        if self.log.debug:
            details.update(history_file=self.log.path.name, receipts=self.receipts)
        return complete(
            f"{self.venue} · {len(self.receipts)} 局中标 {total('won')} 局，"
            f"已核实红品 {self.reds} 件，对局余额变化 {total('cash_change'):+,}"
            + (f"，仓库出售另入账 {self.warehouse_credit:,}" if self.warehouse_credit else "")
            + (f"，展柜收益另入账 {self.showcase_credit:,}" if self.showcase_credit else "")
            + f" · {reason}",
            **details,
        )


async def run_session(game, settings, *, grid_dir=None, inspect_hidden=False):
    session = AuctionSession(game, settings)
    session.grid_dir = grid_dir
    session.inspect_hidden = grid_dir is not None and inspect_hidden

    def failure_details():
        details = dict(
            matches=len(session.receipts),
            submitted=session.submitted,
            committed=session.pending,
            warehouse_credit=session.warehouse_credit,
            showcase_credit=session.showcase_credit,
        )
        if session.log.debug:
            details.update(history_file=session.log.path.name, receipts=session.receipts)
        return details

    try:
        return await session.run()
    except TimeoutError as exc:
        session.log.write("stopped", code="auction_unsettled", committed=session.pending)
        raise TaskError(
            "auction_unsettled",
            "等待结算超时，停止后续匹配",
            details=failure_details(),
        ) from exc
    except TaskError as exc:
        if exc.code != "auction_log_failed":
            session.log.write("stopped", code=exc.code, committed=session.pending)
        exc.details.update(failure_details())
        raise
    finally:
        await game.browser.input.release()
