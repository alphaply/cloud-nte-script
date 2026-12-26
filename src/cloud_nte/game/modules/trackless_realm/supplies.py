"""Read-only supply planning. No button handler or spending primitive lives here."""

from dataclasses import dataclass
from itertools import product

from pydantic import Field

from .config import (
    LANE_LABELS,
    SUPPLY_IDS,
    Lane,
    RealmModel,
    RealmPolicy,
    SupplyId,
    TracklessRealmConfig,
)
from .party import PartySolution
from .snapshot import RealmSnapshot, SupplyItem


class SupplyPick(RealmModel):
    previous: SupplyId | None
    selected: SupplyId | None
    cost: int = 0
    reasons: list[str] = Field(default_factory=list)
    pause: bool = False


class SupplySolution(RealmModel):
    picks: dict[Lane, SupplyPick] = Field(default_factory=dict)
    conflicts: list[str] = Field(default_factory=list)
    reserved_feathers: int = 0


def claim_permitted(policy: RealmPolicy, *, stars: int | None, maximum: int | None) -> bool:
    return bool(policy.claim and maximum and maximum > 0 and stars == maximum)


def supply_refusal(
    item: SupplyItem, lane: Lane, policy: RealmPolicy, balance: int | None, remaining: int
) -> str | None:
    if item.equipped == lane:
        return None
    if item.equipped:
        return f"已由{LANE_LABELS[item.equipped]}装备"
    if item.used_at:
        return f"已用于{item.used_at}，不能跨站使用"
    if item.locked:
        return "已锁定"
    if item.name == "孤胆英雄":
        return "仅单人出战生效，四人队不选择"
    if not item.owned:
        if item.price is None or item.currency != "幽翎羽":
            return "价格或幽翎羽单位未确认"
        if remaining < item.price:
            return f"需 {item.price} 幽翎羽，剩余预算 {remaining}"
        if not policy.exchange:
            return "未授权兑换"
        if balance is None or balance < item.price:
            return "余额不足或未确认"
    if not policy.allow_replace:
        return "尚未确认使用补给"
    return None


@dataclass(frozen=True)
class _Choice:
    name: SupplyId | None
    cost: int
    rank: int
    matched: bool
    reason: str


def solve_supplies(
    config: TracklessRealmConfig, view: RealmSnapshot, parties: PartySolution, *, spent: int = 0
) -> SupplySolution:
    if spent < 0:
        raise ValueError("已用预算不能为负")
    policy = config.policy
    remaining = max(0, policy.feather_budget - spent)
    cap = min(remaining, view.feathers or 0)
    items = {item.name: item for item in view.supplies}
    equipment = {i.equipped: i.name for i in view.supplies if i.equipped}
    if config.buff_mode == "skip" or not policy.allow_replace:
        return SupplySolution(
            picks={
                lane: SupplyPick(
                    previous=equipment.get(lane),
                    selected=equipment.get(lane),
                    reasons=[
                        "未确认使用补给，跳过补给站，保留已有装备"
                        if config.buff_mode == "preferences"
                        else "跳过补给站，沿用已装备补给，不卸下"
                        if lane in equipment or view.lane_info(lane).supply_slot == "occupied"
                        else "不加 Buff，跳过补给站"
                    ],
                )
                for lane in view.lanes
            }
        )
    choices = {}
    skipped = {}
    for lane in view.lanes:
        pref = config.lanes[lane].buff
        info = view.lane_info(lane)
        elements = parties.teams[lane].elements if lane in parties.teams else []
        old = equipment.get(lane)
        blocked = {}
        options = []
        if pref.mode == "keep" or not view.supply_station:
            reason = "保留已有补给" if old else "未确认本行装备，保持原样"
            if not view.supply_station:
                reason = "未读取本期补给站，异境共鸣只读"
            options.append(_Choice(old, 0, 0, pref.mode == "keep", reason))
        elif view.terminal or (old and items[old].locked):
            options.append(
                _Choice(
                    old,
                    0,
                    0,
                    old is not None
                    and (
                        old == pref.selected
                        or (pref.mode == "smart" and old not in pref.exclude)
                        or old in pref.order
                    ),
                    "终点站只核对原有补给，未兑换或换装"
                    if view.terminal
                    else "当前补给已锁定，保留",
                )
            )
        else:
            ranked = [*pref.prefer]
            if info.losses:
                ranked.extend(["核心锚定", "异能协奏-防御力", "异能协奏-生命值", "轨外谐音-生命值"])
            if info.enemy_types > 1:
                ranked.append("顷刻裁决")
            if info.boss and sum(e in info.weaknesses for e in elements) < 2:
                ranked.append("核心锚定")
            ranked.extend(f"轨外谐音-{e}" for e in info.weaknesses if elements.count(e) >= 2)
            if old:
                ranked.append(old)
            ranked.extend(["异能协奏-伤害增加", "轨外谐音-攻击力"])
            ranked.extend(SUPPLY_IDS)
            if pref.mode == "specific":
                requested = [pref.selected]
            elif pref.mode == "priority":
                requested = pref.order
            else:
                requested = []
            order = list(requested)
            if pref.mode == "smart" or pref.on_miss == "next":
                alternatives = [k for k in dict.fromkeys(ranked) if k in items and k not in order]
                # Preserve explicit ranks, but prefer owned smart/fallback choices to a purchase.
                if config.prefer_owned:
                    alternatives.sort(key=lambda name: not items[name].owned)
                order.extend(alternatives)
            for index, name in enumerate(order):
                item = items.get(name)
                if not item:
                    blocked[name] = (index, "本期未识别，请重新核对")
                    continue
                if name in pref.exclude:
                    blocked[name] = (index, "已禁用")
                    continue
                if reason := supply_refusal(item, lane, policy, view.feathers, remaining):
                    blocked[name] = (index, reason)
                    continue
                reason = "按敌情与队伍推荐" if pref.mode == "smart" else "按指定偏好选择"
                if name not in requested and pref.mode != "smart":
                    reason = "偏好不可用，改用下一可用项"
                options.append(_Choice(name, 0 if item.owned else item.price, index, True, reason))
            if not any(o.name == old for o in options):
                options.append(_Choice(old, 0, len(SUPPLY_IDS) + 1, False, "未命中偏好，保留现状"))
        choices[lane] = options
        skipped[lane] = blocked

    def key(sequence):
        # Reserve requested singles and inflexible rows before optimizing other ranks.
        specific = sum(
            c.name == config.lanes[lane].buff.selected and c.name is not None
            for c, lane in zip(sequence, view.lanes)
        )
        return (
            specific,
            sum(c.matched for c in sequence),
            sum(c.matched and len(choices[lane]) <= 2 for lane, c in zip(view.lanes, sequence)),
            -sum(c.rank for c in sequence),
            -sum(c.cost for c in sequence),
        )

    def feasible(sequence):
        names = [c.name for c in sequence if c.name]
        return len(names) == len(set(names)) and sum(c.cost for c in sequence) <= cap

    winner = max(filter(feasible, product(*choices.values())), key=key)
    result = SupplySolution(reserved_feathers=sum(c.cost for c in winner))
    owners = {c.name: LANE_LABELS[lane] for lane, c in zip(view.lanes, winner) if c.name}
    for lane, selected in zip(view.lanes, winner):
        pref = config.lanes[lane].buff
        reasons = [
            f"{name} · {why}" for name, (rank, why) in skipped[lane].items() if rank < selected.rank
        ]
        for choice in choices[lane]:
            if choice.rank >= selected.rank:
                break
            owner = owners.get(choice.name)
            reason = f"为{owner}预留" if owner else "跨路合计超过余额或预算"
            reasons.append(f"{choice.name} · {reason}")
        reasons.append(selected.reason)
        pause = not selected.matched and pref.on_miss == "pause"
        if pause:
            result.conflicts.append(f"{LANE_LABELS[lane]}补给未命中，按设置暂停")
        result.picks[lane] = SupplyPick(
            previous=equipment.get(lane),
            selected=selected.name,
            reasons=reasons,
            cost=selected.cost,
            pause=pause,
        )
    return result
