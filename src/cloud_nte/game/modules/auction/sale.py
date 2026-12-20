"""Sell only a verified selection on the post-auction board. Never open the account warehouse."""

import asyncio
import re
from dataclasses import replace

from cloud_nte.game.common.visual import normalized_text
from cloud_nte.game.modules.auction.evidence import board_grid, red_corners, visible_red
from cloud_nte.game.modules.auction.ledger import require
from cloud_nte.game.modules.auction.templates import TARGETS, protected_icons, target_icons
from cloud_nte.game.modules.auction.vision import BLOCKED, _number, amount, unique_hit
from cloud_nte.runtime.browser import TaskError

SELECTORS = (681, 728, 776, 823, 871, 918)
SELL = (0.865, 0.822, 0.061, 0.051)
EXIT = (0.85, 0.89, 0.12, 0.075)
EXIT_LABEL = r"退出\((\d+)[s秒]\)"
NONRED = (True, True, True, True, True, False)
ALL = (True,) * 6
RED_THRESHOLD = 500_000
AUTO_SELL_LIMIT = 1_000_000


def filters(frame):
    """CN settlement dots are white, green, blue, violet, gold, red in order."""
    if frame.pixels is None or frame.width < 960 or frame.width * 9 != frame.height * 16:
        return None
    import cv2
    import numpy as np

    image = cv2.resize(frame.pixels, (960, 540), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(image[391:416], cv2.COLOR_BGR2HSV)
    outer = np.add.outer(np.arange(-12, 13) ** 2, np.arange(-12, 13) ** 2)
    state = []
    for x, limits in zip(SELECTORS, (None, (65, 92), (94, 119), (124, 157), (6, 25), (170, 6))):
        tile = hsv[:, x - 12 : x + 13]
        hue, sat, val = cv2.split(tile)
        if limits:
            start, end = limits
            color = (hue >= start) & (hue <= end) if start < end else (hue >= start) | (hue <= end)
            color &= (sat > 95) & (val > 115)
        else:
            color = (sat < 45) & (val > 125)
        if np.count_nonzero(color & (outer <= 16)) < 32:
            return None
        # Only the pink annulus indicates selection. Exclude both the coloured
        # centre and a hover highlight. An ambiguous red control vetoes sale.
        rim = (outer >= 49) & (outer <= 110)
        pink = rim & (hue > 149) & (hue < 177) & (sat > 66) & (val > 137)
        if pink.sum() < 7 and (rim & (val > 137)).sum() < 22:
            state.append(False)
        elif min(pink[:12].sum(), pink[13:].sum(), pink[:, :12].sum(), pink[:, 13:].sum()) > 27:
            state.append(True)
        else:
            return None
    return tuple(state)


def exit_seconds(pair):
    times = []
    for sample in pair:
        button = unique_hit(sample.hits, EXIT, EXIT_LABEL, minimum=0.90)
        require(button, "未核对限时退出")
        times.append(int(re.fullmatch(EXIT_LABEL, normalized_text(button.text))[1]))
    require(times[0] >= times[1] > 8, "退出倒计时不足或回跳")
    return times[1]


def receipt_conflict(hits, expected=None):
    for h in hits:
        text = normalized_text(h.text)
        if BLOCKED.search(text) or re.search(
            "异常|断开|断线|重连|登录|下线|离线|失败|确认|取消|购买|兑换|补全|交易|锁定|批量", text
        ):
            return "出现异常或交易提示"
    digits = [
        h for h in hits if 0.45 <= h.x <= 0.56 and 0.55 <= h.y <= 0.616 and re.search(r"\d", h.text)
    ]
    if digits and (
        len(digits) > 1
        or (expected is not None and amount(digits[0].text, exact_digits=True) != expected)
    ):
        return "金额冲突或有歧义"
    return None


def return_credit(pair):
    """A paired receipt identifies a credit, never the retained inventory."""
    if len(pair) != 2 or pair[0].captured_at >= pair[1].captured_at:
        return None
    values = []
    for sample in pair:
        hits = sample.hits
        if receipt_conflict(hits) or not (
            unique_hit(hits, (0.42, 0.40, 0.16, 0.07), "获得物品")
            and unique_hit(hits, (0.38, 0.84, 0.24, 0.09), "点击空白区域关闭")
        ):
            return None
        values.append(_number(hits, (0.45, 0.55, 0.11, 0.066)))
    return values[0] if values[0] and values[0] == values[1] else None


def selection(pair, end, *, include_red=False):
    cells = []
    for sample in pair:
        hits = sample.hits
        flags = sample.filters
        require(
            flags == ALL if include_red else flags is not None and not flags[-1],
            "红品筛选状态与出售计划不符",
        )
        require(
            unique_hit(hits, (0.04, 0.12, 0.13, 0.08), "竞拍结束")
            and unique_hit(hits, (0.67, 0.78, 0.14, 0.07), "出售价值")
            and unique_hit(hits, SELL, "一键出售")
            and _number(hits, (0.048, 0.48, 0.15, 0.055)) == end.sale_price
            and _number(hits, (0.24, 0.48, 0.15, 0.055)) == end.actual_value,
            "未核对本局出售页面，不操作仓库",
        )
        cells.append((flags, _number(hits, (0.766, 0.785, 0.122, 0.055))))
    require(cells[0] == cells[1], "出售筛选或报价不稳定")
    require(exit_seconds(pair) >= 10, "结算剩余时间不足，保留本局全部藏品")
    return cells[0]


def stitch(grid, window, diagnostic=None):
    """Confirm overlap by image content. Scroll position and notch size are not constant."""
    import cv2
    import numpy as np

    def reject(reason):
        if diagnostic is not None:
            diagnostic["reason"] = reason
        return None

    if window is None or grid is None:
        return reject("缺少网格")
    tail = grid[-281:]
    if window.shape != tail.shape:
        return reject("网格尺寸不符")
    # A uniform black area or a repeated row cannot anchor a seam.
    band = window[5:93, 5:-5]
    if band.std() < 14:
        return reject("重叠区纹理不足")
    scores = cv2.matchTemplate(tail[5:, 5:-5], band, cv2.TM_CCOEFF_NORMED).flatten()
    offset = int(scores.argmax())
    if diagnostic is not None:
        diagnostic.update(
            offset=offset,
            peak=round(float(scores[offset]), 5),
            runner_up=round(
                float(max(score for i, score in enumerate(scores) if abs(i - offset) > 5)), 5
            ),
        )
    if scores[offset] < 0.82:
        return reject("峰值不足")
    if offset < 8:
        return reject("滚动距离不足")
    if any(score > scores[offset] - 0.06 and abs(i - offset) > 5 for i, score in enumerate(scores)):
        return reject("峰值不唯一")
    return np.concatenate((grid[:-6], window[-offset - 6 :]), axis=0)


def grid_motion(a, b):
    """Return a rejection reason unless both views peak at zero displacement."""
    import cv2

    scores = cv2.matchTemplate(a, b[3:-3, 3:-3], cv2.TM_CCOEFF_NORMED)
    peak = cv2.minMaxLoc(scores)[3]
    if scores[3, 3] < 0.93 or peak != (3, 3):
        return f"双帧不稳定，中心相关度 {scores[3, 3]:.4f}，峰位 {peak}"
    return None


def paired_stitch(grids, windows, diagnostics=None):
    """Both views must be stationary, with one common, unambiguous overlap."""
    import cv2
    import numpy as np

    def reject(reason):
        if diagnostics is not None:
            diagnostics["reason"] = reason
        return ()

    if len(grids) != 2 or len(windows) != 2 or grids[0].shape != grids[1].shape:
        return reject("双帧网格尺寸不符")
    sides = [{}, {}] if diagnostics is not None else [None, None]
    if diagnostics is not None:
        diagnostics["frames"] = sides
    joined = tuple(stitch(g, w, side) for g, w, side in zip(grids, windows, sides))
    if any(g is None for g in joined):
        return reject("单帧重叠未核实")
    if abs(len(joined[0]) - len(joined[1])) > 1:
        return reject("双帧偏移差超过一像素")
    for label, (a, b) in zip(("前页", "当前页"), ((grids[0][-281:], grids[1][-281:]), windows)):
        if reason := grid_motion(a, b):
            return reject(f"{label}{reason}")
    if len(joined[0]) == len(joined[1]):
        return joined
    # Compression can move the peak by a pixel. Require both independent
    # matches to support the common offset with essentially the same score.
    scores = [
        cv2.matchTemplate(g[-276:, 5:-5], w[5:93, 5:-5], cv2.TM_CCOEFF_NORMED).ravel()
        for g, w in zip(grids, windows)
    ]
    offset = int(np.minimum(*scores).argmax())
    if any(
        abs(offset - int(s.argmax())) > 1 or s[offset] < max(0.82, s.max() - 0.02) for s in scores
    ):
        return reject("双帧共同偏移未核实")
    return tuple(np.concatenate((g[:-6], w[-offset - 6 :])) for g, w in zip(grids, windows))


async def _next_window(session, end):
    # Leave the grid before reading. Otherwise hovering can open an item detail.
    await session.game.scroll(
        1320, x=0.97, y=0.36, settle=0.04, hover_settle=0.12, notch_interval=0.055
    )
    await session.controls.leave_card()
    card, pair = await session.read()
    if card.phase in {"unknown", "settlement"} and card.sale_price is None:
        card, pair = await session.read()
    require(
        card.phase == "settlement" and card.sale_price == end.sale_price,
        "滚动后结算卡发生变化",
    )
    return pair


async def inspect_loss(session, end, pair):
    """Opt-in inspection of hidden tiles on a verified loss. No sale or item counting."""
    if (end.actual_value or 0) < min(t[2] for t in TARGETS.values()):
        return pair
    for _ in range(4):
        if all(s.full_grid for s in pair) or exit_seconds(pair) < 35:
            break
        before = board_grid(session.game.current)
        if before is None:
            break
        pair = await _next_window(session, end)
        if stitch(before, board_grid(session.game.current)) is None:
            break
    return pair


async def count_red(session, end, pair):
    protected = any(s.icons for s in pair)
    reds = visible_red(pair)
    require(reds is not None, "未能核对第一屏红品数")
    if all(s.full_grid for s in pair):
        return reds, pair, protected
    grid = board_grid(session.game.current)
    stagnant = False
    for _ in range(6):
        if protected or exit_seconds(pair) < 40:
            return None, pair, protected
        # The CN client moves about 15 px per notch, leaving half a window
        # for matching. Verify the actual overlap instead of assuming it.
        pair = await _next_window(session, end)
        selection(pair, end)
        protected |= any(s.icons for s in pair)
        window = board_grid(session.game.current)
        joined = stitch(grid, window)
        if joined is None and grid is not None and window is not None and not stagnant:
            import cv2

            if cv2.absdiff(grid[-281:], window).mean() < 5 and not all(s.full_grid for s in pair):
                # No movement at all. One repeat is safe while still on
                # this exact card. Never count the unchanged screen twice.
                stagnant = True
                continue
        require(joined is not None, "未核对跨屏重叠区域，未重复累计红品")
        grid = joined
        if all(s.full_grid for s in pair):
            known = red_corners(grid)
            require(known is not None and len(known) >= reds, "跨屏红品识别冲突")
            # After a scroll the first row can be partial. Check the verified
            # joined grid on its original cell boundaries before a red sale.
            return len(known), pair, protected or bool(protected_icons(grid))
    return None, pair, protected


async def verify_sold_card(session, end, sold):
    """Read through the receipt animation without repeating the sale or dismissal."""
    expected = end.assets + sold
    for attempt in range(8):
        if attempt:
            await asyncio.sleep(0.4)
        after, pair = await session.read()
        if after.phase not in {"unknown", "settlement"} or (
            after.sale_price not in (None, end.sale_price)
            or after.actual_value not in (None, end.actual_value)
            or after.assets not in (None, end.assets, expected)
        ):
            break
        if (
            after.phase == "settlement"
            and after.sale_price == end.sale_price
            and after.actual_value == end.actual_value
            and after.assets == expected
            and all(s.filters == (False,) * 6 for s in pair)
        ):
            return pair
        session.log.write(
            "sale_wait",
            attempt=attempt + 1,
            phase=after.phase,
            assets=after.assets,
            filters=[s.filters for s in pair],
        )
    require(False, "出售后未能核对本局余额和筛选，不再出售")


async def verify_sale_popup(session, sold):
    """Read only after the single sale click. Never combine partial pairs."""
    box = (0.45, 0.55, 0.11, 0.066)
    for attempt in range(5):
        if attempt:
            await asyncio.sleep(0.5)
        screen, pair = await session.read()
        require(len(pair) == 2, "出售回款缺少双帧，禁止重复出售")
        require(
            screen.phase != "blocked" or screen.reason == "存在额外交易控件，停止操作",
            "出售回款出现阻断提示，禁止重复出售",
        )
        missing = set()
        for sample in pair:
            conflict = receipt_conflict(sample.hits, sold)
            require(not conflict, f"出售回款{conflict}，禁止重复出售")
            if _number(sample.hits, box) != sold:
                missing.add("金额")
            if not unique_hit(sample.hits, (0.42, 0.40, 0.16, 0.07), "获得物品"):
                missing.add("获得物品")
            if not unique_hit(sample.hits, (0.38, 0.84, 0.24, 0.09), "点击空白区域关闭"):
                missing.add("关闭提示")
        if not missing:
            return
        reason = "、".join(sorted(missing))
        require(attempt < 4, f"出售回款复读仍缺少{reason}，禁止重复出售")
        session.report(f"出售回款缺少{reason}，被动复读第 {attempt + 1} 次，不重复出售")


async def sell_lot(session, end, pair):
    """Only reachable from a won bid whose precise debit was reconciled."""
    flags, sold = selection(pair, end)
    # ``Sample.icons`` is the paired-frame target evidence collected by the
    # reader. Reuse it before attempting optional pixel-template matching so
    # compressed or synthetic frames remain safe to sell.
    protected = (
        any(s.icons for s in pair)
        or any(protected_icons(board_grid(s)) for s in pair)
        or any(t.get("targets") for t in session.log.rounds.values())
    )
    for i, x in enumerate(SELECTORS[:-1]):
        if flags[i]:
            continue
        await session.controls.tap(x / 960, 404 / 540, settle=0.35)
        for attempt in range(2):
            card, pair = await session.read()
            protected |= any(protected_icons(board_grid(s)) for s in pair)
            if card.phase != "unknown" or attempt:
                require(card == end, "筛选后结算卡发生变化")
                next_flags, total = selection(pair, end)
                if next_flags != flags or attempt:
                    break
            await asyncio.sleep(0.4)
        require(
            next_flags == (*flags[:i], True, *flags[i + 1 :])
            and total is not None
            and total >= (sold or 0),
            "非红品质勾选未核实",
        )
        flags, sold = next_flags, total
    require(
        flags == NONRED and sold is not None and 0 < sold <= end.actual_value,
        "待出售金额与保留红品不符",
    )
    red_value = end.actual_value - sold
    # Only a low-value, conditional sale can change with a hidden icon.
    # A five-dot sale never needs the item count to set its amount.
    visible = visible_red(pair)
    complete = all(s.full_grid for s in pair)
    if visible is not None:
        require(not visible or red_value > 0, "非红报价包含可见红品，停止出售")
        require(not complete or visible or not red_value, "整仓红品与报价不符")
    reds = (visible if complete else None) if red_value else 0
    choice = session.settings.red_policy
    threshold = session.settings.protect_red_min
    if threshold is None:
        threshold = RED_THRESHOLD
    # A verified sum below the cheapest keepsake (烟云盏) also excludes
    # 古旧手提箱, both targets and every item worth 700,000 or more.
    if choice == "sell_loss":
        threshold = min(threshold, RED_THRESHOLD)
        if session.settings.clean_full_warehouse:
            threshold = min(threshold, session.settings.red_sell_below)
    ordinary = 0 < red_value < threshold and not protected
    # The bulk-sale switch uses the lot-value ceiling and the protected-item
    # evidence independently of the 500,000 red-retention threshold. A 900k
    # ordinary red lot is still eligible when no protected icon is present.
    automatic_candidate = (
        bool(session.settings.auto_sell_low_red)
        and 0 < (end.actual_value or 0) < AUTO_SELL_LIMIT
        and red_value > 0
        and not protected
    )
    automatic = automatic_candidate
    sell_loss = choice == "sell_loss" and end.sale_price > end.actual_value and ordinary
    conditional = (choice == "protect" and ordinary) or automatic_candidate
    if conditional and reds is None and visible is not None and exit_seconds(pair) >= 40:
        reds, pair, hidden = await count_red(session, end, pair)
        require(selection(pair, end) == (flags, sold), "滚动期间筛选或出售金额变化，停止出售")
        protected |= hidden
        automatic = automatic_candidate and not protected and reds is not None
    automatic = automatic and reds is not None and not protected
    acquired = reds
    policy = "keep_red" if red_value else "no_red"
    if red_value and (
        choice == "sell_all"
        or sell_loss
        or (automatic and reds and not protected)
        or (choice == "protect" and conditional and reds and not protected)
    ):
        await session.controls.tap(SELECTORS[-1] / 960, 404 / 540, deliberate=True, settle=0.5)
        card, pair = await session.read()
        require(card == end, "勾选红品后结算卡发生变化")
        require(
            choice == "sell_all" or not any(s.icons for s in pair),
            "勾选红品后发现目标藏品，停止出售",
        )
        flags, total = selection(pair, end, include_red=True)
        require(flags == ALL and total == end.actual_value, "含红全卖金额与整仓价值不符")
        sold, acquired, policy = total, 0, "sell_all"
    minimum = (visible or 0) if acquired is None else 0
    evidence = dict(
        reds=reds,
        red_minimum=minimum,
        red_value=red_value,
        red_policy=choice,
        protect_red_min=threshold,
        sale_policy=policy,
        protected=protected,
    )
    session.book.action(session.log.index, "sale", end.assets, sold, **evidence)
    session.log.write("sale_intent", sold=sold, **evidence)
    # selection() verified the two labels below the icon. The icon itself
    # is the clickable area on the CN client.
    await session.controls.tap(860 / 960, 440 / 540, settle=1.35)
    await verify_sale_popup(session, sold)
    await session.controls.tap(0.5, 0.76)
    pair = await verify_sold_card(session, end, sold)
    exit_card = None
    if policy == "sell_all":
        reason = (
            "低价普通红品自动出售，"
            if automatic
            else "买贵且红品合计低于保护门槛，"
            if sell_loss
            else ""
        )
        session.report(f"{reason}出售本局整仓 +{sold:,}，红品价值 {red_value:,}")
    else:
        retained = f"保留红品 {acquired} 件" if acquired is not None else "红品总件数未核实"
        if minimum:
            retained = f"至少保留红品 {minimum} 件"
        session.report(f"出售本局非红藏品 +{sold:,}，{retained}")
    try:
        exit_seconds(pair)
    except TaskError:
        session.report("出售后退出倒计时不足或未核实，等待自动返回大厅")
    else:
        await session.controls.button(pair, EXIT, EXIT_LABEL, minimum=0.90, deliberate=True)
        exit_card = replace(end, assets=end.assets + sold)
        session.report("已核对出售回款并点击退出，正在核对大厅余额")
    sale = {
        "sold": sold,
        "red_total": reds,
        "red_acquired": acquired,
        "red_minimum": minimum,
        "sale_policy": policy,
        "protected": protected,
        "red_value": red_value,
    }
    hall, pair = await session.lobby(
        venue=session.venue,
        assets=end.assets + sold,
        attempts=10,
        after_exit=True,
        exit_card=exit_card,
        sale=sale,
    )
    return hall, pair, sale
