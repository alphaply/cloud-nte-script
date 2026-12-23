"""Guide-based navigation using verified target names, reward cost and map transitions."""

import asyncio
import re
import time
from dataclasses import dataclass

from cloud_nte.game.common.movement import DirectionHold, _motion_sample
from cloud_nte.game.common.visual import GUIDE_DOMAIN_TABS, VisualGame, normalized_text
from cloud_nte.game.modules.stamina.catalog import canonical_target_name, target_labels
from cloud_nte.planning.routine import CATEGORY_LABELS, FarmTarget
from cloud_nte.runtime.browser import TaskError

EXP_TARGETS = {"character_exp": "合订本", "arc_exp": "万花筒", "coins": "硬币记"}
DOMAIN_PANEL = (0.72, 0.04, 0.27, 0.75)
ENTRY_TITLE_REGION = (0.65, 0.09, 0.24, 0.1)


def matches_target(name, text, *, contains=False):
    observed = normalized_text(text)
    return any(label in observed if contains else label == observed
               for label in target_labels(normalized_text(name)))


def split_carrot_title(hits):
    first = next((hit for hit in hits if hit.score >= .88 and normalized_text(hit.text) == "守卫萝"), None)
    if first is None:
        return False
    return any(
        hit.score >= .88 and normalized_text(hit.text) == "卜"
        and abs(first.y - hit.y) <= .018
        and 0 < hit.x - first.x - first.width / 2 <= .055
        for hit in hits
    )


@dataclass(frozen=True)
class DomainEntryState:
    phase: str
    button: object | None = None


def mark_stamina_probe(game, phase):
    points = getattr(game, "stamina_probe_points", None)
    if points is not None:
        points.setdefault(phase, time.monotonic())


def entry_phase(game, phase, message, target_name, elapsed=0):
    game.ctx.emit(
        {
            "type": "task_phase",
            "message": message,
            "details": {
                "phase": phase,
                "target_name": target_name,
                "elapsed_seconds": round(elapsed, 1),
            },
        }
    )


async def observe_domain_entry(game, target_name, *, matchmaking=False, weekly=False):
    """Classify entry pages from one frame, before sending any further input.

    Regions are from our official browser captures. In particular, a normal
    party editor with ``已启用`` is not a challenge confirmation screen.
    """
    if await game.find("剩余敌人数", (0.02, 0.24, 0.18, 0.13), fresh=True, score=0.85):
        return DomainEntryState("battle")
    from cloud_nte.game.modules.stamina.catalog import TARGET_INFO

    frame = getattr(game, "current", None)
    weekly = weekly or matchmaking or target_name in TARGET_INFO["weekly"]
    if not weekly and getattr(frame, "pixels", None) is not None:
        from cloud_nte.game.combat.combat import domain_counter_tile
        from cloud_nte.game.combat.combat_observer import domain_heading_visible

        if domain_heading_visible(domain_counter_tile(frame)):
            return DomainEntryState("battle")
    if weekly and getattr(frame, "pixels", None) is not None:
        from cloud_nte.game.modules.stamina.hunter_combat import identify_boss_plate

        plate = await identify_boss_plate(game, game.current, target_name)
        if plate is not None:
            game.weekly_boss_plate = (target_name, plate)
            return DomainEntryState("battle")
    title = await game.find(["异象界域", "编队"], (0, 0, 0.25, 0.12), score=0.85)
    buttons = await game.texts((0.02, 0.85, 0.94, 0.11))

    def button(label, pool=buttons):
        hits = [h for h in pool if h.score >= 0.85 and normalized_text(h.text) == label]
        return hits[0] if len(hits) == 1 else None

    if button("场景加载中"):
        return DomainEntryState("loading")
    if button("取消匹配"):
        return DomainEntryState("matching")
    if title and normalized_text(title.text) == "编队":
        return DomainEntryState("party", button("开始挑战"))
    if button("取消准备") or button("已准备"):
        return DomainEntryState("matching")
    if button("准备"):
        return DomainEntryState("ready", button("准备"))
    if matchmaking:
        ready_hits = await game.texts((0.02, 0.78, 0.45, 0.18))
        if button("取消准备", ready_hits) or button("已准备", ready_hits):
            return DomainEntryState("matching")
        if ready_btn := button("准备", ready_hits):
            return DomainEntryState("ready", ready_btn)
    exhausted = await game.find(
        "本周领奖次数已用尽", (0.25, 0.43, 0.5, 0.13), contains=True, score=0.85
    )
    if exhausted:
        confirm = await game.find("确认", (0.51, 0.62, 0.19, 0.09), score=0.85)
        return DomainEntryState("weekly_exhausted", confirm)
    if title and normalized_text(title.text) == "异象界域":
        named = await game.find(target_labels(target_name), ENTRY_TITLE_REGION, score=0.85)
        if not named and target_name == "守卫萝卜":
            named = split_carrot_title(await game.texts(ENTRY_TITLE_REGION))
        if named:
            if matchmaking and button("匹配"):
                return DomainEntryState("rematch", button("匹配"))
            return DomainEntryState("entry", button("进入"))
    return DomainEntryState("unknown")


async def wait_domain_entry(game, target_name, *, timeout=90, allow_zero=False, matchmaking=False, weekly=False):
    """Confirm every intermediate page; entry clicks alone never mean combat.

    Retry only an observed button on its known page, at most once after the
    initial click (or up to 3 attempts for matchmaking ready/rematch). A loading
    page and an unknown page never receive guessed keyboard input.
    """
    started = time.monotonic()
    game.weekly_boss_plate = None
    phase_started = started
    previous = None
    stable = 0
    attempts = {"entry": 1, "party": 0, "weekly_exhausted": 0, "ready": 0, "rematch": 0}
    max_clicks = {"entry": 2, "party": 2, "weekly_exhausted": 2, "ready": 3, "rematch": 3}
    last_click = {
        "entry": started,
        "party": started - 3,
        "weekly_exhausted": started - 3,
        "ready": started - 3,
        "rematch": started - 3,
    }
    history = []
    messages = {
        "entry": "正在确认副本进入按钮的响应",
        "party": "正在确认挑战队伍并进入副本",
        "weekly_exhausted": "正在核对本周次数用尽提示",
        "matching": "正在等待周本匹配",
        "loading": "正在等待副本场景加载",
        "ready": "正在确认周本匹配准备",
        "rematch": "其他玩家离开或匹配中断，准备重新匹配",
        "unknown": "正在识别副本进入过程中的画面",
        "battle": "已确认进入战斗场景",
    }
    code, reason = "domain_entry_timeout", "副本进入超时"
    while time.monotonic() - started < timeout:
        try:
            state = await observe_domain_entry(game, target_name, matchmaking=matchmaking, weekly=weekly)
        except TypeError:
            state = await observe_domain_entry(game, target_name)
        now = time.monotonic()
        if state.phase != previous:
            phase_started, previous, stable = now, state.phase, 1
            history.append(state.phase)
            entry_phase(
                game, f"domain_{state.phase}", messages[state.phase], target_name, now - started
            )
        else:
            stable += 1
        if state.phase == "battle":
            return {"wait_seconds": round(now - started, 2), "entry_phases": history}
        if state.phase == "weekly_exhausted" and not allow_zero:
            code, reason = "weekly_allowance_changed", "进入时发现本周领奖次数已用尽"
            break
        actionable = state.phase in attempts and not (
            (matchmaking and state.phase == "entry")
            or (not matchmaking and state.phase == "rematch")
        )
        if actionable:
            if not (matchmaking and state.phase in {"ready", "rematch"}) and now - phase_started >= 12:
                code, reason = (
                    "domain_entry_unconfirmed",
                    messages[state.phase] + "，按钮响应未确认",
                )
                break
            required_stable = 1 if state.phase == "ready" else 2
            if (
                state.button
                and stable >= required_stable
                and now - last_click[state.phase] >= 3
                and attempts[state.phase] < max_clicks[state.phase]
            ):
                await game.tap(state.button.x, state.button.y)
                attempts[state.phase] += 1
                last_click[state.phase] = time.monotonic()
                entry_phase(
                    game,
                    f"domain_{state.phase}_submitted",
                    f"已点击「{state.button.text}」，等待页面变化",
                    target_name,
                    last_click[state.phase] - started,
                )
        await asyncio.sleep(0.6)
    details = {
        "target_name": target_name,
        "entry_phase": previous,
        "entry_phases": history,
        "wait_seconds": round(time.monotonic() - started, 2),
        "entry_attempts": attempts,
    }
    try:
        details["entry_evidence"] = await game.capture_evidence("domain_entry_failed")
    except TaskError as error:
        details["evidence_error"] = error.code
    raise TaskError(code, reason + "，已停止此挑战", details=details)


def map_reward_cost(hits):
    headings = [h for h in hits if h.score >= 0.85 and normalized_text(h.text) == "收取奖励消耗"]
    if len(headings) != 1:
        return None
    heading = headings[0]
    costs = []
    for hit in hits:
        match = re.fullmatch(r"[xX×](\d{1,3})", normalized_text(hit.text))
        if (
            match
            and hit.score >= 0.8
            and 0.9 < hit.x < 0.99
            and abs(hit.y - heading.y) <= max(heading.height, hit.height, 0.02)
        ):
            costs.append(int(match[1]))
    return costs[0] if len(costs) == 1 and costs[0] > 0 else None


def unavailable_reason(hits):
    for hit in hits:
        if hit.score < 0.9:
            continue
        value = normalized_text(hit.text)
        if any(label in value for label in ("未解锁", "未激活", "未开启", "未开放")):
            return "domain_locked", value
        if any(label in value for label in ("暂时无法传送", "当前无法传送", "暂不可用")):
            return "domain_unavailable", value
    return None


async def raise_unavailable(game, name, reason):
    await game.capture_evidence("domain_unavailable")
    code, observed = reason
    raise TaskError(
        code,
        f"{name}：{observed}，本次跳过",
        details={"target_name": name, "observed_text": observed, "safe_to_skip": True},
    )


def weekly_tracking_allowance(hits, name, *, allow_tracked=False):
    """Accept only the named weekly map panel with a single tracking action."""
    from cloud_nte.game.modules.stamina.weekly import parse_allowance

    strong = [hit for hit in hits if hit.score >= .9]
    titles = [normalized_text(h.text) for h in strong if h.x >= .8 and .065 <= h.y <= .115]
    actions = [normalized_text(h.text) for h in hits if h.y >= .81 and h.score >= .75]
    allowed = {"追踪", "取消追踪"} if allow_tracked else {"追踪"}
    if (titles != [normalized_text(name)] or len(actions) != 1 or actions[0] not in allowed
            or not any(h.y >= .81 and normalized_text(h.text) == actions[0] for h in strong)
            or not any(normalized_text(h.text) == "异象巡礼" for h in strong)):
        return None
    return parse_allowance([h.text for h in strong if .335 <= h.y <= .40])


async def wait_teleport(game, name, *, timeout=8, panel_evidence=None):
    """Read the named panel, including disabled-button explanations, before travel."""
    started = time.monotonic()
    deadline, previous = started + timeout, None
    bound_title, bound_cost = None, None
    previous_tracking = None
    scrolls = 0
    if panel_evidence is not None:
        panel_evidence.clear()
    while time.monotonic() < deadline:
        hits = await game.texts((0.72, 0.04, 0.27, 0.91), fresh=True)
        headings = [
            hit
            for hit in hits
            if hit.score >= 0.85 and 0.8 <= hit.x < 0.99 and 0.065 <= hit.y <= 0.115
        ]
        title = normalized_text(headings[0].text) if len(headings) == 1 else None
        if title and matches_target(name, title):
            title = normalized_text(name)
        if bound_title and title and title != bound_title:
            raise TaskError("domain_panel_changed", "滚动后副本地图标题改变，未继续传送")
        cost = map_reward_cost(hits)
        if title and cost is not None:
            bound_title, bound_cost = title, cost
        elif title and any(h.score >= .85 and normalized_text(h.text) == "收取奖励消耗" for h in hits):
            bound_title = title
        named = any(
            matches_target(name, hit.text) and hit.score >= 0.85 for hit in hits
        )
        tracking = weekly_tracking_allowance(hits, name) if named and cost == 60 else None
        if tracking is not None and tracking == previous_tracking:
            evidence = await game.capture_evidence("weekly_tracking_only", fresh=False)
            raise TaskError(
                "domain_unavailable",
                f"「{name}」地图仅有「追踪」，已跳过。请先手动通关一次以开启传送",
                details={"target_name": name, "observed_text": "追踪", "safe_to_skip": True,
                         "map_allowance": tracking, "map_cost": cost, "map_evidence": evidence},
            )
        previous_tracking = tracking
        reason = unavailable_reason([hit for hit in hits if hit.y >= 0.45]) if named else None
        if reason:
            if reason == previous:
                await raise_unavailable(game, name, reason)
            previous = reason
        else:
            previous = None
            if named:
                button = next(
                    (
                        hit
                        for hit in hits
                        if hit.y >= 0.81
                        and hit.score >= 0.85
                        and normalized_text(hit.text) == "传送"
                    ),
                    None,
                )
                if button:
                    # Scrolling may hide the cost row. Bind its actual reading
                    # to the exact unchanged title, never another map panel.
                    if panel_evidence is not None and title and title == bound_title:
                        panel_evidence.update(
                            target_name=name,
                            arena_name=title,
                            reward_cost=bound_cost,
                            scrolls=scrolls,
                        )
                    return button
            values = {normalized_text(hit.text) for hit in hits if hit.score >= 0.85}
            known_list = (
                title is not None
                and title == bound_title
                and "异象界域" in values
                and ("概率获得" in values or scrolls > 0)
            )
            if not named and known_list and scrolls < 4:
                # The observed detail-list interior, never the map canvas.
                # Real cloud input needed hover settling and separated notches.
                # Extend this verified list's budget once, never on each retry.
                deadline = max(deadline, started + 18)
                await game.scroll(
                    120,
                    # Some reward carousels capture the wheel over their icons.
                    # Keep the alternate anchor on the verified text column.
                    x=0.9 if scrolls < 2 else 0.77,
                    y=0.72,
                    settle=0.35,
                    hover_settle=1.0,
                    notch_interval=1.0,
                )
                scrolls += 1
                continue
        await asyncio.sleep(0.5)
    # Missing/grey text alone cannot establish that an account hasn't unlocked a
    # waypoint. Keep this an ordinary recognition failure, without fallback spend.
    raise TaskError(
        "domain_navigation_unconfirmed",
        "未确认目标传送按钮或明确未解锁提示，停止当前步骤",
        details={"target_name": name, "panel_scrolls": scrolls},
    )


async def read_stamina(game: VisualGame, region=(0.77, 0.01, 0.14, 0.08)) -> tuple[int, int]:
    from cloud_nte.web.account_activity import observe_resource

    for attempt in range(3):
        if attempt:
            await asyncio.sleep(.3)
        candidates = []
        for hit in await game.texts(region, fresh=True):
            match = re.fullmatch(r"(\d{1,4})/(\d{2,4})", normalized_text(hit.text))
            if match and hit.score >= 0.85 and 0 < int(match[2]) <= 3000:
                candidates.append((int(match[1]), int(match[2])))
        if len(candidates) == 1:
            break
    else:
        raise TaskError("stamina_unreadable", "无法可靠读取当前体力，不进入挑战")
    observe_resource(game, "stamina", *candidates[0], "stamina_screen")
    return candidates[0]


async def select_guide_target(game: VisualGame, target: FarmTarget) -> str:
    tab = "经验及甲硬币" if target.category in EXP_TARGETS else CATEGORY_LABELS[target.category]
    if target.category != "weekly" or not await game.find(tab, (.10, .724, .28, .083), score=.85):
        await game.click_text(tab, GUIDE_DOMAIN_TABS)
    wanted = canonical_target_name(target.category, target.target_name) or EXP_TARGETS.get(
        target.category
    )

    def matches_wanted(text):
        return matches_target(wanted, canonical_target_name(target.category, text))

    # Hunter titles are embedded in the left artwork; the middle column only
    # contains reward previews. Keep title and travel-button crops paired.
    hunter = target.category == "hunter"
    name_region = (0.24, 0.22, 0.12, 0.64) if hunter else (0.415, 0.25, 0.19, 0.54)
    control_region = (0.78, 0.22, 0.17, 0.64) if hunter else (0.86, 0.25, 0.13, 0.54)
    scroll_x = 0.7 if hunter else 0.88
    await game.scroll(-1500, x=scroll_x, y=0.64, settle=1)
    previous, ordered, unchanged, pending_lock = None, [], 0, None
    observations = []
    for _ in range(30):
        names = await game.texts(name_region, fresh=True)
        if hunter:
            names = [
                hit
                for hit in names
                if re.fullmatch(r"[\u4e00-\u9fff]{2,12}", normalized_text(hit.text))
            ]
        controls = await game.texts(control_region)
        buttons = [
            hit for hit in controls if normalized_text(hit.text) == "前往" and hit.score >= 0.85
        ]
        locked_row = None
        if wanted:
            named = next(
                (
                    hit
                    for hit in names
                    if hit.score >= 0.85 and matches_wanted(hit.text)
                ),
                None,
            )
            if named:
                reason = unavailable_reason(
                    [hit for hit in controls if abs(hit.y - named.y) < 0.055]
                )
                if reason:
                    locked_row = (named.text, reason)
        if locked_row:
            if pending_lock == locked_row:
                await raise_unavailable(game, *locked_row)
            pending_lock = locked_row
            await asyncio.sleep(0.5)
            continue
        pending_lock = None
        rows = []
        for name in sorted(names, key=lambda hit: hit.y):
            if name.score < 0.85:
                continue
            tolerance = 0.055 if target.category in {"weekly", "hunter"} else 0.03
            button = next((hit for hit in buttons if abs(hit.y - name.y) < tolerance), None)
            if button:
                rows.append((name, button))
                if name.text not in ordered:
                    ordered.append(name.text)
        for name, button in rows:
            matches = (
                matches_wanted(name.text)
                if wanted
                else ordered.index(name.text) + 1 == target.stage
            )
            if matches:
                await game.tap(button.x, button.y, settle=1.5)
                return wanted or name.text
        signature = tuple(name.text for name, _ in rows)
        observations.append(
            {
                "names": [
                    {"text": hit.text, "score": round(hit.score, 3), "y": round(hit.y, 3)}
                    for hit in names
                ],
                "buttons": [round(hit.y, 3) for hit in buttons],
            }
        )
        if signature == previous:
            unchanged += 1
            if unchanged >= 3:
                break
            if unchanged == 2 and signature and target.category == "weekly":
                await game.drag((.54, .69), (.54, .31))
                continue
            if unchanged == 2 and signature:
                # The guide can intercept wheel events over its travel buttons.
                # Retry once over the named rows after the cloud frame settles.
                await game.scroll(480, x=0.48 if not hunter else 0.45, y=0.65,
                                  settle=0.75, hover_settle=0.35, notch_interval=0.25)
                continue
            # A wheel event may precede the next decoded cloud frame. Re-read
            # before concluding the list has ended or sending another scroll.
            await asyncio.sleep(0.5)
            game.current = None
            continue
        unchanged = 0
        previous = signature
        await game.scroll(600, x=scroll_x, y=0.64)
    raise TaskError(
        "domain_target_missing",
        "指南中未找到指定副本，不改刷其他目标",
        details={"observations": observations[-4:]},
    )


async def goto_domain(game: VisualGame, target: FarmTarget, *, ledger=None) -> dict | None:
    from cloud_nte.game.modules.stamina.catalog import ENTRANCES, target_info

    def catalog_cost():
        known = target_info(target)
        if not known or known.get("dynamic"):
            raise TaskError("domain_cost_unreadable", "无法确认当前副本奖励的体力消耗")
        return known["stamina_cost"]

    await game.guide("domains")
    if ledger is None or ledger.current_stamina is None:
        stamina, capacity = await read_stamina(game)
        if ledger is not None:
            ledger.observe(stamina, capacity)
    else:
        stamina, capacity = ledger.current_stamina, ledger.capacity
    if ledger is not None:
        metadata = target_info(target)
        if not metadata or not ledger.portions(metadata["stamina_cost"]):
            await game.ensure_map()
            return None
    wanted = canonical_target_name(target.category, target.target_name) or EXP_TARGETS.get(target.category)
    if wanted and target.category in ENTRANCES:
        # The ordinary domains share a portal per tab. The specific challenge
        # is selected and rechecked in open_domain_entry, after interacting.
        tab = "经验及甲硬币" if target.category in EXP_TARGETS else CATEGORY_LABELS[target.category]
        await game.click_text(tab, GUIDE_DOMAIN_TABS)
        await game.scroll(-1200, x=0.57, y=0.61, settle=.6)
        for attempt in range(3):
            if attempt:
                await asyncio.sleep(.3)
            buttons = await game.texts((0.85, 0.225, 0.14, 0.58), fresh=True)
            first = min(
                (hit for hit in buttons if hit.score >= .85 and normalized_text(hit.text) == "前往"),
                key=lambda hit: hit.y, default=None,
            )
            if first:
                break
        else:
            raise TaskError("domain_target_missing", "未识别当前分类的第一个可用入口")
        await game.tap(first.x, first.y, settle=1)
        arena_name = ENTRANCES[target.category]
        await game.wait_text(arena_name, (0.79, 0.065, 0.2, 0.06))
        cost = map_reward_cost(await game.texts(DOMAIN_PANEL))
        if cost is None:
            cost = catalog_cost()
        await game.click_text("传送", (0.72, 0.81, 0.27, 0.13))
        await game.wait_map(timeout=90)
        return {"target_name": wanted, "category": target.category, "stamina": stamina,
                "capacity": capacity, "reward_cost": cost, "arena_name": arena_name}
    name = await select_guide_target(game, target)
    panel_evidence = {}
    await wait_teleport(game, name, panel_evidence=panel_evidence)
    if panel_evidence.get("arena_name"):
        if panel_evidence["reward_cost"] is None:
            panel_evidence["reward_cost"] = catalog_cost()
        # Target and teleport button belong to the same named panel.
        await game.click_text("传送", (0.72, 0.81, 0.27, 0.13))
        await game.wait_map(timeout=90)
        return {
            "target_name": name,
            "category": target.category,
            "stamina": stamina,
            "capacity": capacity,
            "reward_cost": panel_evidence["reward_cost"],
            "arena_name": panel_evidence["arena_name"],
        }
    await game.wait_text("收取奖励消耗", (0.72, 0.25, 0.27, 0.22))
    headings = await game.texts((0.8, 0.065, 0.18, 0.05))
    arena_name = next((hit.text for hit in headings if hit.score >= 0.85), None)
    if not arena_name:
        raise TaskError("domain_name_unreadable", "未识别副本地图标题，停止导航")
    await game.wait_text(target_labels(name), DOMAIN_PANEL, contains=True)
    cost = map_reward_cost(await game.texts(DOMAIN_PANEL))
    if cost is None:
        cost = catalog_cost()
    await game.click_text("传送", (0.72, 0.81, 0.27, 0.13))
    await game.wait_map(timeout=90)
    return {
        "target_name": name,
        "category": target.category,
        "stamina": stamina,
        "capacity": capacity,
        "reward_cost": cost,
        "arena_name": arena_name,
    }


async def _trigger_interaction(game: VisualGame, hit, *, by_pointer: bool) -> None:
    if by_pointer:
        await game.browser.input.key_down("Alt")
        try:
            mark_stamina_probe(game, "entry_interaction")
            await game.tap(hit.x, hit.y, settle=1.5)
        finally:
            await game.browser.input.key_up("Alt")
    else:
        mark_stamina_probe(game, "entry_interaction")
        await game.press("f", settle=1.5)


async def _find_interaction(game: VisualGame, label: str | list[str], *, fresh: bool = True):
    hit = await game.find(label, (0.58, 0.38, 0.28, 0.3), contains=True, fresh=fresh)
    if not hit:
        hit = await game.find(label, (0.5, 0.4, 0.45, 0.3), contains=True, score=0.8)
    if not hit and label == "兔子洞":
        hit = await game.find([label, "免子洞"], (.61, .52, .095, .055), score=.80)
    if not hit and hasattr(game, "texts"):
        names = [label] if isinstance(label, str) else label
        for candidate in await game.texts((0.58, 0.38, 0.28, 0.3)):
            text = normalized_text(candidate.text)
            if candidate.score >= .80 and len(text) >= 3 and any(
                len(text) == len(name) and sum(a != b for a, b in zip(text, name)) <= 1
                for name in map(normalized_text, names)
            ):
                return candidate
    return hit


async def approach_interaction(game: VisualGame, label: str | list[str], *, timeout_steps=10,
                               by_pointer=False, walk_seconds=None):
    from cloud_nte.game.modules.overworld.overworld_field import release_wall
    from cloud_nte.game.modules.stamina.treasure import interaction_key_visible

    hit = await _find_interaction(game, label, fresh=True)
    if hit:
        await _trigger_interaction(game, hit, by_pointer=by_pointer)
        return

    controls = game.browser.input
    if hasattr(controls, "key_down") and hasattr(controls, "key_up"):
        checkpoint = getattr(game, "checkpoint", None)
        max_walk = walk_seconds if walk_seconds is not None else max(1.0, timeout_steps * 0.28)
        next_map_check = time.monotonic() + 1.0
        skipped_prompt = False
        next_prompt_ocr = 0.0
        prev_sample = _motion_sample(getattr(game, "current", None))
        stalled = 0
        async with DirectionHold(controls, "w") as hold:
            while hold.moved < max_walk:
                if checkpoint is not None:
                    await checkpoint()
                lease = min(0.65, max(0.08, max_walk - hold.moved))
                await hold.renew(lease)
                await asyncio.sleep(min(0.14, lease))
                frame = await game.frame(fresh=True)
                key_visible = interaction_key_visible(frame)
                if climbing_visible(frame):
                    await hold.stop()
                    await release_wall(game)
                    hit = await _find_interaction(game, label, fresh=True)
                    if not hit:
                        raise TaskError("entry_climbing", "已松键并脱离攀爬，入口提示待重新定位")
                    await _trigger_interaction(game, hit, by_pointer=by_pointer)
                    return
                if key_visible or time.monotonic() >= next_prompt_ocr:
                    hit = await _find_interaction(game, label, fresh=False)
                    next_prompt_ocr = time.monotonic() + .75
                    if key_visible and not hit and not skipped_prompt:
                        skipped_prompt = True
                        if hasattr(getattr(game, "ctx", None), "log"):
                            game.ctx.log("沿途交互与入口不符，继续前进")
                    if hit:
                        await hold.stop()
                        fresh_hit = await _find_interaction(game, label, fresh=True)
                        # In the cloud stream the F keycap can render before the
                        # portal label. Keep the character stopped as it appears.
                        for _ in range(2):
                            if fresh_hit:
                                break
                            await asyncio.sleep(.18)
                            fresh_hit = await _find_interaction(game, label, fresh=True)
                        if not fresh_hit:
                            continue
                        await _trigger_interaction(game, fresh_hit, by_pointer=by_pointer)
                        return
                sample = _motion_sample(frame)
                if sample is not None and prev_sample is not None:
                    import cv2
                    import numpy as np

                    if float(np.mean(cv2.absdiff(sample, prev_sample))) < 2.2:
                        stalled += 1
                        if stalled >= 4:
                            await hold.stop()
                            break
                    else:
                        stalled = 0
                if sample is not None:
                    prev_sample = sample
                if time.monotonic() >= next_map_check:
                    if not await game.map_ready():
                        await hold.stop()
                        await asyncio.sleep(.3)
                        await game.frame(fresh=True)
                        if not await game.map_ready():
                            raise TaskError("unexpected_game_page", "接近交互点时地图状态发生变化")
                        hit = await _find_interaction(game, label, fresh=False)
                        if hit:
                            await _trigger_interaction(game, hit, by_pointer=by_pointer)
                            return
                    next_map_check = time.monotonic() + 1.0
    else:
        for _ in range(timeout_steps):
            if not await game.map_ready():
                raise TaskError("unexpected_game_page", "接近交互点时地图状态发生变化")
            await controls.hold("w", 0.25)
            game.current = None
            hit = await _find_interaction(game, label, fresh=True)
            if hit:
                await _trigger_interaction(game, hit, by_pointer=by_pointer)
                return

    await game.capture_evidence("interaction_not_found")
    raise TaskError("interaction_not_found", "未在有限移动范围内找到目标交互点，已释放按键")


def climbing_visible(frame):
    if getattr(frame, "pixels", None) is None:
        return False
    from cloud_nte.game.modules.overworld.overworld_field import climbing, controls, reference

    return climbing(controls(reference(frame)))


async def open_domain_entry(game: VisualGame, info: dict):
    """Verify a named entrance and submit its first entry button once."""
    from cloud_nte.game.modules.stamina.catalog import TARGET_INFO, TARGET_NAMES

    entry_phase(game, "domain_entrance", "正在打开并核对副本入口", info["target_name"])
    await approach_interaction(game, info["arena_name"])
    await game.wait_text("异象界域", (0, 0, 0.25, 0.12))
    if info.get("category") == "console" and info["target_name"] in TARGET_NAMES["console"]:
        # OK-NTE selects the substage by slot after opening the shared portal.
        # All six Rabbit Hole slots were visible in the captured cloud panel.
        index = TARGET_NAMES["console"].index(info["target_name"])
        await game.tap(.085, .17 + index * .111, settle=.35)
    else:
        await game.click_text(info["target_name"], (0, 0.11, 0.17, 0.7))
    # Preserve title padding and exclude the magnifier, which can split OCR words.
    if info["target_name"] == "守卫萝卜":
        for _ in range(5):
            hits = await game.texts(ENTRY_TITLE_REGION, fresh=True)
            if any(h.score >= .85 and normalized_text(h.text) == "守卫萝卜" for h in hits) or split_carrot_title(hits):
                break
            await asyncio.sleep(.25)
        else:
            raise TaskError("game_page_not_recognized", "未确认选中的守卫萝卜关名")
    else:
        await game.wait_text(info["target_name"], ENTRY_TITLE_REGION)
    await game.wait_text("本性像素消耗", (0.68, 0.82, 0.2, 0.06))
    costs = await read_entry_costs(game)
    if not costs:
        known = TARGET_INFO.get(info.get("category"), {}).get(info["target_name"])
        costs = [known["stamina_cost"] if known else info["reward_cost"]]
    if costs != [info["reward_cost"]]:
        raise TaskError("domain_cost_changed", "进入面板的奖励消耗与导航读取不一致")
    await game.click_text("进入", (0.66, 0.87, 0.28, 0.08))


async def read_entry_costs(game, *, score=.8):
    for attempt in range(3):
        if attempt:
            await asyncio.sleep(.3)
        hits = await game.texts((0.83, 0.82, 0.07, 0.06), fresh=bool(attempt))
        costs = [int(m[1]) for hit in hits if hit.score >= score and
                 (m := re.fullmatch(r"[xX×](\d{1,3})", normalized_text(hit.text)))]
        if costs:
            break
    return costs


async def enter_domain(game: VisualGame, info: dict):
    await open_domain_entry(game, info)
    return await wait_domain_entry(game, info["target_name"])
