"""One local SQLite transaction per intention or receipt. No browser calls under lock."""

import hashlib
import json
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cloud_nte.game.modules.auction.config import HALLS
from cloud_nte.game.modules.auction.rules import MULTIPLIERS, net_result
from cloud_nte.game.modules.auction.strategy import Decision, Funds, Match, Snapshot, money
from cloud_nte.game.modules.auction.vision import HistoryRow
from cloud_nte.runtime.browser import TaskError


def require(condition, message):
    if not condition:
        raise TaskError("auction_unconfirmed", message)


@dataclass(frozen=True)
class Entry:
    """Verified admission. Assets qualify the seat, cash alone pays a purchase."""

    match: Match
    run_id: str
    limit: int
    assets: int
    starting: int
    balance: int
    ticket: int
    verified: bool
    instrument_cost: int = 0  # Economic cost of the units consumed, even if prepaid.
    instrument_debit: int = 0  # New cash debit only.
    joined_before_run: bool = False
    reserve: int = 0
    committed: int = 0  # Other known, outstanding debits. Excludes any live bid.

    def funds(self) -> Funds:
        require(self.match.known and self.verified is True and self.run_id, "未确认对局或币种")
        hall = HALLS[self.match.venue]
        require(
            money(
                self.assets,
                self.starting,
                self.limit,
                self.ticket,
                self.balance,
                self.instrument_cost,
                self.instrument_debit,
                self.reserve,
                self.committed,
            )
            and type(self.joined_before_run) is bool
            and self.assets >= hall.minimum_assets
            and self.ticket == hall.entry_fee,
            "验资、入场费或会场不符",
        )
        paid = self.instrument_debit + (0 if self.joined_before_run else self.ticket)
        funds = Funds(self.starting, self.limit, paid, self.balance, self.committed, self.reserve)
        require(self.starting - paid == self.balance, "扣款与余额未对平")
        require(self.limit > 0 and funds.available() >= 0, "观察模式或入场费用超预算")
        return funds


@dataclass(frozen=True)
class Settlement:
    match: Match
    round_no: int
    winner: int | None
    price: int
    value: int
    reward: int
    winner_fee: int
    other_fee: int
    balance: int
    verified: bool


class Ledger:
    """One row per account, match and lot. Round slots live inside that locked row."""

    def __init__(self, path: Path, entry: Entry):
        self.path, self.entry = path, entry
        self.funds = entry.funds()
        m = entry.match
        self.key = (m.account, m.match_id, m.lot)
        encoded = json.dumps(asdict(entry), sort_keys=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS matches (
                account TEXT, match_id TEXT, lot TEXT, run_id TEXT, entry TEXT,
                state TEXT NOT NULL, closed INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (account, match_id, lot), UNIQUE(account, run_id))""")
            db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS active_match ON matches(account) WHERE closed=0"
            )
            db.execute(
                "INSERT OR IGNORE INTO matches VALUES (?,?,?,?,?, '{}', 0)",
                (*self.key, entry.run_id, encoded),
            )
            row = db.execute(
                "SELECT entry FROM matches WHERE account=? AND match_id=? AND lot=?", self.key
            ).fetchone()
            require(row and row[0] == encoded, "存在未核对旧局、本次已开局或账本参数不符")

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            where = " WHERE account=? AND match_id=? AND lot=?"
            raw = db.execute("SELECT state FROM matches" + where, self.key).fetchone()[0]
            state = json.loads(raw)
            yield state
            updated = json.dumps(state)
            if updated != raw:
                db.execute(
                    "UPDATE matches SET state=?,closed=?" + where,
                    (updated, int("settlement" in state), *self.key),
                )

    def state(self) -> dict:
        with self.transaction() as state:
            return state

    @property
    def frozen(self) -> int:
        state = self.state()
        if "settlement" in state:
            return 0
        action = state.get(str(state.get("round")), {})
        return action.get("held", 0)

    def last_value(self, view: Snapshot) -> int | None:
        return self.state().get(str(view.round_no - 1), {}).get("lower")

    def _identity(self, view):
        require(
            view.match == self.entry.match
            and view.verified is True
            and type(view.round_no) is int
            and 1 <= view.round_no <= 6,
            "账号、局、席位或轮号不符",
        )

    def reserve_instrument(self, view: Snapshot, *, timeout_exception=False) -> bool:
        """An owned unit never debits cash. Lock its cost until stock loss is confirmed."""
        self._identity(view)
        item = view.instrument
        require(
            item
            and item.useful()
            and view.round_no < 6
            and view.eligible is True
            and view.phase == "bidding"
            and view.balance == self.funds.balance,
            "未确认仪器库存、费用或使用资格",
        )
        with self.transaction() as state:
            self._check_next(state, view, timeout_exception)
            slots = state.setdefault("instruments", {})
            key = str(view.round_no)
            if key in slots or any(s["name"] == item.name for s in slots.values()):
                return False
            slots[key] = {
                "name": item.name,
                "slot": item.slot,
                "stock": item.stock,
                "cost": item.unit_cost,
                "pending": True,
            }
            return True

    def confirm_instrument(self, view: Snapshot):
        self._identity(view)
        item = view.instrument
        with self.transaction() as state:
            slot = state.get("instruments", {}).get(str(view.round_no))
            require(
                "settlement" not in state
                and view.phase == "instrument_used"
                and slot
                and item
                and item.verified is True
                and view.balance == self.funds.balance
                and (item.name, item.slot) == (slot["name"], slot["slot"])
                and money(item.stock, item.unit_cost, item.observed_cost)
                and item.stock == slot["stock"] - 1
                and item.unit_cost == item.observed_cost == slot["cost"],
                "未核实原轮仪器用量、槽位或成本，禁止重用",
            )
            slot["pending"] = False

    def reserve(self, view: Snapshot, action: Decision, *, timeout_exception=False):
        """Only the writer that commits this transition is allowed to touch an input."""
        self._identity(view)
        require(
            view.phase == "bidding" and view.eligible is True and view.amount is None,
            "未确认可报价的空白输入状态",
        )
        amount = action.bid
        if action.action == "bid":
            require(
                money(amount, action.ceiling)
                and 0
                < view.minimum
                <= amount
                <= min(action.ceiling, self.funds.available(view.winner_fee), view.maximum)
                and view.step > 0
                and (amount - view.minimum) % view.step == 0
                and view.balance == self.funds.balance,
                "拒绝越过预算或价格网格",
            )
        else:
            require(action.action == "withdraw" and amount is None, "未知行动")
        with self.transaction() as state:
            self._advance(state, view, timeout_exception)
            state[str(view.round_no)] = {
                "action": action.action,
                "amount": amount,
                "lower": action.lower,
                "held": amount + view.winner_fee if amount else 0,
                "winner_fee": view.winner_fee,
                "status": "reserved",
            }

    def _check_next(self, state, view, timeout_exception):
        last = state.get("round", 0)
        require("settlement" not in state and view.round_no == last + 1, "已占用本轮或发生跳轮")
        require(
            not any(i["pending"] for i in state.get("instruments", {}).values()),
            "仪器用量待核对，禁止重用或换轮",
        )
        if last:
            old, history = state[str(last)], view.history
            require(
                history
                and history.round_no == last
                and history.no_sale is True
                and (view.eligible is True or view.phase in {"out", "timeout"}),
                "缺少上轮未成交及新轮本人资格证据",
            )
            if old["status"] == "timeout":
                require(
                    self.entry.match.field == "紧迫危机"
                    and timeout_exception is True
                    and money(history.own)
                    and history.own == 0,
                    "超时后未确认特殊场继续资格",
                )
            else:
                require(
                    old["action"] == "bid"
                    and old["status"] in {"sent", "dialog", "accepted"}
                    and money(history.own)
                    and history.own == old["amount"],
                    "上轮未核对或本局已放弃，禁止换轮",
                )

    def _advance(self, state, view, timeout_exception):
        self._check_next(state, view, timeout_exception)
        if last := state.get("round"):
            state[str(last)].update(status="released", held=0)
        state["round"] = view.round_no

    def mark(self, number: int, expected: str, status: str):
        with self.transaction() as state:
            row = state.get(str(number))
            require(
                "settlement" not in state and row and row["status"] == expected,
                "报价状态已变，禁止重复确认",
            )
            row["status"] = status

    def record(self, view: Snapshot, *, timeout_exception=False):
        """An old receipt can acknowledge only its original slot, never the next one."""
        self._identity(view)
        require(view.phase in {"locked", "timeout", "out"}, "未取得有效回执")
        with self.transaction() as state:
            require("settlement" not in state, "本局已结算")
            key = str(view.round_no)
            row = state.get(key)
            if row:
                if row["status"] == "released":
                    return
                if view.phase == "locked" and row["action"] == "bid":
                    require(
                        row["status"] in {"sent", "dialog", "accepted"}
                        and money(view.amount)
                        and view.amount == row["amount"],
                        "本人锁价不符",
                    )
                    row["status"] = "accepted"  # Keep the hold until no sale or settlement.
                elif view.phase == "out" and row["action"] == "withdraw":
                    row["status"] = "withdrawn"
                else:
                    require(row["status"] == view.phase, "可能已提交，不能把超时当作撤价")
                return
            self._advance(state, view, timeout_exception)
            if view.phase == "locked":
                require(
                    money(view.amount, view.winner_fee) and view.amount > 0, "未确认本人手动出价"
                )
                state[key] = {
                    "action": "bid",
                    "amount": view.amount,
                    "status": "accepted",
                    "held": view.amount + view.winner_fee,
                    "winner_fee": view.winner_fee,
                    "manual": True,
                }
            else:
                state[key] = {"action": "withdraw", "status": view.phase, "held": 0}

    def settle(self, result: Settlement) -> dict:
        require(result.verified is True and result.match == self.entry.match, "未核实结算身份")
        require(
            money(
                result.value,
                result.price,
                result.reward,
                result.winner_fee,
                result.other_fee,
                result.balance,
            )
            and type(result.round_no) is int
            and 1 <= result.round_no <= 6,
            "未核实结算金额或轮次",
        )
        require(
            (result.winner is None and not result.price and not result.reward)
            or (type(result.winner) is int and 0 <= result.winner < 4 and result.price > 0),
            "成交人、金额或流拍信息冲突",
        )
        won = result.winner == result.match.seat
        with self.transaction() as state:
            if "settlement" in state:
                require(state["settlement"]["receipt"] == asdict(result), "结算回执冲突")
                return state["settlement"]
            last = state.get("round", 0)
            row = state.get(str(last), {})
            require(last and last <= result.round_no, "结算早于已知轮次")
            units = state.get("instruments", {}).values()
            require(not any(i["pending"] for i in units), "未确认仪器实际消耗，暂停结算")
            cost = self.entry.instrument_cost + sum(i["cost"] for i in units)
            if won:
                require(
                    last == result.round_no
                    and row["status"] in {"sent", "dialog", "accepted"}
                    and row.get("amount") == result.price
                    and row["winner_fee"] == result.winner_fee
                    and result.reward == 0,
                    "成交价、附费或本人出价不符",
                )
            else:
                require(not result.winner_fee, "未中标却出现中标附费")
                if row["status"] == "accepted" and last == result.round_no:
                    ratio = MULTIPLIERS[last - 1] if last <= 4 else 10
                    require(
                        (last == 6 and result.winner is None)
                        or result.price * 10 > row["amount"] * ratio,
                        "他人成交价与本人已锁定报价冲突",
                    )
            require(result.other_fee == self.entry.committed, "其他待扣费用与结算不符")
            debit = (result.price + result.winner_fee if won else 0) + result.other_fee
            require(
                result.balance == self.funds.balance - debit + result.reward,
                "实收奖励、成交扣款和可用余额未对平",
            )
            net = net_result(
                won=won,
                value=result.value,
                price=result.price,
                reward=result.reward,
                fee=self.entry.ticket,
                instruments=cost,
            )
            state["settlement"] = {
                "receipt": asdict(result),
                "net_income": net - result.winner_fee - result.other_fee,
                "spent": self.funds.spent + debit,
                "cash_change": result.balance - self.funds.starting,
                "inventory_value": result.value if won else 0,
            }
            row.update(status="settled", held=0)
            return state["settlement"]


STORAGE_WARNING = "疑似藏品仓库已满，已暂停留红匹配。请先手动整理旧仓库与展柜，再到「执行统计 → 即刻落槌分析」确认已腾出仓位"


def storage_warning(db, account):
    """The last extra credit blocks collection, even outside the selected reporting week."""
    row = db.execute(
        """SELECT run_id, ordinal, json_extract(receipt,'$.ended'),
                  json_extract(receipt,'$.return_credit')
             FROM sea_games WHERE account=? AND receipt IS NOT NULL
              AND json_extract(receipt,'$.return_credit')>0 ORDER BY rowid DESC LIMIT 1""",
        (account,),
    ).fetchone()
    if not row:
        return None
    version = hashlib.sha256(json.dumps([account, *row]).encode()).hexdigest()
    if (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='auction_storage_ack'"
        ).fetchone()
        and db.execute(
            "SELECT 1 FROM auction_storage_ack WHERE account=? AND version=?", (account, version)
        ).fetchone()
    ):
        return None
    return {"ended": row[2], "credit": row[3], "version": version}


def confirm_storage(path, account, version):
    """Owner acknowledgement of one receipt. Neither alter the receipt nor start a game."""
    require(account and path.is_file(), "未找到该账号的竞拍记录")
    with (
        closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=2)) as db,
        db,
    ):
        db.execute("BEGIN IMMEDIATE")
        require(
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sea_games'"
            ).fetchone(),
            "未找到竞拍记录",
        )
        warning = storage_warning(db, account)
        require(warning and warning["version"] == version, "仓位提示已更新，请刷新后核对")
        require(
            not db.execute("SELECT 1 FROM auction_pending WHERE account=?", (account,)).fetchone(),
            "请先核对未完成的竞拍",
        )
        db.execute("""CREATE TABLE IF NOT EXISTS auction_storage_ack (
            account TEXT, version TEXT, confirmed REAL NOT NULL, PRIMARY KEY(account,version))""")
        db.execute(
            "INSERT INTO auction_storage_ack VALUES (?,?,?)", (account, version, time.time())
        )


@dataclass(frozen=True)
class ExpiredLotCredit:
    """Supervised evidence only. Not an automatic sale or a way to resume matching."""

    history: HistoryRow
    credit: int
    assets: int
    stock_before: int
    stock_after: int


@dataclass(frozen=True)
class ReviewedPartialCredit:
    """Operator-reviewed return popup, history and current warehouse totals."""

    history: HistoryRow
    credits: tuple[int, int]
    frame_hashes: tuple[str, str]
    assets: int
    stock: int
    exhibit: int
    warehouse_rowid: int


class SessionBook:
    """Local run and admission ordinals, never presented as server match IDs."""

    def __init__(self, ctx):
        require(
            ctx.expected_uid and ctx.run_id and ctx.artifact_dir, "缺少账号、运行标识或持久目录"
        )
        self.path = ctx.artifact_dir.parent / "auction.sqlite3"
        self.key = (ctx.expected_uid, ctx.run_id)

    @contextmanager
    def write(self):
        try:
            with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                yield db
        except sqlite3.Error as exc:
            raise TaskError(
                "auction_unconfirmed", "本次运行已执行或竞拍账本不可用，停止匹配"
            ) from exc

    def begin(self, *, retaining=False):
        with self.write() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS sea_runs (
                account TEXT, run_id TEXT, PRIMARY KEY(account,run_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS sea_turns (
                account TEXT, run_id TEXT, ordinal INTEGER, turn INTEGER, amount INTEGER,
                PRIMARY KEY(account,run_id,ordinal,turn))""")
            db.execute("""CREATE TABLE IF NOT EXISTS sea_games (
                account TEXT, run_id TEXT, ordinal INTEGER, opening INTEGER,
                pending INTEGER NOT NULL DEFAULT 0, receipt TEXT,
                PRIMARY KEY(account,run_id,ordinal))""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS active_sea_bid
                       ON sea_games(account) WHERE pending > 0""")
            db.execute("""CREATE TABLE IF NOT EXISTS auction_actions (
                account TEXT, run_id TEXT, ordinal INTEGER, action TEXT, amount INTEGER,
                created REAL NOT NULL, PRIMARY KEY(account,run_id,ordinal,action))""")
            db.execute("""CREATE TABLE IF NOT EXISTS auction_pending (
                account TEXT PRIMARY KEY, run_id TEXT, ordinal INTEGER, phase TEXT,
                opening INTEGER, evidence TEXT)""")
            # Restrict weekly reports to their time range before decoding receipts.
            db.execute("""CREATE INDEX IF NOT EXISTS auction_by_end
                       ON sea_games(account, json_extract(receipt,'$.ended'))
                       WHERE receipt IS NOT NULL""")
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='matches'"
            ).fetchone():
                require(
                    not db.execute(
                        "SELECT 1 FROM matches WHERE account=? AND closed=0", self.key[:1]
                    ).fetchone(),
                    "存在未核对的旧局",
                )
            require(
                not db.execute(
                    "SELECT 1 FROM sea_games WHERE account=? AND pending>0", self.key[:1]
                ).fetchone(),
                "存在未核对的报价，停止匹配",
            )
            require(
                not db.execute(
                    "SELECT 1 FROM auction_pending WHERE account=?", self.key[:1]
                ).fetchone(),
                "上次竞拍的扣款、仪器或出售还未核对，停止匹配",
            )
            if retaining:
                require(not storage_warning(db, self.key[0]), STORAGE_WARNING)
            db.execute("INSERT INTO sea_runs VALUES (?,?)", self.key)

    def action(self, index, phase, assets, amount, **evidence):
        """Persist before any new paid action. Do not repeat uncertain attempts."""
        with self.write() as db:
            db.execute(
                "INSERT INTO auction_actions VALUES (?,?,?,?,?,?)",
                (*self.key, index, phase, amount, time.time()),
            )
            result = db.execute(
                """INSERT INTO auction_pending VALUES (?,?,?,?,?,?)
                ON CONFLICT(account) DO UPDATE SET phase=excluded.phase, evidence=excluded.evidence
                WHERE run_id=excluded.run_id AND ordinal=excluded.ordinal""",
                (
                    *self.key,
                    index,
                    phase,
                    assets,
                    json.dumps({"amount": amount, **evidence}, ensure_ascii=False),
                ),
            )
            require(result.rowcount == 1, "另一局扣款未核实")

    def reserve_item(self, index, mode, assets, stock, exhibit, name, price, threshold):
        """Pre-admission storage actions never share an ordinal with a paid match."""
        require(
            index > 0
            and mode in ("red", "profit", "dividend")
            and name
            and 0 < price < threshold
            and price <= stock,
            "未核对仓库藏品或出售门槛",
        )
        intent = dict(
            name=name, amount=price, threshold=threshold, mode=mode, stock=stock, exhibit=exhibit
        )
        with self.write() as db:
            key = (*self.key, -index)
            db.execute(
                "INSERT INTO auction_actions VALUES (?,?,?,?,?,?)",
                (*key, "warehouse_sale", price, time.time()),
            )
            db.execute(
                "INSERT INTO auction_pending VALUES (?,?,?,?,?,?)",
                (*key, "warehouse_sale", assets, json.dumps(intent, ensure_ascii=False)),
            )

    @staticmethod
    def _reserved_item(db, key, name, price):
        row = db.execute(
            """SELECT opening, evidence FROM auction_pending p
               JOIN auction_actions a USING(account, run_id, ordinal)
               WHERE account=? AND run_id=? AND ordinal=? AND p.phase='warehouse_sale'
               AND a.action=p.phase AND a.amount=?""",
            (*key, price),
        ).fetchone()
        require(key[-1] < 0 and row, "没有匹配的单件出售预留")
        intent = json.loads(row[1])
        require(
            (name, price) == (intent["name"], intent["amount"]), "藏品名称或出售金额与预留不符"
        )
        return row[0], intent

    def cancel_item(self, index, assets, stock, exhibit, name, price):
        """Keep the original attempt and record a zero-credit, verified non-sale."""
        with self.write() as db:
            key = (*self.key, -index)
            opening, intent = self._reserved_item(db, key, name, price)
            require(
                (assets, stock, exhibit) == (opening, intent["stock"], intent["exhibit"]),
                "单件出售后三项资产有变化，保留待核账",
            )
            db.execute(
                "INSERT INTO auction_actions VALUES (?,?,?,?,?,?)",
                (*key, "warehouse_unsold", 0, time.time()),
            )
            db.execute(
                "DELETE FROM auction_pending WHERE account=? AND run_id=? AND ordinal=?", key
            )

    def close_item(self, index, assets, stock, exhibit, name, price):
        with self.write() as db:
            key = (*self.key, -index)
            opening, intent = self._reserved_item(db, key, name, price)
            require(
                price == assets - opening == intent["stock"] - stock and exhibit == intent["exhibit"],
                "余额、仓库或展柜价值与单件出售不符，停止匹配",
            )
            db.execute("""CREATE TABLE IF NOT EXISTS auction_warehouse_sales (
                account TEXT, run_id TEXT, ordinal INTEGER, mode TEXT, created REAL,
                name TEXT, price INTEGER, threshold INTEGER, assets INTEGER, stock INTEGER,
                exhibit INTEGER, PRIMARY KEY(account,run_id,ordinal))""")
            db.execute(
                "INSERT INTO auction_warehouse_sales VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    *key,
                    intent["mode"],
                    time.time(),
                    name,
                    price,
                    intent["threshold"],
                    assets,
                    stock,
                    exhibit,
                ),
            )
            db.execute(
                "DELETE FROM auction_pending WHERE account=? AND run_id=? AND ordinal=?", key
            )

    def reconcile_refill(self, index, *, assets, price, used):
        """Reconcile an interrupted pre-match refill against the same kit and wallet."""
        with self.write() as db:
            key = (*self.key, index)
            row = db.execute(
                """SELECT opening,evidence FROM auction_pending
                WHERE account=? AND run_id=? AND ordinal=? AND phase='refill'""",
                key,
            ).fetchone()
            require(row, "没有待复核的补全请求")
            before, intent = row[0], json.loads(row[1])
            debit = before - assets
            cancelled = debit == 0 and used and intent == {"amount": price, "items": list(used)}
            filled = not used and not price and debit == intent["amount"] > 0
            require(
                (cancelled or filled)
                and not db.execute(
                    "SELECT 1 FROM sea_games WHERE account=? AND run_id=? AND ordinal=?", key
                ).fetchone(),
                "补全前后余额、库存或场次不符",
            )
            result = db.execute(
                """UPDATE auction_actions SET action=?, amount=?
                WHERE account=? AND run_id=? AND ordinal=? AND action='refill' AND amount=?""",
                (
                    "refill_verified" if filled else "refill_cancelled",
                    debit,
                    *key,
                    intent["amount"],
                ),
            )
            require(result.rowcount == 1, "没有对应的补全请求")
            db.execute(
                "DELETE FROM auction_pending WHERE account=? AND run_id=? AND ordinal=?", key
            )
            return debit

    def cancel_admission(self, recovery, venue, assets):
        """Retire only an unpaid reservation. Keep the cancellation and any real refill."""
        with self.write() as db:
            index, opening, actions, evidence = recovery
            ticket = HALLS[venue].entry_fee
            require(
                self._unbid(db) == recovery
                and actions.keys() <= {"refill", "admission"}
                and actions["admission"] == ticket > 0
                and evidence == {"amount": ticket, "venue": venue}
                and opening - actions.get("refill", 0) == assets,
                "入场期间的余额、门票或操作已变化",
            )
            key = (*self.key, index)
            result = db.execute(
                """DELETE FROM sea_games WHERE account=? AND run_id=? AND ordinal=?
                   AND opening=? AND pending=? AND receipt IS NULL""",
                (*key, assets, ticket),
            )
            require(result.rowcount == 1, "未找到未扣款的门票预留")
            db.execute(
                """UPDATE auction_actions SET action='admission_cancelled',amount=0
                   WHERE account=? AND run_id=? AND ordinal=? AND action='admission'""",
                key,
            )
            db.execute(
                """UPDATE auction_actions SET action='refill_verified'
                   WHERE account=? AND run_id=? AND ordinal=? AND action='refill'""",
                key,
            )
            db.execute(
                "DELETE FROM auction_pending WHERE account=? AND run_id=? AND ordinal=?", key
            )

    def admit(self, index, assets, fee=0):
        with self.write() as db:
            require(
                not db.execute(
                    """SELECT 1 FROM auction_actions WHERE account=? AND run_id=?
                       AND ordinal=? AND action='admission_cancelled'""",
                    (*self.key, index),
                ).fetchone(),
                "本次门票预留已经取消，禁止重放",
            )
            if index > 1:
                require(
                    db.execute(
                        """SELECT 1 FROM sea_games WHERE account=? AND run_id=?
                              AND ordinal=? AND receipt IS NOT NULL""",
                        (*self.key, index - 1),
                    ).fetchone(),
                    "上一局尚未核对",
                )
            db.execute(
                "INSERT INTO sea_games (account,run_id,ordinal,opening,pending) VALUES (?,?,?,?,?)",
                (*self.key, index, assets, fee),
            )

    def reserve(self, index, turn, amount):
        """Only after verified admission or a new eligible round with a prior receipt."""
        with self.write() as db:
            result = db.execute(
                """UPDATE sea_games SET pending=? WHERE account=?
                         AND run_id=? AND ordinal=? AND receipt IS NULL AND opening>=?""",
                (amount, *self.key, index, amount),
            )
            require(result.rowcount == 1, "未确认可用的入场记录")
            db.execute("INSERT INTO sea_turns VALUES (?,?,?,?,?)", (*self.key, index, turn, amount))

    def pending_sale_balance(self, run, credit, *, ordinal=None):
        """Check a post-sale credit without changing the open ledger."""
        with self.write() as db:
            return self._sale_balance(db, run, credit, ordinal)

    def _sale_balance(self, db, run, credit, ordinal, receipt=None, *, review=None):
        pending = db.execute(
            """SELECT g.ordinal,g.opening,g.pending,p.evidence,p.opening FROM auction_pending p
               JOIN sea_games g USING(account,run_id,ordinal)
               WHERE p.account=? AND p.run_id=? AND p.phase='sale'
               AND g.receipt IS NULL AND g.pending>0""",
            (self.key[0], run),
        ).fetchone()
        require(pending, "未找到对应局的出售记录")
        index, opening, bid, evidence, before_refill = pending
        last_bid = db.execute(
            """SELECT amount FROM sea_turns WHERE account=? AND run_id=? AND ordinal=?
               ORDER BY turn DESC LIMIT 1""",
            (self.key[0], run, index),
        ).fetchone()
        actions = dict(
            db.execute(
                "SELECT action,amount FROM auction_actions WHERE account=? AND run_id=? AND ordinal=?",
                (self.key[0], run, index),
            )
        )
        sale = json.loads(evidence)
        ticket = actions.get("admission")
        # A known lower bound can prove multiple retained reds, never an
        # exact count or a partial conversion of a single red.
        known = sale.get("reds")
        if known is None:
            known = sale.get("red_minimum", 0)
        require(
            type(credit) is int
            and (ordinal is None or ordinal == index)
            and 0 < credit <= sale["red_value"]
            and type(known) is int
            and known > 0
            and (credit == sale["red_value"] or known > 1 or review is not None)
            and sale["sale_policy"] == "keep_red"
            and not sale.get("red_sold_values")
            and sale["amount"] == actions.get("sale")
            and bid == actions.get("won")
            and last_bid == (bid,)
            and opening == before_refill - actions.get("refill", 0)
            and ticket in {hall.entry_fee for hall in HALLS.values() if hall.entry_fee},
            "原局未核实保留红品或金额不符",
        )
        balance = opening - ticket - bid + sale["amount"] + credit
        if review is not None:
            require(
                isinstance(review, ReviewedPartialCredit)
                and receipt is not None
                and run == self.key[1],
                "缺少部分回款核账证据",
            )
            self._review_partial(db, index, receipt, review, sale, actions, before_refill)
        if receipt is not None:
            partial = credit < sale["red_value"]
            require(
                receipt.get("assets") == balance
                and receipt.get("paid") == bid
                and receipt.get("ticket") == ticket
                and receipt.get("refill") == actions.get("refill", 0)
                and receipt.get("sold") == sale["amount"] + credit
                and receipt.get("red_total") == sale.get("reds")
                and receipt.get("red_minimum", 0) == 0
                and receipt.get("red_value") == sale["red_value"]
                and receipt.get("inventory_value") == sale["red_value"] - credit
                and receipt.get("sale_policy") == ("partial_red" if partial else "converted_all"),
                "退厅回款或本局出售记录已变化，停止核销",
            )
        return balance

    def _review_partial(self, db, index, receipt, proof, sale, actions, opening):
        """For an unknown count, require independent value evidence. Never infer a count."""
        key = (*self.key, index)
        row, credit = proof.history, receipt.get("return_credit")
        require(
            isinstance(row, HistoryRow)
            and money(
                credit,
                proof.assets,
                proof.stock,
                proof.exhibit,
                row.highest_bid,
                row.actual_value,
                proof.warehouse_rowid,
                *proof.credits,
            )
            and type(row.reported_income) is int
            and proof.credits == (credit, credit)
            and len(proof.frame_hashes) == len(set(proof.frame_hashes)) == 2
            and all(
                len(h) == 64 and all(c in "0123456789abcdef" for c in h) for h in proof.frame_hashes
            )
            and sale.get("reds") is None
            and sale.get("red_minimum") == 1
            and sale.get("protected") is False
            and receipt.get("protected") is False
            and sale.get("red_policy") == receipt.get("red_policy") == "keep_all"
            and 0 < credit < sale["red_value"]
            and receipt.get("red_acquired") is None
            and receipt.get("red_minimum") == 0
            and receipt.get("reconciled") is True
            and receipt.get("history_verified") is True,
            "部分回款证据或留红记录不符",
        )
        (started,) = db.execute(
            "SELECT created FROM auction_actions WHERE account=? AND run_id=? AND ordinal=? AND action='admission'",
            key,
        ).fetchone()
        try:
            when = (
                datetime.strptime(row.record_time, "%Y-%m-%d %H:%M:%S")
                .replace(tzinfo=timezone(timedelta(hours=8)))
                .timestamp()
            )
        except (ValueError, TypeError):
            require(False, "竞拍记录时间有误")
        bids = db.execute(
            "SELECT turn,amount FROM sea_turns WHERE account=? AND run_id=? AND ordinal=? ORDER BY turn",
            key,
        ).fetchall()
        hall = HALLS.get(row.venue)
        require(
            hall
            and hall.entry_fee == actions["admission"] > 0
            and actions.keys() <= {"refill", "admission", "instrument_1", "won", "sale"}
            and actions.get("instrument_1", 0) == receipt.get("instrument_cost")
            and receipt.get("spent") == hall.entry_fee + actions["won"] + actions.get("refill", 0)
            and started <= receipt["ended"] <= started + 420
            and started - 3 <= when <= min(started + 420, receipt["ended"] + 3)
            and row.outcome == "竞拍成功"
            and row.venue == receipt.get("venue")
            and receipt.get("won") is True
            and receipt.get("reward") == 0
            and receipt.get("match_index") == index
            and bids == [(t.get("round_no"), t.get("bid")) for t in receipt.get("rounds", [])]
            and all(t.get("verified") is True for t in receipt["rounds"])
            and bids[-1] == (receipt.get("winning_round"), row.highest_bid)
            and row.highest_bid == actions["won"] == receipt.get("sale_price")
            and row.actual_value
            == receipt.get("actual_value")
            == sale["amount"] + sale["red_value"]
            and row.reported_income == row.actual_value - row.highest_bid
            and receipt.get("net_income")
            == row.reported_income - hall.entry_fee - receipt["instrument_cost"],
            "部分回款战绩、报价或扣款不符",
        )
        # Rebuild both wallet and stock from the latest verified sale. Do not
        # accept an estimated opening inventory provided by the caller.
        last = db.execute(
            """SELECT rowid,created,assets,stock,exhibit FROM auction_warehouse_sales
               WHERE account=? ORDER BY rowid DESC LIMIT 1""",
            self.key[:1],
        ).fetchone()
        require(
            last
            and last[0] == proof.warehouse_rowid
            and last[1] < started
            and last[4] == proof.exhibit,
            "缺少可核对的仓库流水或展柜价值变化",
        )
        _, stamp, assets, stock, _ = last
        for (data,) in db.execute(
            """SELECT receipt FROM sea_games WHERE account=? AND json_extract(receipt,'$.ended')>?
               ORDER BY rowid""",
            (self.key[0], stamp),
        ):
            prior = json.loads(data)
            require(
                prior["ended"] <= started and assets + prior["cash_change"] == prior["assets"],
                "仓库流水后的余额不连续",
            )
            assets = prior["assets"]
            stock += prior["inventory_value"]
        require(
            assets == opening
            and proof.assets == receipt.get("assets")
            and proof.assets - opening == receipt.get("cash_change")
            and proof.stock - stock == sale["red_value"] - credit == receipt.get("inventory_value"),
            "部分回款与实测资产或入库差额不符",
        )

    def pending_unbid(self):
        """Snapshot a supervised diagnostic match. Never reissue a payment on recovery."""
        with self.write() as db:
            return self._unbid(db)

    def pending_unsubmitted(self):
        """Return an admission whose first bid was reserved but never sent.

        Cancellation can arrive after ``reserve`` persisted the planned amount
        and before the keyboard submission. This state needs a separate
        recovery path from an untouched admission.
        """
        with self.write() as db:
            pending = db.execute(
                """SELECT p.ordinal,p.opening,p.phase,p.evidence,g.opening,g.pending
                   FROM auction_pending p
                   JOIN sea_games g USING(account,run_id,ordinal)
                   JOIN sea_turns t USING(account,run_id,ordinal)
                   WHERE p.account=? AND p.run_id=? AND p.phase='admission'
                     AND g.receipt IS NULL AND g.pending>0
                     AND NOT EXISTS(
                       SELECT 1 FROM auction_actions a
                       WHERE a.account=p.account AND a.run_id=p.run_id
                         AND a.ordinal=p.ordinal
                         AND a.action IN ('bid_intent','bid_sent','won','sale')
                     )
                   ORDER BY t.turn LIMIT 1""",
                self.key,
            ).fetchone()
            require(pending, "没有对应的未提交入场记录")
            index, opening, phase, raw_evidence, lobby, amount = pending
            evidence = json.loads(raw_evidence)
            actions = dict(
                db.execute(
                    """SELECT action, amount FROM auction_actions
                       WHERE account=? AND run_id=? AND ordinal=?""",
                    (*self.key, index),
                )
            )
            require(
                actions.keys() <= {"refill", "admission"}
                and actions.get("admission") == HALLS[evidence["venue"]].entry_fee
                and opening - actions.get("refill", 0) == lobby
                and amount > 0,
                "待核账记录包含已提交报价或余额不符",
            )
            return index, opening, actions, evidence, amount

    def _unbid(self, db):
        pending = db.execute(
            """SELECT p.ordinal,p.opening,p.phase,p.evidence,g.opening FROM auction_pending p
               JOIN sea_games g USING(account,run_id,ordinal)
               WHERE p.account=? AND p.run_id=? AND p.phase IN ('admission','instrument_1')
               AND g.receipt IS NULL AND NOT EXISTS(
                 SELECT 1 FROM sea_turns t WHERE t.account=p.account
                 AND t.run_id=p.run_id AND t.ordinal=p.ordinal
               )""",
            self.key,
        ).fetchone()
        require(pending, "没有对应的未报价入场记录")
        index, opening, phase, evidence, lobby = pending
        actions = dict(
            db.execute(
                "SELECT action, amount FROM auction_actions WHERE account=? AND run_id=? AND ordinal=?",
                (*self.key, index),
            )
        )
        require(
            actions.keys() <= {"refill", "admission", "instrument_1"}
            and "admission" in actions
            and phase in actions
            and (phase == "instrument_1") == ("instrument_1" in actions)
            and opening - actions.get("refill", 0) == lobby,
            "待核账记录包含其他操作或余额不符",
        )
        return index, opening, actions, json.loads(evidence)

    def _expired_lot(self, db, index, receipt, proof):
        """Check an externally reviewed timeout. Never record a fictitious sale intent."""
        key = (*self.key, index)
        pending = db.execute(
            """SELECT g.opening,g.pending,p.opening,p.phase,a.amount,a.created FROM sea_games g
            JOIN auction_pending p USING(account,run_id,ordinal)
            JOIN auction_actions a USING(account,run_id,ordinal)
            WHERE g.account=? AND g.run_id=? AND g.ordinal=? AND g.receipt IS NULL
              AND a.action='admission'""",
            key,
        ).fetchone()
        require(pending, "没有对应的中断入场记录")
        lobby, bid, opening, phase, ticket, started = pending
        actions = dict(
            db.execute(
                "SELECT action,amount FROM auction_actions WHERE account=? AND run_id=? AND ordinal=?",
                key,
            )
        )
        last = db.execute(
            """SELECT turn, amount FROM sea_turns WHERE account=? AND run_id=? AND ordinal=?
                ORDER BY turn DESC LIMIT 1""",
            key,
        ).fetchone()
        row, credit = proof.history, proof.credit
        require(
            isinstance(row, HistoryRow)
            and money(
                proof.assets,
                proof.stock_before,
                proof.stock_after,
                credit,
                row.highest_bid,
                row.actual_value,
            )
            and type(row.reported_income) is int,
            "战绩、额外回款、余额与入库价值须为完整金额",
        )
        hall = HALLS.get(row.venue)
        try:
            ended = (
                datetime.strptime(row.record_time, "%Y-%m-%d %H:%M:%S")
                .replace(tzinfo=timezone(timedelta(hours=8)))
                .timestamp()
            )
        except (TypeError, ValueError):
            require(False, "竞拍记录时间有误")
        require(
            hall
            and ticket == hall.entry_fee > 0
            and receipt.get("ticket") == ticket
            and phase in ("admission", "instrument_1", "won")
            and phase in actions
            and actions.keys() <= {"admission", "instrument_1", "refill", "won"}
            and actions.get("won", bid) == bid
            and actions.get("instrument_1", 0) == receipt.get("instrument_cost")
            and opening - lobby == actions.get("refill", 0) == receipt.get("refill")
            and last == (receipt.get("winning_round"), bid)
            and bid > 0
            and row.outcome == "竞拍成功"
            and row.venue == receipt.get("venue")
            and row.highest_bid == bid == receipt.get("paid") == receipt.get("sale_price")
            and row.actual_value
            and row.actual_value == receipt.get("actual_value")
            and row.reported_income == row.actual_value - bid
            and started - 3 <= ended <= min(started + 420, receipt["ended"] + 3),
            "限时退出的战绩、扣款或待核账操作不符",
        )
        require(
            receipt.get("reconciled")
            and receipt.get("history_verified")
            and receipt.get("won")
            and receipt.get("reward") == 0
            and receipt.get("sale_policy") == "mixed_credit"
            and receipt.get("red_acquired") is None
            and receipt.get("red_total") is None
            and 0 < credit < row.actual_value
            and credit == receipt.get("return_credit") == receipt.get("sold")
            and proof.assets == receipt.get("assets") == lobby - ticket - bid + credit
            and proof.assets - opening == receipt.get("cash_change")
            and proof.stock_after - proof.stock_before
            == row.actual_value - credit
            == receipt.get("inventory_value"),
            "退厅回款、入库价值与余额不符，保留待核账记录",
        )

    def close(self, index, receipt, *, recovery=None):
        with self.write() as db:
            if isinstance(recovery, ExpiredLotCredit):
                self._expired_lot(db, index, receipt, recovery)
            elif isinstance(recovery, ReviewedPartialCredit):
                self._sale_balance(
                    db, self.key[1], receipt.get("return_credit"), index, receipt, review=recovery
                )
                receipt = {**receipt, "partial_credit_review": asdict(recovery)}
            elif credit := receipt.get("return_credit"):
                self._sale_balance(db, self.key[1], credit, index, receipt)
            if recovery is not None and not isinstance(
                recovery, (ExpiredLotCredit, ReviewedPartialCredit)
            ):
                require(
                    recovery[0] == index and self._unbid(db) == recovery and not receipt["paid"],
                    "核账期间出现新的报价或操作，停止结算",
                )
            result = db.execute(
                """UPDATE sea_games SET receipt=?, pending=0
                WHERE account=? AND run_id=? AND ordinal=? AND receipt IS NULL""",
                (json.dumps(receipt, ensure_ascii=False), *self.key, index),
            )
            require(result.rowcount == 1, "结算无法对应本次入场")
            db.execute(
                "DELETE FROM auction_pending WHERE account=? AND run_id=? AND ordinal=?",
                (*self.key, index),
            )
            db.execute(
                "DELETE FROM auction_actions WHERE account=? AND run_id=? AND ordinal=?",
                (*self.key, index),
            )
            db.execute(
                "DELETE FROM sea_turns WHERE account=? AND run_id=? AND ordinal=?",
                (*self.key, index),
            )

    def recent(self, limit=500):
        with closing(sqlite3.connect(self.path, timeout=2)) as db:
            return [
                json.loads(row[0])
                for row in db.execute(
                    """SELECT receipt FROM sea_games WHERE account=? AND receipt IS NOT NULL
                ORDER BY rowid DESC LIMIT ?""",
                    (self.key[0], limit),
                )
            ]
