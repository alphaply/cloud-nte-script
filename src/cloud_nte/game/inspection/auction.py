"""Supervised auction diagnostics and reconciliation. No matching or rebidding."""

from dataclasses import asdict

from cloud_nte.game.modules.auction.config import AuctionConfig
from cloud_nte.game.modules.auction.controls import Controls, fill_price, paired_button
from cloud_nte.game.modules.auction.ledger import require
from cloud_nte.game.modules.auction.strategy import base_price
from cloud_nte.game.modules.auction.task import observe, read_pair
from cloud_nte.runtime.browser import TaskError

MAX_PREFILL = 10_000


def history_result(details, venue, started, stopped, balance):
    """Only reconcile the newest row of this venue on the CN server clock."""
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace

    records = details["observation"]["records"]
    require(records and details["lobby_restored"] and details["venue"] == venue, "未核对会场和历史")

    def timestamp(row):
        local = datetime.strptime(row["record_time"], "%Y-%m-%d %H:%M:%S")
        return local.replace(tzinfo=timezone(timedelta(hours=8))).timestamp()

    match = records[0]
    when = timestamp(match)
    require(
        match["venue"] == venue
        and started - 3 <= when <= started + 420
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


async def unbid_settlement(game, command, settings):
    """Supervised reconciliation only. No bids, purchases, refills or resales."""
    import json
    import time
    from types import SimpleNamespace

    from cloud_nte.game.modules.auction.loadout import TOOLS, reconcile_consumption
    from cloud_nte.game.modules.auction.session import AuctionSession

    run_id = command["previous_run"]
    require(run_id.startswith("auction_live_") and run_id[13:].isdigit(), "未指定诊断局")
    previous, game.ctx.run_id = game.ctx.run_id, run_id
    try:
        session = AuctionSession(game, settings)
        recovery = session.book.pending_unbid()
        index, opening, actions, evidence = recovery
        session.refill = actions.get("refill", 0)
        require(actions["admission"] == session.ticket, "门票与原会场不符")
        starts = [json.loads(line) for line in session.log.path.read_text().splitlines()]
        require(
            len(starts) == 1
            and starts[0]["event"] == "start"
            and starts[0]["settings"] == settings.model_dump(),
            "诊断设置与原局不符",
        )
        session.log.begin_match(index)
        rows = [json.loads(line) for line in session.log.path.read_text().splitlines()]
        require(
            all(
                r["match_index"] == index
                and r["mode"] == settings.mode
                and r["event"] not in ("closed", "bid_intent", "bid_sent", "sale_intent")
                for r in rows
            ),
            "原局已结算或有其他操作，不得重放",
        )
        require(
            [r["cost"] for r in rows if r["event"] == "refill"]
            == ([session.refill] if session.refill else []),
            "原局补全记录不符",
        )
        admissions = [r for r in rows if r["event"] == "admission"]
        require(len(admissions) == 1, "没有唯一入场记录")
        start = admissions[0]
        started = start["recorded_at"]
        require(
            start["venue"] == session.venue
            and start["entry_fee"] == session.ticket
            and start["assets"] == opening - session.refill,
            "入场记录不符",
        )
        panels = [r for r in rows if r.get("phase") in ("bidding", "waiting") and r.get("round_no")]
        require(
            panels
            and panels[0]["phase"] == "bidding"
            and panels[0]["round_no"] == 1
            and panels[0]["assets"] == start["assets"] - session.ticket,
            "未核实首轮扣费",
        )
        source = SimpleNamespace(**panels[0])
        session.spent = session.ticket + session.refill
        session.animation_skipped = any(r["event"] == "skip_sent" for r in rows)
        session.log.field = source.field
        for entry in panels:
            turn = session.log.rounds.setdefault(entry["round_no"], {})
            turn.update(
                {k: entry.get(k) for k in ("round_no", "estimate", "visible_red", "visible_gold")}
            )
            turn["reason"] = "未报价，中断后核账"
        if "instrument_1" in actions:
            name = evidence["instrument"]
            require(
                settings.instruments in {"stock", "refill"}
                and TOOLS.get(name) == actions["instrument_1"]
                and [r["name"] for r in rows if r["event"] == "instrument_intent"] == [name],
                "未核实首轮仪器",
            )
            session.pending_tool = (name, 1)

        if command.get("from_history") is True:
            stopped = rows[-1]
            require(
                stopped["event"] == "stopped"
                and stopped["committed"] == 0
                and 0 < stopped["recorded_at"] - started < 420,
                "中断时间或未提交状态未核实",
            )
            details = await history(game, command)
            end, ended, aborted = history_result(
                details, session.venue, started, stopped["recorded_at"], source.assets
            )
            hall, pair = await session.lobby(venue=session.venue, assets=end.assets)
            result = (hall, pair, end, None, {"red_total": None, "aborted": aborted})
        else:
            require(0 < time.time() - started < 420, "超出原局时限，请核对竞拍历史")
            cards = [r for r in rows if r.get("phase") == "settlement" and r.get("sale_price")]
            if cards:
                end = SimpleNamespace(**cards[-1])
                require(
                    end.reward is not None and end.assets == source.assets + end.reward,
                    "未核对入场费和分红",
                )
                hall, pair = await session.lobby(venue=session.venue, assets=end.assets)
                result = (hall, pair, end, end.visible_red, {"red_total": None})
            else:
                result = await session.settle(source)
            ended = time.time()
        if session.pending_tool:
            hall, pair = await reconcile_consumption(session, result[0], result[1])
            result = (hall, pair, *result[2:])
        now = time.monotonic() - (ended - rows[0]["recorded_at"])
        session.close_match(
            index, opening, source, [], result, now, recovered_at=ended, recovery=recovery
        )
        return session.receipts[0]
    finally:
        game.ctx.run_id = previous
        await game.browser.input.release()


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


async def prefill(game, command):
    limit = AuctionConfig.model_validate(command.get("auction", {})).spend_limit
    require(limit and limit > 0, "需明确本次试填上限，未操作")
    traces = []
    controls = Controls(game)

    async def read():
        screen, samples, path = await read_pair(game, save_trace=True)
        traces.append(path.name)
        controls.accept(samples)
        return screen, samples

    try:
        board, pair = await read()
        require(
            board.phase == "bidding" and board.round_no == 1 and board.assets and board.estimate,
            f"未确认首轮试填画面。{board.reason}",
        )
        value = min(limit, MAX_PREFILL, board.assets, base_price(board.estimate))
        echo, _, _ = await fill_price(controls, read, board, pair, value)
        result = {"observation": asdict(echo), "submitted": False, "traces": traces}
        game.ctx.log(f"首轮试填 {value:,}，两帧回读一致，未提交。请核对当前回合和倒计时")
        return result
    except TaskError as error:
        error.details.update(traces=traces, submitted=False)
        raise
    finally:
        await game.browser.input.release()
