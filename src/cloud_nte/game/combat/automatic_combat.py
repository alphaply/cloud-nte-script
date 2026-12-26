"""Browser combat with observed cooldowns, role rotation and bounded recovery signals."""

import asyncio
import re

from cloud_nte.game.combat.basic_attack import basic_attack
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.runtime.browser import TaskError

DODGE_KEYS = """() => {
  window.__nteDodgeKeys?.abort();
  const abort = window.__nteDodgeKeys = new AbortController(), events = [];
  abort.events = events;
  abort.counter = [];
  for (const type of ['keydown','keyup']) window.addEventListener(type, e => {
    if (e.isTrusted && e.code === 'KeyE' && !e.repeat) {
      abort.counter.push({type, code:e.code, at:e.timeStamp});
      if (abort.counter.length > 2) abort.counter.shift();
    }
    if (!e.isTrusted || !['KeyD','ShiftLeft'].includes(e.code)) return;
    events.push({type, code:e.code, at:e.timeStamp, target:e.target?.id || e.target?.tagName,
                 location:e.location, repeat:e.repeat});
    if (events.length > 6) events.shift();
  }, {capture:true, signal:abort.signal});
  window.addEventListener('mousedown', e => {
    if (e.isTrusted && e.button === 0) abort.attack = [{type:'mousedown', code:'left', at:e.timeStamp}];
  }, {capture:true, signal:abort.signal});
}"""


async def dodge_key_receipt(page):
    events = await page.evaluate("() => window.__nteDodgeKeys?.events.splice(0) || []")
    expected = [("keydown", "KeyD"), ("keydown", "ShiftLeft"), ("keyup", "ShiftLeft"),
                ("keyup", "KeyD"), ("keydown", "ShiftLeft"), ("keyup", "ShiftLeft")]
    delivered = [(e["type"], e["code"]) for e in events if not e["repeat"]] == expected
    lead = round(events[1]["at"] - events[0]["at"], 1) if delivered and len(events) == len(expected) else None
    return {"browser_sequence_verified": delivered, "browser_events": events, "direction_to_shift_ms": lead}


async def counter_key_receipt(page, action, earliest_ms):
    key = "counter" if action.kind == "skill" else "attack"
    events = await page.evaluate("key => window.__nteDodgeKeys?.[key]?.splice(0) || []", key)
    expected = ["keydown", "keyup"] if key == "counter" else ["mousedown"]
    delivered = [e["type"] for e in events] == expected and events[0]["at"] >= earliest_ms
    return {"browser_sequence_verified": delivered, "browser_events": events}


PARTY_COLUMNS = ((.13, .30), (.30, .50), (.50, .72), (.72, .92))


def party_name_slots(hits):
    slots = {}
    for hit in hits:
        name = normalized_text(hit.text)
        # The protagonist uses the player's name, which may contain Latin
        # letters/digits. Keep level labels and preset numbers out of the slots.
        if hit.score < 0.85 or not re.fullmatch(r"[A-Za-z0-9_\-\u4e00-\u9fff·]{1,40}", name):
            continue
        if not re.search(r"[A-Za-z\u4e00-\u9fff]", name) or re.fullmatch(r"lv[·.]?\d+", name, re.I):
            continue
        if name in {"添加角色", "选择角色", "编队", "快捷编队", "已启用"}:
            continue
        slot = next(
            (
                i
                for i, (left, right) in enumerate(PARTY_COLUMNS, 1)
                if left < hit.x < right
            ),
            None,
        )
        if slot is not None:
            slots.setdefault(slot, set()).add(name)
    return slots


def party_names(hits, *, strict_party_read=False):
    slots = party_name_slots(hits)
    if strict_party_read:
        if not slots or any(len(group) != 1 for group in slots.values()):
            raise TaskError("combat_party_unreadable", "无法准确读取当前编队名称，未启动自动排轴")
        if sorted(slots) != list(range(1, len(slots) + 1)):
            raise TaskError("combat_party_unreadable", "编队位置读取不完整，未启动自动排轴")
    return tuple(next(iter(slots[i])) if len(slots.get(i, ())) == 1 else f"未知槽位{i}"
                 for i in range(1, max(slots, default=4) + 1))


async def prepare(game, config, *, force=False, team_slot=None, strict_party_read=False):
    from cloud_nte.game.common.party import prepare_combat_party

    if config.mode != "automatic" and not force and team_slot is None:
        return
    cached = getattr(game.ctx, "combat_party", None)
    if (cached and (not strict_party_read or all(n and not n.startswith("未知槽位") for n in cached))
            and (team_slot is None or team_slot == getattr(game.ctx, "combat_party_slot", None))):
        return
    party = await prepare_combat_party(game, team_slot, strict_party_read=strict_party_read)
    names = tuple(party["members"])
    game.ctx.combat_party = names
    game.ctx.combat_party_slot = party["slot"]
    label = f"第 {party['slot']} 队" if party["slot"] is not None else "当前队伍"
    game.ctx.log(f"战斗使用{label}：" + "、".join(names))


async def execute_input(game, decision):
    control = game.browser.input
    interrupt = getattr(game, "audio_interrupt", None)
    if decision.kind in {"attack", "heavy_attack", "jump_attack", "counter"}:
        ignore_interrupt = decision.kind == "counter"
        if decision.kind == "jump_attack":
            if interrupt is not None and interrupt.is_set():
                return False
            await control.hold("Space", .08)
        if await basic_attack(game, decision.hold_seconds, asyncio.sleep, ignore_interrupt=ignore_interrupt) is False:
            return False
        await asyncio.sleep(0.02)
    elif decision.kind == "dodge":
        keyboard = game.browser.page.keyboard
        try:
            # Allow one frame of movement after Chromium accepts the direction key.
            await keyboard.down(decision.key)
            await asyncio.sleep(.020)
            await keyboard.press("ShiftLeft", delay=40)
            await keyboard.up(decision.key)
            await asyncio.sleep(.02)
            await keyboard.press("ShiftLeft", delay=40)
        except BaseException:
            try:
                await keyboard.up("ShiftLeft")
            finally:
                await keyboard.up(decision.key)
            raise
    elif decision.kind in {"switch", "skill"}:
        if decision.cause != "audio_counter" and interrupt is not None and interrupt.is_set():
            return False
        await control.hold(decision.key, decision.hold_seconds)
    else:
        await asyncio.sleep(0.15)
    game.current = None


async def fight(game, config, *, evidence_prefix, progress_reader=None, advance=True, strict_party_read=False):
    from cloud_nte.game.combat.continuous_combat import fight as run

    return await run(
        game,
        config,
        evidence_prefix=evidence_prefix,
        progress_reader=progress_reader,
        advance=advance,
        strict_party_read=strict_party_read,
    )
