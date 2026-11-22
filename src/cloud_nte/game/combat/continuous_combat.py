"""Preemptible short inputs consume the newest CV state while OCR runs separately."""

import asyncio
import os
import time
from contextlib import suppress
from dataclasses import asdict, dataclass, field

import numpy as np
import psutil

from cloud_nte.game.combat.audio_dodge import AudioDodge, close_reader
from cloud_nte.game.combat.combat_observer import CombatObserver
from cloud_nte.game.combat.combat_resume import CombatResume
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


@dataclass
class DepletionWatch:
    """Require repeated evidence for the same teammate, not alternating dim icons."""

    observations: dict[int, tuple[float, int]] = field(default_factory=dict)
    last_frame: float | None = None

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
    game, config, *, evidence_prefix, progress_reader=None, advance=True, observer=None, planner=None
):
    from cloud_nte.game.combat.automatic_combat import DODGE_KEYS, dodge_key_receipt, execute_input
    from cloud_nte.game.combat.combat import encounter_progress
    from cloud_nte.game.common.targets import engage_visible_enemy

    names = game.ctx.combat_party
    if not names:
        raise TaskError("combat_party_unreadable", "进入挑战前尚未读取编队，未启动自动排轴")
    read = progress_reader or encounter_progress
    observer = observer or CombatObserver(game)
    planner = planner or RotationPlanner(names, config)
    for slot, source in planner.profile_metadata["sources"].items():
        if source == "generic":
            game.ctx.log(f"{names[slot - 1]} 未配置角色档案，使用通用策略；特殊连招尚未验证")
    start = time.monotonic()
    cpu_start, rss_peak = process_usage()
    stats = {
        "mode": "automatic",
        "skill_inputs": 0,
        "cooldown_transitions": 0,
        "unconfirmed_skill_inputs": 0,
        "switches_confirmed": 0,
        "dodges": 0,
        "expired_audio_cues": 0,
        "audio_counters": 0,
        "attack_clicks": 0,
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
            "profiles": planner.profile_metadata,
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
            },
        }

    sound = AudioDodge()
    audio_enabled = config.auto_dodge
    listener = None
    key_observer = None
    dodging = False

    async def sound_dodge(detected_at):
        # The audio consumer owns directional dodge input. A combat OCR or
        # switch confirmation awaiting in the rotation cannot delay this path.
        nonlocal dodging
        tiles, hud = observer.latest, observer.hud
        now = time.monotonic()
        if (observer.error or observer.outcome or not tiles or not hud or not hud.active_slot
                or not (hud.health_ratio or 0) > 0 or now-tiles.captured_at > .9
                or takeover is not None or resume.pending_at is not None):
            event("audio_dodge_suppressed", "闪避音命中，当前画面或角色不可操作")
            return
        dodging = True
        try:
            await execute_input(game, Decision("dodge", "d", "声音闪避", hud.active_slot))
            sent = time.monotonic()
            receipt = await dodge_key_receipt(key_observer) if key_observer else {}
            stats["dodges"] += 1
            event("audio_dodge_sent", "声音闪避已发键，游戏判定待核对",
                  hit_to_dispatch_ms=round(1000*(now-detected_at), 1),
                  dispatch_to_return_ms=round(1000*(sent-now), 1),
                  boss_gate=observer.gate, game_feedback_confirmed=False, **receipt)
        finally:
            dodging = False
    try:
        progress = await read(game)
        for _ in range(6):
            if progress is not None:
                break
            await asyncio.sleep(0.5)
            progress = await read(game)
        if progress is None:
            raise TaskError("combat_not_confirmed", "未确认目标战斗状态，未发送战斗输入")
        if progress[0] == 0 and advance:
            await engage_visible_enemy(game, initial=True)
        if audio_enabled or os.getenv("CLOUD_NTE_AUDIO_OBSERVE") == "1":
            if audio_enabled and getattr(game.browser, "page", None) is not None:
                key_observer = game.browser.page
                await key_observer.evaluate(DODGE_KEYS)
            game.audio_interrupt = sound.interrupt if audio_enabled else None
            listener = asyncio.create_task(sound.listen(game, sound_dodge if audio_enabled else None))
        await observer.start()
        while time.monotonic() - start < config.timeout_seconds:
            observer.check()
            if listener and listener.done():
                listener.result()
            if dodging:
                await asyncio.sleep(.01)
                continue
            now = time.monotonic()
            if sound.until and now >= sound.until:
                tiles = observer.latest
                if not observer.gate:
                    reason = "战斗信号暂不可用"
                elif takeover or resume.pending_at is not None:
                    reason = "特殊动作或画面恢复中"
                elif tiles is None or now - tiles.captured_at > (.35 if tiles.source == "video_tiles" else .9):
                    reason = "战斗帧已过期"
                else:
                    reason = "排轴未及时取得输入窗口"
                stats["expired_audio_cues"] += 1
                event("audio_cue_expired", f"反击提示音已过期，未发左键（{reason}）",
                      cue=sound.kind, age_ms=round(1000 * (now - sound.detected_at)), reason=reason)
                sound.until = 0.
                sound.interrupt.clear()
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
                reading = observer.mechanic_reading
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
            resumed = await resume.update(game, tiles, hud, observer.gate, now)
            if resumed == "revive_declined" and planner.pending_switch is not None:
                planner.switch_blocked_until[planner.pending_switch] = float("inf")
                planner.pending_switch = None
            # Recovery OCR may have taken hundreds of milliseconds. Reacquire
            # both the gate and HUD rather than deciding from the pre-await frame.
            observer.check()
            now = time.monotonic()
            tiles, hud = observer.latest, observer.hud
            if observer.outcome == "cleared":
                continue
            # A recovery click must be followed by two fresh, normal frames.
            if resume.pending_at is not None:
                await asyncio.sleep(0.02)
                continue
            if dodging:
                continue
            # Unknown combat state or old frames suspend input immediately.
            max_age = 0.35 if tiles and tiles.source == "video_tiles" else 0.9
            if (
                tiles is None
                or hud is None
                or not observer.gate
                or now - tiles.captured_at > max_age
            ):
                await asyncio.sleep(0.02)
                continue
            if hud.active_slot not in planner.slots or hud.health_ratio is None:
                missing_since = missing_since or now
                if now - missing_since > 12:
                    raise TaskError("combat_hud_unreadable", "角色或生命值画面持续不明，停止排轴")
                await asyncio.sleep(0.02)
                continue
            missing_since = None
            depleted = depletion.update(tiles.frame_id, hud, planner.slots, now)
            if hud.health_ratio == 0:
                raise TaskError(
                    "combat_party_down",
                    "当前角色生命值已归零，停止战斗输入",
                    details={"depleted_slots": [hud.active_slot]},
                )
            if depleted and set(depleted) != degraded_slots:
                degraded_slots = set(depleted)
                event(
                    "party_degraded",
                    "部分队友血量弧未显示，继续使用当前可用角色",
                    unavailable_slots=depleted,
                )
            if last_slot != hud.active_slot:
                if planner.pending_switch == hud.active_slot:
                    stats["switches_confirmed"] += 1
                    switch_confirmed_at = now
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
            if hud.elements != seen_elements and any(hud.elements):
                seen_elements = hud.elements
                roster = "，".join(f"{i}号{name}（{element or '待识别'}）"
                                  for i, (name, element) in enumerate(zip(names, hud.elements), 1))
                partners = {i: reaction_neighbors(hud.elements, i) for i in planner.slots}
                pairs = "、".join(f"{i}↔{j}" for i, targets in partners.items() for j in targets if i < j)
                event("reaction_roster", f"环合队伍　{roster}；预计可配对　{pairs or '暂未识别'}",
                      elements=list(hud.elements), partners=partners)
            if audio_enabled and sound.until > time.monotonic() and sound.kind == "counter":
                decision = Decision("counter", "attack", "声音反击", hud.active_slot)
                cue_detected_at = sound.detected_at
                sound.until = 0.
            else:
                decision = planner.decide(hud, now)
            sound.interrupt.clear()
            t_decide = time.monotonic()
            if decision.kind == "switch_failed":
                raise TaskError(
                    "combat_switch_unconfirmed",
                    decision.reason,
                    details={"requested_slot": decision.slot, "observed_slot": hud.active_slot},
                )
            if decision.kind == "wait":
                await asyncio.sleep(0.02)
                continue
            if decision.kind not in {"attack", "switch"}:
                game.ctx.log("排轴输入：" + decision.reason)
            if decision.kind == "switch":
                event("switch_requested", decision.reason, slot=decision.slot, cause=decision.cause)
            elif decision.cause == "switch_deferred":
                event("switch_deferred", decision.reason, active_slot=decision.slot)
            input_at = time.monotonic()
            input_ages.append((input_at - tiles.captured_at) * 1000)
            if decision.kind in {"attack", "jump_attack"}:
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
            if decision.kind == "counter":
                event("audio_counter_sent", "声音反击已发出左键，游戏判定待核对",
                      input_time=t_input_sent, hit_to_dispatch_ms=round((input_at-cue_detected_at)*1000, 1),
                      dispatch_to_return_ms=round((t_input_sent-input_at)*1000, 1), game_feedback_confirmed=False)
            latency.record_cycle(
                t_frame=t_frame,
                t_detect=t_detect,
                t_decide=t_decide,
                t_input_sent=t_input_sent,
                frame_ms=getattr(tiles, "latency_ms", None),
                expect_effect=decision.kind in {"skill", "switch"},
            )
            planner.sent(decision, t_input_sent)
            counter = {"skill": "skill_inputs", "dodge": "dodges", "attack": "attack_clicks",
                       "counter": "audio_counters", "jump_attack": "attack_clicks"}.get(
                decision.kind
            )
            if counter:
                stats[counter] += 1
        await game.capture_evidence(evidence_prefix + "_timeout")
        raise TaskError("combat_timeout", "自动排轴达到单场时限，停止当前挑战")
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
