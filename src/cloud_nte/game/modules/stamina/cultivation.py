"""Read configured game cultivation deficits and their visible acquisition routes."""

import asyncio
import re
from dataclasses import dataclass, field
from pathlib import Path

from cloud_nte.game.common.visual import (
    GameFrame,
    TextHit,
    VisualGame,
    load_template,
    normalized_text,
)
from cloud_nte.game.modules.stamina.catalog import (
    ENTRANCES,
    TARGET_NAMES,
    material_sources,
    target_labels,
)
from cloud_nte.planning.routine import FarmTarget
from cloud_nte.runtime.browser import TaskError

_SOURCE_TRIM = '·:：-「」『』“”"()（）【】[] '
_GUIDE_NAMES = {
    category: {label: name for name in names for label in target_labels(name)}
    for category, names in TARGET_NAMES.items()
}
_NON_STAMINA = (
    "自选", "白选", "选箱", "宝箱", "商店", "交易所", "合成", "转换",
    "大世界", "小怪掉落", "怪物掉落", "敌人掉落", "野外掉落",
)


@dataclass
class CultivationRead:
    state: str
    targets: list[FarmTarget] = field(default_factory=list)
    materials: list[dict] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)
    character: str | None = None


def parse_fraction(text: str) -> tuple[int, int] | None:
    match = re.fullmatch(r"(\d{1,9})[/／](\d{1,9})", normalized_text(text))
    return (int(match[1]), int(match[2])) if match else None


def _non_stamina_source(source: str) -> bool:
    text = normalized_text(source)
    return any(keyword in text for keyword in _NON_STAMINA)


def _guide_target(category: str, label: str) -> FarmTarget | None:
    name = label.strip(_SOURCE_TRIM)
    if not name or any(mark in name for mark in "【】[]"):
        return None
    return FarmTarget(category=category, target_name=_GUIDE_NAMES[category].get(name, name))


def source_target(source: str, row_title: str) -> FarmTarget | None:
    if _non_stamina_source(source):
        return None
    text = normalized_text(source).strip(_SOURCE_TRIM)
    for category, labels in _GUIDE_NAMES.items():
        if text in labels:
            return _guide_target(category, text)
        entrance = ENTRANCES.get(category)
        if entrance and text.startswith(entrance + "·"):
            name = text[len(entrance) + 1 :].strip(_SOURCE_TRIM)
            # The XP and coin portal alone cannot identify a new variant's category.
            if name in labels or category in ("ability", "arc", "console"):
                return _guide_target(category, name)
    for prefix, category in (
        ("异象巡礼", "weekly"),
        ("异象追猎", "hunter"),
        ("异象界域", "ability"),
    ):
        if prefix not in text:
            continue
        if prefix == "异象界域":
            if "空幕" in row_title:
                category = "console"
            elif "弧盘" in row_title:
                category = "arc_exp" if "经验" in row_title else "arc"
            elif "硬币" in row_title:
                category = "coins"
            elif "经验" in row_title:
                category = "character_exp"
        return _guide_target(category, text.split(prefix, 1)[1])
    # A nearby 空幕 heading must not override an explicit boss route.
    if "空幕" in row_title and "·" in text:
        return _guide_target("console", text.rsplit("·", 1)[1])
    return None


def _material_target(
    name: str, sources: list[str], row_title: str
) -> tuple[FarmTarget | None, str | None]:
    target = next((route for text in sources if (route := source_target(text, row_title))), None)
    matches = material_sources(name.strip(_SOURCE_TRIM))
    if len(matches) == 1:
        entry = matches[0]
        expected = FarmTarget(category=entry["category"], target_name=entry["name"])
        if target != expected:
            return expected, "副本目录中可核对的唯一掉落来源"
    if target:
        return target, "游戏内材料获取途径"
    if sources and all(_non_stamina_source(source) for source in sources):
        return None, "非体力获取途径"
    return None, None


def weekly_only(read: CultivationRead | None) -> bool:
    return bool(
        read
        and read.state == "configured"
        and read.targets
        and not read.blocked
        and all(target.category == "weekly" for target in read.targets)
    )


async def _capture_console_failure(game: VisualGame) -> str | None:
    capture = getattr(game, "capture_evidence", None)
    if not callable(capture):
        return None
    try:
        shot = await capture("cultivation_console_unreadable", required=True)
    except TypeError:
        try:
            shot = await capture("cultivation_console_unreadable")
        except Exception:
            return None
    except Exception:
        return None
    return shot if isinstance(shot, str) and shot else None


async def read_recommended_console(game: VisualGame) -> dict:
    """Read the first recommended set, independent of its inventory count."""
    await game.guide("cultivation")
    try:
        await game.wait_text("培养所需材料", (0.35, 0.13, 0.61, 0.15))
        console_heading = await game.wait_text("空幕推荐", (0.36, 0.35, 0.28, 0.52))
    except TaskError as exc:
        if exc.status != "waiting_login" and exc.code == "game_page_not_recognized":
            shot = await _capture_console_failure(game)
            if shot:
                exc.details["screenshot"] = shot
        raise
    # This fixed row shifts up when materials are satisfied/collapsed (e.g. y=0.525 vs 0.737).
    # Its first item is the set's cartridge, followed by modules of the same set.
    tap_y = (
        console_heading.y
        if (console_heading is not None and abs(console_heading.y - 0.737) > 0.05)
        else 0.737
    )
    await game.tap(0.735, tap_y)
    try:
        heading = await game.wait_text("获取途径", (0.36, 0.30, 0.28, 0.56), timeout=5)
    except TaskError as exc:
        if exc.code == "game_page_not_recognized" and tap_y != 0.737:
            await game.tap(0.735, 0.737)
            try:
                heading = await game.wait_text("获取途径", (0.36, 0.30, 0.28, 0.56), timeout=6)
            except TaskError as retry_exc:
                if retry_exc.status != "waiting_login" and retry_exc.code == "game_page_not_recognized":
                    shot = await _capture_console_failure(game)
                    if shot:
                        retry_exc.details["screenshot"] = shot
                raise
        else:
            if exc.status != "waiting_login" and exc.code == "game_page_not_recognized":
                shot = await _capture_console_failure(game)
                if shot:
                    exc.details["screenshot"] = shot
            raise
    names: list[str] = []
    sources: list[str] = []
    for _ in range(3):
        hits = await game.texts((0.36, 0.15, 0.28, 0.72), fresh=True)
        # Cross-check set titles when both appear; accept one high-confidence title
        # if a concrete console domain route was also read.
        names = [
            normalized_text(hit.text).strip('「」『』“”"[] ')
            for hit in hits
            if hit.score >= 0.8
            and ((0.22 < hit.y < 0.29 and hit.x > 0.47) or (0.43 < hit.y < 0.48 and hit.x < 0.47))
        ]
        sources = [hit.text for hit in hits if hit.score >= 0.85 and hit.y > heading.y + 0.02]
        routes = [target for text in sources if (target := source_target(text, "空幕推荐"))]
        if names and len(set(names)) == 1 and routes:
            break
        # Tooltip animation/compression can lower a single title's confidence.
        # Re-read without clicking or relaxing the two-title agreement.
        await asyncio.sleep(0.3)
    else:
        shot = await _capture_console_failure(game)
        details: dict = {"observed_names": names, "observed_sources": sources}
        if shot:
            details["screenshot"] = shot
        raise TaskError(
            "cultivation_console_unreadable",
            "未确认培养页推荐空幕及获取途径，停止清体力",
            details=details,
        )
    recommendation = {
        "set_name": names[0],
        "target": routes[0].model_dump(),
        "acquisition_text": sources,
    }
    await game.capture_evidence("cultivation_console")
    await game.press("Escape")
    await game.wait_text("培养所需材料", (0.35, 0.13, 0.61, 0.15))
    return recommendation


def _green_quantity(frame: GameFrame, hit: TextHit) -> bool:
    """A green count is already satisfied, even when OCR drops a leading digit."""
    x, y = hit.x * frame.width, hit.y * frame.height
    dx, dy = hit.width * frame.width / 2, hit.height * frame.height / 2
    label = frame.pixels[round(y - dy) : round(y + dy), round(x - dx) : round(x + dx)]
    if not label.size:
        return False
    # Use signed channels to avoid wrapping near-white pixels. The 1080p samples
    # had at least 17% green ink inside a detected green box, 0% in white ones.
    blue, green, red = label.astype("int16").transpose(2, 0, 1)
    bright_green = (green > 110) & (green > blue + 40) & (green > red + 40)
    return bool(bright_green.mean() >= 0.08)


def _matches_yi(frame: GameFrame) -> bool:
    """The text detector can omit the single glyph 翳. Reuse its party label at card size."""
    import cv2

    path = Path(__file__).resolve().parents[2] / "assets" / "party_name_yi.png"
    template = load_template(path, optional=True)
    if template is None:
        return False
    scale = frame.height / 720  # The 24px party template is 36px tall on the 1080p card.
    template = cv2.resize(template, None, fx=scale, fy=scale)
    slot = frame.pixels[
        round(0.811 * frame.height) : round(0.851 * frame.height),
        round(0.150 * frame.width) : round(0.176 * frame.width),
    ]
    return cv2.minMaxLoc(cv2.matchTemplate(slot, template, cv2.TM_CCOEFF_NORMED))[1] >= 0.90


async def _read_character(game: VisualGame) -> str | None:
    card = await game.texts((0.13, 0.77, 0.18, 0.09))
    anchor = next(
        (hit for hit in card if hit.score >= 0.85 and normalized_text(hit.text) == "培养目标"),
        None,
    )
    if anchor:
        left = anchor.x - anchor.width / 2
        names = {
            normalized_text(hit.text)
            for hit in card
            if hit.score >= 0.85
            and 0.015 < hit.y - anchor.y < 0.055
            and abs(hit.x - hit.width / 2 - left) < 0.02
            and re.fullmatch(r"[\w·「」]{1,16}", normalized_text(hit.text))
        }
        if not names and _matches_yi(await game.frame()):
            return "翳"
    else:
        # Older layouts use a single labelled line in the header.
        header = await game.texts((0.02, 0.12, 0.33, 0.58))
        names = {
            match[1]
            for hit in [*card, *header]
            if hit.score >= 0.85
            and (
                match := re.fullmatch(
                    r"(?:当前角色|培养角色|培养目标):([\w·「」]{1,16})", normalized_text(hit.text)
                )
            )
        }
    return names.pop() if len(names) == 1 else None


async def read_cultivation(game: VisualGame) -> CultivationRead:
    await game.guide("cultivation")
    if await game.find(
        ["未设置培养目标", "尚未设置", "暂无培养计划", "设置培养目标"], contains=True
    ):
        return CultivationRead("empty")
    try:
        await game.wait_text("培养所需材料", (0.35, 0.13, 0.61, 0.15), timeout=8)
    except TaskError as error:
        if error.code != "game_page_not_recognized":
            raise
        raise TaskError(
            "cultivation_unreadable", "无法确认游戏内培养计划状态，已停止清体力"
        ) from error
    result = CultivationRead("configured", character=await _read_character(game))
    seen_materials: set[str] = set()
    known_icons = []
    previous_page = None
    saw_counts = False
    reached_end = False
    for _ in range(12):
        hits = await game.texts((0.36, 0.25, 0.58, 0.38), fresh=True)
        page_frame = await game.frame()
        fractions = [(hit, parse_fraction(hit.text)) for hit in hits]
        fractions = [
            (hit, count)
            for hit, count in fractions
            if count and count[1] > 0 and 0.33 <= hit.y <= 0.62
        ]
        signature = tuple(
            sorted((normalized_text(hit.text), round(hit.y, 1)) for hit in hits if hit.score >= 0.8)
        )
        if signature == previous_page:
            reached_end = True
            break
        previous_page = signature
        saw_counts |= bool(fractions)
        for hit, (owned, needed) in fractions:
            if owned >= needed or _green_quantity(page_frame, hit):
                continue
            icon = page_frame.pixels[
                int((hit.y - 0.069) * page_frame.height) : int((hit.y - 0.029) * page_frame.height),
                int((hit.x - 0.012) * page_frame.width) : int((hit.x + 0.012) * page_frame.width),
            ].copy()
            import cv2

            if any(
                game.vision.match(
                    icon, cv2.resize(known, (icon.shape[1], icon.shape[0])), threshold=0.97
                )["matched"]
                for known in known_icons
            ):
                continue
            titles = [item for item in hits if item.x < 0.65 and abs(item.y - hit.y) < 0.12]
            row_title = " ".join(item.text for item in titles)
            # Quantity is immediately below the material icon on this verified page.
            game.ctx.log(f"读取培养缺口 {owned}/{needed} 的获取途径")
            await game.tap(hit.x, hit.y - 0.05)
            try:
                source_heading = await game.wait_text(
                    "获取途径", (0.36, 0.3, 0.28, 0.55), timeout=10
                )
            except TaskError:
                await game.capture_evidence("cultivation_source_unknown")
                raise
            tooltip = await game.texts((0.36, 0.15, 0.28, 0.72))
            names = [
                item
                for item in tooltip
                if 0.22 <= item.y <= 0.32 and item.x > 0.46 and item.score >= 0.75
            ]
            if not names:
                raise TaskError(
                    "cultivation_material_unreadable", "无法识别培养材料名称，已停止清体力"
                )
            name = names[0].text
            if name not in seen_materials:
                sources = [
                    item.text
                    for item in tooltip
                    if item.y > source_heading.y + 0.02 and item.score >= 0.75
                ]
                target, source_reason = _material_target(name, sources, row_title)
                result.materials.append(
                    {
                        "name": name,
                        "owned": owned,
                        "needed": needed,
                        "source": target.model_dump() if target else None,
                        "acquisition_text": sources,
                        "source_reason": source_reason,
                    }
                )
                if target:
                    if not any(
                        item.category == target.category and item.target_name == target.target_name
                        for item in result.targets
                    ):
                        result.targets.append(target)
                elif source_reason is None:
                    result.blocked.append(name)
                    await game.capture_evidence(f"cultivation_source_{len(result.blocked)}")
                seen_materials.add(name)
            known_icons.append(icon)
            await game.press("Escape")
            await game.wait_text("培养所需材料", (0.35, 0.13, 0.61, 0.15), timeout=10)
        await game.scroll(420, x=0.88, y=0.5)
    if not saw_counts:
        raise TaskError("cultivation_unreadable", "未可靠读取培养材料数量，不能确认计划已经完成")
    if not reached_end:
        raise TaskError("cultivation_scan_incomplete", "培养材料列表未确认读取到底，停止清体力")
    return result
