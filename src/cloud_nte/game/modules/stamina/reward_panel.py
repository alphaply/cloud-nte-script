"""Read a single reward frame and select an affordable offer before any input."""

import asyncio
import re
import time
from dataclasses import asdict, dataclass
from uuid import uuid4

from cloud_nte.game.common.parsing import integer_amount
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.runtime.browser import TaskError

TITLE_REGION = (.30, .28, .40, .14)


@dataclass(frozen=True)
class Offer:
    label: str
    cost: int
    portions: int
    x: float
    y: float


@dataclass(frozen=True)
class RewardPanel:
    target: str
    frame_at: float
    offers: tuple[Offer, ...]
    activity_bonus: str | None


def choose(panel, ledger, balance, *, prefer_double=True, portions=1):
    for offer in reversed(panel.offers):
        if offer.portions == 2 and (not prefer_double or portions < 2):
            continue
        if ledger.affordable(balance, offer.cost):
            return offer
    return None


def numbers(hits):
    return [value for hit in hits if hit.score >= 0.85 and
            (value := integer_amount(hit.text)) is not None]


def hunter_costs(hits):
    sentence = r'是否消耗(\d+)[「『"]?本性像素[」』"]?领取奖励'
    complete = [int(match[1]) for hit in hits if hit.score >= .78 and
                (match := re.fullmatch(sentence, normalized_text(hit.text)))]
    if complete or len(hits) < 2 or any(hit.score < .78 for hit in hits):
        return complete
    # OCR can separate the orange price from the grey text on either side.
    line = sorted(hits, key=lambda hit: hit.x)
    for left, right in zip(line, line[1:]):
        gap = (right.x - right.width / 2) - (left.x + left.width / 2)
        if abs(left.y - right.y) > min(left.height, right.height) / 3 or not -.004 <= gap <= .015:
            return []
    match = re.fullmatch(sentence, "".join(normalized_text(hit.text) for hit in line))
    return [int(match[1])] if match else []


async def panel_visible(game):
    await game.frame(fresh=True)
    title = await game.find("领取奖励", TITLE_REGION)
    if not title or normalized_text(title.text) != "领取奖励":
        return False
    currency = await game.find("本性像素", (.20, .40, .60, .20), contains=True)
    return bool(currency and "本性像素" in normalized_text(currency.text))


async def inspect_panel(game, kind, info):
    current = getattr(game, "current", None)
    title_seen = (current is not None and time.monotonic() - current.captured_at <= .9
                  and any(hit.score >= .75 and normalized_text(hit.text) == "领取奖励"
                          for hit in current.regions.get(TITLE_REGION, ())))
    if not title_seen:
        await game.wait_text("领取奖励", TITLE_REGION, timeout=60)
    try:
        return await inspect_panel_frame(game, kind, info, fresh=False)
    except TaskError as error:
        if error.code not in {"reward_cost_unreadable", "reward_panel_unknown"}:
            raise
    # The title can appear before the body and buttons have settled.
    # Read the entire dialog again before submitting any input.
    await asyncio.sleep(0.35)
    return await inspect_panel_frame(game, kind, info)


async def inspect_panel_frame(game, kind, info, *, fresh=True):
    frame = await game.frame(fresh=fresh)
    title = await game.find("领取奖励", TITLE_REGION)
    if not title:
        raise TaskError("reward_panel_unknown", "当前帧未确认领奖标题")
    if kind != "hunter" and not await game.find("本性像素", (0.2, 0.4, 0.6, 0.2), contains=True):
        raise TaskError("reward_panel_unknown", "当前领奖面板未确认本性像素")
    base = info["reward_cost"]
    lower = right = None
    if kind == "hunter":
        # The full sentence identifies both the currency and the price.
        body = await game.texts((0.2, 0.4, 0.6, 0.2))
        costs = hunter_costs(body)
        if not costs:
            narrow = await game.texts((0.35, 0.45, 0.32, 0.1))
            costs = hunter_costs(narrow)
            body = [*body, *narrow]
        if len(costs) != 1:
            raise TaskError("reward_cost_unreadable", f"追猎领奖正文未能读出唯一的体力消耗，副本信息为 {base}",
                            details={"body_ocr": [{"text": h.text, "score": round(h.score, 3)} for h in body]})
        region, label = (0.52, 0.62, 0.18, 0.08), "确认"
    elif kind == "weekly":
        if "entry_allowance" in info:
            from cloud_nte.game.modules.stamina.weekly import parse_allowance

            counter = await game.texts((.36, .55, .28, .055))
            remaining = parse_allowance([hit.text for hit in counter if hit.score >= .85])
            if remaining is None:
                raise TaskError("reward_panel_unknown", "领奖面板未读到本周剩余次数")
            if remaining != info["entry_allowance"]:
                raise TaskError("weekly_allowance_changed", "周本领奖面板与入口剩余次数不符，未提交领奖")
        bottom = await game.texts((0.25, 0.58, 0.5, 0.14))
        lower = [hit for hit in bottom if hit.y <= .71]
        costs = numbers(lower)
        if not costs:
            lower = await game.texts((0.25, 0.58, 0.5, 0.13))
            costs = numbers(lower)
        right = [hit for hit in bottom if hit.x >= .50]
        region, label = (0.4, 0.59, 0.22, 0.13), "领取"
    else:
        costs = numbers(await game.texts((0.27, 0.60, 0.065, 0.095)))
        region, label = (0.33, 0.61, 0.16, 0.075), "领取"
    if not costs:
        raise TaskError("reward_cost_unreadable", "当前帧未读到单次领奖费用")
    if costs != [base] or base <= 0 or (kind in {"hunter", "weekly"} and base != 60):
        raise TaskError("reward_cost_changed", f"领奖对话框的单次体力消耗未与副本信息一致，弹窗读数 {costs}，副本信息 {base}")
    if kind == "hunter":
        lower = right = await game.texts((0.50, 0.58, 0.25, 0.14))
    x, y, width, height = region
    buttons = [hit for hit in lower or () if hit.score >= .85 and normalized_text(hit.text) == label
               and x <= hit.x <= x + width and y <= hit.y <= y + height]
    button = buttons[0] if len(buttons) == 1 else await game.find(label, region, score=0.85)
    if not button:
        raise TaskError("reward_panel_unknown", "没有识别到当前面板的单倍按钮")
    offers = [Offer(label, base, 1, button.x, button.y)]
    if right is None:
        right = await game.texts((0.50, 0.58, 0.25, 0.14))
    if kind not in {"hunter", "weekly"}:
        buttons = [hit for hit in right if hit.score >= 0.85 and
                   normalized_text(hit.text) in {"双倍", "双倍领取", "双倍领奖"}]
        if len(buttons) == 1 and numbers(right) == [base * 2]:
            offers.append(Offer(buttons[0].text, base * 2, 2, buttons[0].x, buttons[0].y))
    bonus = next((hit.text for hit in right if hit.score >= 0.85 and "活动" in hit.text and
                  any(token in hit.text for token in ("双倍", "翻倍", "×2"))), None)
    panel = RewardPanel(info["target_name"], frame.captured_at, tuple(offers), bonus)
    game.ctx.emit({"type": "reward_panel", "message": "到达领奖窗口", "details": asdict(panel)})
    return panel


def simulate(panel, offer):
    """The mock sink takes immutable observations and has no browser or input handle."""
    return {"target": panel.target, "frame_at": panel.frame_at,
            "mock_click": asdict(offer) if offer else None, "activity_bonus": panel.activity_bonus,
            "estimated_cost": offer.cost if offer else 0, "claim_submitted": False}


async def submit(game, kind, info, ledger, balance):
    if getattr(game.ctx, "pending_reward", None) or (getattr(game.ctx, "account_state", None) or {}).get("pending_reward"):
        raise TaskError("reward_pending", "上一笔领奖结果尚未核对")
    if kind == "weekly" and info.get("entry_allowance") == 0:
        raise TaskError("weekly_allowance_changed", "本周领奖次数已用尽，未提交领奖")
    panel = await inspect_panel(game, kind, info)
    expected = 60 if kind in {"weekly", "hunter"} else 40
    if any(item.cost != expected * item.portions for item in panel.offers):
        raise TaskError("reward_cost_changed", "领奖单次费用与配置不符，停止提交")
    offer = choose(panel, ledger, balance, prefer_double=ledger.prefer_double_claim,
                   portions=ledger.desired_portions)
    if not offer:
        raise TaskError("stamina_budget", "剩余体力或配置预算不足，未点击领取")
    game.ctx.pending_reward = {
        "id": uuid4().hex, "target": panel.target, "kind": kind, "balance_before": balance,
        **asdict(offer),
    }
    await persist_submission(game, pending=True)
    await game.tap(offer.x, offer.y, settle=0.5)
    return offer, panel.activity_bonus


def submission_message(details):
    if details["pending"]:
        return "领奖待核对"
    if details.get("outcome") == "expired":
        return "追猎谢礼已被回收，本轮未领取"
    return "实际领奖回执已核对"


async def persist_submission(game, *, pending, expired=False):
    submission = game.ctx.pending_reward
    details = {"pending": pending, **submission}
    if expired:
        details.update(outcome="expired", claimed=False)
    persist = getattr(game.ctx, "persist_state", None)
    if persist:
        await persist("stamina_reward", submission["id"], details)
    else:
        game.ctx.emit({"type": "reward_submission",
                       "message": submission_message(details),
                       "details": details})


async def finish_submission(game, *, expired=False):
    await persist_submission(game, pending=False, expired=expired)
    game.ctx.pending_reward = None
