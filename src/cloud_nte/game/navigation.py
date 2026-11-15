"""Guide-based navigation using verified target names, reward cost and map transitions."""

import asyncio
import re
import time

from cloud_nte.browser import TaskError
from cloud_nte.game.visual import VisualGame, normalized_text
from cloud_nte.routine import CATEGORY_LABELS, FarmTarget

EXP_TARGETS = {"character_exp": "合订本", "arc_exp": "万花筒", "coins": "硬币记"}
DOMAIN_PANEL = (0.72, 0.04, 0.27, 0.75)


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


async def wait_teleport(game, name, *, timeout=8):
    """Read the named panel, including disabled-button explanations, before travel."""
    deadline, previous = time.monotonic() + timeout, None
    while time.monotonic() < deadline:
        hits = await game.texts((0.72, 0.04, 0.27, 0.91), fresh=True)
        named = any(
            normalized_text(name) in normalized_text(hit.text) and hit.score >= 0.85 for hit in hits
        )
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
                    return button
        await asyncio.sleep(0.5)
    # Missing/grey text alone cannot establish that an account hasn't unlocked a
    # waypoint. Keep this an ordinary recognition failure, without fallback spend.
    raise TaskError(
        "domain_navigation_unconfirmed",
        "未确认目标传送按钮或明确未解锁提示，停止当前步骤",
        details={"target_name": name},
    )


async def read_stamina(game: VisualGame, region=(0.77, 0.01, 0.14, 0.08)) -> tuple[int, int]:
    from cloud_nte.account_activity import observe_resource

    candidates = []
    for hit in await game.texts(region, fresh=True):
        match = re.fullmatch(r"(\d{1,4})/(\d{2,4})", normalized_text(hit.text))
        if match and hit.score >= 0.85 and 0 < int(match[2]) <= 3000:
            candidates.append((int(match[1]), int(match[2])))
    if len(candidates) != 1:
        raise TaskError("stamina_unreadable", "无法可靠读取当前体力，不进入挑战")
    observe_resource(game, "stamina", *candidates[0], "stamina_screen")
    return candidates[0]


async def select_guide_target(game: VisualGame, target: FarmTarget) -> str:
    tab = "经验及甲硬币" if target.category in EXP_TARGETS else CATEGORY_LABELS[target.category]
    await game.click_text(tab, (0.1, 0.11, 0.88, 0.09))
    wanted = target.target_name or EXP_TARGETS.get(target.category)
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
                    if hit.score >= 0.85 and normalized_text(hit.text) == normalized_text(wanted)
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
                normalized_text(name.text) == normalized_text(wanted)
                if wanted
                else ordered.index(name.text) + 1 == target.stage
            )
            if matches:
                await game.tap(button.x, button.y, settle=1.5)
                return name.text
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


async def goto_domain(game: VisualGame, target: FarmTarget) -> dict:
    await game.guide("domains")
    stamina, capacity = await read_stamina(game)
    name = await select_guide_target(game, target)
    await wait_teleport(game, name)
    await game.wait_text("收取奖励消耗", (0.72, 0.25, 0.27, 0.22))
    headings = await game.texts((0.8, 0.065, 0.18, 0.05))
    arena_name = next((hit.text for hit in headings if hit.score >= 0.85), None)
    if not arena_name:
        raise TaskError("domain_name_unreadable", "未识别副本地图标题，停止导航")
    await game.wait_text(name, DOMAIN_PANEL, contains=True)
    # Reuse the named panel's OCR. A narrow crop sometimes joins the currency
    # icon to x60 at 720p; the full row preserves context and follows wrapping.
    cost = None
    for attempt in range(3):
        hits = await game.texts(DOMAIN_PANEL, fresh=attempt > 0)
        if any(h.score >= 0.85 and name in normalized_text(h.text) for h in hits):
            cost = map_reward_cost(hits)
        if cost is not None:
            break
        if attempt < 2:
            await asyncio.sleep(0.3)
    if cost is None:
        raise TaskError("domain_cost_unreadable", "无法确认当前副本奖励的体力消耗")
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


async def approach_interaction(game: VisualGame, label: str, *, timeout_steps=10, by_pointer=False):
    for index in range(timeout_steps):
        hit = await game.find(label, (0.58, 0.38, 0.28, 0.3), contains=True, fresh=True)
        if not hit:
            # The compact crop can read 兔子洞 as 免子洞. Re-check the same
            # frame with more surrounding pixels, retaining an exact target
            # match instead of treating OCR substitutions as valid entrances.
            hit = await game.find(label, (0.5, 0.4, 0.45, 0.3), contains=True, score=0.8)
        if hit:
            if by_pointer:
                await game.browser.input.key_down("Alt")
                try:
                    await game.tap(hit.x, hit.y, settle=1.5)
                finally:
                    await game.browser.input.key_up("Alt")
            else:
                await game.press("f", settle=1.5)
            return
        if not await game.map_ready():
            raise TaskError("unexpected_game_page", "接近交互点时地图状态发生变化")
        await game.browser.input.hold("w", 0.25)
        game.current = None
    await game.capture_evidence("interaction_not_found")
    raise TaskError("interaction_not_found", "未在有限移动范围内找到目标交互点，已释放按键")


async def enter_domain(game: VisualGame, info: dict):
    await approach_interaction(game, info["arena_name"])
    await game.wait_text("异象界域", (0, 0, 0.25, 0.12))
    await game.click_text(info["target_name"], (0, 0.11, 0.17, 0.7))
    await game.wait_text(info["target_name"], (0.65, 0.1, 0.28, 0.1))
    await game.wait_text("本性像素消耗", (0.68, 0.82, 0.2, 0.06))
    costs = [hit.text for hit in await game.texts((0.83, 0.82, 0.07, 0.06))]
    if not any(
        re.fullmatch(r"[xX×]" + str(info["reward_cost"]), normalized_text(text)) for text in costs
    ):
        raise TaskError("domain_cost_changed", "进入面板的奖励消耗与导航读取不一致")
    await game.click_text("进入", (0.66, 0.87, 0.28, 0.08))
    await game.wait_text("剩余敌人数", (0.02, 0.24, 0.18, 0.13), timeout=90)
