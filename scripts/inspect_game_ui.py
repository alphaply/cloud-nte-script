"""Developer inspection of an authenticated game, with exclusive local ownership.

Stop the native controller first. This helper shares its account profile and never handles
login challenges. Commands are JSON lines in the ignored data directory, not arbitrary code.
"""

import argparse
import asyncio
import json
import re
import sqlite3
import time
from contextlib import ExitStack
from dataclasses import asdict
from datetime import datetime, timedelta
from importlib import import_module, reload
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from filelock import FileLock, Timeout

from cloud_nte.core.config import Settings
from cloud_nte.game.inspection.actions import preflight_reload
from cloud_nte.game.inspection.pause import InspectionPause
from cloud_nte.game.inspection.stream import MonitorTiming
from cloud_nte.game.inspection.viewer import InspectionViewer
from cloud_nte.orchestration.inspection_cache import InspectionCache
from cloud_nte.orchestration.preferences import DiagnosticPreferences
from cloud_nte.orchestration.tasks import TaskContext, available_budget, enter_world
from cloud_nte.runtime.browser import BrowserSession, CloudSite, TaskError
from cloud_nte.runtime.vision import Vision


def inspection_budget(balance, requested, *, now=None):
    """Return the visible session timer and a separate non-paid cloud cutoff."""
    days = balance.get("membership_days") or 0
    if days > 0:
        # The lobby sometimes shows only “N 天后到期”. Do not let an
        # unattended session cross into paid time on the expiry date.
        zone = ZoneInfo("Asia/Shanghai")
        now = datetime.now(zone) if now is None else now
        expiry = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=days)
        raw = balance.get("membership_expires_at") or ""
        if raw:
            value = re.sub(r"[年/月.]", "-", raw).replace("日", "").replace("T", " ")
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
                try:
                    expiry = datetime.strptime(value, fmt).replace(tzinfo=zone)
                    break
                except ValueError:
                    continue
        safe = int((expiry - now).total_seconds()) - 120
        if safe >= 30:
            if requested is None:
                return None, safe
            timer = min(requested, safe)
            return timer, timer
    # No reliable membership coverage. Always reserve two minutes, even for
    # a user who has selected no software timer. Never count paid minutes.
    ceiling = requested if requested is not None else (balance.get("free_minutes") or 0) * 60
    timer = available_budget({**balance, "membership_days": 0}, ceiling, False)
    return timer, timer


def inspection_context(settings, browser, identity, log, emit, **state):
    return TaskContext(
        browser, identity, log, emit,
        artifact_dir=settings.data_dir / "game-inspection",
        remote_catalog=settings.data_dir / "remote-catalog",
        run_id="inspection",
        ocr_profile=settings.ocr_profile,
        title_timeout_seconds=settings.title_timeout_seconds,
        world_load_timeout_seconds=settings.world_load_timeout_seconds,
        **state,
    )


async def inspect(args, *, hosted=None):
    control_window = getattr(args, "control", False)
    agent_provider = None
    settings = Settings(data_dir=args.data_dir, **({
        key: hosted.spec[key] for key in (
            "runtime_dir", "ocr_profile", "title_timeout_seconds", "world_load_timeout_seconds"
        )
    } if hosted else {}))
    output = args.data_dir / "game-inspection"
    output.mkdir(parents=True, exist_ok=True)
    command_file = output / "commands.jsonl"
    # A hosted child inherits the WebUI's reservation. The owner process keeps
    # .controller.lock throughout the session, including browser shutdown.
    lock_name = ".inspection.lock" if hosted else ".controller.lock"
    with FileLock(str(args.data_dir / lock_name), timeout=0), ExitStack() as resources:
        with sqlite3.connect(
            f"file:{(args.data_dir / 'cloud-nte.db').as_posix()}?mode=ro", uri=True
        ) as db:
            if getattr(args, "agent", None):
                from cloud_nte.game.agent.providers import AgentError, AgentProfileStore

                try:
                    agent_provider = AgentProfileStore(args.data_dir).get(args.agent)
                except AgentError as exc:
                    raise SystemExit(str(exc)) from None
            accounts = db.execute(
                "SELECT id, expected_uid, routine_config, week_settings FROM accounts "
                "WHERE enabled=1 AND auth_status='ready' AND (? IS NULL OR id=?)",
                (args.account_id, args.account_id),
            ).fetchall()
        if len(accounts) != 1:
            raise RuntimeError("Select one enabled, ready account using --account-id")
        account_id, identity, routine_config, week_settings = accounts[0]
        common = json.loads(week_settings or "{}").get("module_defaults", {})
        routine = json.loads(routine_config or "{}")
        routine["overworld_v2"] = {**common.get("overworld_v2", {}), **routine.get("overworld_v2", {})}
        command_file.write_text("", encoding="utf-8")
        with sqlite3.connect(
            f"file:{(args.data_dir / 'cloud-nte.db').as_posix()}?mode=ro", uri=True
        ) as db:
            pending = db.execute(
                "SELECT recovery FROM account_automation WHERE account_id=?", (account_id,)
            ).fetchone()
            if getattr(args, "read_only_entry", False) and pending and json.loads(pending[0] or "{}"):
                raise TaskError("readonly_recovery", "存在待恢复的编队，只读进场已停止")
            stored = db.execute("SELECT value FROM app_preferences WHERE key='diagnostics'").fetchone()
            prefs = DiagnosticPreferences.model_validate_json(stored[0]) if stored else DiagnosticPreferences()
        cache = InspectionCache(output, prefs.retention_days)
        await asyncio.to_thread(cache.trim)
        resources.callback(cache.close)
        async with BrowserSession(
            settings.chrome_path, args.data_dir / "profiles" / account_id, headless=not args.headed,
            fast_game_capture=not args.headed and settings.ocr_profile == "low_cpu",
        ) as browser, InspectionViewer(
            browser, output, control=control_window, open_window=args.open,
            web_origin=hosted.origin if hosted else None,
        ) as viewer:
            if hosted:
                hosted.attached(viewer)
            browser.inspection_viewer = viewer if viewer.enabled else None
            if viewer.control:
                viewer.control.storage = await asyncio.to_thread(cache.summary)
            if args.no_pointer_lock:
                await browser.context.add_init_script("""(() => {
                    const original = Element.prototype.requestPointerLock;
                    Element.prototype.requestPointerLock = function(...args) {
                        if (location.hostname === 'yh.wanmei.com') return Promise.resolve();
                        return original.apply(this, args);
                    };
                })()""")
            site = CloudSite(browser)
            vision = Vision(settings.runtime_dir, profile=settings.ocr_profile)
            write_stream = cache.log_writer("stream")
            stream_start = time.monotonic()

            def stream_event(kind, **details):
                write_stream({
                    "seconds": round(time.monotonic() - stream_start, 2),
                    "kind": kind,
                    **details,
                })

            def websocket_open(socket):
                # Transport lifecycle only: never save URL queries, headers,
                # websocket payloads, login fields or official console dumps.
                host = urlparse(socket.url).hostname
                stream_event("websocket_open", host=host)
                socket.on("close", lambda: stream_event("websocket_close", host=host))
                socket.on("socketerror", lambda _: stream_event("websocket_error", host=host))

            browser.page.on("websocket", websocket_open)
            browser.page.on("crash", lambda: stream_event("page_crash"))
            browser.page.on(
                "requestfailed",
                lambda req: stream_event(
                    "request_failed",
                    host=urlparse(req.url).hostname,
                    resource_type=req.resource_type,
                ),
            )

            timing = MonitorTiming(stream_event, origin=stream_start)

            async def monitor_stream():
                while True:
                    try:
                        status = await timing.evaluate(
                            lambda: browser.page.evaluate("""() => {
                          const v=document.querySelector('#gameVideo video'), q=v?.getVideoPlaybackQuality?.();
                          const popup=document.querySelector('.remind-popup');
                          const notice=popup?.getClientRects().length ? popup.querySelector('.scroll-panel')?.textContent || '' : '';
                          return {observer_wall_ms:Date.now(),observer_monotonic_ms:performance.now(),
                            online:navigator.onLine,visibility:document.visibilityState,
                            video:!!v,ready:v?.readyState,media_time:v?.currentTime,
                            frames:q?.totalVideoFrames,dropped:q?.droppedVideoFrames,
                            paused:v?.paused,video_error:v?.error?.code,
                            network_notice:/网络|连接|服务繁忙/.test(notice),
                            inactive_notice:/未操作|无操作|长时间/.test(notice),
                            conflict_notice:/其他设备|异地|顶号|重复登录/.test(notice),
                            duration_notice:/时长不足|时长已|时长耗尽/.test(notice),
                            notice_codes:notice.match(/[（(]([A-Z]\\d{1,5})[）)]/g)||[]};
                        }""")
                        )
                        stream_event("sample", **status)
                    except Exception:
                        stream_event("sample_unavailable")
                    await asyncio.sleep(2)

            viewer.log("诊断观看页已就绪，正在核对云游戏账号")
            await site.open()
            await site.require_identity(identity)
            balance = await site.ready_balance()
            timer, budget = inspection_budget(balance, args.seconds)
            deadline = time.monotonic() + budget
            viewer.deadline = None if timer is None else deadline
            if hosted:
                hosted.budget(timer)
            print(json.dumps({"balance": balance, "budget_seconds": timer, "cloud_cutoff_seconds": budget}), flush=True)

            def emit(message):
                viewer.log(message)
                print(json.dumps({"message": message}, ensure_ascii=True), flush=True)

            write_progress = cache.log_writer("progress")
            recording = None
            timing.start()
            monitoring = asyncio.create_task(monitor_stream())

            def record_progress(event):
                if event.get("type") == "reward_simulation":
                    viewer.mark_offer(event["details"].get("mock_click"))
                if event.get("type") in {"task_phase", "combat_event", "step_result", "reward_simulation", "reward_panel"}:
                    viewer.log(event.get("message") or (event.get("details") or {}).get("message"))
                elif event.get("type") == "combat_summary":
                    details = event.get("details") or {}
                    viewer.log(f"战斗统计　普攻 {details.get('attack_clicks', 0)} 次，"
                               f"技能 {details.get('skill_inputs', 0)} 次，换人 {details.get('switches_confirmed', 0)} 次"
                               + (f"，全队轮转 {details['party_rounds']} 轮" if "party_rounds" in details else ""))
                if event.get("type") not in {
                    "step_result",
                    "combat_summary",
                    "combat_input",
                    "combat_event",
                    "combat_recovery",
                    "reward_simulation",
                    "reward_panel",
                    "target_skipped",
                    "plan_fallback",
                    "task_phase",
                }:
                    return
                write_progress(event)
                print(json.dumps({"progress": event}, ensure_ascii=True), flush=True)

            ctx = inspection_context(
                settings,
                browser,
                identity,
                emit,
                record_progress,
                on_evidence=cache.remember,
                routine_config=routine,
                account_state={
                    "party_recovery": json.loads(pending[0]) if pending else {},
                    "volleyball_players": common.get("volleyball", {}).get("volleyball", {}).get("players", []),
                },
                _vision=vision,
            )

            async def snapshot(label, *, ocr=False, automatic=True):
                if not re.fullmatch(r"[a-z0-9_]{1,60}", label):
                    raise ValueError("Invalid capture label")
                await site.require_identity(identity)
                data = await browser.frames.capture(game_only=True)
                (output / f"{label}.png").write_bytes(data)
                if automatic:
                    cache.remember(f"{label}.png")
                frame = vision.decode(data)
                text_file = output / f"{label}.json"
                if ocr:
                    recognized = await asyncio.to_thread(vision.text, frame)
                    text_file.write_text(
                        json.dumps(recognized, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
                    if automatic:
                        cache.remember(text_file.name)
                else:
                    text_file.unlink(missing_ok=True)
                print(
                    json.dumps(
                        {
                            "capture": label,
                            "width": frame.shape[1],
                            "height": frame.shape[0],
                            "ocr": ocr,
                        }
                    ),
                    flush=True,
                )

            try:
                async with asyncio.timeout(max(0, deadline - time.monotonic())):
                    await site.enter_game(max(10, budget - 90), emit)
                    entry_scene = await enter_world(
                        ctx,
                        allow_cleared_weekly=args.interactive and args.skip_basics,
                        allow_detention=args.interactive and args.skip_basics,
                        read_only_entry=getattr(args, "read_only_entry", False),
                    )
                    if ctx.account_state.get("party_recovery"):
                        from cloud_nte.game.common.visual import VisualGame
                        from cloud_nte.game.inspection.actions import heist_probe

                        await heist_probe(VisualGame(ctx), {"restore_only": True})
                    await browser.page.evaluate("""() => {
                        window.__inspectionInput = [];
                        for (const type of ['mousedown','mouseup','mousemove']) {
                            document.addEventListener(type,e => {
                                window.__inspectionInput.push({type,target:e.target.id,
                                    x:e.clientX,y:e.clientY,ox:e.offsetX,oy:e.offsetY,
                                    dx:e.movementX,dy:e.movementY,locked:document.pointerLockElement?.id});
                                window.__inspectionInput = window.__inspectionInput.slice(-12);
                            },true);
                        }
                    }""")
                    await snapshot("world")
                    from cloud_nte.game.common.visual import VisualGame

                    parking = InspectionPause(VisualGame(ctx))
                    for key, label in (
                        ()
                        if args.skip_basics
                        else (
                            ("Escape", "phone"),
                            ("F1", "guide"),
                            ("c", "characters"),
                            ("F5", "city"),
                        )
                    ):
                        await browser.page.keyboard.press(key, delay=80)
                        await asyncio.sleep(2)
                        await snapshot(label)
                        await browser.page.keyboard.press("Escape", delay=80)
                        await asyncio.sleep(1)
                    if args.pause_on_ready and entry_scene not in {"cleared_weekly", "detention"}:
                        if getattr(args, "read_only_entry", False):
                            result = await parking.pause()
                        else:
                            result = await parking.interactive_start() if viewer.control else await parking.standby()
                        if result.get("scene") == "unconfirmed":
                            viewer.control.message = "未确认手机菜单，已释放键鼠。游戏仍在运行，请核对画面"
                            viewer.log(viewer.control.message, "warning")
                            await snapshot("inspection_unconfirmed")
                        else:
                            await snapshot("inspection_paused")
                    if not (args.interactive or control_window):
                        return
                    print("Inspection commands ready", flush=True)
                    consumed = 0
                    async def execute(command):
                        nonlocal parking, recording
                        kind = command["type"]
                        if kind not in {"quit", "action", "key", "text", "click", "hover",
                                        "wheel", "drag", "alt_click", "relative", "hold",
                                        "inspect_input", "record", "capture", "wait", "sequence"}:
                            print(json.dumps({"command_rejected": kind,
                                              "reason": "unsupported_type"}), flush=True)
                            return False
                        if kind == "action":
                            try:
                                source_checked = await asyncio.to_thread(preflight_reload)
                                viewer.source = {"ok": True, **source_checked}
                            except (SyntaxError, UnicodeError, OSError) as exc:
                                # A half-saved edit must leave the old modules,
                                # browser and safety watchdog intact. Repair
                                # the source, then issue the command again.
                                print(
                                    json.dumps(
                                        {
                                            "action": command.get("name"),
                                            "result": {
                                                "code": "inspection_reload_rejected",
                                                "browser_reused": True,
                                                "file": Path(
                                                    getattr(exc, "filename", "") or ""
                                                ).name,
                                                "line": getattr(exc, "lineno", None),
                                            },
                                        }
                                    ),
                                    flush=True,
                                )
                                file = Path(getattr(exc, "filename", "") or "").name
                                line = getattr(exc, "lineno", None)
                                viewer.source = {"ok": False, "file": file, "line": line}
                                viewer.log(f"语法检查失败 {file}:{line} · {getattr(exc, 'msg', exc)}", "error")
                                return False
                        readonly_action = kind == "action" and command.get("name") in {
                            "reload",
                            "session_status",
                            "auction_observe",
                            "reload_anomaly_chess",
                            "anomaly_chess_observe",
                            "capture_stability",
                            "combat_hud",
                            "audio_probe",
                            "combat_capture_probe",
                        }
                        if (
                            kind not in {"capture", "inspect_input", "record"}
                            and not readonly_action
                        ):
                            parking.disarm()
                        await site.require_identity(identity)
                        async def run_primitive(step_cmd: dict):
                            skind = step_cmd["type"]
                            if skind == "key":
                                key = step_cmd["key"]
                                if key not in {
                                    "Escape",
                                    "F1",
                                    "F2",
                                    "F3",
                                    "F4",
                                    "F5",
                                    "Space",
                                    "w",
                                    "a",
                                    "s",
                                    "d",
                                    "b",
                                    "c",
                                    "e",
                                    "f",
                                    "g",
                                    "j",
                                    "k",
                                    "l",
                                    "m",
                                    "q",
                                    "r",
                                    "t",
                                    "v",
                                    "x",
                                    "z",
                                    "Alt",
                                    "Tab",
                                    "1",
                                    "2",
                                    "3",
                                    "4",
                                    "ArrowUp",
                                    "ArrowDown",
                                    "ArrowLeft",
                                    "ArrowRight",
                                    "Enter",
                                }:
                                    raise ValueError(f"Unsupported inspection key: {key}")
                                await browser.page.keyboard.press(key, delay=80)
                            elif skind == "text":
                                value = step_cmd["text"]
                                if not isinstance(value, str) or not 1 <= len(value) <= 60:
                                    raise ValueError("Inspection text must contain 1–60 characters")
                                await browser.page.keyboard.insert_text(value)
                            elif skind in {"click", "hover"}:
                                x, y = float(step_cmd["x"]), float(step_cmd["y"])
                                if not 0 <= x <= 1 or not 0 <= y <= 1:
                                    raise ValueError("Click outside game surface")
                                bounds = await browser.page.locator(
                                    "#gameVideo video"
                                ).bounding_box()
                                px = bounds["x"] + bounds["width"] * x
                                py = bounds["y"] + bounds["height"] * y
                                await browser.page.mouse.move(px, py)
                                await asyncio.sleep(0.10)
                                if skind == "click":
                                    button = step_cmd.get("button", "left")
                                    if button not in {"left", "right", "middle"}:
                                        raise ValueError("Unsupported mouse button")
                                    await browser.page.mouse.click(px, py, delay=80, button=button)
                            elif skind == "wheel":
                                for _ in range(max(1, min(12, int(step_cmd.get("count", 1))))):
                                    await browser.page.mouse.wheel(
                                        0, max(-1500, min(1500, step_cmd["dy"]))
                                    )
                                    await asyncio.sleep(.08)
                            elif skind == "drag":
                                from cloud_nte.game.common.visual import VisualGame

                                await VisualGame(ctx).drag(
                                    tuple(step_cmd["start"]), tuple(step_cmd["end"])
                                )
                            elif skind == "alt_click":
                                from cloud_nte.game.common.visual import VisualGame

                                await browser.input.key_down("Alt")
                                try:
                                    await asyncio.sleep(0.15)
                                    await VisualGame(ctx).tap(
                                        float(step_cmd["x"]), float(step_cmd["y"])
                                    )
                                finally:
                                    await browser.input.key_up("Alt")
                            elif skind == "relative":
                                await browser.input.move_relative(step_cmd["dx"], step_cmd["dy"])
                            elif skind == "hold":
                                if step_cmd["key"] not in {"w", "a", "s", "d", "Shift", "Space", "e", "f"}:
                                    raise ValueError(f"Unsupported movement key: {step_cmd['key']}")
                                await browser.input.hold(
                                    step_cmd["key"], max(0.05, min(5.0, float(step_cmd["seconds"])))
                                )
                            elif skind == "wait":
                                await asyncio.sleep(max(0.05, min(30.0, float(step_cmd.get("seconds", 0.5)))))
                            else:
                                raise ValueError(f"Unsupported primitive command: {skind}")

                        primitive_kinds = {
                            "key", "text", "click", "hover", "wheel", "drag",
                            "alt_click", "relative", "hold", "wait",
                        }
                        if kind in primitive_kinds:
                            await run_primitive(command)
                        elif kind == "sequence" and command.get("demo") is True:
                            from cloud_nte.game.inspection.demo_recorder import replay_demo

                            await replay_demo(parking.game, command["steps"])
                        elif kind == "sequence":
                            sub_steps = command.get("steps")
                            if not isinstance(sub_steps, list) or not 1 <= len(sub_steps) <= 64:
                                raise ValueError("sequence 需要 1–64 个子步骤")
                            try:
                                for sub in sub_steps:
                                    if sub.get("type") not in primitive_kinds:
                                        raise ValueError(f"sequence 不支持的子步骤类型: {sub.get('type')}")
                                    await run_primitive(sub)
                            finally:
                                await browser.input.release()
                        elif kind == "inspect_input":
                            print(
                                json.dumps(
                                    await browser.page.evaluate("""() => ({
                                locked:document.pointerLockElement?.id,
                                focused:document.activeElement?.id,
                                video:document.querySelector('#gameVideo video')?.getBoundingClientRect().toJSON(),
                                input:document.getElementById('gamePlayLayer')?.getBoundingClientRect().toJSON()
                                ,events:window.__inspectionInput
                            })""")
                                ),
                                flush=True,
                            )
                        elif kind == "record":
                            from record_game_video import record_video

                            if recording is not None and not recording.done():
                                raise ValueError("A bounded recording is already running")
                            recording = asyncio.create_task(
                                record_video(
                                    browser,
                                    output,
                                    command["label"],
                                    min(60, max(1, command.get("seconds", 15))),
                                )
                            )
                        elif kind == "action":
                            reload(import_module("cloud_nte.game.modules.stamina.config"))
                            reload(import_module("cloud_nte.game.modules.stamina.catalog"))
                            reload(import_module("cloud_nte.planning.routine"))
                            from cloud_nte.game.common import visual
                            from cloud_nte.game.modules.daily import daily
                            from cloud_nte.game.modules.stamina import cultivation

                            for module in (visual, cultivation, daily):
                                reload(module)
                            for module_name in (
                                "modules.stamina.budget",
                                "modules.stamina.treasure",
                                "common.movement",
                                "modules.overworld.overworld_field",
                                "common.targets",
                                "modules.stamina.reward_navigation",
                                "modules.stamina.weekly_reward",
                                "modules.stamina.reward_panel",
                                "combat.combat_hud",
                                "combat.combat_capture",
                                "combat.combat_signals",
                                "combat.skill_mechanics",
                                "combat.mechanic_adapters",
                                "combat.encounter_state",
                                "combat.combat_observer",
                                "combat.rotation",
                                "combat.combat_resume",
                                "combat.combat_trace",
                                "combat.audio_dodge",
                                "combat.basic_attack",
                                "combat.continuous_combat",
                                "combat.automatic_combat",
                                "combat.combat",
                                "common.navigation",
                                "common.recovery",
                                "modules.stamina.planning",
                                "modules.stamina.availability",
                                "modules.stamina.hunter_rewards",
                                "modules.stamina.hunter_combat",
                                "modules.stamina.hunter",
                                "modules.stamina.weekly",
                                "modules.daily.pass_rewards",
                                "modules.stamina.farming",
                                "modules.stamina.task",
                                "modules.daily.house",
                                "modules.daily.fountain",
                                "modules.city.city",
                            ):
                                reload(import_module("cloud_nte.game." + module_name))
                            game = visual.VisualGame(ctx)
                            pause_module = reload(
                                import_module("cloud_nte.game.inspection.pause")
                            )
                            previous_parking = parking
                            parking = pause_module.InspectionPause(game)
                            viewer.game = visual.VisualGame(ctx)
                            if readonly_action:
                                parking.paused = previous_parking.paused
                                parking.world_reward = previous_parking.world_reward
                                parking.next_check = previous_parking.next_check
                            name = command["name"]
                            try:
                                if name == "reload":
                                    result = {
                                        "modules_reloaded": True,
                                        "browser_reused": True,
                                        **source_checked,
                                    }
                                elif name == "cultivation":
                                    result = asdict(await cultivation.read_cultivation(game))
                                elif name in {
                                    "coffee",
                                    "mail",
                                    "activity_rewards",
                                    "battle_pass",
                                }:
                                    result = asdict(await getattr(daily, name)(game))
                                elif name == "map":
                                    await game.ensure_map()
                                    viewer.log("已恢复大世界操作")
                                    result = {"map_ready": True}
                                elif name == "pause":
                                    parking.game = game
                                    result = await parking.standby(keep_reward=False)
                                elif name == "standby":
                                    result = await parking.standby()
                                elif name == "teleport_safe":
                                    from cloud_nte.game.common.recovery import teleport_nearby_tower

                                    await teleport_nearby_tower(game)
                                    result = await parking.standby(keep_reward=False)
                                elif name == "leave_domain":
                                    from cloud_nte.game.modules.stamina.farming import (
                                        abandon_domain,
                                    )

                                    await abandon_domain(game)
                                    result = {"map_ready": True}
                                elif name == "navigate_domain":
                                    from cloud_nte.game.common import navigation
                                    from cloud_nte.planning.routine import FarmTarget

                                    reload(navigation)
                                    result = await navigation.goto_domain(
                                        game, FarmTarget.model_validate(command["target"])
                                    )
                                elif name == "fight":
                                    from cloud_nte.game.combat import combat
                                    from cloud_nte.planning.routine import CombatConfig

                                    reload(combat)
                                    result = await combat.fight(
                                        game,
                                        CombatConfig.model_validate(command.get("config", {})),
                                    )
                                elif name == "combat_prepare":
                                    from cloud_nte.game.combat.automatic_combat import prepare
                                    from cloud_nte.planning.routine import CombatConfig

                                    await prepare(game, CombatConfig(), force=True)
                                    result = {"party": list(game.ctx.combat_party)}
                                elif name == "hunter_combat_probe":
                                    from cloud_nte.game.modules.stamina import (
                                        hunter_combat,
                                        hunter_rewards,
                                    )
                                    from cloud_nte.planning.routine import CombatConfig, FarmTarget

                                    reload(hunter_rewards)
                                    reload(hunter_combat)
                                    result = await hunter_combat.combat_probe(
                                        game,
                                        FarmTarget.model_validate(command["target"]),
                                        CombatConfig.model_validate(command.get("config", {})),
                                        open_reward=command.get("open_reward", False) is True,
                                    )
                                elif name == "hunter_reward_inspect":
                                    from cloud_nte.game.modules.stamina import hunter_rewards

                                    reload(hunter_rewards)
                                    result = await hunter_rewards.inspect_reward(game)
                                elif name == "combat_hud":
                                    module = reload(import_module("cloud_nte.game.combat.combat_hud"))
                                    result = asdict(await module.observe(game))
                                elif name == "combat_capture_probe":
                                    from cloud_nte.game.combat.combat_capture import benchmark

                                    result = await benchmark(
                                        game,
                                        seconds=max(3, min(30, command.get("seconds", 10))),
                                    )
                                elif name == "revive_party":
                                    from cloud_nte.game.common.navigation import goto_domain
                                    from cloud_nte.game.common.recovery import revive_party
                                    from cloud_nte.game.modules.stamina.farming import (
                                        abandon_domain,
                                    )
                                    from cloud_nte.planning.routine import FarmTarget

                                    await abandon_domain(game)
                                    target = FarmTarget.model_validate(command["target"])
                                    info = await goto_domain(game, target)
                                    result = await revive_party(game, target, info)
                                elif name == "domain":
                                    from cloud_nte.game.combat import combat
                                    from cloud_nte.game.combat.automatic_combat import prepare
                                    from cloud_nte.game.common import navigation
                                    from cloud_nte.game.modules.stamina import (
                                        reward_navigation as targets,
                                    )
                                    from cloud_nte.planning.routine import CombatConfig, FarmTarget

                                    for module in (targets, navigation, combat):
                                        reload(module)
                                    config = CombatConfig.model_validate(command.get("config", {}))
                                    info = await navigation.goto_domain(
                                        game, FarmTarget.model_validate(command["target"])
                                    )
                                    await prepare(game, config)
                                    await navigation.enter_domain(game, info)
                                    result = await combat.fight(game, config)
                                    await targets.approach_treasure(game)
                                    await game.press("f", settle=0.3)
                                    result["domain"] = info
                                    await game.capture_evidence("claim_dialog")
                                elif name == "treasure":
                                    from cloud_nte.game.modules.stamina import (
                                        reward_navigation as targets,
                                    )

                                    reload(targets)
                                    await targets.approach_treasure(game)
                                    await game.press("f", settle=0.3)
                                    result = {"interaction": True}
                                elif name == "free_track":
                                    from cloud_nte.game.modules.daily.pass_rewards import free_track

                                    result = await free_track(game)
                                elif name == "stamina":
                                    from cloud_nte.game.modules.stamina.farming import (
                                        stamina_operation,
                                    )
                                    from cloud_nte.planning.routine import RoutineConfig

                                    result = await stamina_operation(
                                        game,
                                        RoutineConfig.model_validate(command.get("config", {})),
                                    )
                                elif name == "weekly_allowance":
                                    from cloud_nte.game.modules.stamina.weekly import read_allowance

                                    result = {"remaining": await read_allowance(game)}
                                elif name == "weekly_combat_probe":
                                    from cloud_nte.game.modules.stamina.weekly import combat_probe
                                    from cloud_nte.planning.routine import FarmTarget, RoutineConfig

                                    result = await combat_probe(
                                        game,
                                        FarmTarget.model_validate(command["target"]),
                                        RoutineConfig.model_validate(command.get("config", {})),
                                    )
                                elif name == "weekly_entry":
                                    from cloud_nte.game.common.navigation import goto_domain
                                    from cloud_nte.game.modules.stamina.weekly import (
                                        open_entry,
                                        read_allowance,
                                    )
                                    from cloud_nte.planning.routine import FarmTarget

                                    remaining = await read_allowance(game)
                                    info = await goto_domain(
                                        game, FarmTarget.model_validate(command["target"])
                                    )
                                    await open_entry(
                                        game, info, remaining, allow_zero=remaining == 0
                                    )
                                    result = {"remaining": remaining, "entry": info}
                                elif name == "house_panel":
                                    await daily.open_city(game)
                                    hit = await game.wait_text("房产", contains=True)
                                    await game.tap(hit.x, hit.y + 0.045, settle=2)
                                    result = {
                                        "visible_text": [
                                            hit.text for hit in await game.texts(fresh=True)
                                        ]
                                    }
                                elif name == "furniture":
                                    reload(import_module("cloud_nte.game.modules.daily.mammon"))
                                    from cloud_nte.game.modules.daily.house import furniture

                                    result = asdict(await furniture(game))
                                elif name == "owner_open":
                                    from cloud_nte.game.modules.city import city

                                    reload(city)
                                    result = await city.open_owner_selection(game)
                                elif name == "owner_zero_round":
                                    from cloud_nte.game.modules.city import city

                                    reload(city)
                                    await city.open_owner_selection(game)
                                    before = await city.read_vitality(game)
                                    if before != 0:
                                        raise TaskError(
                                            "probe_requires_zero",
                                            "此诊断只允许在都市活力为 0 时运行",
                                        )
                                    await city.select_owner_stage(game)
                                    result = await city.owner_round(game, before)
                                elif name == "fountain_approach":
                                    from cloud_nte.game.modules.daily import fountain

                                    reload(fountain)
                                    result = await fountain.approach_fountain(game)
                                elif name == "fountain_finish_route":
                                    from cloud_nte.game.modules.daily import fountain

                                    reload(fountain)
                                    await fountain.walk_to(
                                        game,
                                        "minimap_fountain",
                                        fountain.FOUNTAIN_APPROACH,
                                        "w",
                                        motion_limit=30,
                                        arrival_radius=108,
                                    )
                                    result = await fountain.approach_fountain(game)
                                elif name in {
                                    "fountain",
                                    "fountain_open",
                                    "gift_scan",
                                    "gifts",
                                    "city_vitality",
                                    "volleyball",
                                    "volleyball_open",
                                }:
                                    from cloud_nte.planning.routine import RoutineConfig

                                    module_name = {
                                        "fountain": "modules.daily.fountain",
                                        "fountain_open": "modules.daily.fountain",
                                        "gift_scan": "modules.gifts.gifts",
                                        "gifts": "modules.gifts.gifts",
                                        "city_vitality": "modules.city.city",
                                        "volleyball": "modules.volleyball.task",
                                        "volleyball_open": "modules.volleyball.task",
                                    }[name]
                                    module = reload(
                                        import_module("cloud_nte.game." + module_name)
                                    )
                                    result = await getattr(module, name)(
                                        game,
                                        RoutineConfig.model_validate(command.get("config", {})),
                                    )
                                    if hasattr(result, "__dataclass_fields__"):
                                        result = asdict(result)
                                else:
                                    module = reload(
                                        import_module("cloud_nte.game.inspection.actions")
                                    )
                                    result = await module.dispatch(game, command)
                            except TaskError as exc:
                                if (
                                    exc.status == "waiting_login"
                                    or exc.code
                                    in {
                                        "no_video",
                                        "browser_page_crashed",
                                        "browser_disconnected",
                                        "video_stalled",
                                        "video_layout_unstable",
                                        "provider_network_error",
                                        "network_offline",
                                        "overworld_retreat_unconfirmed",
                                    }
                                    or name in {"pause", "standby", "teleport_safe"}
                                    or exc.code.startswith("inspection_")
                                ):
                                    # Never leave a live character unattended
                                    # after an unconfirmed pause. The outer
                                    # finally releases inputs and exits cloud.
                                    raise
                                result = {
                                    "code": exc.code,
                                    "message": exc.message,
                                    "details": exc.details,
                                }
                            except ValueError as exc:
                                # An invalid developer command must not close the
                                # persistent inspection browser/account session.
                                result = {
                                    "code": "invalid_inspection_command",
                                    "message": str(exc),
                                }
                            (output / f"{name}_result.json").write_text(
                                json.dumps(result, ensure_ascii=False, default=str),
                                encoding="utf-8",
                            )
                            summary = result
                            if isinstance(result, dict) and isinstance(
                                result.get("gifts"), list
                            ):
                                summary = {
                                    **result,
                                    "gifts": [
                                        {
                                            key: value
                                            for key, value in item.items()
                                            if key != "template_png"
                                        }
                                        for item in result["gifts"]
                                    ],
                                }
                            print(
                                json.dumps(
                                    {"action": name, "result": summary},
                                    ensure_ascii=True,
                                    default=str,
                                ),
                                flush=True,
                            )
                        elif kind != "capture":
                            raise ValueError("Unsupported inspection command")
                        park_after = kind == "action" and (
                            command.get("pause_after")
                            or (
                                name == "hunter_combat_probe"
                                and not command.get("open_reward")
                                and isinstance(result, dict)
                                and result.get("combat", {}).get("cleared")
                            )
                            or (
                                isinstance(result, dict)
                                and result.get("code")
                                and not command.get("resume_hunter_reward")
                                and name
                                in {
                                    "fight",
                                    "domain",
                                    "hunter_combat_probe",
                                    "hunter_reward_inspect",
                                    "weekly_combat_probe",
                                    "acceptance_probe",
                                }
                            )
                        )
                        if park_after:
                            parking.game = game
                            parked = await parking.standby()
                            print(json.dumps(parked), flush=True)
                        default_wait = 0.15 if kind in (primitive_kinds | {"sequence"}) else 2
                        default_snap = kind not in (primitive_kinds | {"sequence"})
                        await asyncio.sleep(max(0.05, min(10, command.get("wait", default_wait))))
                        if command.get("snapshot", default_snap):
                            await snapshot(
                                command.get("label", f"command_{consumed}"),
                                ocr=command.get("ocr", False) is True,
                                automatic="label" not in command,
                            )
                        if park_after:
                            await snapshot("inspection_paused")

                        return kind != "action" or not isinstance(result, dict) or not (result.get("code") or result.get("status") == "failed")

                    control = viewer.control
                    if control:
                        from cloud_nte.game.modules.overworld_v2.recording import CampRecorder

                        control.recorder = CampRecorder(parking.game)
                        def discard_file_queue():
                            nonlocal consumed
                            consumed = len(command_file.read_text(encoding="utf-8-sig").splitlines())
                            parking.disarm()
                            viewer.log("自动编排已暂停，正在释放键鼠")
                        control.on_take = discard_file_queue
                        control.parked_in_menu = lambda: parking.paused and not parking.world_reward
                        control.agent_session.on_input = lambda: parking.disarm()
                        if agent_provider:
                            control.agent_provider = agent_provider
                        # Analysis owns its frame cache and cannot replace the task's current frame.
                        viewer.game = VisualGame(ctx)

                        async def capture_demo_frame():
                            async with browser.frames._game_capture_lock:
                                fast = await browser.frames._fast_video_frame()
                                if fast is not None:
                                    return fast
                            return await browser.frames.capture(
                                game_only=True, max_game_capture_attempts=1
                            )

                        control.capture_frame = capture_demo_frame
                        if viewer.window:
                            async def stop_on_close(_):
                                await control.stop()
                            viewer.window.page.on("close", stop_on_close)
                        control.ready = True
                        if hosted:
                            hosted.ready()

                    def discard_agent_queue():
                        nonlocal consumed
                        lines = command_file.read_text(encoding="utf-8-sig").splitlines()
                        for line in lines[consumed:]:
                            try:
                                event = json.loads(line)
                            except ValueError:
                                continue
                            if isinstance(event, dict) and event.get("type") == "quit":
                                control.quit_requested = True
                        consumed = len(lines)

                    async def controlled(coro, label, *, checking_idle=False):
                        task = control.start_step(coro, label, checking_idle=checking_idle)
                        try:
                            if control.agent_request:
                                # The harness may stop a run, but cannot queue extra inputs
                                # behind a model call or a human handover.
                                while not task.done():
                                    discard_agent_queue()
                                    if control.quit_requested:
                                        task.cancel()
                                        break
                                    await asyncio.wait({task}, timeout=.25)
                            return await task
                        except asyncio.CancelledError:
                            # Cancellation of the command is expected during handover.
                            if asyncio.current_task().cancelling():
                                raise
                            return False
                        finally:
                            if not task.done():
                                task.cancel()
                                await asyncio.gather(task, return_exceptions=True)
                            control.complete(task)

                    while time.monotonic() < deadline:
                        lines = command_file.read_text(encoding="utf-8-sig").splitlines()
                        if (control and control.quit_requested) or (viewer.window and viewer.window.page.is_closed()):
                            return
                        if control and control.active:
                            if any(json.loads(line).get("type") == "quit" for line in lines[consumed:]):
                                return
                            consumed = len(lines)
                            await control.expire()
                            await asyncio.sleep(.05)
                            continue
                        if control and control.returned:
                            consumed = len(lines)
                            control.ready = False
                            await browser.input.release()
                            await snapshot("inspection_handoff")
                            control.returned = False
                            control.ready = True
                            viewer.log("已交还控制，已保存当前画面，可选择步骤续跑")
                        if control and control.agent_request:
                            from cloud_nte.game.agent.model import ChatRequest
                            from cloud_nte.game.agent.runtime import run_agent

                            request = control.agent_request
                            try:
                                if isinstance(request, ChatRequest):
                                    reason = await controlled(
                                        control.agent_session.run(parking.game, request), '游戏 Agent',
                                    )
                                elif parking.paused:
                                    reason = "请先接管并回到大世界或对白，交还后再启动"
                                else:
                                    reason = await controlled(
                                        run_agent(parking.game, control.agent_provider, request,
                                                  lambda message: viewer.log(f"Agent · {message}")),
                                        "剧情与跑图 Agent",
                                    )
                                if reason:
                                    control.message = f"Agent 停止 · {reason}"
                                    viewer.log(control.message)
                            finally:
                                control.agent_request = None
                                control.running = False
                                control.notify()
                                discard_agent_queue()
                            continue
                        scheduled = control and control.running
                        if scheduled:
                            command = control.steps[control.index]
                        elif consumed < len(lines):
                            line = lines[consumed]
                            consumed += 1
                            try:
                                command = json.loads(line)
                                if not isinstance(command, dict) or "type" not in command:
                                    raise ValueError("命令需要 type")
                            except ValueError as exc:
                                viewer.log(f"命令格式错误 {exc}")
                                continue
                        else:
                            if control:
                                if parking.paused and time.monotonic() >= parking.next_check:
                                    await controlled(parking.check_idle(), "检查停留画面", checking_idle=True)
                            else:
                                await parking.check_idle()
                            await asyncio.sleep(.1 if control else .5)
                            continue
                        if command["type"] == "quit":
                            return
                        label = command.get("name", command["type"])
                        if control:
                            viewer.log(f"执行步骤 {label}")
                            try:
                                ok = await controlled(execute(command), label)
                            except (ValueError, KeyError, ImportError, AttributeError, TypeError) as exc:
                                await browser.input.release()
                                viewer.log(f"步骤失败 {label} · {exc}")
                                ok = False
                            if scheduled:
                                if ok:
                                    control.index += 1
                                control.running = bool(ok and control.running and control.index < len(control.steps))
                                if control.running and control.steps[control.index].get('breakpoint'):
                                    control.running = False
                                    control.paused_step = control.index
                                    control.message = f"断点 · 已停在第 {control.index + 1} 步之前"
                                    viewer.log(control.message)
                                elif not control.running and not control.active:
                                    control.message = "编排已完成" if ok else f"已停在 {label}"
                                    viewer.log(control.message, 'info' if ok else 'warning')
                                control.notify()
                        else:
                            await execute(command)
            except TimeoutError:
                print("Inspection time budget reached", flush=True)
            except Exception:
                try:
                    await browser.page.screenshot(path=str(output / "inspection_browser_error.png"))
                    cache.remember("inspection_browser_error.png")
                except Exception:
                    pass
                raise
            finally:
                if hosted:
                    hosted.finishing = True
                if viewer.control:
                    await viewer.control.stop()
                stream_event("inspection_cleanup")
                monitoring.cancel()
                await asyncio.gather(monitoring, return_exceptions=True)
                await timing.close()
                if recording is not None:
                    recording.cancel()
                    await asyncio.gather(recording, return_exceptions=True)
                await browser.input.release()
                await site.exit_game()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="异环本机诊断台 · 默认安全观看，按需接管")
    parser.add_argument("--data-dir", type=Path, default=Path(".data"))
    parser.add_argument("--account-id", help="选择已登录且启用的账号")
    parser.add_argument(
        "--retry-account-in-use",
        action="store_true",
        help="仅指定账号在明确被顶号后等 10 分钟再登录，返回诊断台等待核账，不重放命令",
    )
    parser.add_argument("--seconds", type=int, help="会话上限（秒），默认不限时，仍受可用云时长限制")
    parser.add_argument("--open", action=argparse.BooleanOptionalAction, default=True,
                        help="自动打开诊断窗口；无桌面或 Compose 请加 --no-open")
    parser.add_argument("--pause-on-ready", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--read-only-entry", action="store_true",
                        help="进场不处理登录奖励或编队恢复，不自动传送脱战；不限制之后手动提交的命令")
    parser.add_argument("--skip-basics", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--interactive", action="store_true", default=True, help="兼容参数，已默认启用")
    parser.add_argument("--headed", action="store_true", help="同时显示原始游戏浏览器")
    parser.add_argument("--view-only", action="store_true", help="仅创建旁观链接，禁用控制服务")
    parser.add_argument("--viewer-url-only", action="store_true", help="等同 --view-only --no-open")
    parser.add_argument("--control", action="store_true", help="兼容参数，已默认启用")
    parser.add_argument("--control-url-only", action="store_true", help="等同 --no-open")
    parser.add_argument("--no-pointer-lock", action="store_true")
    parser.add_argument("--agent", nargs="?", const="env", choices=("env", "settings"),
                        help="预选模型配置来源，亦可在诊断台内启用")
    args = parser.parse_args(argv)
    if args.retry_account_in_use and not args.account_id:
        parser.error("--retry-account-in-use 需要明确指定 --account-id")
    if args.seconds is not None and args.seconds < 1:
        parser.error("--seconds 需为正整数，不限时请省略该选项")
    args.view_only |= args.viewer_url_only
    if args.view_only and (args.control or args.control_url_only or args.agent):
        parser.error("只读模式不可启用手动控制或 Agent")
    args.control = not args.view_only
    args.open = args.open and not (args.viewer_url_only or args.control_url_only)
    return args


async def inspect_with_relogin(args):
    """Only a supervised, explicitly selected account may opt in. Never replay a step."""
    from copy import copy

    deadline = time.monotonic() + args.seconds if args.seconds else None
    attempt = copy(args)
    while True:
        try:
            return await inspect(attempt)
        except TaskError as exc:
            if not args.retry_account_in_use or exc.code != "account_in_use":
                raise
            # inspect() has already released input, closed the browser and left
            # the account lock. A new session must pass the normal checks again.
            if deadline is not None and deadline - time.monotonic() <= 600:
                raise
            print("account_in_use · 已退出，等待 600 秒后重新登录，旧步骤不会重放", flush=True)
            await asyncio.sleep(600)
            if deadline is not None:
                attempt.seconds = int(deadline - time.monotonic())
                if attempt.seconds <= 0:
                    raise


def main(argv=None):
    args = parse_args(argv)
    try:
        asyncio.run(inspect_with_relogin(args))
    except Timeout as exc:
        raise SystemExit(f"数据目录正在使用（{exc.lock_file}）。请先核对任务，停止管理服务或已有诊断台；不要删除锁文件。") from None


if __name__ == "__main__":
    main()
