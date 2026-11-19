"""Account-bound patrol checkpoints and verified material pickups."""

import math
import json
import re
import time
from collections import Counter
from copy import deepcopy
from datetime import date, timedelta
from functools import lru_cache

from sqlalchemy import select

from cloud_nte.account_activity import game_day
from cloud_nte.browser import TaskError
from cloud_nte.models import OverworldPeriod


def periods(config, now=None):
    day = game_day(time.time() if now is None else now, config)
    return "day:" + day.isoformat(), "week:" + (day - timedelta(days=day.weekday())).isoformat()


def read_periods(db, account_id, game_uid, keys):
    rows = db.scalars(select(OverworldPeriod).where(
        OverworldPeriod.account_id == account_id, OverworldPeriod.game_uid == game_uid,
        OverworldPeriod.period.in_(keys)))
    return {row.period: row.progress for row in rows}


def encounter_rates(db, account_id, game_uid, day_key):
    """Average confirmed nearby encounters over previously surveyed game days."""
    from cloud_nte.game.overworld_landmarks import STOPS

    since = date.fromisoformat(day_key.removeprefix("day:")) - timedelta(days=14)
    rows = db.scalars(select(OverworldPeriod).where(
        OverworldPeriod.account_id == account_id, OverworldPeriod.game_uid == game_uid,
        OverworldPeriod.period >= "day:" + since.isoformat(), OverworldPeriod.period < day_key))
    sampled, encounters = Counter(), Counter()
    for row in rows:
        visited, seen = set(), set()
        for run in row.progress.get("rounds", []):
            if "encounters" not in run and "fixes" not in run:
                continue
            visited.update(run.get("visited", []))
            for item in run.get("encounters", []):
                fix = item.get("last_fix")
                if not item.get("cleared_at") or not isinstance(fix, (list, tuple)) or len(fix) != 2:
                    continue
                if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in fix):
                    continue
                stop = min(STOPS, key=lambda s: math.dist(s.point, fix))
                if math.dist(stop.point, fix) <= .09:
                    seen.add(stop.name)
        sampled.update(visited)
        encounters.update(seen & visited)
    return {name: encounters[name] / count for name, count in sampled.items()}


def save_period(db, account_id, game_uid, key, details):
    if not game_uid:
        raise ValueError("保存锄地进度需要已确认的游戏账号")
    if not re.fullmatch(r"(day|week):\d{4}-\d{2}-\d{2}", key):
        raise ValueError("无效的锄地进度周期")
    db.merge(OverworldPeriod(account_id=account_id, game_uid=game_uid, period=key,
                             progress=deepcopy(details)))


def save_safe_progress(db, account_id, game_uid, key, details):
    """Write each box atomically. A stale opening intent cannot undo a receipt."""
    from sqlalchemy import func
    from sqlalchemy.dialects.sqlite import insert

    if not game_uid or not re.fullmatch(r"week:\d{4}-\d{2}-\d{2}", key):
        raise ValueError("保险箱进度需要游戏 UID 和游戏周")
    for box_id, record in details["boxes"].items():
        if not re.fullmatch(r"[a-z0-9_]{1,40}", box_id) or record.get("status") not in {"opening", "confirmed"}:
            raise ValueError("无效的保险箱进度")
        field = f'$.boxes.{box_id}'
        row = insert(OverworldPeriod).values(account_id=account_id, game_uid=game_uid, period=key,
                                              progress={"boxes": {box_id: record}})
        db.execute(row.on_conflict_do_update(
            index_elements=["account_id", "game_uid", "period"],
            set_={"progress": func.json_set(OverworldPeriod.progress, field, func.json(json.dumps(record)))},
            where=func.coalesce(func.json_extract(OverworldPeriod.progress, field + ".status"), "") != "confirmed",
        ))


class PatrolJournal:
    def __init__(self, game, config):
        self.ctx = game.ctx
        self.config = config
        self.day, self.week = periods(config)
        state = (self.ctx.account_state or {}).get("overworld", {})
        self.daily = deepcopy(state.get(self.day, {"rounds": []}))
        self.before_run = deepcopy(self.daily)
        self.safes = deepcopy(state.get(self.week, {"boxes": {}}))

    async def commit(self, *, weekly=False):
        key, value = (self.week, self.safes) if weekly else (self.day, self.daily)
        if self.ctx.persist_state is None:
            raise TaskError("state_unconfirmed", "当前会话无法保存锄地进度")
        await self.ctx.persist_state("overworld", key, deepcopy(value))
        if self.ctx.account_state is None:
            self.ctx.account_state = {}
        self.ctx.account_state.setdefault("overworld", {})[key] = deepcopy(value)

    def current_round(self, maximum, targets=None):
        rounds = self.daily["rounds"]
        if rounds and rounds[-1].get("finished") == "targets":
            if target_met(rounds[-1]["materials"], targets or {}):
                return None
            # The target or completion condition changed after an early finish.
            # Continue the same circuit from its last verified stop.
            rounds[-1]["finished"] = False
        if rounds and not rounds[-1].get("finished"):
            return rounds[-1]
        if len(rounds) >= maximum:
            return None
        result = {"visited": [], "battles": 0, "materials": {}, "unread": [], "finished": False}
        rounds.append(result)
        return result

    def check_period(self, weekly=False):
        today, week = periods(self.config)
        if (week != self.week if weekly else today != self.day):
            raise TaskError("overworld_refresh", "已到游戏刷新时间，保留进度并重新核对路线")


def target_met(counts, targets):
    return bool(targets) and all(counts.get(name, 0) >= count for name, count in targets.items())


def total_drops(daily):
    counts = Counter()
    for run in daily.get("rounds", []):
        counts.update(run.get("materials", {}))
    return dict(counts)


ITEM = re.compile(r"^(.+?)\s*[×xX＊*]\s*(\d[\d,，]*)$")
UNREAD_QUANTITY = re.compile(r"\s*[×xX＊*]\s*[^\u4e00-\u9fff]{0,8}$")


def loot_rows(hits):
    """Parse only the pickup list ROI; OCR sometimes splits the trailing quantity."""
    rows = []
    for hit in sorted(hits, key=lambda h: (h.y, h.x)):
        if hit.score < .76:
            continue
        if not rows or abs(hit.y - rows[-1][0].y) > .012:
            rows.append([])
        rows[-1].append(hit)
    result = []
    for row in rows:
        label = "".join(h.text.strip() for h in sorted(row, key=lambda h: h.x)).strip()
        match = ITEM.fullmatch(label)
        name = (match[1] if match else UNREAD_QUANTITY.sub("", label)).strip()
        # Verified spellings on the native pickup panel. These specific OCR
        # confusions otherwise make a stationary row appear to be a new drop.
        if re.fullmatch(r"U[-‐－][O0]{2}NE", name, re.IGNORECASE):
            name = "U-00NE"
        elif name == "情谬絮语":
            name = "悖谬絮语"
        elif re.fullmatch(r"(?:\d?甲|电|申)硬[币市]", name):
            name = "甲硬币"
        elif name == "喝念幻妄":
            name = "渴念幻妄"
        elif name == "失落絮语·":
            name = "失落絮语"
        elif name == "茫味絮语":
            name = "茫昧絮语"
        elif name in {"渴念幻宴", "悬想幻宴"}:
            name = name[:-1] + "妄"
        elif re.fullmatch(r"[Ll][vV]?\.?\s*\d+", name):
            continue
        if not 2 <= len(name) <= 40 or not re.search(r"[A-Za-z\u4e00-\u9fff]", name):
            continue
        amount = int(match[2].replace(",", "").replace("，", "")) if match else None
        result.append((name, amount if amount and amount > 0 else None))
    return result


class LootFeed:
    """The game's oldest rows scroll upward. Consume only the new suffix."""

    def __init__(self, current):
        self.current = current
        self.empty_frames = 0
        self.candidate = None
        self.added = []

    def observe(self, rows, *, verified=False):
        self.added = []
        previous = [tuple(row) for row in self.current.get("feed", [])]
        if not rows:
            self.empty_frames += 1
            self.candidate = None
            if self.empty_frames >= 2 and previous:
                self.current["feed"] = []
                return True
            return False
        self.empty_frames = 0
        tentative = self.candidate or []
        self.candidate = list(rows)
        if not verified and not self.overlap(tentative, rows):
            return False
        # OCR can temporarily omit a middle row as the list slides. Align
        # occurrences in order; two equal stacked rewards still occupy two slots.
        @lru_cache(None)
        def align(i, j):
            if i == len(previous) or j == len(rows):
                return ()
            options = [align(i+1, j), align(i, j+1)]
            a, u = previous[i]
            b, v = rows[j]
            if a == b and (u == v or None in (u, v)):
                options.append(((i,j), *align(i+1,j+1)))
            return max(options, key=lambda pairs: (len(pairs), tuple(-n for _,n in pairs),
                                                   tuple(k for k,_ in pairs)))
        pairs = align(0, 0)
        visible = list(previous)
        for i, j in pairs:
            name, old = previous[i]
            _, amount = rows[j]
            if old is None and amount is not None:
                if name in self.current["unread"]:
                    self.current["unread"].remove(name)
                self.added.append((name, amount))
                visible[i] = (name, amount)
        matched = {j for _, j in pairs}
        for j in reversed(range(len(rows))):
            if j in matched:
                continue
            name, amount = rows[j]
            insert_at = next((i for i, k in pairs if k > j), len(previous))
            visible.insert(insert_at, (name, amount))
            if amount is None:
                self.current["unread"].append(name)
            else:
                self.added.insert(0, (name, amount))
        for name, amount in self.added:
            counts = self.current["materials"]
            counts[name] = counts.get(name, 0) + amount
        self.current["feed"] = [list(row) for row in visible[-12:]]
        return self.current["feed"] != [list(row) for row in previous]

    @staticmethod
    def overlap(old, new):
        for size in range(min(len(old), len(new)), 0, -1):
            if all(a == b and (u == v or None in (u, v))
                   for (a, u), (b, v) in zip(old[-size:], new[:size])):
                return size
        return 0
