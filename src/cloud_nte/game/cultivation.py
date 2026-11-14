"""Read configured game cultivation deficits and their visible acquisition routes."""

import re
from dataclasses import dataclass, field

from cloud_nte.browser import TaskError
from cloud_nte.game.visual import VisualGame, normalized_text
from cloud_nte.routine import FarmTarget


@dataclass
class CultivationRead:
    state: str
    targets: list[FarmTarget] = field(default_factory=list)
    materials: list[dict] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)


def parse_fraction(text: str) -> tuple[int, int] | None:
    match = re.fullmatch(r"(\d{1,6})[/／](\d{1,6})", normalized_text(text))
    return (int(match[1]), int(match[2])) if match else None


def source_target(source: str, row_title: str) -> FarmTarget | None:
    text = normalized_text(source)
    if "自选" in text or "商店" in text or "合成" in text:
        return None
    # This material tooltip names the arena, while the guide lists its variant.
    # Both the source and “小心鸽子” guide row were verified in browser frames.
    if text.startswith("胡迪尼的诡计舞台·") and "异能" in row_title:
        return FarmTarget(category="ability", target_name=text.split("·", 1)[1], runs=1)
    for prefix, category in (
        ("异象巡礼", "weekly"),
        ("异象追猎", "hunter"),
        ("异象界域", "ability"),
    ):
        if prefix not in text:
            continue
        name = text.split(prefix, 1)[1].strip('·:：-「」『』“”"()（） ')
        if not name:
            return None
        if prefix == "异象界域":
            if "弧盘" in row_title:
                category = "arc"
            elif "经验" in row_title:
                category = "character_exp"
        return FarmTarget(category=category, target_name=name, runs=1)
    return None


async def read_cultivation(game: VisualGame) -> CultivationRead:
    await game.guide("cultivation")
    if await game.find(
        ["未设置培养目标", "尚未设置", "暂无培养计划", "设置培养目标"], contains=True
    ):
        return CultivationRead("empty")
    if not await game.find("培养所需材料", (0.35, 0.13, 0.61, 0.15)):
        raise TaskError("cultivation_unreadable", "无法确认游戏内培养计划状态，已停止清体力")
    result = CultivationRead("configured")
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
            if owned >= needed:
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
                target = next(
                    (target for text in sources if (target := source_target(text, row_title))), None
                )
                result.materials.append(
                    {
                        "name": name,
                        "owned": owned,
                        "needed": needed,
                        "source": target.model_dump() if target else None,
                        "acquisition_text": sources,
                    }
                )
                if target:
                    if not any(
                        item.category == target.category and item.target_name == target.target_name
                        for item in result.targets
                    ):
                        result.targets.append(target)
                else:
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
    if result.blocked and not result.targets:
        raise TaskError(
            "cultivation_source_unsupported", "当前培养缺口的获取途径尚未适配，已保留培养优先策略"
        )
    return result
