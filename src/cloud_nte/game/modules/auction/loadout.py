"""Verify the equipped kit, optional refills, consumable use and assistant selection."""

import asyncio
import re
import time

from cloud_nte.game.common.visual import normalized_text
from cloud_nte.game.modules.auction.config import HALLS
from cloud_nte.game.modules.auction.controls import fresh_pair, paired_button
from cloud_nte.game.modules.auction.ledger import require
from cloud_nte.game.modules.auction.policy import spendable
from cloud_nte.game.modules.auction.vision import (
    _in,
    _number,
    amount,
    modal_conflict,
    same_turn,
    unique_hit,
)

KIT = "超级品鉴仪器组"
TOOLS = {
    "特殊鉴定仪器": 50_000,
    "超级品鉴仪器": 10_000,
    "超级尺寸仪器": 10_000,
    "超级鉴定仪器": 10_000,
    "金品计数仪器": 20_000,
}
TOOL_ROWS = dict(zip(TOOLS, (0.291, 0.414, 0.536, 0.658, 0.781)))
ASSISTANT_CARD = (0.845, 0.78, 0.11, 0.08)
HELPER_TITLE = (0.085, 0.07, 0.18, 0.095)
KIT_CARD = (0.62, 0.69, 0.19, 0.08)
KIT_PRICE = (0.17, 0.858, 0.13, 0.08)
KIT_ASSETS = (0.14, 0.024, 0.14, 0.072)
KIT_BUTTON = (0.30, 0.85, 0.17, 0.09)


def both(pair, region, name, *, minimum=0.88):
    return all(unique_hit(s.hits, region, name, minimum=minimum) for s in pair)


def selected(pair, name):
    if not both(pair, HELPER_TITLE, "竞拍帮手列表") or not both(
        pair, (0.66, 0.375, 0.16, 0.087), "技能描述"
    ):
        return False
    if name == "小吱":
        return both(pair, (0.58, 0.44, 0.24, 0.064), "下午茶")
    return both(pair, (0.635, 0.19, 0.21, 0.12), name)


async def _read_panel(session, ready):
    for attempt in range(3):
        page, pair = await session.read()
        if ready(pair) or attempt == 2 or page is None or page.phase not in {"unknown", "lobby"}:
            return page, pair
        await asyncio.sleep(0.4)


async def choose_helper(session, hall, pair):
    """Use the unique skill on the detail panel when the stylized lobby name is weak."""
    name = session.settings.helper
    if both(pair, ASSISTANT_CARD, name):
        return hall, pair
    require(
        hall.phase == "lobby" and hall.assets is not None and hall.venue == session.settings.hall,
        "未核实帮手面板入口",
    )
    await session.controls.tap(0.901, 0.77)
    _, pair = await _read_panel(session, lambda p: both(p, HELPER_TITLE, "竞拍帮手列表"))
    require(both(pair, HELPER_TITLE, "竞拍帮手列表"), "未打开竞拍帮手列表")
    if not selected(pair, name):
        # Known default top scroll position. Verify neighbours before using the
        # 小吱 card, whose stylized name is not reliable enough for OCR.
        require(
            both(pair, (0.10, 0.46, 0.15, 0.08), "阿德勒")
            and both(pair, (0.26, 0.46, 0.14, 0.08), "哈尼娅")
            and both(pair, (0.41, 0.46, 0.14, 0.08), "九原"),
            "帮手位置与列表不符",
        )
        await session.controls.tap(*((0.179, 0.69) if name == "小吱" else (0.327, 0.38)))
        _, pair = await _read_panel(session, lambda p: selected(p, name))
    require(selected(pair, name), f"无法确认已选中{name}，停止匹配")
    await session.controls.button(pair, (0.64, 0.77, 0.2, 0.10), "确认")
    hall, pair = await session.lobby(venue=hall.venue, assets=hall.assets)
    session.report(f"已核对竞拍帮手 · {name}")
    return hall, pair


def choose_tool(settings, board, reds, available, *, consumed=()):
    if (
        settings.instruments == "off"
        or board.field == "紧迫危机"
        or board.seconds < 32
        # First-round scouting uses identification regardless of colour.
        or (
            reds is None
            and not (board.round_no == 1 and (settings.red_scout or settings.xiaozhi_red))
        )
        or not board.estimate
        or board.estimate >= 1_000_000
    ):
        return None
    if board.round_no == 2 and settings.red_scout:
        if reds and tuple(consumed) == ("超级鉴定仪器",) and "超级品鉴仪器" in available:
            return "超级品鉴仪器"
        return None
    if board.round_no != 1 or consumed:
        return None
    if settings.mode == "profit" and (reds or board.estimate >= 600_000):
        return None
    if "超级鉴定仪器" in available:
        return "超级鉴定仪器"
    return None


def _used_tools(hits):
    return tuple(
        name
        for name, y in TOOL_ROWS.items()
        if unique_hit(hits, (0.47, y - 0.05, 0.12, 0.095), "已使用")
    )


def kit_info(hits):
    if not (
        unique_hit(hits, (0.02, 0.1, 0.14, 0.09), "仪器组合")
        and unique_hit(hits, (0.26, 0.18, 0.21, 0.09), "内含下列仪器")
        and all(
            unique_hit(hits, (0.27, y - 0.04, 0.20, 0.08), name) for name, y in TOOL_ROWS.items()
        )
    ):
        return None
    return _used_tools(hits), _number(hits, KIT_PRICE), _number(hits, KIT_ASSETS)


def _partial_kit(pair, assets):
    """Carry incomplete evidence forward only as a veto, never as a purchase quote."""

    def amounts(region):
        return {
            amount(h.text, exact_digits=True)
            for s in pair
            for h in s.hits
            if _in(h, region) and re.search(r"\d", h.text)
        }

    used, other = (_used_tools(s.hits) for s in pair)
    prices = amounts(KIT_PRICE)
    require(
        used == other
        and amounts(KIT_ASSETS) <= {assets}
        and None not in prices
        and len(prices) <= 1
        and (not used or prices <= {sum(TOOLS[t] for t in used)}),
        "仪器库存、报价或资产冲突，停止复读",
    )
    return used, next(iter(prices), None), assets


async def read_kit(session, hall, pair):
    """A partial kit sorts first. A complete one is near the bottom of the list."""
    require(both(pair, KIT_CARD, KIT), "未确认当前装备的仪器组")
    await session.controls.tap(0.732, 0.778, settle=1.1)

    def kit_ready(samples):
        return both(samples, (0.02, 0.1, 0.14, 0.09), "仪器组合")

    page, pair = await _read_panel(session, kit_ready)
    if page == hall and both(pair, KIT_CARD, KIT):
        # A click immediately after returning from this panel may be ignored.
        # Only the read-only kit entrance is safe to try again.
        await session.controls.leave_card()
        page, pair = await session.read()
        if page == hall and both(pair, KIT_CARD, KIT):
            await session.controls.button(pair, KIT_CARD, KIT, settle=1.1)
            _, pair = await _read_panel(session, kit_ready)
    if (
        both(pair, (0.02, 0.1, 0.14, 0.09), "仪器组合")
        and both(pair, (0.03, 0.20, 0.12, 0.08), "初级泛用仪器组")
        and all(_number(s.hits, KIT_ASSETS) == hall.assets for s in pair)
    ):
        # The wheel can change the selection without moving the list.
        # Jump to its bottom through the left scrollbar, then verify the tail.
        await session.controls.tap(226 / 960, 426 / 540, settle=1.1)
        _, pair = await _read_panel(
            session, lambda p: both(p, (0.03, 0.64, 0.12, 0.09), "至尊仪器组")
        )
        require(
            both(pair, (0.02, 0.1, 0.14, 0.09), "仪器组合")
            and both(pair, (0.03, 0.64, 0.12, 0.09), "至尊仪器组")
            and all(_number(s.hits, KIT_ASSETS) == hall.assets for s in pair),
            "未能核对仪器组列表末尾",
        )
        await session.controls.button(pair, (0.03, 0.32, 0.12, 0.09), KIT)
        _, pair = await _read_panel(session, lambda p: all(kit_info(s.hits) for s in p))
    previous = None
    for _ in range(2):
        first, second = [kit_info(s.hits) for s in pair]
        if (
            previous is None
            and kit_ready(pair)
            and (not first or first != second or first[2] is None)
        ):
            previous = _partial_kit(pair, hall.assets)
            session.report("仪器组或资产缺读，原位复读一次", kit_reads=[first, second])
            _, pair = await session.read()
            continue
        require(first and first == second and first[2] == hall.assets, "无法确认当前仪器组及资产")
        used, price, _ = first
        expected = sum(TOOLS[name] for name in used)
        if previous:
            known, quoted, _ = previous
            require(
                (not known or known == used) and (quoted is None or quoted == price),
                "复核时仪器库存或定价变化",
            )
        label = "一键补全" if used else "使用"
        if both(pair, KIT_BUTTON, label):
            if price == expected:
                return pair, first
            # The isolated zero on a complete kit is often undetected.
            # Leave price unknown. Only Escape and an unchanged lobby
            # balance are allowed here, never a refill or a Use click.
            x, y, w, h = KIT_PRICE
            if (
                not used
                and price is None
                and not any(
                    (x <= hit.x <= x + w and y <= hit.y <= y + h)
                    or re.search("已使用|购买|补全", hit.text)
                    for sample in pair
                    for hit in sample.hits
                )
            ):
                return pair, first
        # The small used badge or footer can fade in late. Only observe
        # again before any purchase intent, never retry a conflicting quote.
        if previous or (used and price is not None and price != expected):
            break
        previous = first
        _, pair = await session.read()
    require(False, "仪器组定价与库存不符，未补购")


REFILL_CONFIRM = (0.55, 0.63, 0.11, 0.06)
REFILL_CANCEL = (0.34, 0.63, 0.11, 0.06)
REFILL_CLICKS = 3


def _same_kit(hits, quote):
    return (
        kit_info(hits) == quote
        and unique_hit(hits, KIT_BUTTON, "一键补全", minimum=0.88)
        and not any(
            re.search(
                "提示|确认|取消|消耗|购买|支付|付费|时长|充值|兑换|出售|扣款|重连|断开",
                normalized_text(h.text),
            )
            for h in hits
        )
    )


def _refill_fields(pair, price, *, assets=None, opening=None):
    fields = (
        ("标题", (0.44, 0.3, 0.12, 0.09), "提示", 0.94),
        ("金额", (0.31, 0.42, 0.38, 0.17), rf"是否消耗{price:,}金贝铢一键补全\?", 0.90),
        ("取消", REFILL_CANCEL, "取消", 0.94),
        ("确认", REFILL_CONFIRM, "确认", 0.94),
    )
    scores = []
    missing = set()
    conflict = len(pair) != 2
    for sample in pair:
        hits = sample.hits
        matched = []
        frame = {}
        for key, region, pattern, threshold in fields:
            hit = unique_hit(hits, region, pattern, minimum=0)
            frame[key] = round(hit.score, 3) if hit else None
            if hit:
                matched.append(hit)
            if not hit or hit.score < threshold:
                missing.add(key)
        scores.append(frame)
        # A pair straddling the entrance can still show the exact old kit
        # in one frame. It is missing the dialog, not evidence of another price.
        if not matched and opening and _same_kit(hits, opening):
            continue
        # Even a weak extra line can be a different amount or a connection alert.
        if modal_conflict(hits, matched) or any(
            normalized_text(h.text) in {"使用", "已补全", "补全成功"}
            or (
                assets is not None
                and _in(h, KIT_ASSETS)
                and re.search(r"\d", h.text)
                and amount(h.text, exact_digits=True) != assets
            )
            for h in hits
        ):
            conflict = True
    return scores, missing, conflict


def refill_prompt(pair, price):
    _, missing, conflict = _refill_fields(pair, price)
    return not missing and not conflict


async def verified_refill_preview(session, pair, quote):
    """Reopen only from the original, still unpaid inventory, never from a dialog."""
    _, price, assets = quote
    require(all(_same_kit(s.hits, quote) for s in pair), "仪器组存在其他提示，未打开补全")
    for click in range(REFILL_CLICKS):
        if click:
            session.report(f"原仪器组、缺项、价格和余额未变，补点一键补全第 {click} 次")
        await session.controls.button(pair, KIT_BUTTON, "一键补全", deliberate=True, settle=1.8)
        _, pair = await session.read()
        if not all(_same_kit(s.hits, quote) for s in pair):
            break
        # A late modal can arrive between reads. Inspect the second pair before
        # any new input, including Escape when the optional refill is skipped.
        await asyncio.sleep(0.35)
        previous = pair
        _, pair = await session.read()
        if not all(_same_kit(s.hits, quote) for s in pair):
            break
        require(fresh_pair(previous, pair), "补全入口画面未更新，未重复点击")
    else:
        session.report("补全预览未打开，原库存与资产未变，本局仅用库存")
        return None

    for attempt in range(2):
        scores, missing, conflict = _refill_fields(pair, price, assets=assets, opening=quote)
        if conflict:
            reason = "补全金额或控件不符、存在额外文字或弹窗缺失"
        elif missing:
            reason = "补全预览缺读或低置信度：" + "、".join(sorted(missing))
        elif not _stable_refill_buttons(pair):
            reason = "补全预览按钮尚未稳定"
        else:
            return pair
        retry = not conflict and not attempt
        session.report(reason + ("，仅复读一次" if retry else "，未确认扣款"), refill_scores=scores)
        require(retry, reason)
        await asyncio.sleep(0.35)
        _, pair = await session.read()


def _stable_refill_buttons(pair):
    return all(
        paired_button(pair, region, name, minimum=0.94, allow_motion=True)
        for region, name in ((REFILL_CANCEL, "取消"), (REFILL_CONFIRM, "确认"))
    )


async def _confirm_refill(session, pair, quote):
    """One recorded intent. Only a continuously visible, unchanged modal can retry."""
    _, price, assets = quote
    for click in range(REFILL_CLICKS):
        if click:
            session.report(f"原补全提示仍在，金额 {price:,}，补点确认第 {click} 次")
        await session.controls.button(
            pair, REFILL_CONFIRM, "确认", minimum=0.94, deliberate=True, settle=1.3
        )
        previous = pair
        view, pair = await session.read()
        if view.phase == "lobby" and view.assets == assets:
            # The hall can appear before its balance refresh. Only read again.
            await asyncio.sleep(0.35)
            return None
        # The generic observer blocks all 补全 controls. Only that specific
        # overlay is eligible here. Hand all transitions back to lobby().
        if view.phase != "blocked" or view.assets not in (None, assets):
            break
        _, missing, conflict = _refill_fields(pair, price, assets=assets)
        require(not conflict, "补全确认后出现冲突信息，不重复扣款，保留待核账记录")
        if missing or not fresh_pair(previous, pair) or not _stable_refill_buttons(pair):
            # Loss of the original prompt revokes all further clicks. Allow
            # a partial closing animation to finish before checking the lobby.
            await asyncio.sleep(0.35)
            return None
    else:
        require(False, "补全确认提示未退出，已达点击上限，保留待核账记录")
    return view, pair


async def prepare_kit(session, hall, pair, index):
    settings = session.settings
    session.available = set()
    session.refill = 0
    if settings.instruments == "off" or not both(pair, KIT_CARD, KIT):
        return hall, pair
    pair, first = await read_kit(session, hall, pair)
    used, price, assets = first
    session.available = set(TOOLS) - set(used)
    need = "超级鉴定仪器"
    ticket = HALLS[hall.venue]
    preview = None
    if (
        settings.instruments == "refill"
        and need in used
        and price
        and price == sum(TOOLS[name] for name in used)
        and spendable(settings, assets, session.spent) > price + ticket.entry_fee
        and assets - price >= ticket.minimum_assets
    ):
        preview = await verified_refill_preview(session, pair, first)
    if preview:
        session.book.action(index, "refill", assets, price, items=used)
        session.log.write("refill_intent", cost=price, items=used)
        observed = await _confirm_refill(session, preview, first)
        # A successful refill returns directly to the lobby. Do not press Escape.
        hall, pair = await session.lobby(
            venue=hall.venue, assets=assets - price, attempts=5, observed=observed
        )
        require(both(pair, KIT_CARD, KIT), "补全后装备的仪器组发生变化")
        session.refill, session.available = price, set(TOOLS)
        session.spent += price
        session.log.write("refill", cost=price)
        session.report(f"已核对补全仪器组，扣款 {price:,}")
        return hall, pair
    await session.game.press("Escape", settle=0.55)
    if used:
        # A partial kit has a permanent 一键补全 button. If Escape was lost,
        # allow one more Escape only after two fresh reads of the original
        # unpaid inventory. A late popup or changed wallet gets no input.
        for attempt in range(2):
            view, current = await session.read()
            if (
                view.phase != "blocked"
                or not all(_same_kit(s.hits, first) for s in current)
                or any(
                    normalized_text(h.text)
                    in {"获得物品", "领取", "已补全", "补全成功", "开始匹配"}
                    for s in current
                    for h in s.hits
                )
            ):
                return await session.lobby(
                    venue=hall.venue, assets=assets, observed=(view, current)
                )
            if not fresh_pair(pair, current, after_input=session.controls.last_input):
                break
            if attempt:
                session.report("原仪器组库存和余额未变，补按一次 Esc 返厅")
                await session.game.press("Escape", settle=0.55)
            else:
                pair = current
                await asyncio.sleep(0.35)
    return await session.lobby(venue=hall.venue, assets=assets - session.refill)


TOOL_BUTTON = (0.15, 0.90, 0.12, 0.065)
PANEL_TITLE = (0.025, 0.115, 0.1, 0.07)
USE_BUTTON = (0.13, 0.85, 0.15, 0.09)


def selected_tool_row(frame):
    """Find the only pair of pink horizontal borders in the in-game tool list."""
    if frame.pixels is None or frame.width < 960 or frame.width * 9 != frame.height * 16:
        return None
    import cv2

    pixels = cv2.resize(frame.pixels, (960, 540), interpolation=cv2.INTER_AREA)
    hue, sat, val = cv2.split(cv2.cvtColor(pixels[:455, 70:315], cv2.COLOR_BGR2HSV))
    rows = ((hue >= 150) & (hue <= 178) & (sat > 40) & (val >= 180)).mean(axis=1)
    marks = []
    for i in range(5):
        y = 140 + 66 * i
        if rows[y - 22 : y - 11].max() > 0.72 and rows[y + 36 : y + 47].max() > 0.72:
            marks.append(i)
    return marks[0] if len(marks) == 1 else None


def _same_list(pair, board):
    return len(pair) == 2 and all(
        unique_hit(s.hits, PANEL_TITLE, "仪器列表")
        and unique_hit(s.hits, (0.40, 0.14, 0.17, 0.06), f"竞拍第{board.round_no}回合")
        and unique_hit(s.hits, (0.85, 0.90, 0.12, 0.065), "出价")
        and unique_hit(s.hits, USE_BUTTON, "使用")
        and _number(s.hits, (0.85, 0.03, 0.14, 0.06)) == board.assets
        and not any(
            re.search("购买|补全|兑换|确认|竞拍结束|出售|断开|重连|取消", normalized_text(h.text))
            for h in s.hits
        )
        for s in pair
    )


def tool_choice(pair, board, name):
    """Rows close up as consumables are spent. Match the current item, never a fixed slot."""
    if not _same_list(pair, board):
        return None
    indices = []
    for s in pair:
        item = unique_hit(s.hits, (0.095, 0.225, 0.16, 0.56), name)
        if not item:
            return None
        row = round((item.y * 540 - 140) / 66)
        if not 0 <= row < 5 or abs(item.y * 540 - 140 - row * 66) > 5:
            return None
        indices.append(row)
    return indices[0] if indices[0] == indices[1] else None


def _selected_seconds(pair, board, name, row):
    """Only an advancing, actionable list can prove the same kit slot is still available."""
    if tool_choice(pair, board, name) != row or not all(s.tool_row == row for s in pair):
        return None
    seconds = []
    for sample in pair:
        clock = unique_hit(sample.hits, (0.465, 0.047, 0.08, 0.05), r"00:[0-5][0-9]")
        if not clock or any(
            0.33 < h.x < 0.65 and name in normalized_text(h.text) for h in sample.hits
        ):
            return None
        seconds.append(int(normalized_text(clock.text)[-2:]))
    if pair[0].video_frames < pair[1].video_frames and 0 < seconds[1] <= seconds[0] < board.seconds:
        return seconds[1]
    return None


def consumed(session, name):
    session.consumed.append(name)
    session.available.discard(name)
    session.log.rounds.setdefault(session.pending_tool[1], {"round_no": session.pending_tool[1]})[
        "instrument"
    ] = name
    session.log.write("instrument", name=name, cost=TOOLS[name], round_no=session.pending_tool[1])
    session.pending_tool = None
    session.report(f"已核对使用{name}，耗材计价 {TOOLS[name]:,}")


async def reconcile_consumption(session, hall, pair):
    """If the on-board effect was obscured, check inventory once. No refill here."""
    name, _ = session.pending_tool
    require(both(pair, KIT_CARD, KIT), "需复核仪器库存，未确认原组合")
    _, first = await read_kit(session, hall, pair)
    if name in first[0]:
        consumed(session, name)
    else:
        session.report("已复核库存，仪器未消耗")
        session.pending_tool = None
    await session.game.press("Escape", settle=0.55)
    return await session.lobby(venue=hall.venue, assets=hall.assets)


async def use_tool(session, index, board, pair, name):
    require(name in session.available and name in TOOLS, "仪器库存未确认")
    deadline = pair[-1].captured_at + board.seconds
    # Account for the effect animation, another board read and the measured
    # keyboard cycle even if a list read falls back to full-frame OCR.
    timing = getattr(session, "bid_timing", None)
    reserve = timing.reserve() if timing else 20
    started = time.monotonic()
    await session.controls.button(pair, TOOL_BUTTON, "仪器", settle=0.75, deadline=deadline - 21)
    for attempt in range(2):
        current, panel = await session.read(scene="instrument")
        row = tool_choice(panel, board, name)
        if row is not None:
            break
        if current and current.phase == "bidding":
            # A missed opening tap leaves the full bidding bar visible. Reopen
            # only here, before reserving or using any instrument.
            if not same_turn(current, board):
                return None
            deadline = min(deadline, panel[-1].captured_at + current.seconds)
            if (
                attempt
                or current.seconds == board.seconds
                or time.monotonic() + reserve + 14 >= deadline
            ):
                session.report("仪器列表未打开，按原轮最新盘面报价")
                return current, panel
            session.report("仍在原轮竞价页，补开一次仪器列表")
            await session.controls.button(
                panel, TOOL_BUTTON, "仪器", deliberate=True, settle=0.75, deadline=deadline - 21
            )
        elif time.monotonic() + reserve + 14 >= deadline:
            break
    if (
        row is not None
        and time.monotonic() + reserve + 12 < deadline
        and not all(s.tool_row == row for s in panel)
    ):
        await session.controls.tap(
            0.152,
            (148 + 66 * row) / 540,
            settle=0.48,
            deadline=deadline - 22,
            deliberate=True,
        )
        # A hover border can coexist with the previous selection. Move off
        # the list before requiring one and only one selected row on both frames.
        await session.controls.leave_card()
        _, panel = await session.read(scene="instrument")
        # The former outline can fade between the two captures. Read once
        # more before reserving a use, never click the row again.
        if (
            {s.tool_row for s in panel} == {None, row}
            and tool_choice(panel, board, name) == row
            and time.monotonic() + reserve + 12 < deadline
        ):
            session.report("仪器选中边框尚未稳定，原位复读一次")
            _, panel = await session.read(scene="instrument")
    selected = (
        row is not None
        and tool_choice(panel, board, name) == row
        and all(s.tool_row == row for s in panel)
    )
    now = time.monotonic()
    # The list has already been read. Reserve only the remaining effect
    # time here, in addition to the full measured keypad allowance.
    effect = 9 if timing and len(timing.tools) >= 2 else 10
    if now - started > 8:
        effect = 13
    if not selected or now + reserve + effect >= deadline:
        # A transition may lose an anchor on just one frame. Re-read the
        # list to close it, never to spend or change the selection.
        if not _same_list(panel, board) and time.monotonic() + reserve + 5 < deadline:
            current, panel = await session.read(scene="instrument")
            if current and same_turn(current, board):
                session.report("仪器列表未打开，按原轮最新盘面报价")
                return current, panel
        if not _same_list(panel, board) or time.monotonic() + 17 >= deadline:
            session.report("未核实仪器列表与回合，未使用仪器，停止本局输入")
            return None
        reason = (
            f"仪器核验时间不足，余 {deadline - now:.1f} 秒，需要 {reserve + effect:.1f} 秒"
            if selected
            else "仪器选中行未核实"
        )
        session.report(f"{reason}，保留仪器，关闭列表后核对报价")
        await session.controls.tap(
            347 / 960, 79 / 540, settle=0.6, deliberate=True, deadline=deadline - 16
        )
    else:
        session.book.action(
            index, "instrument_" + str(board.round_no), board.assets, TOOLS[name], instrument=name
        )
        session.pending_tool = (name, board.round_no)
        session.log.write("instrument_intent", name=name, round_no=board.round_no)
        session.report(f"第 {board.round_no} 轮 · 尝试使用{name}，核对列表与盘面")
        await session.controls.button(
            panel, USE_BUTTON, "使用", deliberate=True, settle=3.8, deadline=deadline - 17
        )
    previous_seconds = board.seconds
    closed = False
    for attempt in range(3):
        after, samples = await session.read(scene="effect" if session.pending_tool else "board")
        if (
            session.pending_tool
            and after.phase == "unknown"
            and not closed
            and attempt < 2
            and (left := _selected_seconds(samples, board, name, row))
        ):
            deadline = min(deadline, samples[-1].captured_at + left)
            # Used slots disappear. Only retry a still-selected slot in the
            # same round, once, against the original reservation.
            if not attempt and time.monotonic() + reserve + 6 < deadline:
                session.report(f"{name}仍在原轮选中，补点一次使用")
                session.log.write("instrument_retry", name=name, round_no=board.round_no)
                await session.controls.leave_card()
                await session.controls.button(
                    samples, USE_BUTTON, "使用", deliberate=True, settle=3.8, deadline=deadline - 17
                )
                continue
            if time.monotonic() + 17 < deadline:
                session.report("仪器仍未生效，关闭列表，优先按原轮盘面报价")
                await session.controls.tap(
                    347 / 960, 79 / 540, settle=0.6, deliberate=True, deadline=deadline - 16
                )
                closed = True
                continue
        if after.phase == "bidding":
            require(
                same_turn(after, board) and after.seconds <= previous_seconds,
                "仪器操作后局面改变，不再出价",
            )
            if session.pending_tool:
                if all(
                    any(
                        0.33 < h.x < 0.65
                        and 0.2 < h.y < 0.82
                        and h.score >= 0.94
                        and name in normalized_text(h.text)
                        for h in s.hits
                    )
                    for s in samples
                ):
                    consumed(session, name)
                else:
                    session.available.clear()
                    session.report("仪器效果待回大厅核对，不再使用")
            # The value can settle a frame before the actual icon. Only read
            # another pair on the same board once the list has closed.
            a, b = samples
            if (
                not attempt
                and name in session.consumed
                and after.seconds >= 26
                and time.monotonic() + 23 < deadline
                and (a.red_origins, a.gold_origins, a.icons)
                != (b.red_origins, b.gold_origins, b.icons)
            ):
                previous_seconds = after.seconds
                session.log.write("instrument_animation", round_no=board.round_no)
                continue
            return after, samples
        if after.phase != "unknown" or time.monotonic() + 17 >= deadline:
            break
    return None
