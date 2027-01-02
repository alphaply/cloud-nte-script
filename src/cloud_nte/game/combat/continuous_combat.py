"""Preemptible short inputs consume the newest CV state while OCR runs separately."""

import asyncio
import os
import time
from asyncio import Lock
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict, dataclass, field

import numpy as np
import psutil

from cloud_nte.game.combat.audio_dodge import CUE_TTL, AudioDodge, close_reader
from cloud_nte.game.combat.combat_observer import CombatObserver
from cloud_nte.game.combat.combat_resume import CombatResume
from cloud_nte.game.combat.combat_trace import CombatTrace
from cloud_nte.game.combat.mechanic_adapters import create_adapter
from cloud_nte.game.combat.rotation import Decision, RotationPlanner, reaction_neighbors
from cloud_nte.game.combat.skill_mechanics import SkillTakeover
from cloud_nte.game.common.latency import StageLatencyTracker
from cloud_nte.runtime.browser import TaskError


def process_usage():
    cpu, rss = 0.0, 0
    for process in [psutil.Process(), *psutil.Process().children(recursive=True)]:
        try:
            times = process.cpu_times()
            cpu += times.user + times.system
            rss += process.memory_info().rss
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return cpu, rss


def percentiles(values):
    return (
        {
            "p50": round(float(np.percentile(values, 50)), 2),
            "p95": round(float(np.percentile(values, 95)), 2),
        }
        if values
        else None
    )


@asynccontextmanager
async def cue_lock(lock, detected_at):
    """Expire while waiting, never time out halfway through a held key."""
    remaining = detected_at + CUE_TTL - time.monotonic()
    if remaining <= 0:
        yield False
        return
    try:
        async with asyncio.timeout(remaining):
            await lock.acquire()
    except TimeoutError:
        yield False
        return
    try:
        yield True
    finally:
        lock.release()


@dataclass
class DepletionWatch:
    """Require repeated evidence for the same teammate, not alternating dim icons."""

    observations: dict[int, tuple[float, int]] = field(default_factory=dict)
    last_frame: float | None = None
    zero_since: tuple[int, float, float] | None = None

    def rechecking_zero(self, tiles, hud):
        # A fading HUD can show zero fill, no digits and four missing arcs.
        # Yield to the result observer while waiting for a new same-slot frame.
        if not hud or hud.health_ratio != 0:
            self.zero_since = None
            return False
        if not tiles or not hud.active_slot:
            self.zero_since = None
            return True
        if self.zero_since is None or self.zero_since[0] != hud.active_slot:
            self.zero_since = (hud.active_slot, tiles.frame_id, tiles.captured_at)
        _, first, since = self.zero_since
        reserve = any(ok is True and i != hud.active_slot for i, ok in enumerate(hud.party_usable, 1))
        return tiles.frame_id == first or tiles.captured_at - since < (0.2 if reserve else 1.0)

    def update(self, frame_id, hud, slots, now):
        if frame_id != self.last_frame:
            self.last_frame = frame_id
            for slot in slots:
                if hud.party_usable[slot - 1] is False:
                    since, count = self.observations.get(slot, (now, 0))
                    self.observations[slot] = (since, count + 1)
                else:
                    self.observations.pop(slot, None)
        return [
            slot
            for slot, (since, count) in self.observations.items()
            if count >= 3 and now - since >= 1
        ]


async def fight(
    game, config, *, evidence_prefix, progress_reader=None, advance=True, observer=None, planner=None,
    strict_party_read=False,
):
    from cloud_nte.core.remote_catalog import load_cached_catalog
    from cloud_nte.game.combat.automatic_combat import (
        DODGE_KEYS,
        counter_key_receipt,
        dodge_key_receipt,
        execute_input,
    )
    from cloud_nte.game.combat.combat import battle_active, encounter_progress
    from cloud_nte.game.common.targets import engage_visible_enemy

    names = getattr(game.ctx, "combat_party", None)
    if strict_party_read and (not names or any(not n or n.startswith("未知槽位") for n in names)):
        raise TaskError("combat_party_unreadable", "进入挑战前尚未读清编队，未启动自动排轴")
    names = tuple(name or f"未知槽位{i}" for i, name in enumerate(names or [None] * 4, 1))
    read = progress_reader or encounter_progress
    observer = observer or CombatObserver(game)
    catalog = getattr(game.ctx, "remote_catalog", None)
    pack, rules = load_cached_catalog(catalog.parent if catalog else None)
    nickname = getattr(game.ctx, "protagonist_name", None)
    if planner is None:
        planner = RotationPlanner(names, config, v2_profiles=pack, synergies=rules, protagonist_name=nickname)
    elif pack and isinstance(planner, RotationPlanner) and not planner.v2_profiles:
        planner.apply_catalog(pack, rules, nickname)
    if isinstance(planner, RotationPlanner):
        names = planner.names
    for slot, source in planner.profile_metadata["sources"].items():
        if source == "generic":
            game.ctx.log(f"{names[slot - 1]} 暂未匹配档案，继续使用通用策略，按血量、技能和环合换人")
    start = time.monotonic()
    last_progress = None
    next_search = start + 20
    cpu_start, rss_peak = process_usage()
    stats = {
        "mode": "automatic",
        "target_searches": 0,
        "skill_inputs": 0,
        "cooldown_transitions": 0,
        "unconfirmed_skill_inputs": 0,
        "switches_confirmed": 0,
        "dodges": 0,
        "expired_audio_cues": 0,
        "audio_counters": 0,
        "attack_clicks": 0,
        "attack_clicks_by_slot": {slot: 0 for slot in planner.slots},
        "reaction_switches": 0,
        "reactions_confirmed": 0,
        "special_entries": 0,
        "special_exits": 0,
    }
    input_ages, attack_intervals, switch_skill_delays = [], [], []
    latency = StageLatencyTracker()
    last_attack = last_slot = None
    pending_skill = None
    switch_confirmed_at = None
    missing_since = None
    depletion = DepletionWatch()
    next_usage = 0
    usage_task = None
    seen_elements = ()
    pending_reaction = None
    degraded_slots = set()
    takeover = None
    resume = CombatResume(continue_combat=True)

    def event(kind, message, **details):
        game.ctx.emit(
            {"type": "combat_event", "message": message, "details": {"kind": kind, **details}}
        )

    def report():
        elapsed = time.monotonic() - start
        cpu, _ = process_usage()
        observed = (observer.last_at - observer.first_at) if observer.frames > 1 else 0
        return {
            **stats,
            "expired_audio_cues": stats["expired_audio_cues"] + getattr(getattr(sound, "executor", None), "expired", 0),
            "profiles": planner.profile_metadata,
            **({"protagonist_suggestion": planner.protagonist_suggestion}
               if getattr(planner, "protagonist_suggestion", None) else {}),
            "unconfirmed_skill_inputs": stats["unconfirmed_skill_inputs"]
            + int(pending_skill is not None),
            "elapsed_seconds": round(elapsed, 1),
            "progress": observer.progress,
            **({"party_rounds": planner.rounds} if hasattr(planner, "rounds") else {}),
            "page_resume_attempts": resume.attempts,
            "pages_resumed": resume.confirmed,
            **(
                {
                    "encounter": observer.encounter.report(),
                    "transition_artifacts": observer.transition_artifacts,
                }
                if hasattr(observer, "encounter")
                else {}
            ),
            "performance": {
                "hud_frames": observer.frames,
                "hud_hz": round((observer.frames - 1) / observed, 2) if observed else 0,
                "capture_ms": percentiles(observer.latencies),
                "recognition_ms": percentiles(observer.recognition_ms),
                "ocr_calls": observer.ocr_calls,
                **(
                    {
                        "end_image_checks": observer.end_image_checks,
                        "end_ocr_skipped": observer.end_ocr_skipped,
                        "end_image_ms": percentiles(observer.end_image_ms),
                    }
                    if hasattr(observer, "end_image_checks")
                    else {}
                ),
                "hud_to_input_ms": percentiles(input_ages),
                "attack_interval_ms": percentiles(attack_intervals),
                "switch_confirmed_to_skill_ms": percentiles(switch_skill_delays),
                "stage_latency_ms": latency.summary(),
                "process_tree_cpu_percent": round((cpu - cpu_start) / max(0.01, elapsed) * 100, 1),
                "process_tree_rss_peak_mb": round(rss_peak / 1024**2, 1),
                "audio": {"windows": sound.windows, "non_silent": sound.non_silent, "hits": sound.hits, "cue_hits": dict(sound.cue_hits),
                          "source": sound.audio_path, "status": sound.status},
                "capture_source": observer.latest.source if observer.latest else None,
                **({"diagnostics": {**trace.summary(),
                                    "critical_reads": getattr(observer, "critical_reads", 0),
                                    "critical_confirmed": getattr(observer, "critical_confirmed", 0),
                                    "duplicate_windows": getattr(sound, "duplicates", 0)}} if trace else {}),
            },
        }

    sound = AudioDodge()
    audio_enabled = config.auto_dodge
    listener = None
    key_observer = None
    dodging = False
    audio_priority = False
    last_dodge_sent = -10.0
    input_lock = getattr(observer, "input_lock", None) or Lock()
    want_receipt = (getattr(game.ctx, "diagnostics", None) or {}).get("dodge_receipt") is True
    trace = CombatTrace(start) if want_receipt else None
    if trace:
        sound.trace = trace

    cancelled = getattr(game.ctx, "cancel_requested", None)

    def audio_blocked():
        tiles, hud = observer.latest, observer.hud
        if cancelled and cancelled():
            return "已请求停止"
        if getattr(observer, "error", None) or observer.outcome:
            return "战斗已结束或观察异常"
        if takeover is not None:
            return "特殊技能接管中"
        if resume.pending_at is not None or resume.dialog_seen:
            return "战斗画面恢复中"
        if hud is not None and hud.health_ratio == 0:
            return "当前角色已倒下"
        if tiles is None or time.monotonic() - tiles.captured_at > 2.5:
            return "战斗帧已过期"
        if not observer.gate:
            return "非战斗有效画面"
        return None

    async def on_audio_cue(kind, detected_at, cue_score, _all_scores):
        nonlocal dodging, audio_priority, last_dodge_sent, pending_skill

        def suppressed(reason):
            if trace:
                trace.update(detected_at, "suppressed", reason=reason)
            game.ctx.log(
                f"声音{'闪避' if kind == 'dodge' else '反击'}已抑制：{reason}（匹配度 {cue_score:.3f}）"
            )
            event(
                "audio_dodge_suppressed",
                f"声音{'闪避' if kind == 'dodge' else '反击'}已抑制：{reason}",
                cue=kind,
                reason=reason,
                score=round(cue_score, 4),
            )

        def expired():
            stats["expired_audio_cues"] += 1
            if trace:
                trace.update(detected_at, "expired")
            event("audio_cue_expired", "提示音匹配距今超过 250 毫秒，已跳过过期闪避或反击",
                  cue=kind, age_ms=round((time.monotonic() - detected_at) * 1000))

        if reason := audio_blocked():
            return suppressed(reason)
        audio_priority = True
        if trace:
            requested_at = time.monotonic()
        try:
            async with cue_lock(input_lock, detected_at) as acquired:
                if not acquired:
                    return expired()
                dodging = True
                if trace:
                    locked_at = time.monotonic()
                try:
                    if reason := audio_blocked():
                        return suppressed(reason)
                    hud = observer.hud
                    now = time.monotonic()
                    active_slot = (
                        hud.active_slot
                        if hud and hud.active_slot in planner.slots
                        else last_slot or next(iter(planner.slots))
                    )
                    slot_state = planner.slots.get(active_slot)
                    if kind == "dodge":
                        action = Decision("dodge", "d", "声音闪避", active_slot, cause="audio_dodge")
                    else:
                        # Counter priority: E skill > dodge > basic attack.
                        has_e_mechanic = bool(slot_state and slot_state.profile.mechanics.get("e"))
                        e_ready = bool(
                            hud
                            and hud.active_slot == active_slot
                            and hud.health_ratio
                            and planner.pending_switch is None
                            and now - observer.latest.captured_at <= .35
                            and hud.skill.ready
                            and slot_state
                            and not has_e_mechanic
                            and now - slot_state.last_e >= 0.95
                        )
                        if e_ready:
                            action = Decision(
                                "skill",
                                "e",
                                "声音反击(E技能)",
                                active_slot,
                                hold_seconds=slot_state.profile.e_hold_seconds,
                                cause="audio_counter",
                            )
                        elif now - last_dodge_sent >= 0.30:
                            action = Decision(
                                "dodge",
                                "d",
                                "声音反击(闪避)",
                                active_slot,
                                cause="audio_counter_dodge",
                            )
                        else:
                            action = Decision(
                                "counter",
                                "attack",
                                "声音反击(普攻)",
                                active_slot,
                                cause="audio_counter_attack",
                            )
                    dispatch_at = time.monotonic()
                    if dispatch_at - detected_at > CUE_TTL:
                        return expired()
                    if await execute_input(game, action) is False:
                        if trace:
                            trace.update(detected_at, "cancelled")
                        return
                    sent = time.monotonic()
                    if kind == "counter":
                        stats["audio_counters"] += 1
                    if action.kind == "dodge":
                        last_dodge_sent = sent
                        prev_settle = planner.settle_until
                        planner.sent(action, sent)
                        planner.settle_until = max(prev_settle, sent + 0.18)
                        stats["dodges"] += 1
                    elif action.kind == "skill":
                        if pending_skill:
                            stats["unconfirmed_skill_inputs"] += 1
                        pending_skill = (active_slot, action.key, dispatch_at)
                        if trace:
                            trace.skill(active_slot, action.key, dispatch_at)
                        planner.sent(action, sent)
                        stats["skill_inputs"] += 1
                    receipt = {}
                    if trace and key_observer:
                        if action.kind == "dodge":
                            receipt = await dodge_key_receipt(key_observer)
                        else:
                            earliest = dispatch_at * 1000 - trace.offset_ms - trace.uncertainty_ms
                            receipt = await counter_key_receipt(key_observer, action, earliest)
                        receipt.update(trace.sent(
                            detected_at, requested_at, locked_at, dispatch_at, sent, action, receipt,
                        ))
                    hit_ms = round(1000 * (dispatch_at - detected_at), 1)
                    game.ctx.log(
                        f"排轴输入：{action.reason}（匹配度 {cue_score:.3f}，响应 {hit_ms:.0f}ms）"
                    )
                    event(
                        "audio_dodge_sent" if action.kind == "dodge" else "audio_counter_sent",
                        f"{action.reason}已发键，游戏判定待核对",
                        cue=kind,
                        action=action.kind,
                        key=action.key,
                        score=round(cue_score, 4),
                        hit_to_dispatch_ms=receipt.pop("hit_to_dispatch_ms", hit_ms),
                        dispatch_monotonic=dispatch_at,
                        dispatch_to_return_ms=round(1000 * (sent - dispatch_at), 1),
                        boss_gate=observer.gate,
                        game_feedback_confirmed=False,
                        **receipt,
                    )
                finally:
                    dodging = False
        finally:
            audio_priority = False

    try:
        progress = await read(game)
        for _ in range(6):
            if progress is not None or battle_active(game, progress, progress_reader):
                break
            await asyncio.sleep(0.5)
            progress = await read(game)
        if progress is None and not battle_active(game, progress, progress_reader):
            raise TaskError("combat_not_confirmed", "未确认目标战斗状态，未发送战斗输入")
        if advance and (progress is None or progress[0] == 0):
            await engage_visible_enemy(game, initial=True)
        if audio_enabled or os.getenv("CLOUD_NTE_AUDIO_OBSERVE") == "1":
            if audio_enabled and want_receipt and getattr(game.browser, "page", None) is not None:
                key_observer = game.browser.page
                await key_observer.evaluate(DODGE_KEYS)
                await trace.calibrate(key_observer)
            game.audio_interrupt = sound.interrupt if audio_enabled else None
            sound.blocked = audio_blocked
            listener = asyncio.create_task(
                sound.listen(game, on_cue=on_audio_cue if audio_enabled else None)
            )
        await observer.start()
        if listener:
            # Start sampling before the first rotation action, even with a pre-warmed HUD.
            await asyncio.sleep(0)
        while time.monotonic() - start < config.timeout_seconds:
            if cancelled and cancelled():
                raise asyncio.CancelledError
            observer.check()
            if listener and listener.done():
                listener.result()
            if dodging or audio_priority or sound.interrupt.is_set():
                if trace:
                    trace.mark("audio")
                await asyncio.sleep(.01)
                continue
            now = time.monotonic()
            if usage_task is not None and usage_task.done():
                _, rss = usage_task.result()
                rss_peak = max(rss_peak, rss)
                usage_task = None
            if now >= next_usage and usage_task is None and hasattr(asyncio, "to_thread"):
                usage_task = asyncio.create_task(asyncio.to_thread(process_usage))
                next_usage = now + 1
            if observer.outcome == "cleared":
                result = {**report(), "cleared": True}
                game.ctx.emit({"type": "combat_summary", "details": result})
                await game.capture_evidence(evidence_prefix + "_cleared")
                return result
            tiles, hud = observer.latest, observer.hud
            if takeover is not None:
                if trace:
                    trace.mark("special")
                reading = observer.mechanic_reading
                if depletion.rechecking_zero(tiles, hud):
                    await asyncio.sleep(0.02)
                    continue
                if hud and hud.health_ratio == 0:
                    raise TaskError("combat_party_down", "特殊技能期间已确认倒下，停止输入后恢复")
                action = takeover.decide(reading, now, hud.party_usable if hud else ())
                if (
                    action.kind != "fail"
                    and hud
                    and hud.health_ratio is not None
                    and 0 < hud.health_ratio <= config.switch_health_ratio
                ):
                    action = takeover.emergency(reading, now) or action
                if action.kind == "release":
                    await game.browser.input.release()
                elif action.kind == "key":
                    await game.browser.input.hold(action.key, 0.08)
                elif action.kind == "click":
                    await game.tap(*action.point, settle=0)
                elif action.kind == "fail":
                    await game.browser.input.release()
                    await game.capture_evidence(evidence_prefix + "_special_failed")
                    event(
                        "special_failed",
                        action.reason,
                        interface=takeover.spec.interface,
                        phase=takeover.phase,
                    )
                    raise TaskError(
                        "combat_special_unconfirmed",
                        action.reason,
                        details={"interface": takeover.spec.interface, "phase": takeover.phase},
                    )
                elif action.kind == "finish":
                    stats["special_exits"] += 1
                    event(
                        "special_exited",
                        action.reason,
                        interface=takeover.spec.interface,
                        confirmed_stages=takeover.stages,
                        followup_inputs=takeover.stage_inputs,
                    )
                    observer.set_mechanic()
                    takeover = None
                    # Re-enter only on the next fresh normal HUD. Field time is not reset.
                    planner.settle_until = now + 0.15
                if action.kind in {"key", "click"}:
                    event("special_input", action.reason, interface=takeover.spec.interface)
                await asyncio.sleep(0.02)
                continue
            # The arena timer and old portrait can remain visible behind a revive dialog.
            resume.stalled_switch = (
                planner.pending_switch is not None
                and (not hud or hud.active_slot != planner.pending_switch)
                and now - planner.switch_sent_at >= 0.95
            )
            resumed = await resume.update(game, tiles, hud, observer.gate, now)
            if resumed == "revive_declined":
                planner.decline_revive()
                resume.pending_at = time.monotonic()
            # Recovery OCR may have taken hundreds of milliseconds. Reacquire
            # both the gate and HUD rather than deciding from the pre-await frame.
            observer.check()
            now = time.monotonic()
            tiles, hud = observer.latest, observer.hud
            if observer.outcome == "cleared":
                continue
            # A recovery click must be followed by two fresh, normal frames.
            if resume.pending_at is not None or resume.dialog_seen:
                depletion.zero_since = None
                if trace:
                    trace.mark("recovery")
                await asyncio.sleep(0.02)
                continue
            if dodging or audio_priority or sound.interrupt.is_set():
                if trace:
                    trace.mark("audio")
                await asyncio.sleep(0.01)
                continue
            # Unknown combat state or old frames suspend input immediately.
            max_age = 0.35 if tiles and tiles.source == "video_tiles" else 0.9
            if (
                tiles is None
                or hud is None
                or not observer.gate
                or now - tiles.captured_at > max_age
            ):
                depletion.zero_since = None
                if trace:
                    trace.mark("stale_frame" if tiles is None or now - tiles.captured_at > max_age
                               else "gate" if not observer.gate else "missing_hud")
                await asyncio.sleep(0.02)
                continue
            if (not strict_party_read and len(names) < 4 and hud.active_slot is not None
                    and hud.health_ratio is not None and isinstance(planner, RotationPlanner)):
                for slot, name in planner.include_visible_slots(hud):
                    stats["attack_clicks_by_slot"][slot] = 0
                    game.ctx.log(f"战斗画面已确认 {slot} 号位，{name} 使用通用策略继续战斗")
                names = planner.names
            missing_slot = hud.active_slot not in planner.slots
            missing_health = hud.health_ratio is None
            if missing_slot or missing_health:
                depletion.zero_since = None
                if missing_slot and missing_health:
                    phase, reason = "missing_slot_and_health", "当前槽位和血条均不明"
                elif missing_slot:
                    phase, reason = "missing_slot", "当前槽位不明"
                else:
                    phase, reason = "missing_health", "血条不明"
                if trace:
                    if trace.phase != phase:
                        game.ctx.log(f"{reason}，暂停排轴")
                    trace.mark(phase)
                if missing_since is None:
                    missing_since = now
                if now - missing_since > 12:
                    raise TaskError("combat_hud_unreadable", f"战斗画面持续不明，停止排轴（{reason}）")
                await asyncio.sleep(0.02)
                continue
            missing_since = None
            depleted = depletion.update(tiles.frame_id, hud, planner.slots, now)
            if depletion.rechecking_zero(tiles, hud):
                await asyncio.sleep(0.02)
                continue
            if depleted and set(depleted) != degraded_slots:
                degraded_slots = set(depleted)
                event(
                    "party_degraded",
                    "部分队友血量弧未显示，继续使用当前可用角色",
                    unavailable_slots=depleted,
                )
            if hud.health_ratio and advance and progress_reader is None and observer.progress is not None:
                count = observer.progress
                if count != last_progress:
                    last_progress, next_search = count, now + 20
                elif count[0] < count[1] and now >= next_search and not input_lock.locked():
                    def still_active():
                        observer.check()
                        return (observer.gate and not observer.outcome and observer.progress == count
                                and observer.latest and time.monotonic() - observer.latest.captured_at <= max_age
                                and observer.hud and observer.hud.health_ratio
                                and not audio_priority and not sound.interrupt.is_set())

                    async with input_lock:
                        if trace:
                            trace.mark("search")
                        found = await engage_visible_enemy(game, still_active=still_active)
                    stats["target_searches"] += 1
                    event("target_search", f"击败计数停在 {count[0]}/{count[1]}，重新搜索敌人",
                          progress=count, approached=found)
                    next_search = time.monotonic() + (5 if found else 10)
                    continue
            if last_slot != hud.active_slot:
                if planner.pending_switch == hud.active_slot:
                    stats["switches_confirmed"] += 1
                    switch_confirmed_at = now
                    if trace:
                        trace.confirm_switch(hud.active_slot, now)
                    latency.confirm_effect(tiles.captured_at)
                    event(
                        "switch_confirmed",
                        f"已确认切换至 {names[hud.active_slot - 1]}",
                        slot=hud.active_slot,
                        cause=planner.pending_switch_cause,
                    )
                    if planner.pending_switch_cause == "reaction":
                        stats["reaction_switches"] += 1
                        pending_reaction = (hud.active_slot, now)
                last_slot = hud.active_slot
            if pending_reaction:
                slot, at = pending_reaction
                if hud.reaction_feedback and tiles.captured_at > at:
                    stats["reactions_confirmed"] += 1
                    event(
                        "reaction_confirmed",
                        "已观察到独立的环合反应反馈",
                        slot=slot,
                        feedback=hud.reaction_feedback,
                    )
                    pending_reaction = None
                elif now - at > 3:
                    event("reaction_unconfirmed", "换人已确认，未观察到独立反应反馈", slot=slot)
                    pending_reaction = None
            if pending_skill:
                slot, key, sent_at = pending_skill
                reading = hud.skill if key == "e" else hud.ultimate
                if (
                    hud.active_slot == slot
                    and tiles.captured_at > sent_at + 0.1
                    and not reading.ready
                ):
                    stats["cooldown_transitions"] += 1
                    if trace:
                        trace.cooldown(tiles.captured_at)
                    latency.confirm_effect(tiles.captured_at)
                    pending_skill = None
                elif now - sent_at > 2 or hud.active_slot != slot:
                    stats["unconfirmed_skill_inputs"] += 1
                    latency.clear_pending()
                    pending_skill = None
            t_frame = float(getattr(tiles, "captured_at", now))
            t_detect = float(getattr(observer, "last_detected_at", None) or time.monotonic())
            if t_detect < t_frame:
                t_detect = time.monotonic()
            if isinstance(planner, RotationPlanner):
                planner.observe_elements(hud.elements)
            elements = getattr(planner, "elements", hud.elements)
            if elements != seen_elements and any(elements):
                seen_elements = elements
                roster = "，".join(f"{i}号{name}（{element or '待识别'}）"
                                  for i, (name, element) in enumerate(zip(names, elements), 1))
                partners = {i: reaction_neighbors(elements, i) for i in planner.slots}
                pairs = "、".join(f"{i}↔{j}" for i, targets in partners.items() for j in targets if i < j)
                event("reaction_roster", f"环合队伍　{roster}；预计可配对　{pairs or '暂未识别'}",
                      elements=list(elements), partners=partners)
            decision = planner.decide(hud, now)
            t_decide = time.monotonic()
            if decision.kind == "party_down":
                if any(s not in depleted and planner.switch_blocked_until.get(s) != float("inf")
                       for s in planner.slots):
                    await asyncio.sleep(0.02)
                    continue
                raise TaskError(
                    "combat_party_down", decision.reason, details={"depleted_slots": list(planner.slots)}
                )
            if decision.kind == "switch_failed":
                raise TaskError(
                    "combat_switch_unconfirmed",
                    decision.reason,
                    details={"requested_slot": decision.slot, "observed_slot": hud.active_slot},
                )
            if decision.kind == "wait":
                if trace:
                    trace.mark("switch_wait" if planner.pending_switch else
                               "settle" if now < planner.settle_until else "cadence")
                await asyncio.sleep(0.02)
                continue
            if input_lock.locked():
                if trace:
                    trace.mark("input_lock")
                # A field camera sweep or audio action owns the input. Replan
                # on the next observation instead of queueing a stale attack.
                await asyncio.sleep(.02)
                continue
            async with input_lock:
                if dodging or audio_priority or sound.interrupt.is_set():
                    await asyncio.sleep(0.01)
                    continue
                if decision.kind not in {"attack", "switch"}:
                    game.ctx.log("排轴输入：" + decision.reason)
                if decision.kind == "switch":
                    event("switch_requested", decision.reason, slot=decision.slot, cause=decision.cause)
                elif decision.cause == "switch_deferred":
                    event("switch_deferred", decision.reason, active_slot=decision.slot)
                input_at = time.monotonic()
                if trace:
                    trace.mark("input_" + decision.kind)
                input_ages.append((input_at - tiles.captured_at) * 1000)
                if decision.kind in {"attack", "jump_attack", "heavy_attack"}:
                    if last_attack is not None:
                        attack_intervals.append((input_at - last_attack) * 1000)
                    last_attack = input_at
                if decision.kind == "skill":
                    spec = planner.slots[decision.slot].profile.mechanics.get(decision.key)
                    if spec is not None:
                        adapter = create_adapter(spec, names)
                        takeover = SkillTakeover(spec, decision.slot, input_at)
                        observer.set_mechanic(adapter, takeover.deadline)
                        stats["special_entries"] += 1
                        event(
                            "special_entered",
                            "特殊技能接管普通排轴",
                            slot=decision.slot,
                            interface=spec.interface,
                            trigger=decision.key,
                        )
                    if pending_skill:
                        stats["unconfirmed_skill_inputs"] += 1
                    pending_skill = (hud.active_slot, decision.key, input_at)
                    if switch_confirmed_at is not None:
                        switch_skill_delays.append((input_at - switch_confirmed_at) * 1000)
                        switch_confirmed_at = None
                if decision.kind == "skill" and decision.key == "q":
                    observer.ultimate_sent_at = time.monotonic()
                if await execute_input(game, decision) is False:
                    continue
                t_input_sent = time.monotonic()
                if trace:
                    if decision.kind == "switch":
                        trace.switch(decision.slot, input_at, decision.cause)
                    elif decision.kind == "skill":
                        trace.skill(decision.slot, decision.key, input_at)
                latency.record_cycle(
                    t_frame=t_frame,
                    t_detect=t_detect,
                    t_decide=t_decide,
                    t_input_sent=t_input_sent,
                    frame_ms=getattr(tiles, "latency_ms", None),
                    expect_effect=decision.kind in {"skill", "switch"},
                )
                planner.sent(decision, t_input_sent)
                counter = {
                    "skill": "skill_inputs",
                    "dodge": "dodges",
                    "attack": "attack_clicks",
                    "counter": "audio_counters",
                    "jump_attack": "attack_clicks",
                    "heavy_attack": "attack_clicks",
                }.get(decision.kind)
                if counter:
                    stats[counter] += 1
                    if counter == "attack_clicks":
                        stats["attack_clicks_by_slot"][hud.active_slot] += 1
        details = {}
        with suppress(Exception):
            shot = await game.capture_evidence(evidence_prefix + "_timeout", required=True)
            if shot:
                details.update(screenshot=shot, screenshot_source="before_domain_exit")
        raise TaskError("combat_timeout", "自动排轴达到单场时限，停止当前挑战", details=details)
    except TaskError as error:
        error.details["combat"] = report()
        game.ctx.emit({"type": "combat_summary", "details": error.details["combat"]})
        diagnostic = getattr(game.ctx, "diagnostics", None)
        if observer.latest is not None and getattr(game.ctx, "artifact_dir", None) and (diagnostic is None or diagnostic.get("screenshots")):
            import cv2

            filename = game.ctx.run_id + "_combat_hud.png"
            ok, png = cv2.imencode(".png", observer.latest.pixels)
            if ok:
                try:
                    (game.ctx.artifact_dir / filename).write_bytes(png.tobytes())
                    error.details["combat"]["hud_artifact"] = filename
                except OSError:
                    error.details["combat"]["hud_artifact_error"] = "保存诊断区域失败"
        if observer.hud:
            error.details["combat"]["hud"] = asdict(observer.hud)
        raise
    finally:
        if listener is not None:
            game.audio_interrupt = None
            listener.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await listener
            with suppress(Exception):
                await close_reader(sound.source or game.browser.page)
        await game.browser.input.release()
        if key_observer:
            with suppress(Exception):
                await key_observer.evaluate("() => window.__nteDodgeKeys?.abort()")
        if usage_task is not None:
            with suppress(Exception):
                await usage_task
        await observer.close()
