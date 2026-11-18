"""Browser combat with observed cooldowns, role rotation and bounded recovery signals."""

import asyncio
import re

from cloud_nte.browser import TaskError
from cloud_nte.game.visual import normalized_text


def party_names(hits):
    slots = {}
    for hit in hits:
        name = normalized_text(hit.text)
        # The protagonist uses the player's name, which may contain Latin
        # letters/digits. Keep level labels and preset numbers out of the slots.
        if hit.score < 0.85 or not re.fullmatch(r"[A-Za-z0-9_\-\u4e00-\u9fff·]{1,20}", name):
            continue
        if not re.search(r"[A-Za-z\u4e00-\u9fff]", name) or re.fullmatch(r"lv[·.]?\d+", name, re.I):
            continue
        if name in {"添加角色", "选择角色", "编队", "快捷编队", "已启用"}:
            continue
        slot = next(
            (
                i
                for i, (left, right) in enumerate(
                    ((0.13, 0.30), (0.30, 0.50), (0.50, 0.72), (0.72, 0.92)), 1
                )
                if left < hit.x < right
            ),
            None,
        )
        if slot is not None:
            slots.setdefault(slot, set()).add(name)
    if not slots or any(len(names) != 1 for names in slots.values()):
        raise TaskError("combat_party_unreadable", "无法准确读取当前编队名称，未启动自动排轴")
    if sorted(slots) != list(range(1, len(slots) + 1)):
        raise TaskError("combat_party_unreadable", "编队位置读取不完整，未启动自动排轴")
    return tuple(next(iter(slots[index])) for index in sorted(slots))


async def prepare(game, config, *, force=False):
    if config.mode != "automatic" and not force:
        return
    if getattr(game.ctx, "combat_party", None):
        return
    await game.phone()
    await game.click_text("编队", (0.82, 0.64, 0.11, 0.15))
    await game.wait_text("编队", (0, 0, 0.25, 0.12))
    names = party_names(await game.texts((0.13, 0.55, 0.79, 0.27), fresh=True))
    game.ctx.combat_party = names
    game.ctx.log("自动排轴角色：" + "、".join(f"{i} {name}" for i, name in enumerate(names, 1)))
    await game.capture_evidence("combat_party")
    await game.ensure_map()


async def execute_input(game, decision):
    control = game.browser.input
    if decision.kind == "attack":
        await game.browser.page.mouse.down()
        try:
            await asyncio.sleep(0.06)
        finally:
            await game.browser.page.mouse.up()
        await asyncio.sleep(0.08)
    elif decision.kind == "dodge":
        await control.key_down(decision.key)
        try:
            await control.hold("Shift", 0.08)
        finally:
            await control.key_up(decision.key)
    elif decision.kind in {"switch", "skill"}:
        await control.hold(decision.key, decision.hold_seconds)
    else:
        await asyncio.sleep(0.15)
    game.current = None


async def fight(game, config, *, evidence_prefix, progress_reader=None, advance=True):
    from cloud_nte.game.continuous_combat import fight as run

    return await run(
        game,
        config,
        evidence_prefix=evidence_prefix,
        progress_reader=progress_reader,
        advance=advance,
    )
