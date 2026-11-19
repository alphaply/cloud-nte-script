"""Weekly open-world safes. Persist an intent before sending the interaction."""

import asyncio
import re
import time
from copy import deepcopy
from functools import lru_cache
from pathlib import Path

import cv2

from cloud_nte.browser import TaskError
from cloud_nte.game.overworld_progress import periods
from cloud_nte.game.results import StepResult, complete, skip
from cloud_nte.game.visual import normalized_text
from cloud_nte.game.weekly_safes_route import BOXES, approach, resume_from_box


class SafeJournal:
    def __init__(self, ctx, config):
        self.ctx, self.config = ctx, config
        self.week = periods(config)[1]
        state = (ctx.account_state or {}).get("overworld", {}).get(self.week, {})
        self.boxes = deepcopy(state.get("boxes", {}))
        self.before = deepcopy(self.boxes)

    def check_week(self):
        if periods(self.config)[1] != self.week:
            raise TaskError("safe_week_changed", "游戏周已刷新，旧周进度已保留")

    def confirmed(self, box):
        return self.boxes.get(box.id, {}).get("status") == "confirmed"

    def remaining(self):
        todo = [box for box in BOXES if not self.confirmed(box)]
        return sorted(todo, key=lambda box: self.boxes.get(box.id, {}).get("status") != "opening")

    async def record(self, box, status, *, amount=None, evidence=None):
        self.check_week()
        if self.confirmed(box):
            return
        if not self.ctx.expected_uid or not self.ctx.persist_state:
            raise TaskError("state_unconfirmed", "无法按游戏 UID 保存本周开箱进度")
        boxes = deepcopy(self.boxes)
        boxes[box.id] = {
            "status": status,
            "amount": amount,
            "evidence": evidence,
            "run_id": self.ctx.run_id,
            "at": time.time(),
        }
        state = {"boxes": boxes}
        await self.ctx.persist_state("weekly_safes", self.week, {"boxes": {box.id: boxes[box.id]}})
        self.boxes = boxes
        if self.ctx.account_state is None:
            self.ctx.account_state = {}
        self.ctx.account_state.setdefault("overworld", {})[self.week] = state

    def report(self):
        confirmed = [b for b in BOXES if self.confirmed(b)]
        new = [b for b in confirmed if self.before.get(b.id, {}).get("status") != "confirmed"]
        return {
            "game_week": self.week[5:],
            "total_boxes": len(BOXES),
            "confirmed_boxes": len(confirmed),
            "new_boxes": len(new),
            "week_fons": sum(self.boxes[b.id].get("amount") or 0 for b in confirmed),
            "run_fons": sum(self.boxes[b.id].get("amount") or 0 for b in new),
            "unknown_amounts": [
                b.name for b in confirmed if self.boxes[b.id].get("amount") is None
            ],
            "boxes": [
                {"id": b.id, "name": b.name, **self.boxes.get(b.id, {"status": "remaining"})}
                for b in BOXES
            ],
        }


PROMPT = (0.57, 0.43, 0.24, 0.23)
FEED = (0, 0.40, 0.24, 0.35)
AMOUNT = re.compile(r"方斯[×xX*](\d{1,3}(?:[,，]\d{3})+|\d+)$")


def cash_rows(hits):
    rows = []
    for hit in sorted((h for h in hits if h.score >= 0.76), key=lambda h: (h.y, h.x)):
        if not rows or abs(rows[-1][0].y - hit.y) > 0.012:
            rows.append([])
        rows[-1].append(hit)
    receipts = []
    for row in rows:
        text = normalized_text("".join(h.text for h in sorted(row, key=lambda h: h.x)))
        if text.startswith("方斯") and (text == "方斯" or text[2:3] in {"×", "x", "X", "*"}):
            match = AMOUNT.fullmatch(text)
            receipts.append(int(match[1].replace(",", "").replace("，", "")) if match else None)
    return receipts


def action_state(hits):
    words = [normalized_text(hit.text) for hit in hits if hit.score >= 0.78]
    if any(s in word for word in words for s in ("本周已开启", "保险箱已开启", "保险箱已打开")):
        return "opened"
    if any("撬锁中" in w or "开锁中" in w for w in words):
        return "opening"
    if any(w in {"强制开启", "强制开锁", "强制打开"} for w in words):
        return "ready"
    return "unknown"


@lru_cache(maxsize=2)
def empty_compartments(kind):
    name = "weekly_safes_open_gold.png" if kind == "金" else "weekly_safes_open_gray.png"
    return cv2.imread(str(Path(__file__).with_name("assets") / name))


def opened_box(pixels, kind):
    if kind not in {"灰", "金"}:
        return None
    scene = cv2.resize(pixels, (640, 360), interpolation=cv2.INTER_AREA)[65:335, 40:575]
    source = empty_compartments(kind)
    minimum = 0.92 if kind == "金" else 0.89
    best = None
    for scale in (0.48, 0.63, 0.8, 1, 1.23, 1.48):
        target = cv2.resize(source, None, fx=scale, fy=scale)
        _, score, _, pos = cv2.minMaxLoc(cv2.matchTemplate(scene, target, cv2.TM_CCOEFF_NORMED))
        if score >= minimum and (best is None or score > best[0]):
            best = (score, pos[0] + target.shape[1] // 2, pos[1] + target.shape[0] // 2)
    return best


async def confirm_open_door(game, kind):
    if getattr(game, "current", None) is None:
        return False
    first = opened_box(game.current.pixels, kind)
    if first is None:
        return False
    await asyncio.sleep(0.18)
    second = opened_box((await game.frame(fresh=True)).pixels, kind)
    return second is not None and abs(second[1] - first[1]) + abs(second[2] - first[2]) < 12


async def open_box(game, journal, box):
    # approach() verifies the individual box position and floor. Generic F
    # prompts and the absence of an interaction never count as a receipt.
    state = action_state(await game.texts(PROMPT, fresh=True))
    if state == "unknown" and await confirm_open_door(game, box.kind):
        state = "opened"
    if state == "opened":
        evidence = await game.capture_evidence("safe_opened_" + box.id, fresh=False, required=True)
        await journal.record(box, "confirmed", evidence=evidence)
        return
    if state != "ready":
        raise TaskError("safe_interaction_missing", "箱点未确认开箱交互")
    # A pickup from the previous box or battle must disappear before attributing
    # a new amount, including two consecutive rewards with identical text.
    for _ in range(12):
        if not cash_rows(await game.texts(FEED, fresh=True)):
            break
        await asyncio.sleep(0.3)
    else:
        raise TaskError("safe_feed_busy", "上一条方斯提示仍在画面中")
    if action_state(await game.texts(PROMPT, fresh=True)) != "ready":
        raise TaskError("safe_interaction_missing", "开箱交互已离开画面")
    evidence = await game.capture_evidence("safe_before_" + box.id, fresh=False, required=True)
    await journal.record(box, "opening", evidence=evidence)
    await game.press("f", settle=0.12)
    last_amount, last_evidence, opened = None, None, False
    deadline = time.monotonic() + 9
    while time.monotonic() < deadline:
        journal.check_week()
        hits = await game.texts(FEED, fresh=True)
        rows = cash_rows(hits)
        state = action_state(await game.texts(PROMPT))
        if state == "opened" or rows:
            opened = True
            if last_evidence is None:
                last_evidence = await game.capture_evidence(
                    "safe_reward_" + box.id, fresh=False, required=True
                )
        if len(rows) == 1 and rows[0] is not None:
            if rows[0] == last_amount:
                await journal.record(box, "confirmed", amount=rows[0], evidence=last_evidence)
                return
            last_amount = rows[0]
        else:
            last_amount = None
        await asyncio.sleep(0.12)
    if opened:
        await journal.record(box, "confirmed", evidence=last_evidence)
        return
    if await confirm_open_door(game, box.kind):
        evidence = await game.capture_evidence("safe_opened_" + box.id, fresh=False, required=True)
        await journal.record(box, "confirmed", evidence=evidence)
        return
    raise TaskError("safe_reward_unconfirmed", "开箱结果未读清，下次先回查这个箱点")


async def weekly_safes(game, config):
    from cloud_nte.game.automatic_combat import prepare

    journal = SafeJournal(game.ctx, config)
    if not journal.remaining():
        return skip("本周十箱已确认", verified=True, **journal.report())
    await prepare(game, config.combat, force=True, team_slot=config.combat_team_slot)
    blocked = []
    remaining = journal.remaining()
    previous = await resume_from_box(game, journal, remaining[0])
    for box in remaining:
        journal.check_week()
        game.ctx.log(f"每周保险箱 · {box.name}")
        try:
            await approach(game, config, box, previous)
            await open_box(game, journal, box)
            previous = box
            report = journal.report()
            game.ctx.emit(
                {
                    "type": "task_phase",
                    "message": f"{box.name}已确认，本周 {report['confirmed_boxes']}/{len(BOXES)}",
                    "details": {
                        "phase": "safe_progress",
                        "module_id": game.current_module_id,
                        "step": "weekly_safes",
                        "report": report,
                    },
                }
            )
        except TaskError as error:
            if (
                not error.code.startswith("safe_")
                and error.code != "overworld_climb_unconfirmed"
                or error.code == "safe_week_changed"
            ):
                error.details.update(journal.report())
                raise
            evidence = await game.capture_evidence("safe_check_" + box.id, required=True)
            blocked.append(
                {"id": box.id, "name": box.name, "reason": str(error), "evidence": evidence}
            )
            game.ctx.log(f"{box.name}待核对：{error}")
            if journal.boxes.get(box.id, {}).get("status") == "opening":
                break
            await game.ensure_map()
            # Arrival and opening are separate. Keep the measured room approach
            # for the adjacent safe even when this door could not be identified.
            previous = box if getattr(game, "safe_reached_box", None) == box.id else None
    details = {**journal.report(), "blocked": blocked}
    if journal.remaining():
        return StepResult(
            "partial", f"本周已确认 {details['confirmed_boxes']}/{len(BOXES)} 箱", False, details
        )
    return complete("本周十箱已确认", **details)
