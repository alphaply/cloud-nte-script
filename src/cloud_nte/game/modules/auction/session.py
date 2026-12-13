"""Admission, round execution, settlement and accounting for the three CN halls."""

import asyncio
import time
from dataclasses import asdict
from itertools import count

from cloud_nte.game.common.results import complete, skip
from cloud_nte.game.modules.auction.config import HALLS, LIVE_MODES, VERSION, AuctionConfig
from cloud_nte.game.modules.auction.controls import Controls, fill_price
from cloud_nte.game.modules.auction.evidence import (
    AuctionLog,
    confirmed_targets,
    visible_gold,
    visible_red,
)
from cloud_nte.game.modules.auction.history import history_result, read_history
from cloud_nte.game.modules.auction.ledger import SessionBook, require
from cloud_nte.game.modules.auction.loadout import (
    TOOLS,
    choose_helper,
    choose_tool,
    prepare_kit,
    use_tool,
)
from cloud_nte.game.modules.auction.policy import fixed_offer, ruleset_for, spendable, stop_reason
from cloud_nte.game.modules.auction.sale import EXIT, EXIT_LABEL, exit_seconds, sell_lot
from cloud_nte.game.modules.auction.strategy import SEA_RATES
from cloud_nte.game.modules.auction.task import read_pair, watch_reveal
from cloud_nte.game.modules.auction.vision import (
    can_skip_animation,
    classify_pair,
    loss_wallet,
    revealed_rivals,
)
from cloud_nte.runtime.browser import TaskError

CONFIRM = (0.55, 0.63, 0.11, 0.06)


class AuctionSession:
    def __init__(self, game, settings: AuctionConfig):
        self.game, self.settings = game, settings
        self.controls = Controls(game)
        self.book = SessionBook(game.ctx)
        self.log = AuctionLog(game.ctx, settings)
        self.end_panel = None
        self.animation_skipped = False
        self.receipts = []
        self.spent = 0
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

    async def read(self, *, keypad=False, settling=False, scene=None):
        started = time.monotonic()
        screen, pair, _ = await read_pair(self.game, keypad=keypad, scene=scene)
        if screen.phase != "blocked" and self.controls.stalled(pair):
            # Transitions can straddle an input or duplicate the last video
            # frame. Discard both observations, never repeat the input.
            self.log.write(
                "stalled_pair",
                stage=scene or screen.phase,
                frames=[s.video_frames for s in pair],
                last_input=self.controls.last_input,
            )
            await asyncio.sleep(0.4)
            screen, pair, _ = await read_pair(self.game, keypad=keypad, scene=scene)
        self.controls.accept(pair)
        self.log.panel(screen, pair)
        if self.log.debug:
            stage = "keypad" if keypad else "settlement" if settling else scene or screen.phase
            self.log.timing(stage, screen, pair, time.monotonic() - started)
            if stage in ("effect", "keypad", "instrument", "board", "dark") and self.log.index:
                self.log.write(
                    "paired_read",
                    stage=stage,
                    phase=screen.phase,
                    seconds=screen.seconds,
                    age_ms=round((time.monotonic() - pair[-1].captured_at) * 1000),
                    elapsed_ms=round((time.monotonic() - started) * 1000),
                    cropped=[s.cropped for s in pair],
                    digits=[s.numbers for s in pair],
                )
        self.last_phase = screen.phase
        return screen, pair

    async def read_keypad(self):
        return await self.read(keypad=True)

    async def lobby(self, *, venue=None, assets=None, attempts=3):
        for _ in range(attempts):
            hall, pair = await self.read()
            if hall.phase == "lobby":
                require(
                    hall.venue in HALLS
                    and hall.assets is not None
                    and (venue is None or hall.venue == venue)
                    and (assets is None or hall.assets == assets),
                    "未核对会场和资产，停止匹配",
                )
                return hall, pair
            # The bottom bar is drawn before hall/asset labels during return.
            # No input until a new pair confirms the full lobby.
            require(
                hall.phase in {"unknown", "settlement"}
                or hall.reason == "未确认大厅，存在兑换入口，停止操作",
                f"未返回安全大厅。{hall.reason}",
            )
            await asyncio.sleep(0.38)
        raise TaskError("auction_state_unknown", "等待大厅超时，不重复退出或匹配")

    async def select(self, hall, pair, venue):
        if hall.venue == venue:
            return hall, pair
        await self.controls.button(pair, (0.87, 0.60, 0.09, 0.07), "选择会场")
        cards, pair = await self.read()
        require(cards.phase == "venues", "未确认三张会场卡片")
        x = {"海贝场": 0.24, "珊瑚场": 0.50, "真珠场": 0.76}[venue]
        await self.controls.button(pair, (x - 0.05, 0.71, 0.10, 0.06), venue, settle=1.3)
        return await self.lobby(venue=venue, assets=hall.assets)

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
        await self.controls.button(pair, (0.76, 0.89, 0.21, 0.065), "开始匹配")
        prompt, pair = await self.read()
        require(
            prompt.phase == "admission"
            and prompt.quoted_fee == self.ticket
            and all(len(sample.hits) == 4 for sample in pair),
            "入场费与所选会场不符，停在提示页",
        )
        self.book.admit(index, hall.assets, self.ticket)
        if self.paid:
            self.book.action(index, "admission", hall.assets, self.ticket, venue=self.venue)
        self.log.write(
            "admission", venue=hall.venue, assets=hall.assets, entry_fee=prompt.quoted_fee
        )
        self.end_panel = None
        self.animation_skipped = False
        self.entered_at = time.time()
        self.report(f"{self.venue} · 第 {index} 局 · 入场费 {self.ticket:,}")
        await self.controls.button(pair, CONFIRM, "确认")
        # The matched toast overlays a fully usable-looking lobby. Never match twice.
        await asyncio.sleep(4)
        for _ in range(30):
            board, pair = await self.read(scene="board")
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
        self.log.write("withdraw_sent", round_no=board.round_no)

    async def wait_for_intel(self, board, pair):
        """The CN round header changes before the assistant's reveal updates the price."""
        if board.seconds <= 40 or board.field == "紧迫危机":
            return board, pair
        # A normal round starts with 47–50s. In particular 小吱's R3
        # reveal can still be animating at 42s on this stream. Wait once,
        # before opening the keypad, and only re-read the unchanged round.
        remaining = pair[-1].captured_at + board.seconds - time.monotonic()
        await asyncio.sleep(max(0, min(8, remaining - 39)))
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

    async def play(self, index, opening, pair, starting):
        """Advance only on our exact revealed bid followed by the next live panel."""
        board = opening
        bids = []
        while True:
            reds = visible_red(pair)
            tool = choose_tool(self.settings, board, reds, self.available)
            # Allow time for the menu, selection, effect and two keyboard
            # reads at this connection's observed OCR speed. Prefer a bid
            # without an instrument to timing out after consuming it.
            if tool:
                elapsed = time.monotonic() - pair[0].captured_at
                left = board.seconds - (time.monotonic() - pair[1].captured_at)
                if left < max(35, 15 + 5 * elapsed):
                    self.report("本轮识别耗时较长，保留仪器，优先核对报价")
                    tool = None
            if tool:
                used = await use_tool(self, index, board, pair, tool)
                if not used:
                    self.log.rounds[board.round_no]["reason"] = "仪器操作后未及时确认盘面"
                    break
                board, pair = used
                reds = visible_red(pair)
            elif self.paid and board.seconds > 40:
                ready = await self.wait_for_intel(board, pair)
                if not ready:
                    self.log.rounds[board.round_no]["reason"] = "等待情报后未核实该轮盘面"
                    break
                board, pair = ready
                reds = visible_red(pair)
            turn = self.log.rounds[board.round_no]
            instrument_cost = sum(TOOLS[t] for t in self.consumed)
            if self.pending_tool:
                instrument_cost += TOOLS[self.pending_tool[0]]
            if instrument_cost:
                turn["instrument_cost"] = instrument_cost
            if self.paid:
                turn["available"] = spendable(self.settings, board.assets, self.spent)
            gold = visible_gold(pair)
            targets = confirmed_targets(pair, board.estimate) if self.paid else ()
            if targets:
                turn["targets"] = targets
            offer = fixed_offer(
                self.settings,
                board,
                reds=reds,
                gold=gold,
                targets=targets,
                history=bids,
                instruments=instrument_cost,
                starting=starting,
                spent=self.spent,
            )
            price = offer.amount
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
                ceiling=offer.ceiling, reason=offer.reason, valuation=offer.value, planned=price
            )
            if self.paid:
                if offer.rival is not None:
                    turn["rival"] = offer.rival
                    turn["target"] = offer.target
            if board.seconds < (12 if self.paid else 16):
                turn["reason"] = "倒计时不足，未操作"
                self.log.write("wait", round_no=board.round_no, reason="倒计时不足")
                self.report("倒计时不足，不操作键盘或确认框，只等待结算")
                break
            if not price or (not self.paid and (board.field == "紧迫危机" or board.seconds < 26)):
                self.log.write("withdraw_intent", round_no=board.round_no, estimate=board.estimate)
                self.book.reserve(index, board.round_no, 0)
                self.pending = 0
                await self.withdraw(board, pair)
                break
            detail = ""
            if self.paid:
                r = reds if reds is not None else "?"
                g = gold if gold is not None else "?"
                detail = f" · 可见 {r} 红 {g} 金 · 上限 {offer.ceiling:,}"
            self.report(
                f"第 {board.round_no} 轮 · 估价 {board.estimate:,}，计划出价 {price:,} · {offer.reason}{detail}",
                estimate=board.estimate,
                round_no=board.round_no,
                suggested_bid=price,
            )
            if self.paid:
                require(
                    price <= spendable(self.settings, board.assets, self.spent),
                    "出价超过实际可用额度",
                )
                if board.seconds < 16:
                    turn["reason"] = "剩余时间不足以核实报价"
                    self.report("本轮剩余时间不足以回读完整报价，等结算")
                    break
            try:
                _, pair, deadline = await fill_price(
                    self.controls, self.read_keypad, board, pair, price, compact=self.paid
                )
            except TaskError as error:
                if (
                    not self.paid
                    or error.code != "auction_unconfirmed"
                    or self.last_phase == "blocked"
                ):
                    raise
                # No confirmation is possible here. Await settlement without
                # any further keyboard events or replaying an earlier offer.
                self.log.rounds[board.round_no].update(reason="输入未核实，未提交")
                self.log.write("unconfirmed_input", round_no=board.round_no, reason=error.message)
                self.report("未提交报价，等待结算核对余额。" + error.message)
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
                pair, (0.62, 0.86, 0.14, 0.065), "确认出价", deadline=deadline
            )
            self.log.write("bid_sent", round_no=board.round_no, bid=price)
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
                bids[-1].update(visible_red=reds, targets=targets)
            self.report(f"已发送 {price:,}，等待本方席位揭价", committed=price)
            follow = await self.next_board(board, bids[-1])
            if follow is None:
                break
            board, pair = follow
        return bids

    async def next_board(self, board, bid):
        # The keypad closes before the reveal appears. Use all adjacent pairs
        # for this short receipt, including the gap between two OCR batches.
        await asyncio.sleep(0.25)
        previous = None
        for _ in range(45):
            current, pair = await self.read(scene="dark" if board.field == "天黑了" else "reveal")
            require(
                current.phase not in {"blocked", "admission", "withdrawal", "lobby", "venues"},
                "报价后出现未知页面，停止操作",
            )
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
                    return None
            if (
                self.paid
                and not bid["verified"]
                and current.phase == "waiting"
                and board.field != "天黑了"
                and (current.round_no, current.seat_no, current.assets)
                == (board.round_no, board.seat_no, board.assets)
            ):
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
                    self.report("未连续核对席位揭价和新回合，停止输入，只等待结算")
                    return None
                self.pending = 0
                return current, pair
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
            and hall.venue == self.venue
            and hall.assets is not None
            and hall.assets >= opening.assets
            and not self.pending_tool,
            "未确认未中标的大厅余额，保留原局待核账",
        )
        self.report("结算卡缺少完整数字，核对本局竞拍历史")
        details = await read_history(self.game, confirmed=(hall, pair))
        end, _, aborted = history_result(
            details, self.venue, self.entered_at, stopped, opening.assets
        )
        require(not aborted and end.assets == hall.assets, "竞拍记录与本局不一致，停止匹配")
        hall, pair = await self.lobby(venue=self.venue, assets=end.assets)
        self.log.write("history_verified", price=end.sale_price, reward=end.reward)
        return hall, pair, end, red, {"red_total": None, "history_verified": True}

    async def settle(self, opening):
        async with asyncio.timeout(420):
            uncertain_cards = 0
            while True:
                if self.end_panel:
                    end, pair = self.end_panel
                    self.end_panel = None
                else:
                    end, pair = await self.read(settling=True)
                if end.phase == "lobby" and uncertain_cards:
                    return await self.check_loss_history(opening, end, pair)
                require(
                    end.phase not in {"blocked", "lobby", "admission", "withdrawal", "venues"},
                    "未读到本局结算，停止后续匹配",
                )
                if end.phase != "settlement":
                    await asyncio.sleep(2)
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
                    if uncertain_cards >= 3 and self.entered_at and not self.pending_tool:
                        wallet = loss_wallet(pair, opening.assets)
                        if wallet is not None:
                            exit_seconds(pair)
                            await self.controls.button(pair, EXIT, EXIT_LABEL, minimum=0.90)
                            hall, fresh = await self.lobby(
                                venue=self.venue, assets=wallet, attempts=10
                            )
                            return await self.check_loss_history(
                                opening, hall, fresh, visible_red(pair)
                            )
                    if not self.animation_skipped and can_skip_animation(pair):
                        await self.controls.button(pair, (0.69, 0.89, 0.13, 0.075), "跳过动画")
                        self.animation_skipped = True
                        self.log.write("skip_sent")
                        self.report("已点击跳过动画，等待最终结算")
                    else:
                        await asyncio.sleep(0.5)
                    continue
                final_red = visible_red(pair)
                complete_grid = all(s.full_grid for s in pair)
                debit = opening.assets - end.assets
                if debit > 0:
                    require(
                        debit == self.pending == end.sale_price
                        and not end.reward
                        and debit <= spendable(self.settings, opening.assets, self.spent),
                        "成交扣款与本方报价或预算不一致",
                    )
                    if self.paid:
                        self.report(f"已核对成交价 {debit:,}，正在核对本局藏品")
                        self.book.action(
                            self.log.index,
                            "won",
                            opening.assets,
                            debit,
                            value=end.actual_value,
                            wallet=end.assets,
                        )
                        hall, pair, sale = await sell_lot(self, end, pair)
                        return hall, pair, end, final_red, sale
                elif end.reward is None:
                    continue
                else:
                    require(-debit == end.reward, "结算奖励与资产变化不符")
                exit_seconds(pair)
                self.report(
                    f"本局支出 {max(0, debit):,}，奖励 {end.reward or 0:,}，正在核对大厅余额"
                )
                await self.controls.button(pair, EXIT, EXIT_LABEL, minimum=0.90)
                hall, pair = await self.lobby(venue=self.venue, assets=end.assets, attempts=10)
                return (
                    hall,
                    pair,
                    end,
                    final_red,
                    {"red_total": final_red if complete_grid else None},
                )

    def close_match(
        self, index, opening, board, bids, result, now, *, recovered_at=None, recovery=None
    ):
        hall, pair, end, final_red, sale = result
        price = max(0, board.assets - end.assets)
        if price and bids:
            bids[-1]["verified"] = True
            self.log.rounds[bids[-1]["round_no"]]["verified"] = True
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
            "assistant": self.settings.helper if self.paid else None,
            "instrument_policy": self.settings.instruments,
            "instruments": self.consumed,
            "instrument_cost": cost,
            "refill": self.refill,
            "duration": round(time.monotonic() - now, 2),
            "ended": recovered_at if recovered_at is not None else time.time(),
            "rounds": list(self.log.rounds.values()),
            "visible_red": final_red,
            "red_total": sale.get("red_total"),
            "red_acquired": red,
            "sale_policy": sale.get("sale_policy"),
            "red_value": sale.get("red_value"),
            "skip_sent": self.animation_skipped,
            "won": bool(price),
            "spent": spent,
            "paid": price,
            "ticket": self.ticket,
            "winning_round": bids[-1]["round_no"] if price and bids else None,
            "sold": sold,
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
        self.book.close(index, receipt, recovery=recovery)
        self.log.write("closed", receipt=receipt)
        self.receipts.append({**receipt, "bids": bids})
        self.pending = 0
        self.reds += red
        self.spent += price
        self.report(
            f"第 {index} 局 · {'中标' if price else '未中标'} · 余额 {cash:+,} · 获得红品 {red} 件",
            **{k: v for k, v in receipt.items() if k != "rounds"},
        )
        if self.log.debug:
            self.log.prune()
        return hall, pair

    async def run(self):
        require(self.paid or self.settings.mode in SEA_RATES, "未选择竞拍模式")
        started = time.monotonic()
        hall, pair = await self.lobby()
        original, starting = hall.venue, hall.assets
        self.book.begin()
        self.log.write(
            "start", venue=original, assets=starting, settings=self.settings.model_dump()
        )
        reason = ""
        for index in count(1):
            now = time.monotonic()
            deadline = getattr(self.game, "session_deadline", None)
            reason = stop_reason(
                self.settings,
                matches=index - 1,
                elapsed=now - started,
                reds=self.reds,
                assets=hall.assets,
                spent=self.spent,
                remaining=deadline - asyncio.get_running_loop().time() if deadline else None,
            )
            if reason:
                self.report(reason)
                break
            self.log.begin_match(index)
            opening = hall.assets
            self.consumed, self.refill = [], 0
            if index == 1:
                hall, pair = await self.select(hall, pair, self.venue)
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
        if not self.receipts:
            return skip(reason, verified=True, matches=0, stop_reason=reason)
        await self.select(hall, pair, original)

        def total(key):
            return sum(r[key] for r in self.receipts)

        details = dict(
            matches=len(self.receipts),
            mode=self.settings.mode,
            won_matches=total("won"),
            red_acquired=self.reds,
            stop_reason=reason,
            net_income=total("net_income"),
            cash_change=hall.assets - starting,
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
            restored_venue=original,
            assets=hall.assets,
        )
        if self.log.debug:
            details.update(history_file=self.log.path.name, receipts=self.receipts)
        return complete(
            f"{self.venue} · {len(self.receipts)} 局中标 {total('won')} 局，"
            f"获得红品 {self.reds} 件，余额变化 {hall.assets - starting:+,} · {reason}",
            **details,
        )


async def run_session(game, settings):
    session = AuctionSession(game, settings)

    def failure_details():
        details = dict(
            matches=len(session.receipts), submitted=session.submitted, committed=session.pending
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
