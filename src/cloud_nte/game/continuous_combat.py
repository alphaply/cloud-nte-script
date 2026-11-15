"""Preemptible short inputs consume the newest CV state while OCR runs separately."""

import asyncio
import time
from dataclasses import asdict, dataclass, field

import numpy as np
import psutil

from cloud_nte.browser import TaskError
from cloud_nte.game.combat_observer import CombatObserver
from cloud_nte.game.rotation import RotationPlanner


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


async def fight(game, config, *, evidence_prefix, progress_reader=None, advance=True):
    from cloud_nte.game.automatic_combat import execute_input
    from cloud_nte.game.combat import encounter_progress
    from cloud_nte.game.targets import engage_visible_enemy

    names = game.ctx.combat_party
    if not names:
        raise TaskError("combat_party_unreadable", "进入挑战前尚未读取编队，未启动自动排轴")
    read = progress_reader or encounter_progress
    observer = CombatObserver(game)
    planner = RotationPlanner(names, config)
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
        "attack_clicks": 0,
    }
    input_ages, attack_intervals, switch_skill_delays = [], [], []
    last_attack = last_slot = None
    pending_skill = None
    switch_confirmed_at = None
    missing_since = None
    depletion = DepletionWatch()
    next_usage = 0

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
            "performance": {
                "hud_frames": observer.frames,
                "hud_hz": round((observer.frames - 1) / observed, 2) if observed else 0,
                "capture_ms": percentiles(observer.latencies),
                "ocr_calls": observer.ocr_calls,
                "hud_to_input_ms": percentiles(input_ages),
                "attack_interval_ms": percentiles(attack_intervals),
                "switch_confirmed_to_skill_ms": percentiles(switch_skill_delays),
                "process_tree_cpu_percent": round((cpu - cpu_start) / max(0.01, elapsed) * 100, 1),
                "process_tree_rss_peak_mb": round(rss_peak / 1024**2, 1),
                "capture_source": observer.latest.source if observer.latest else None,
            },
        }

    try:
        progress = await read(game)
        for _ in range(6):
            if progress is not None:
                break
            await asyncio.sleep(0.5)
            progress = await read(game)
        if progress is None:
            raise TaskError("combat_not_confirmed", "未确认副本敌人计数，未发送战斗输入")
        if progress[0] == 0 and advance:
            await engage_visible_enemy(game, initial=True)
        await observer.start()
        while time.monotonic() - start < config.timeout_seconds:
            observer.check()
            now = time.monotonic()
            if now >= next_usage:
                _, rss = process_usage()
                rss_peak = max(rss_peak, rss)
                next_usage = now + 1
            if observer.outcome == "cleared":
                result = {**report(), "cleared": True}
                game.ctx.emit({"type": "combat_summary", "details": result})
                await game.capture_evidence(evidence_prefix + "_cleared")
                return result
            tiles, hud = observer.latest, observer.hud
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
            if depleted or hud.health_ratio == 0:
                raise TaskError(
                    "combat_party_down",
                    "连续画面显示队友倒下或血量过低，准备传送恢复",
                    details={"depleted_slots": depleted or [hud.active_slot]},
                )
            if last_slot != hud.active_slot:
                if planner.pending_switch == hud.active_slot:
                    stats["switches_confirmed"] += 1
                    switch_confirmed_at = now
                    game.ctx.log(f"已确认切换至 {names[hud.active_slot - 1]}")
                last_slot = hud.active_slot
            if pending_skill:
                slot, key, sent_at = pending_skill
                reading = hud.skill if key == "e" else hud.ultimate
                if (
                    hud.active_slot == slot
                    and tiles.captured_at > sent_at + 0.1
                    and not reading.ready
                ):
                    stats["cooldown_transitions"] += 1
                    pending_skill = None
                elif now - sent_at > 2 or hud.active_slot != slot:
                    stats["unconfirmed_skill_inputs"] += 1
                    pending_skill = None
            decision = planner.decide(hud, now)
            if decision.kind == "switch_failed":
                raise TaskError(
                    "combat_switch_unconfirmed",
                    decision.reason,
                    details={"requested_slot": decision.slot, "observed_slot": hud.active_slot},
                )
            if decision.kind == "wait":
                await asyncio.sleep(0.02)
                continue
            if decision.kind not in {"attack"}:
                game.ctx.log("排轴输入：" + decision.reason)
            input_at = time.monotonic()
            input_ages.append((input_at - tiles.captured_at) * 1000)
            if decision.kind == "attack":
                if last_attack is not None:
                    attack_intervals.append((input_at - last_attack) * 1000)
                last_attack = input_at
            if decision.kind == "skill":
                if pending_skill:
                    stats["unconfirmed_skill_inputs"] += 1
                pending_skill = (hud.active_slot, decision.key, input_at)
                if switch_confirmed_at is not None:
                    switch_skill_delays.append((input_at - switch_confirmed_at) * 1000)
                    switch_confirmed_at = None
            await execute_input(game, decision)
            planner.sent(decision, time.monotonic())
            counter = {"skill": "skill_inputs", "dodge": "dodges", "attack": "attack_clicks"}.get(
                decision.kind
            )
            if counter:
                stats[counter] += 1
        await game.capture_evidence(evidence_prefix + "_timeout")
        raise TaskError("combat_timeout", "自动排轴达到单场时限，停止当前挑战")
    except TaskError as error:
        error.details["combat"] = report()
        game.ctx.emit({"type": "combat_summary", "details": error.details["combat"]})
        if observer.latest is not None and getattr(game.ctx, "artifact_dir", None):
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
        await game.browser.input.release()
        await observer.close()
