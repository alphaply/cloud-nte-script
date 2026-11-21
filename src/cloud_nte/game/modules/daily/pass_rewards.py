"""The free reward track; level and premium-purchase controls are never inputs."""

import re

from cloud_nte.game.common.visual import normalized_text
from cloud_nte.runtime.browser import TaskError


def reward_columns(headers):
    candidates = []
    for hit in headers:
        value = normalized_text(hit.text)
        match = re.fullmatch(r"(?:LEVEL)?(\d{1,2})", value)
        if match and 0.315 < hit.x and hit.x + hit.width / 2 < 0.825:
            x = hit.x + hit.width * 0.32 if value.startswith("LEVEL") else hit.x
            candidates.append((int(match[1]), x, hit.score))
    strong = {level: x for level, x, score in candidates if score >= 0.85}
    columns = []
    for level, x, score in candidates:
        # The narrow '1' glyph has low OCR confidence even in a sharp frame.
        # Accept it only alongside independently recognized 2 and 3 columns
        # with the measured equal spacing; clipped 11/21/31 cannot pass this.
        first_in_sequence = (
            level == 1
            and score >= 0.55
            and 2 in strong
            and 3 in strong
            and 0.095 < strong[2] - x < 0.115
            and abs((strong[3] - strong[2]) - (strong[2] - x)) < 0.008
        )
        if score >= 0.85 or first_in_sequence:
            columns.append((level, x))
    return columns


async def free_track(game):
    await game.tap(0.055, 0.23)
    await game.wait_text("历练奖赏", (0, 0, 0.25, 0.12))
    await game.wait_text("常规猎人补给", (0.17, 0.39, 0.13, 0.1))
    levels = [
        int(hit.text)
        for hit in await game.texts((0.18, 0.135, 0.06, 0.08))
        if hit.text.isdecimal() and hit.score >= 0.85 and 0 <= int(hit.text) <= 100
    ]
    if len(levels) != 1:
        raise TaskError("pass_level_unreadable", "未可靠读取环期等级，未操作奖励栏")
    current = levels[0]
    seen, collected, previous = set(), [], None
    for _ in range(25):
        headers = await game.texts((0.28, 0.235, 0.56, 0.07), fresh=True)
        columns = reward_columns(headers)
        positions = dict(columns)
        if 1 not in positions and 2 in positions and 3 in positions:
            spacing = positions[3] - positions[2]
            x = positions[2] - spacing
            if 0.34 < x < 0.375 and 0.095 < spacing < 0.115:
                # OCR sometimes omits the thin glyph completely. Require an
                # independently captured '1' template at the sequence's start.
                if await game.markers("bp_level_one", (x - 0.025, 0.245, 0.05, 0.06)):
                    columns.insert(0, (1, x))
        if not columns:
            raise TaskError("pass_track_unreadable", "未识别免费奖励栏等级")
        for level, x in columns:
            if not 1 <= level <= current or level in seen:
                continue
            region = (x - 0.045, 0.31, 0.085, 0.06)
            if not await game.markers("bp_free_claimed", region):
                await game.tap(x - 0.025, 0.38)
                await game.wait_text(
                    ["获得物品", "获得道具", "获得奖励"], (0.2, 0.1, 0.6, 0.4), timeout=8
                )
                await game.dismiss_reward()
                if not await game.markers("bp_free_claimed", region, fresh=True):
                    raise TaskError("pass_track_claim_unconfirmed", "免费环期奖励的领取标记未更新")
                collected.append(level)
            seen.add(level)
        if all(level in seen for level in range(1, current + 1)):
            break
        signature = tuple(level for level, _ in columns)
        if signature == previous:
            missing = sorted(set(range(1, current + 1)) - seen)
            raise TaskError(
                "pass_track_scan_incomplete",
                f"免费奖励栏未覆盖等级 {missing}，停止重复点击",
                details={"checked_levels": sorted(seen), "missing_levels": missing},
            )
        previous = signature
        # Keep adjacent views overlapping so clipped edge columns are read on
        # the next page instead of being skipped by a full-width swipe.
        await game.drag((0.4, 0.74), (0.65, 0.74), settle=2)
    if any(level not in seen for level in range(1, current + 1)):
        raise TaskError("pass_track_scan_incomplete", "免费奖励栏扫描未完成")
    await game.capture_evidence("battle_pass_free")
    return {"level": current, "checked_levels": sorted(seen), "claimed_levels": collected}
