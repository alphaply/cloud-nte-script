"""Developer acceptance through the reward dialog, with no reward submission.

The successful probe deliberately leaves the verified dialog (or entry page)
open for inspection. It owns no stamina ledger and never imports a claim helper.
"""

import asyncio
import time
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path

from cloud_nte.game.combat import automatic_combat, combat
from cloud_nte.game.common import navigation
from cloud_nte.game.common.visual import load_template, normalized_text
from cloud_nte.game.modules.stamina import farming, weekly
from cloud_nte.game.modules.stamina import reward_navigation as targets
from cloud_nte.planning.routine import FarmTarget, RoutineConfig
from cloud_nte.runtime.browser import TaskError

TRANSPORT_ERRORS = {
    "account_mismatch",
    "video_stalled",
    "provider_network_error",
    "no_video",
    "video_layout_unstable",
    "network_offline",
    "rehearsal_input_detected",
}


async def audit_boundary(game):
    page = game.browser.page
    await page.evaluate("""() => {
              const events = [];
              window.__rewardAudit?.abort.abort();
              window.__rewardAudit = {events, abort: new AbortController()};
              for (const type of ['pointerdown','click','keydown','keyup']) {
                document.addEventListener(type, e => events.push({
                  type, key:e.key, x:e.clientX, y:e.clientY, at:performance.now()
                }), {capture:true, signal:window.__rewardAudit.abort.signal});
              }
            }""")


def clear_reward_preview(game):
    game.ctx.emit({"type": "reward_simulation", "details": {"mock_click": None}})


@asynccontextmanager
async def reward_input_audit(game, result, *, allow_f, max_presses=1):
    await audit_boundary(game)
    try:
        yield
    finally:
        try:
            events = await game.browser.page.evaluate("""() => {
                window.__rewardAudit.abort.abort(); return window.__rewardAudit.events;
            }""")
        except Exception as error:
            result["browser_audit_error"] = type(error).__name__
        else:
            result.setdefault("browser_boundary_events", []).extend(events)
            invalid = [
                event for event in events
                if not (event["type"] in {"keydown", "keyup"} and (event.get("key") or "").lower() == "f")
            ]
            result.setdefault("browser_input_after_panel", []).extend(invalid)
            types = [event["type"] for event in events]
            if (invalid or len(events) > 2 * max_presses * int(allow_f)
                    or types != ["keydown", "keyup"] * (len(events) // 2)):
                raise TaskError("rehearsal_input_detected", "演练安全边界检测到非预期输入",
                                details={"acceptance": result.copy()})


async def instance_rehearsal_panel(game, info, result, allowed):
    """Follow OK-NTE's locate, approach, interact and verify loop, without claiming."""
    from cloud_nte.game.modules.stamina.reward_panel import inspect_panel, panel_visible

    attempts = result.setdefault("reward_attempts", [])
    for number, timeout in enumerate((32, 20, 20), 1):
        attempt = {"number": number}
        attempts.append(attempt)
        sent_f = False
        try:
            if number > 1 and await panel_visible(game):
                async with reward_input_audit(game, result, allow_f=False):
                    panel = await inspect_panel(game, "domain", info)
                attempt["status"] = "panel_verified"
                return panel
            interaction = await record_approach(game, timeout=timeout, attempt=number)
            text = normalized_text(interaction.text)
            result.update(interaction=text, last_safe_phase="reward_interaction")
            if text not in allowed:
                raise TaskError("reward_interaction_unverified", "当前提示未确认只打开普通界域领奖弹窗")
            async with reward_input_audit(game, result, allow_f=True, max_presses=2):
                await targets.open_reward_panel(game, interaction, allowed=allowed, retry_domain_prompt=True)
                sent_f = True
                panel = await inspect_panel(game, "domain", info)
            attempt["status"] = "panel_verified"
            return panel
        except TaskError as error:
            attempt["failure_code"] = error.code
            motion = getattr(game, "treasure_navigation_performance", None)
            result["reward_navigation"] = motion
            if number == 3 or error.code not in {
                "treasure_unreachable", "reward_prompt_lost", "game_page_not_recognized",
            }:
                raise
            step_back = error.code == "reward_prompt_lost"
            if sent_f:
                if await panel_visible(game):
                    continue
                # A missed interaction can leave the same prompt on screen.
                # Change position before reattempting, only in a verified arena.
                if not await cleared_arena_visible(game):
                    raise
                step_back = True
            navigation.entry_phase(game, "acceptance_reward_retry",
                                   f"领奖弹窗未打开，留在已清场副本内重试 ({number + 1}/3)",
                                   info["target_name"])
            if step_back and not await panel_visible(game):
                # Recover from overrunning the interaction range by undoing a
                # short part of the last observed movement, then re-detect.
                await targets.retry_reward_position(game)


async def cleared_arena_visible(game):
    await game.frame(fresh=True)
    if await game.find("领取奖励", (.30, .28, .40, .14), score=.85):
        return False
    if await game.find("本性像素", (.20, .40, .60, .20), contains=True, score=.85):
        return False
    return bool(
        await game.find(["挑战成功", "挑战完成"], (.33, .15, .34, .14), score=.9)
        and await game.find(["ESC", "Esc"], (.003, .055, .06, .05), score=.85)
    )


async def probe(
    game,
    target: FarmTarget,
    config: RoutineConfig,
    *,
    entry_only=False,
    combat_only=False,
    keep_cleared_on_failure=False,
    full_hunter_entry=False,
    retained_receipt=None,
    inspect_weekly_reward=False,
    rehearse=False,
    show_panel_seconds=0,
):
    """Run one explicit target. ``entry_only`` stops after the first entry click."""
    if not target.target_name.strip():
        raise ValueError("Acceptance requires an explicitly named target")
    if entry_only and target.category == "hunter":
        raise ValueError("Hunter is an open-world encounter, not a party entry page")
    if combat_only and (entry_only or target.category == "hunter"):
        raise ValueError("Combat-only diagnostics require an ordinary or weekly instance")
    started = time.monotonic()
    result = {
        "target": target.model_dump(),
        "diagnostic_only": True,
        "claim_submitted": False,
        "reward_verified": False,
        "reward_dialog_verified": False,
        "combat": None,
        "combat_seconds": 0.0,
        "reward_dialog_seconds": 0.0,
    }
    points = None
    if rehearse and target.category in {"hunter", "weekly"}:
        points = {"probe_started": started}
        game.stamina_probe_points = points
    phase_started = started
    phase = "entry"
    entered = False
    panel = None
    try:
        if rehearse:
            from cloud_nte.game.modules.stamina.catalog import target_info

            metadata = target_info(target)
            if not metadata:
                result.update(status="skipped", last_safe_phase="before_entry", reason="target_not_in_catalog")
                return result
        if target.category == "hunter":
            from cloud_nte.game.modules.stamina.hunter_combat import combat_probe
            from cloud_nte.game.modules.stamina.hunter_rewards import inspect_reward

            phase, phase_started, entered = "combat", time.monotonic(), True
            # Keep the completed combat receipt before approach/dialog can fail.
            try:
                if retained_receipt:
                    receipt = {k: retained_receipt[k] for k in ("entry", "combat")}
                    from cloud_nte.game.modules.stamina.hunter_combat import hunter_arena_visible

                    if not receipt["entry"].get("hunter_arena_entered") and not hunter_arena_visible(await game.frame(fresh=True)):
                        await game.ensure_map()
                else:
                    receipt = await combat_probe(game, target, config.combat, open_reward=False,
                                                team_slot=config.combat_team_slot, full_entry=full_hunter_entry)
            except TaskError as error:
                if not rehearse or error.code != "hunter_entry_choice_verified":
                    raise
                result.update(status="skipped", last_safe_phase="hunter_entry_choice",
                              reason=error.code,
                              entry_evidence=await game.capture_evidence("acceptance_hunter_entry"))
                return result
            result.update(receipt)
            result["combat_seconds"] = receipt["combat"].get("elapsed_seconds")
            result["combat_and_navigation_seconds"] = round(time.monotonic() - phase_started, 2)
            phase, phase_started = "reward_dialog", time.monotonic()
            if rehearse:
                from cloud_nte.game.modules.stamina.hunter_rewards import (
                    approach_reward,
                    read_reward_prompt,
                )
                from cloud_nte.game.modules.stamina.reward_panel import inspect_panel, panel_visible

                info = receipt["entry"]
                if await panel_visible(game):
                    async with reward_input_audit(game, result, allow_f=False):
                        panel = await inspect_panel(game, "hunter", info)
                else:
                    interaction = await approach_reward(game)
                    result["reward_navigation"] = getattr(game, "treasure_navigation_performance", None)
                    read_prompt = read_reward_prompt
            else:
                result["interaction"] = await inspect_reward(game, in_arena=receipt.get("entry", {}).get("hunter_arena_entered", False))
        else:
            remaining = await weekly.read_allowance(game) if target.category == "weekly" else None
            if target.category == "weekly":
                result["weekly_remaining"] = remaining
            try:
                info = await navigation.goto_domain(game, target)
            except TaskError as error:
                if not (target.category == "weekly" and error.code == "domain_unavailable"
                        and error.details.get("observed_text") == "追踪"
                        and error.details.get("map_allowance") == remaining
                        and error.details.get("safe_to_skip") is True):
                    raise
                result.update(status="skipped", message=error.message,
                              reason="weekly_zero_tracking_only" if remaining == 0 else "weekly_tracking_only",
                              last_safe_phase="weekly_map", map_allowance=remaining, map_cost=60,
                              map_action="追踪", map_target=target.target_name,
                              map_evidence=error.details["map_evidence"],
                              total_seconds=round(time.monotonic() - started, 2))
                game.ctx.log(error.message)
                return result
            result["entry"] = info
            if target.category == "weekly" and info["reward_cost"] != 60:
                raise TaskError("weekly_cost_unconfirmed", "验收入口未确认周本奖励消耗")
            if target.category in farming.NORMAL_DOMAINS and info["reward_cost"] != 40:
                raise TaskError("domain_cost_changed", "验收入口未确认单次 40 体力，未进入挑战")
            await automatic_combat.prepare(game, config.combat, team_slot=config.combat_team_slot)
            entered = True
            if target.category == "weekly":
                inspect_match = inspect_weekly_reward and config.weekly.mode == "matchmaking"
                if rehearse and (entry_only or (not inspect_match and (remaining != 0 or config.weekly.mode != "solo"))):
                    await weekly.open_entry(game, info, remaining, allow_zero=True)
                    result.update(status="skipped", last_safe_phase="weekly_entry",
                                  reason="weekly_entry_action_not_confirmed_safe",
                                  entry_evidence=await game.capture_evidence("acceptance_weekly_entry"))
                    return result
                if entry_only:
                    result["entry_allowance"] = await weekly.open_entry(
                        game, info, remaining, allow_zero=True
                    )
                    await game.click_text("进入", (0.8, 0.87, 0.14, 0.08))
                else:
                    if getattr(game.ctx, "combat_party", None):
                        from cloud_nte.game.common.recovery import recover_before_combat

                        await recover_before_combat(game, target, info, config.combat)
                    result["entry_confirmation"] = await weekly.enter_weekly(
                        game, info, remaining, allow_zero=True, settings=config.weekly
                    )
                    # enter_weekly only returns after open_entry has read the
                    # actual allowance and required it to equal the guide.
                    result["entry_allowance"] = remaining
            elif entry_only:
                await navigation.open_domain_entry(game, info)
            else:
                result["entry_confirmation"] = await navigation.enter_domain(game, info)
            if entry_only:
                result["entry_only"] = True
                result["entry_evidence"] = await game.capture_evidence("acceptance_entry")
                result["total_seconds"] = round(time.monotonic() - started, 2)
                return result
            phase, phase_started = "combat", time.monotonic()
            navigation.entry_phase(
                game, "acceptance_combat", "正在验收战斗结束反馈", target.target_name
            )
            if target.category == "weekly":
                navigation.mark_stamina_probe(game, "combat_started")
                result["combat"] = await weekly.boss_encounter(game, target.target_name, config)
            else:
                result["combat"] = await combat.fight(game, config.combat)
            result["combat_seconds"] = round(time.monotonic() - phase_started, 2)
            if not result["combat"].get("cleared"):
                raise TaskError("combat_result_unconfirmed", "未确认战斗结束，不继续前往领奖")
            navigation.mark_stamina_probe(game, "combat_confirmed")
            result["combat_evidence"] = await game.capture_evidence("acceptance_combat_finished")
            if target.category == "weekly" and result["entry_allowance"] == 0 and not inspect_weekly_reward:
                result.update(
                    status="skipped",
                    reason="weekly_rewards_exhausted",
                    last_safe_phase="combat_complete",
                    reward_dialog_available=False,
                    total_seconds=round(time.monotonic() - started, 2),
                )
                if combat_only:
                    result["combat_only"] = True
                navigation.entry_phase(
                    game,
                    "acceptance_reward_unavailable",
                    "周本战斗已确认结束，本周领奖次数为零，跳过奖励验收",
                    target.target_name,
                    result["total_seconds"],
                )
                return result
            if combat_only:
                result["combat_only"] = True
                result["total_seconds"] = round(time.monotonic() - started, 2)
                return result
            phase, phase_started = "reward_dialog", time.monotonic()
            navigation.entry_phase(
                game, "acceptance_reward_dialog", "正在接近掉落并核对领奖确认框", target.target_name
            )
            if rehearse and target.category in farming.NORMAL_DOMAINS:
                panel = await instance_rehearsal_panel(game, info, result, metadata["safe_reward_prompts"])
            elif target.category == "weekly":
                from cloud_nte.game.modules.stamina.reward_panel import inspect_panel, panel_visible
                from cloud_nte.game.modules.stamina.weekly_reward import (
                    approach_weekly_reward,
                    weekly_prompt,
                )

                if await panel_visible(game):
                    async with reward_input_audit(game, result, allow_f=False):
                        panel = await inspect_panel(game, "weekly", info)
                else:
                    approach = partial(approach_weekly_reward, target_name=info["target_name"])
                    interaction = (await record_approach(game, weekly_approach=approach)
                                   if inspect_weekly_reward else await approach(game))
                read_prompt = weekly_prompt
            elif rehearse:
                interaction = await record_approach(game)
                read_prompt = targets.instance_prompt
            else:
                await targets.approach_treasure(game)
            result["reward_navigation"] = getattr(game, "treasure_navigation_performance", None)
            if not rehearse and panel is None:
                await game.press("f", settle=0.4)
        if rehearse:
            from cloud_nte.game.modules.stamina.budget import StaminaLedger
            from cloud_nte.game.modules.stamina.reward_panel import choose, inspect_panel, simulate

            if panel is None:
                result["interaction"] = normalized_text(interaction.text)
                result["last_safe_phase"] = "reward_interaction"
                interaction_at = time.monotonic()
                navigation.mark_stamina_probe(game, "reward_interaction")
                allow_f = result["interaction"] in metadata["safe_reward_prompts"]
                if inspect_weekly_reward and target.category == "weekly" and result["entry_allowance"] == 0:
                    allow_f |= result["interaction"] in {"领取奖励", "领取纪念品", "收取奖励"}
                if full_hunter_entry and target.category == "hunter" and info["reward_cost"] == 60:
                    # OK-NTE's do_combat_and_claim opens a separate confirmation
                    # only after tracking the boss drop. Keep that same boundary.
                    observed_drop = (result["combat"].get("encounter", {}).get("end_evidence")
                                     in {"boss_reward_waypoint", "containment_interaction"}
                                     or result["combat"].get("reason") == "existing_drop")
                    label = result["interaction"]
                    allow_f |= observed_drop and (label in {"收容", "领取奖励"} or label.endswith("的谢礼"))
                if target.category == "hunter":
                    from cloud_nte.game.modules.stamina.hunter_rewards import (
                        reward_waypoint as retry_drop,
                    )
                elif target.category == "weekly":
                    from cloud_nte.game.modules.stamina.weekly_reward import (
                        reward_drop_visible as retry_drop,
                    )
                else:
                    retry_drop = None
                async with reward_input_audit(game, result, allow_f=allow_f, max_presses=2 if retry_drop else 1):
                    if not allow_f:
                        result.update(status="skipped", reason="interaction_not_confirmed_safe",
                                      reward_evidence=await game.capture_evidence("acceptance_before_interaction"))
                        return result
                    await targets.open_reward_panel(game, interaction, read_prompt=read_prompt,
                                                    retry_drop_visible=retry_drop,
                                                    settle=.8 if target.category == "hunter" else .4)
                    opened_at = time.monotonic()
                    navigation.mark_stamina_probe(game, "panel_opened")
                    phase = "panel_read_only"
                    if inspect_weekly_reward and target.category == "weekly":
                        result["after_f_evidence"] = await game.capture_evidence("weekly_after_f", fresh=False)
                    panel = await inspect_panel(game, target.category, info)
                    result["reward_timing"] = {
                        "to_interaction_seconds": round(interaction_at - phase_started, 2),
                        "open_seconds": round(opened_at - interaction_at, 2),
                        "panel_read_seconds": round(time.monotonic() - opened_at, 2),
                    }
            if result.get("browser_audit_error"):
                raise TaskError("rehearsal_input_detected", "未能核对领奖弹窗前的浏览器输入")
            phase = "panel_read_only"
            navigation.mark_stamina_probe(game, "panel_confirmed")
            limit = config.stamina_budget
            if config.manual_stamina_limit is not None:
                limit = min(limit, config.manual_stamina_limit)
            choice = choose(panel, StaminaLedger(limit, config.stamina_reserve), info["stamina"],
                            prefer_double=config.prefer_double_claim, portions=target.runs)
            simulation = simulate(panel, choice)
            game.ctx.emit({"type": "reward_simulation", "message": "模拟提交 · 演练不扣体力",
                           "details": simulation})
            result.update(simulation=simulation, reward_dialog_verified=True, last_safe_phase="reward_panel",
                          reward_evidence=await game.capture_evidence("acceptance_reward_dialog"),
                          reward_dialog_seconds=round(time.monotonic()-phase_started, 2),
                          total_seconds=round(time.monotonic()-started, 2))
            if show_panel_seconds:
                await asyncio.sleep(show_panel_seconds)
            return result
        # These labels are present on observed ordinary/weekly/hunter reward
        # dialogs. They are only read; no confirm/claim button is ever submitted.
        await game.wait_text("领取奖励", (0.3, 0.28, 0.4, 0.14))
        await game.wait_text("本性像素", (0.2, 0.4, 0.6, 0.2), contains=True)
        result["reward_dialog_seconds"] = round(time.monotonic() - phase_started, 2)
        result["reward_dialog_verified"] = True
        result["reward_evidence"] = await game.capture_evidence("acceptance_reward_dialog")
        result["total_seconds"] = round(time.monotonic() - started, 2)
        navigation.entry_phase(
            game,
            "acceptance_reward_confirmed",
            "领奖确认框已核对，验收停在提交前",
            target.target_name,
            result["total_seconds"],
        )
        return result
    except TaskError as error:
        navigation.mark_stamina_probe(game, "failed_at")
        if (phase == "combat" and target.category == "hunter" and points is not None
                and "combat_started" not in points):
            phase = "entry"
        result["failed_phase"] = phase
        if phase in {"combat", "reward_dialog"}:
            result[f"{phase}_seconds"] = round(time.monotonic() - phase_started, 2)
        result["total_seconds"] = round(time.monotonic() - started, 2)
        if result["combat"] is None and error.details.get("combat"):
            result["combat"] = error.details["combat"]
        await game.browser.input.release()
        try:
            result["failure_evidence"] = await game.capture_evidence("acceptance_failed")
        except TaskError as capture_error:
            result["capture_error"] = capture_error.code
        error.details["acceptance"] = result
        if rehearse and target.category == "hunter" and error.code == "hunter_result_unconfirmed":
            result.update(status="failed", failure_code=error.code, failure_message=error.message,
                          combat_instance_retained=True)
            return result
        if rehearse and target.category in farming.NORMAL_DOMAINS and phase == "combat" and error.code in {
            "combat_not_confirmed", "combat_result_unconfirmed", "combat_hud_unreadable",
        }:
            result.update(status="failed", failure_code=error.code, failure_message=error.message,
                          combat_instance_retained=True)
            return result
        if (
            (keep_cleared_on_failure or rehearse)
            and phase in {"reward_dialog", "panel_read_only"}
            and result["combat"]
            and (result["combat"].get("cleared") or result["combat"].get("reason") == "existing_drop")
            and error.status != "waiting_login"
            and error.code not in TRANSPORT_ERRORS
        ):
            # Leave the verified clear available for reward-only recovery.
            result.update(
                status="failed",
                failure_code=error.code,
                failure_message=error.message,
                cleared_instance_retained=error.code != "weekly_arena_lost",
                navigation_failure={k: v for k, v in error.details.items() if k != "acceptance"},
            )
            return result
        if not (rehearse and phase == "panel_read_only") and entered and error.status != "waiting_login" and error.code not in TRANSPORT_ERRORS:
            try:
                async with asyncio.timeout(60):
                    if target.category == "hunter":
                        if error.details.get("hunter_arena_entered") or result.get("entry", {}).get("hunter_arena_entered"):
                            from cloud_nte.game.modules.stamina.hunter_combat import (
                                leave_hunter_arena,
                            )

                            await leave_hunter_arena(game)
                        else:
                            from cloud_nte.game.modules.stamina.hunter import retreat

                            await retreat(game, {"original_code": error.code})
                    else:
                        await farming.abandon_domain(game)
                    result["returned_to_map"] = True
            except (TaskError, TimeoutError) as cleanup_error:
                result["cleanup_error"] = getattr(cleanup_error, "code", "cleanup_timeout")
        raise
    finally:
        if points is not None:
            points["probe_finished"] = time.monotonic()
            result["phase_clock"] = {key: round(value, 3) for key, value in points.items()}
            del game.stamina_probe_points
        await game.browser.input.release()


async def record_approach(game, *, timeout=60, attempt=1, weekly_approach=None):
    """Keep the timestamped source frames and browser-side input for offline A/B."""
    import json

    suffix = "_approach" if attempt == 1 else f"_approach_{attempt}"
    if weekly_approach:
        suffix = f"_weekly_approach_{time.time_ns()}"
    output = game.ctx.artifact_dir / (game.ctx.run_id + suffix)
    output.mkdir(exist_ok=True)
    capture = game.frame
    frames = []
    page = game.browser.page
    start = time.monotonic()
    browser_clock = await page.evaluate("performance.now()")
    clock_anchor = {"python_s": (start+time.monotonic())/2, "browser_ms": browser_clock}
    await page.evaluate("""() => {
      const controller = new AbortController(), events = [];
      window.__approachTrace = {controller, events};
      for (const type of ['keydown','keyup','mousemove']) {
        document.addEventListener(type, e => events.push({type,key:e.key,dx:e.movementX,
          at:performance.now(),video:document.querySelector('#gameVideo video')?.currentTime}),
          {capture:true, signal:controller.signal});
      }
    }""")
    async def traced_frame(fresh=False):
        frame = await capture(fresh=fresh)
        if not frames or frame.captured_at != frames[-1]["at"]:
            extension = "png" if frame.data.startswith(b"\x89PNG") else "jpg"
            filename = f"{len(frames):04d}.{extension}"
            (output / filename).write_bytes(frame.data)
            frames.append({"file": filename, "at": frame.captured_at})
        return frame
    game.frame = traced_frame
    try:
        if weekly_approach:
            return await weekly_approach(game)
        return await targets.approach_treasure(game, timeout=timeout)
    finally:
        game.frame = capture
        events = await page.evaluate("""() => {
          window.__approachTrace.controller.abort(); return window.__approachTrace.events;
        }""")
        (output / "trace.json").write_text(json.dumps({"frames": frames, "events": events, "clock_anchor": clock_anchor}), encoding="utf-8")


async def run(game, command):
    # Each rehearsal is a separate fight in a long-lived diagnostic browser.
    # Reload the cue matcher only between fights, after the prior reader closed.
    from importlib import reload

    from cloud_nte.game.combat import audio_dodge, combat_resume, continuous_combat
    reload(audio_dodge)
    reload(combat_resume)
    reload(combat)
    reload(continuous_combat)
    retained = getattr(game.ctx, "retained_hunter_rehearsal", None)
    if command.get("resume_hunter_reward") is True:
        if (not retained or FarmTarget.model_validate(retained["target"])
                != FarmTarget.model_validate(command["target"])):
            raise ValueError("本次诊断会话没有该追猎已清场并保留掉落的回执")
    else:
        retained = None
    game.ctx.retained_hunter_rehearsal = None
    result = await probe(
        game,
        FarmTarget.model_validate(command["target"]),
        RoutineConfig.model_validate(command.get("config", {})),
        rehearse=True,
        retained_receipt=retained,
        inspect_weekly_reward=command.get("inspect_weekly_reward") is True,
        entry_only=command.get("entry_only") is True,
        full_hunter_entry=command.get("full_hunter_entry") is True,
        combat_only=command.get("combat_only") is True,
        keep_cleared_on_failure=command.get("keep_cleared_on_failure") is True,
        show_panel_seconds=min(15, max(0, float(command.get("show_panel_seconds", 0)))),
    )
    if (result.get("cleared_instance_retained") and result["target"]["category"] == "hunter"
            and result["combat"].get("cleared") and not result["claim_submitted"]):
        game.ctx.retained_hunter_rehearsal = result
    return result


async def exit_rehearsal(game, target, result):
    """Return to the world from a known rehearsal stop, without accepting a reward."""
    if result.get("reward_dialog_verified"):
        await close_unclaimed_panel(game, hunter=target.category == "hunter")
        clear_reward_preview(game)
    if result.get("last_safe_phase") == "hunter_entry_choice":
        await game.ensure_map()
        return
    if target.category == "hunter":
        from cloud_nte.game.modules.stamina.hunter_combat import (
            hunter_arena_visible,
            leave_hunter_arena,
        )

        for _ in range(8):
            if hunter_arena_visible(await game.frame(fresh=True)):
                await leave_hunter_arena(game)
                return
            if await game.map_ready():
                break
            await asyncio.sleep(.25)
        else:
            raise TaskError("rehearsal_world_unconfirmed", "关窗后未确认追猎场地或大世界，停止后续演练")
        from cloud_nte.game.modules.stamina.hunter import retreat

        await retreat(game, {"reward_dialog_verified": result.get("reward_dialog_verified", False)})
    elif result.get("last_safe_phase") == "weekly_entry":
        await game.ensure_map()
    else:
        await farming.abandon_domain(game)


async def close_unclaimed_panel(game, *, hunter=False):
    """Close only a recognized reward modal via its isolated X or Cancel."""
    import cv2

    frame = await game.frame(fresh=True)
    title = await game.find("领取奖励", (0.3, 0.28, 0.4, 0.14), score=.85)
    if not title:
        return False
    if not await game.find("本性像素", (0.2, 0.4, 0.6, 0.2), contains=True, score=.85):
        raise TaskError("rehearsal_panel_still_open", "未确认奖励面板的消耗说明，保留当前画面")
    cancel = await game.find("取消", (0.31, 0.60, 0.17, 0.12), score=.9) if hunter else None
    if cancel:
        point = (cancel.x, cancel.y)
    else:
        left, top = round(frame.width * .8), round(frame.height * .30)
        view = frame.pixels[top:round(frame.height * .40), left:round(frame.width * .86)]
        view = cv2.cvtColor(view, cv2.COLOR_BGR2GRAY)
        source = Path(__file__).parents[1] / "heist" / "routes" / "assets" / "close_button.png"
        glyph = load_template(source, grayscale=True, optional=True)
        point = None
        if glyph is not None:
            for factor in (.65, .72, .6):
                scale = frame.width / 1920 * factor
                template = cv2.resize(glyph, None, fx=scale, fy=scale)
                h, w = template.shape
                if h > view.shape[0] or w > view.shape[1]:
                    continue
                _, score, _, (x, y) = cv2.minMaxLoc(
                    cv2.matchTemplate(view, template, cv2.TM_CCOEFF_NORMED)
                )
                if score >= .88:
                    point = ((left + x + w / 2) / frame.width, (top + y + h / 2) / frame.height)
                    break
        if point is None:
            raise TaskError("rehearsal_panel_still_open", "未识别领奖面板独立关闭按钮，保留当前画面")
    await game.tap(*point, settle=.6)
    if await game.find("领取奖励", (0.3, 0.28, 0.4, 0.14), fresh=True):
        raise TaskError("rehearsal_panel_still_open", "关闭后领奖面板仍可见，结束逐关演练")
    return True
