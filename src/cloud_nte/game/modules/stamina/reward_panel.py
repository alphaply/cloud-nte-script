"""Read a single reward frame and select an affordable offer before any input."""

import re
from dataclasses import asdict, dataclass
from uuid import uuid4

from cloud_nte.game.common.parsing import integer_amount
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.runtime.browser import TaskError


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


async def panel_visible(game):
    await game.frame(fresh=True)
    title = await game.find("领取奖励", (.30, .28, .40, .14))
    if not title or normalized_text(title.text) != "领取奖励":
        return False
    currency = await game.find("本性像素", (.20, .40, .60, .20), contains=True)
    return bool(currency and "本性像素" in normalized_text(currency.text))


async def inspect_panel(game, kind, info):
    # Wait for the animation, then use one frozen frame for all OCR regions.
    await game.wait_text("领取奖励", (0.3, 0.28, 0.4, 0.14))
    frame = await game.frame(fresh=True)
    title = await game.find("领取奖励", (0.3, 0.28, 0.4, 0.14))
    currency = await game.find("本性像素", (0.2, 0.4, 0.6, 0.2), contains=True)
    if not (title and currency):
        raise TaskError("reward_panel_unknown", "当前帧未同时确认领奖标题与本性像素")
    base = info["reward_cost"]
    if kind == "hunter":
        body = await game.texts((0.35, 0.45, 0.32, 0.1))
        costs = [int(m[1]) for hit in body if hit.score >= 0.9 and
                 (m := re.fullmatch(r'是否消耗(\d+)[「『"]?本性像素[」』"]?领取奖励', normalized_text(hit.text)))]
        region, label = (0.52, 0.62, 0.18, 0.08), "确认"
    elif kind == "weekly":
        costs = numbers(await game.texts((0.25, 0.58, 0.5, 0.13)))
        region, label = (0.4, 0.59, 0.22, 0.13), "领取"
    else:
        costs = numbers(await game.texts((0.29, 0.61, 0.035, 0.075)))
        region, label = (0.33, 0.61, 0.16, 0.075), "领取"
    if costs != [base] or base <= 0 or (kind in {"hunter", "weekly"} and base != 60):
        raise TaskError("reward_cost_changed", "领奖对话框的单次体力消耗未与副本信息一致")
    button = await game.find(label, region, score=0.85)
    if not button:
        raise TaskError("reward_panel_unknown", "没有识别到当前面板的单倍按钮")
    offers = [Offer(label, base, 1, button.x, button.y)]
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
    panel = await inspect_panel(game, kind, info)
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


async def persist_submission(game, *, pending):
    submission = game.ctx.pending_reward
    details = {"pending": pending, **submission}
    persist = getattr(game.ctx, "persist_state", None)
    if persist:
        await persist("stamina_reward", submission["id"], details)
    else:
        game.ctx.emit({"type": "reward_submission",
                       "message": "领奖待核对" if pending else "实际领奖回执已核对",
                       "details": details})


async def finish_submission(game):
    await persist_submission(game, pending=False)
    game.ctx.pending_reward = None
