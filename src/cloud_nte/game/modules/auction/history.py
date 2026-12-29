"""Read-only CN auction history, shared by live recovery and diagnostics."""

import asyncio
from dataclasses import asdict

from cloud_nte.game.modules.auction.config import AuctionConfig
from cloud_nte.game.modules.auction.controls import paired_button
from cloud_nte.game.modules.auction.ledger import require
from cloud_nte.game.modules.auction.task import observe, read_pair
from cloud_nte.runtime.browser import TaskError


def history_result(
    details, venue, started, stopped, balance, *, allow_late=False, lobby_venue=None, exit_seen=None
):
    """Only reconcile the newest row of this venue on the CN server clock."""
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace

    records = details["observation"]["records"]
    require(
        records and details["lobby_restored"] and details["venue"] == (lobby_venue or venue),
        "未核对会场和历史",
    )

    def timestamp(row):
        local = datetime.strptime(row["record_time"], "%Y-%m-%d %H:%M:%S")
        return local.replace(tzinfo=timezone(timedelta(hours=8))).timestamp()

    match = records[0]
    when = timestamp(match)
    upper = stopped + 3 if allow_late else min(started + 420, stopped + 3)
    if exit_seen is not None:
        # A disconnected player can time out after the browser stopped. Use the
        # server's exit time, never the later supervised history read, for duration.
        require(match["outcome"] == "退出竞拍", "入场断流后未核实退出竞拍")
        upper = min(started + 420, exit_seen + 3)
    require(
        match["venue"] == venue
        and started - 3 <= when <= upper
        and all(timestamp(r) < started - 3 for r in records[1:]),
        "最新竞拍历史无法唯一对应中断的对局",
    )
    value, price, reward = (match[k] for k in ("actual_value", "highest_bid", "reported_income"))
    aborted = match["outcome"] == "退出竞拍"
    if aborted:
        require(value is None and price is None and reward is None, "退出竞拍的历史数据不完整")
        reward = 0
    else:
        require(
            match["outcome"] == "竞拍失败"
            and value
            and price
            and reward is not None
            and reward >= 0,
            "未核实未中标的历史收益",
        )
    require(details["assets"] == balance + reward, "历史收益与余额不符，保留待核账记录")
    end = SimpleNamespace(
        assets=details["assets"], reward=reward, actual_value=value, sale_price=price
    )
    return end, max(when, stopped), aborted


async def read_history(game, *, confirmed=None, save_trace=False):
    """Open the visible records from the lobby and verify the return path."""
    if confirmed is None:
        lobby, pair, _ = await read_pair(game)
    else:
        lobby, pair = confirmed
    require(lobby.phase == "lobby" and lobby.assets is not None and lobby.venue, "未核对当前大厅")
    info = paired_button(pair, (0.43, 0.03, 0.10, 0.06), "我的信息")
    await game.tap(info.x, info.y)
    profile, pair, _ = await read_pair(game)
    require(profile.phase == "profile" and profile.assets == lobby.assets, "个人信息或资产不一致")
    button = paired_button(pair, (0.81, 0.84, 0.13, 0.075), "竞拍历史")
    await game.tap(button.x, button.y, hover_settle=0.32, press_ms=160, settle=1.2)
    details = None
    for attempt in range(3):
        details = await observe(game, AuctionConfig(), save_trace=save_trace)
        if details["observation"]["phase"] != "unknown" or attempt == 2:
            break
        await asyncio.sleep(0.5)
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
