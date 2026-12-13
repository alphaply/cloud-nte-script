"""One local SQLite transaction per intention or receipt. No browser calls under lock."""

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

from cloud_nte.game.modules.auction.config import HALLS
from cloud_nte.game.modules.auction.rules import MULTIPLIERS, net_result
from cloud_nte.game.modules.auction.strategy import Decision, Funds, Match, Snapshot, money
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
