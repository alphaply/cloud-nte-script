"""Supervised auction diagnostics and reconciliation. No matching or rebidding."""

from dataclasses import asdict

from cloud_nte.game.modules.auction.config import DEFAULT_RED_SELL_BELOW, AuctionConfig
from cloud_nte.game.modules.auction.controls import Controls, fill_price
from cloud_nte.game.modules.auction.history import history_result, read_history
from cloud_nte.game.modules.auction.ledger import require
from cloud_nte.game.modules.auction.strategy import base_price
from cloud_nte.game.modules.auction.task import read_pair
from cloud_nte.runtime.browser import TaskError

MAX_PREFILL = 10_000


async def warehouse(game, command, settings):
    """Supervised storage check. Never clear a warning, match or refill here."""
    from cloud_nte.game.modules.auction.session import AuctionSession
    from cloud_nte.game.modules.auction.warehouse import ensure_space

    require(
        settings.clean_full_warehouse
        and settings.allows_warehouse
        and game.ctx.run_id.startswith("auction_live_")
        and command.get("record_batch"),
        "仓位检查需要独立诊断记录和明确的仓库清理设置",
    )
    session = AuctionSession(game, settings)
    hall, pair = await session.lobby()
    opening = hall.assets
    if command.get("save_grids") is True:
        from cloud_nte.game.inspection.actions import acceptance_directory

        session.grid_dir = (
            acceptance_directory(game, command["record_batch"]) / game.ctx.run_id / "grids"
        )
    hall, _ = await ensure_space(session, 1, hall, pair, inspect_only=True)
    return {"matches": 0, "warehouse_credit": hall.assets - opening, "inspect_only": True}


async def kit(game, command, settings=None):
    """Read the equipped instrument kit without buying or matching."""
    settings = settings or AuctionConfig.model_validate(command.get("auction", {}))
    from cloud_nte.game.modules.auction.loadout import TOOLS, read_kit
    from cloud_nte.game.modules.auction.session import AuctionSession

    session = AuctionSession(game, settings)
    hall, pair = await session.lobby(venue=settings.hall)
    pair, info = await read_kit(session, hall, pair)
    used, price, assets = info
    await game.press("Escape", settle=1.2)
    await session.lobby(venue=hall.venue, assets=hall.assets)
    return {
        "venue": hall.venue,
        "assets": assets,
        "used": list(used),
        "price": price,
        "available": [name for name in TOOLS if name not in used],
    }


def _normal_run_evidence(game, run_id, settings, ordinal):
    """Load immutable control-plane evidence for a cancelled WebUI run."""
    import json
    import sqlite3

    path = game.ctx.artifact_dir.parent / "cloud-nte.db"
    require(path.is_file(), "未找到原 WebUI 运行记录")
    with sqlite3.connect(path) as db:
        row = db.execute(
            """SELECT r.status,r.params,r.started_at,r.finished_at,a.expected_uid
               FROM runs r JOIN accounts a ON a.id=r.account_id
               WHERE r.id=?""",
            (run_id,),
        ).fetchone()
        events = db.execute(
            """SELECT created_at,message,details FROM run_events
               WHERE run_id=? ORDER BY id""",
            (run_id,),
        ).fetchall()
    require(row and row[4] == game.ctx.expected_uid, "原运行不属于当前账号")
    require(row[0] == "cancelled", "原 WebUI 运行尚未核实为取消状态")
    try:
        params = json.loads(row[1]) if isinstance(row[1], str) else row[1]
        auction = next(
            module["params"]["auction"]
            for module in params.get("modules", [])
            if module.get("kind") == "auction"
        )
        persisted = AuctionConfig.model_validate(auction)
    except (KeyError, TypeError, ValueError, StopIteration, json.JSONDecodeError) as exc:
        raise TaskError("auction_unconfirmed", "原 WebUI 运行缺少可核对的竞拍设置") from exc
    require(persisted.model_dump() == settings.model_dump(), "诊断设置与原局不符")

    def decode(details):
        if isinstance(details, str):
            try:
                return json.loads(details)
            except json.JSONDecodeError:
                return {}
        return details or {}

    admission_marker = f" · 第 {ordinal} 局 · 入场费 "
    admission = [event for event in events if admission_marker in event[1]]
    planned = []
    for created, message, details in events:
        if not message.startswith("第 1 轮 · 估价 "):
            continue
        phase = decode(details).get("task_phase", {})
        if (
            phase.get("matches") == ordinal - 1
            and phase.get("round_no") == 1
            and phase.get("estimate")
            and phase.get("suggested_bid")
        ):
            planned.append((created, phase))
    cancelled = [event for event in events if event[1] == "已请求取消任务"]
    require(len(admission) == 1 and len(planned) == 1 and len(cancelled) == 1, "原局缺少唯一入场或首轮计划证据")
    require(row[2] and row[3] and row[2] <= admission[0][0] <= row[3], "原局运行时间不连续")
    require(admission[0][0] < planned[0][0] < cancelled[0][0], "原局首轮计划时序不符")
    return {
        "started": admission[0][0],
        "stopped": cancelled[0][0],
        "estimate": planned[0][1]["estimate"],
        "planned": planned[0][1]["suggested_bid"],
    }


async def _normal_unsubmitted_settlement(game, command, settings):
    """Reconcile a regular WebUI run cancelled after admission, before bid send."""
    import time
    from types import SimpleNamespace

    from cloud_nte.game.modules.auction.session import AuctionSession

    run_id = command["previous_run"]
    previous, game.ctx.run_id = game.ctx.run_id, run_id
    try:
        session = AuctionSession(game, settings)
        index, opening, actions, pending, planned = session.book.pending_unsubmitted()
        evidence = _normal_run_evidence(game, run_id, settings, index)
        session.refill = actions.get("refill", 0)
        require(
            pending["venue"] == session.venue
            and actions.get("admission") == session.ticket
            and planned > 0,
            "原局入场证据与账本不符",
        )
        source = SimpleNamespace(
            phase="bidding",
            round_no=1,
            estimate=evidence["estimate"],
            assets=opening - session.refill - session.ticket,
            field=None,
            lot=None,
        )
        require(source.assets > 0, "原局首轮资产不符")
        session.log.begin_match(index)
        session.log.field = source.field
        session.log.rounds[1] = {
            "round_no": 1,
            "estimate": source.estimate,
            "visible_red": None,
            "visible_gold": None,
            "planned": planned,
            "reason": "未报价，中断后核账",
        }
        session.spent = session.ticket + session.refill
        details = await history(game, command)
        end, ended, aborted = history_result(
            details,
            session.venue,
            evidence["started"],
            evidence["stopped"],
            source.assets,
            allow_late=True,
        )
        require(aborted, "原局历史不是退出竞拍，不能按未提交局恢复")
        hall, pair = await session.lobby(venue=session.venue, assets=end.assets)
        result = (hall, pair, end, None, {"red_total": None, "aborted": True})
        now = time.monotonic() - (ended - evidence["started"])
        session.close_match(
            index, opening, source, [], result, now, recovered_at=ended, recovery=None
        )
        return session.receipts[0]
    finally:
        game.ctx.run_id = previous
        await game.browser.input.release()


async def unbid_settlement(game, command, settings):
    """Supervised reconciliation only. No bids, purchases, refills or resales."""
    import json
    import time
    from types import SimpleNamespace

    from cloud_nte.game.modules.auction.loadout import TOOLS, reconcile_consumption
    from cloud_nte.game.modules.auction.session import AuctionSession

    run_id = command["previous_run"]
    if not (run_id.startswith("auction_live_") and run_id[13:].isdigit()):
        return await _normal_unsubmitted_settlement(game, command, settings)
    previous, game.ctx.run_id = game.ctx.run_id, run_id
    try:
        session = AuctionSession(game, settings)
        recovery = session.book.pending_unbid()
        index, opening, actions, evidence = recovery
        session.refill = actions.get("refill", 0)
        require(actions["admission"] == session.ticket, "门票与原会场不符")
        starts = [json.loads(line) for line in session.log.path.read_text().splitlines()]
        if len(starts) == 1 and starts[0].get("settings", {}).get("red_policy") == "by_item":
            starts[0]["settings"]["red_policy"] = "keep_all"
        require(
            len(starts) == 1
            and starts[0]["event"] == "start"
            and {
                "red_policy": "protect",
                "red_sell_below": DEFAULT_RED_SELL_BELOW,
                "clean_full_warehouse": False,
                "warehouse_min_free": 1,
                **starts[0]["settings"],
            }
            == settings.model_dump(),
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
        if command.get("cancel_prompt") is True:
            require(
                not command.get("from_history")
                and rows[-1]["event"] == "stopped"
                and rows[-1].get("code") == "auction_unconfirmed"
                and rows[-1].get("committed") == 0
                and rows[-2]["event"] == "paired_read"
                and rows[-2].get("phase") == "admission"
                and not any(r["event"] in {"panel", "cancel_prompt_intent"} for r in rows),
                "非持续入场提示或已操作，禁止再次取消",
            )
            return await session.cancel_unpaid_prompt(recovery, started)
        panels = [r for r in rows if r.get("phase") in ("bidding", "waiting") and r.get("round_no")]
        if panels:
            require(
                panels[0]["phase"] == "bidding"
                and panels[0]["round_no"] == 1
                and panels[0]["assets"] == start["assets"] - session.ticket,
                "未核实首轮扣费",
            )
            source = SimpleNamespace(**panels[0])
        else:
            # No board arrived before the stream ended. Only a paid, untouched
            # admission can be proved by an explicit exit and the exact fee.
            require(
                command.get("from_history") is True
                and rows[-1].get("code") in {"no_video", "account_in_use"}
                and actions.keys() <= {"refill", "admission"}
                and session.ticket > 0
                and evidence == {"venue": session.venue, "amount": session.ticket}
                and not any(
                    r["event"]
                    in {"panel", "instrument_intent", "instrument", "cancel_prompt_intent"}
                    for r in rows
                ),
                "未核实首轮扣费",
            )
            source = SimpleNamespace(assets=start["assets"] - session.ticket, field=None, lot=None)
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
                details,
                session.venue,
                started,
                stopped["recorded_at"],
                source.assets,
                exit_seen=None if panels else time.time(),
            )
            hall, pair = await session.lobby(venue=session.venue, assets=end.assets)
            sale = {"red_total": None, "aborted": aborted, "history_verified": True}
            result = (hall, pair, end, None, sale)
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
    trace = command.get("save_trace") is True
    if "return_credit" in command:
        from cloud_nte.game.modules.auction.ledger import SessionBook
        from cloud_nte.game.modules.auction.sale import return_credit

        run, credit = command.get("previous_run", ""), command["return_credit"]
        require(
            run.startswith("auction_live_")
            and run[13:].isdigit()
            and "profile_assets" not in command,
            "需指定原诊断局，仅关闭额外回款回执",
        )
        expected = SessionBook(game.ctx).pending_sale_balance(run, credit)
        controls = Controls(game)
        popup, pair, _ = await read_pair(game)
        controls.accept(pair)
        require(
            popup.phase == "unknown"
            and pair[0].digest != pair[1].digest
            and return_credit(pair) == credit,
            "未核实额外回款回执，不操作",
        )
        await controls.tap(0.5, 0.76, settle=1.3)
        hall, pair, _ = await read_pair(game)
        controls.accept(pair)
        require(hall.phase == "lobby" and hall.assets == expected, "额外回款与大厅余额未对平")
        return await read_history(game, confirmed=(hall, pair), save_trace=trace)
    if "profile_assets" not in command:
        return await read_history(game, save_trace=trace)
    # Supervised recovery after a missed read-only history navigation.
    expected = command["profile_assets"]
    profile, _, _ = await read_pair(game)
    require(
        type(expected) is int
        and expected > 0
        and profile.phase == "profile"
        and profile.assets == expected,
        "未核实原个人信息页和资产",
    )
    await game.press("Escape", settle=1.5)
    hall, pair, _ = await read_pair(game)
    require(hall.phase == "lobby" and hall.assets == expected, "未恢复原大厅或资产变动")
    return await read_history(game, confirmed=(hall, pair), save_trace=trace)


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
