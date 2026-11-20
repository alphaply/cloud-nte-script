"""Bounded developer inspection of an authenticated game, with exclusive local ownership.

Stop the native controller first. This helper shares its account profile and never handles
login challenges. Commands are JSON lines in the ignored data directory, not arbitrary code.
"""

import argparse
import asyncio
import json
import re
import sqlite3
import time
from dataclasses import asdict
from importlib import import_module, reload
from pathlib import Path
from urllib.parse import urlparse

from filelock import FileLock

from cloud_nte.browser import BrowserSession, CloudSite, TaskError
from cloud_nte.config import Settings
from cloud_nte.game.inspection_actions import preflight_reload
from cloud_nte.game.inspection_pause import InspectionPause
from cloud_nte.game.inspection_stream import MonitorTiming
from cloud_nte.game.inspection_viewer import InspectionViewer
from cloud_nte.tasks import TaskContext, available_budget, enter_world
from cloud_nte.vision import Vision


async def inspect(args):
    control_window = getattr(args, "control", False)
    settings = Settings(data_dir=args.data_dir)
    output = args.data_dir / "game-inspection"
    output.mkdir(parents=True, exist_ok=True)
    command_file = output / "commands.jsonl"
    command_file.write_text("", encoding="utf-8")
    with FileLock(str(args.data_dir / ".controller.lock"), timeout=0):
        with sqlite3.connect(
            f"file:{(args.data_dir / 'cloud-nte.db').as_posix()}?mode=ro", uri=True
        ) as db:
            accounts = db.execute(
                "SELECT id, expected_uid, routine_config FROM accounts "
                "WHERE enabled=1 AND auth_status='ready'"
            ).fetchall()
        if len(accounts) != 1:
            raise RuntimeError("Inspection requires exactly one ready account")
        account_id, identity, routine_config = accounts[0]
        with sqlite3.connect(
            f"file:{(args.data_dir / 'cloud-nte.db').as_posix()}?mode=ro", uri=True
        ) as db:
            pending = db.execute(
                "SELECT recovery FROM account_automation WHERE account_id=?", (account_id,)
            ).fetchone()
        async with BrowserSession(
            settings.chrome_path, args.data_dir / "profiles" / account_id, headless=not args.headed
        ) as browser, InspectionViewer(
            browser, output, enabled=getattr(args, "view_only", False) or control_window, control=control_window
        ) as viewer:
            if args.no_pointer_lock:
                await browser.context.add_init_script("""(() => {
                    const original = Element.prototype.requestPointerLock;
                    Element.prototype.requestPointerLock = function(...args) {
                        if (location.hostname === 'yh.wanmei.com') return Promise.resolve();
                        return original.apply(this, args);
                    };
                })()""")
            site = CloudSite(browser)
            vision = Vision(settings.runtime_dir)
            stream_file = output / f"stream-{time.time_ns()}.jsonl"
            stream_start = time.monotonic()

            def stream_event(kind, **details):
                with stream_file.open("a", encoding="utf-8") as handle:
                    handle.write(
                        json.dumps(
                            {
                                "seconds": round(time.monotonic() - stream_start, 2),
                                "kind": kind,
                                **details,
                            }
                        )
                        + "\n"
                    )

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
            budget = available_budget(balance, args.seconds, False)
            print(json.dumps({"balance": balance, "budget_seconds": budget}), flush=True)

            def emit(message):
                viewer.log(message)
                print(json.dumps({"message": message}, ensure_ascii=True), flush=True)

            progress_file = output / f"progress-{time.time_ns()}.jsonl"
            recording = None
            timing.start()
            monitoring = asyncio.create_task(monitor_stream())

            def record_progress(event):
                if event.get("type") in {"task_phase", "combat_event", "step_result"}:
                    viewer.log(event.get("message") or (event.get("details") or {}).get("message"))
                elif event.get("type") == "combat_summary":
                    details = event.get("details") or {}
                    viewer.log(f"战斗统计　普攻 {details.get('attack_clicks', 0)} 次，"
                               f"技能 {details.get('skill_inputs', 0)} 次，换人 {details.get('switches_confirmed', 0)} 次"
                               + (f"，全队轮转 {details['party_rounds']} 轮" if "party_rounds" in details else ""))
                if event.get("type") not in {
                    "step_result",
                    "combat_summary",
                    "combat_event",
                    "combat_recovery",
                    "target_skipped",
                    "plan_fallback",
                    "task_phase",
                }:
                    return
                with progress_file.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(event, ensure_ascii=False) + "\n")
                print(json.dumps({"progress": event}, ensure_ascii=True), flush=True)

            ctx = TaskContext(
                browser,
                identity,
                emit,
                record_progress,
                artifact_dir=output,
                run_id="inspection",
                routine_config=json.loads(routine_config or "{}"),
                account_state={"party_recovery": json.loads(pending[0]) if pending else {}},
                _vision=vision,
            )

            async def snapshot(label, *, ocr=False):
                if not re.fullmatch(r"[a-z0-9_]{1,60}", label):
                    raise ValueError("Invalid capture label")
                await site.require_identity(identity)
                data = await browser.frames.capture(game_only=True)
                (output / f"{label}.png").write_bytes(data)
                frame = vision.decode(data)
                text_file = output / f"{label}.json"
                if ocr:
                    recognized = await asyncio.to_thread(vision.text, frame)
                    text_file.write_text(
                        json.dumps(recognized, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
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
                async with asyncio.timeout(budget):
                    await site.enter_game(max(10, budget - 90), emit)
                    await enter_world(ctx)
                    if ctx.account_state.get("party_recovery"):
                        from cloud_nte.game.inspection_actions import heist_probe
                        from cloud_nte.game.visual import VisualGame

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
                    from cloud_nte.game.visual import VisualGame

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
                    if args.pause_on_ready:
                        await parking.standby()
                        await snapshot("inspection_paused")
                    if not (args.interactive or control_window):
                        return
                    print("Inspection commands ready", flush=True)
                    consumed = 0
                    deadline = time.monotonic() + budget
                    while time.monotonic() < deadline:
                        lines = command_file.read_text(encoding="utf-8-sig").splitlines()
                        control = viewer.control
                        if control and (control.quit_requested or viewer.window.page.is_closed()):
                            return
                        if control and control.active:
                            parking.disarm()
                            for line in lines[consumed:]:
                                if json.loads(line)["type"] == "quit":
                                    return
                                print(json.dumps({"command_rejected": "manual_control"}), flush=True)
                                consumed += 1
                            await control.expire()
                            await asyncio.sleep(.05)
                            continue
                        if control and control.returned:
                            # Reconfirm the scene before resuming automatic input.
                            control.returned = False
                            await parking.standby()
                        for line in lines[consumed:]:
                            command = json.loads(line)
                            kind = command["type"]
                            if kind not in {"quit", "action", "key", "text", "click", "hover",
                                            "wheel", "drag", "alt_click", "relative", "hold",
                                            "inspect_input", "record", "capture"}:
                                print(json.dumps({"command_rejected": kind,
                                                  "reason": "unsupported_type"}), flush=True)
                                consumed += 1
                                continue
                            if kind == "quit":
                                return
                            if kind == "action":
                                try:
                                    source_checked = preflight_reload()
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
                                    consumed += 1
                                    continue
                            readonly_action = kind == "action" and command.get("name") in {
                                "reload",
                                "session_status",
                                "capture_stability",
                                "combat_hud",
                                "combat_capture_probe",
                            }
                            if (
                                kind not in {"capture", "inspect_input", "record"}
                                and not readonly_action
                            ):
                                parking.disarm()
                            await site.require_identity(identity)
                            if kind == "key":
                                key = command["key"]
                                if key not in {
                                    "Escape",
                                    "F1",
                                    "F2",
                                    "F3",
                                    "F4",
                                    "F5",
                                    "c",
                                    "m",
                                    "l",
                                    "f",
                                    "Alt",
                                    "Tab",
                                    "1",
                                    "2",
                                    "3",
                                    "4",
                                    "e",
                                    "q",
                                    "r",
                                    "x",
                                    "ArrowUp",
                                    "ArrowDown",
                                    "ArrowLeft",
                                    "ArrowRight",
                                    "Enter",
                                }:
                                    raise ValueError("Unsupported inspection key")
                                await browser.page.keyboard.press(key, delay=80)
                            elif kind == "text":
                                value = command["text"]
                                if not isinstance(value, str) or not 1 <= len(value) <= 60:
                                    raise ValueError("Inspection text must contain 1–60 characters")
                                await browser.page.keyboard.insert_text(value)
                            elif kind in {"click", "hover"}:
                                x, y = float(command["x"]), float(command["y"])
                                if not 0 <= x <= 1 or not 0 <= y <= 1:
                                    raise ValueError("Click outside game surface")
                                bounds = await browser.page.locator(
                                    "#gameVideo video"
                                ).bounding_box()
                                px = bounds["x"] + bounds["width"] * x
                                py = bounds["y"] + bounds["height"] * y
                                await browser.page.mouse.move(px, py)
                                await asyncio.sleep(0.15)
                                if kind == "click":
                                    button = command.get("button", "left")
                                    if button not in {"left", "right", "middle"}:
                                        raise ValueError("Unsupported mouse button")
                                    await browser.page.mouse.click(px, py, delay=80, button=button)
                            elif kind == "wheel":
                                for _ in range(max(1, min(12, int(command.get("count", 1))))):
                                    await browser.page.mouse.wheel(
                                        0, max(-1500, min(1500, command["dy"]))
                                    )
                                    await asyncio.sleep(.08)
                            elif kind == "drag":
                                from cloud_nte.game.visual import VisualGame

                                await VisualGame(ctx).drag(
                                    tuple(command["start"]), tuple(command["end"])
                                )
                            elif kind == "alt_click":
                                from cloud_nte.game.visual import VisualGame

                                await browser.input.key_down("Alt")
                                try:
                                    await asyncio.sleep(0.2)
                                    await VisualGame(ctx).tap(
                                        float(command["x"]), float(command["y"])
                                    )
                                finally:
                                    await browser.input.key_up("Alt")
                            elif kind == "relative":
                                await browser.input.move_relative(command["dx"], command["dy"])
                            elif kind == "hold":
                                if command["key"] not in {"w", "a", "s", "d", "Shift"}:
                                    raise ValueError("Unsupported movement key")
                                await browser.input.hold(
                                    command["key"], max(0.05, min(2, command["seconds"]))
                                )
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
                                reload(import_module("cloud_nte.routine"))
                                from cloud_nte.game import cultivation, daily, visual

                                for module in (visual, cultivation, daily):
                                    reload(module)
                                for module_name in (
                                    "budget",
                                    "treasure",
                                    "targets",
                                    "combat_hud",
                                    "combat_capture",
                                    "combat_signals",
                                    "skill_mechanics",
                                    "mechanic_adapters",
                                    "encounter_state",
                                    "combat_observer",
                                    "rotation",
                                    "combat_resume",
                                    "continuous_combat",
                                    "automatic_combat",
                                    "combat",
                                    "navigation",
                                    "recovery",
                                    "weekly",
                                    "pass_rewards",
                                    "farming",
                                    "house",
                                    "fountain",
                                    "city",
                                ):
                                    reload(import_module("cloud_nte.game." + module_name))
                                game = visual.VisualGame(ctx)
                                pause_module = reload(
                                    import_module("cloud_nte.game.inspection_pause")
                                )
                                previous_parking = parking
                                parking = pause_module.InspectionPause(game)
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
                                        from cloud_nte.game.recovery import teleport_nearby_tower

                                        await teleport_nearby_tower(game)
                                        result = await parking.standby(keep_reward=False)
                                    elif name == "leave_domain":
                                        from cloud_nte.game.farming import abandon_domain

                                        await abandon_domain(game)
                                        result = {"map_ready": True}
                                    elif name == "navigate_domain":
                                        from cloud_nte.game import navigation
                                        from cloud_nte.routine import FarmTarget

                                        reload(navigation)
                                        result = await navigation.goto_domain(
                                            game, FarmTarget.model_validate(command["target"])
                                        )
                                    elif name == "fight":
                                        from cloud_nte.game import combat
                                        from cloud_nte.routine import CombatConfig

                                        reload(combat)
                                        result = await combat.fight(
                                            game,
                                            CombatConfig.model_validate(command.get("config", {})),
                                        )
                                    elif name == "combat_prepare":
                                        from cloud_nte.game.automatic_combat import prepare
                                        from cloud_nte.routine import CombatConfig

                                        await prepare(game, CombatConfig(), force=True)
                                        result = {"party": list(game.ctx.combat_party)}
                                    elif name == "hunter_combat_probe":
                                        from cloud_nte.game import hunter_combat, hunter_rewards
                                        from cloud_nte.routine import CombatConfig, FarmTarget

                                        reload(hunter_rewards)
                                        reload(hunter_combat)
                                        result = await hunter_combat.combat_probe(
                                            game,
                                            FarmTarget.model_validate(command["target"]),
                                            CombatConfig.model_validate(command.get("config", {})),
                                            open_reward=command.get("open_reward", False) is True,
                                        )
                                    elif name == "hunter_reward_inspect":
                                        from cloud_nte.game import hunter_rewards

                                        reload(hunter_rewards)
                                        result = await hunter_rewards.inspect_reward(game)
                                    elif name == "combat_hud":
                                        module = reload(import_module("cloud_nte.game.combat_hud"))
                                        result = asdict(await module.observe(game))
                                    elif name == "combat_capture_probe":
                                        from cloud_nte.game.combat_capture import benchmark

                                        result = await benchmark(
                                            game,
                                            seconds=max(3, min(30, command.get("seconds", 10))),
                                        )
                                    elif name == "revive_party":
                                        from cloud_nte.game.farming import abandon_domain
                                        from cloud_nte.game.navigation import goto_domain
                                        from cloud_nte.game.recovery import revive_party
                                        from cloud_nte.routine import FarmTarget

                                        await abandon_domain(game)
                                        target = FarmTarget.model_validate(command["target"])
                                        info = await goto_domain(game, target)
                                        result = await revive_party(game, target, info)
                                    elif name == "domain":
                                        from cloud_nte.game import combat, navigation, targets
                                        from cloud_nte.game.automatic_combat import prepare
                                        from cloud_nte.routine import CombatConfig, FarmTarget

                                        for module in (targets, navigation, combat):
                                            reload(module)
                                        await prepare(
                                            game,
                                            CombatConfig.model_validate(command.get("config", {})),
                                        )
                                        info = await navigation.goto_domain(
                                            game, FarmTarget.model_validate(command["target"])
                                        )
                                        await navigation.enter_domain(game, info)
                                        result = await combat.fight(
                                            game,
                                            CombatConfig.model_validate(command.get("config", {})),
                                        )
                                        await targets.approach_treasure(game)
                                        await game.press("f", settle=0.3)
                                        result["domain"] = info
                                        await game.capture_evidence("claim_dialog")
                                    elif name == "treasure":
                                        from cloud_nte.game import targets

                                        reload(targets)
                                        await targets.approach_treasure(game)
                                        await game.press("f", settle=0.3)
                                        result = {"interaction": True}
                                    elif name == "free_track":
                                        from cloud_nte.game.pass_rewards import free_track

                                        result = await free_track(game)
                                    elif name == "stamina":
                                        from cloud_nte.game.farming import stamina_operation
                                        from cloud_nte.routine import RoutineConfig

                                        result = await stamina_operation(
                                            game,
                                            RoutineConfig.model_validate(command.get("config", {})),
                                        )
                                    elif name == "weekly_allowance":
                                        from cloud_nte.game.weekly import read_allowance

                                        result = {"remaining": await read_allowance(game)}
                                    elif name == "weekly_combat_probe":
                                        from cloud_nte.game.weekly import combat_probe
                                        from cloud_nte.routine import FarmTarget, RoutineConfig

                                        result = await combat_probe(
                                            game,
                                            FarmTarget.model_validate(command["target"]),
                                            RoutineConfig.model_validate(command.get("config", {})),
                                        )
                                    elif name == "weekly_entry":
                                        from cloud_nte.game.navigation import goto_domain
                                        from cloud_nte.game.weekly import open_entry, read_allowance
                                        from cloud_nte.routine import FarmTarget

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
                                        from cloud_nte.game.house import furniture

                                        result = asdict(await furniture(game))
                                    elif name == "owner_open":
                                        from cloud_nte.game import city

                                        reload(city)
                                        result = await city.open_owner_selection(game)
                                    elif name == "owner_zero_round":
                                        from cloud_nte.game import city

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
                                        from cloud_nte.game import fountain

                                        reload(fountain)
                                        result = await fountain.approach_fountain(game)
                                    elif name == "fountain_finish_route":
                                        from cloud_nte.game import fountain

                                        reload(fountain)
                                        await fountain.walk_to(
                                            game,
                                            "minimap_fountain",
                                            (80, 155, 175, 232),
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
                                    }:
                                        from cloud_nte.routine import RoutineConfig

                                        module_name = {
                                            "fountain": "fountain",
                                            "fountain_open": "fountain",
                                            "gift_scan": "gifts",
                                            "gifts": "gifts",
                                            "city_vitality": "city",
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
                                            import_module("cloud_nte.game.inspection_actions")
                                        )
                                        result = await module.dispatch(game, command)
                                except TaskError as exc:
                                    if (
                                        exc.status == "waiting_login"
                                        or exc.code
                                        in {
                                            "no_video",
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
                            await asyncio.sleep(max(0.5, min(10, command.get("wait", 2))))
                            if command.get("snapshot", True):
                                await snapshot(
                                    command.get("label", f"command_{consumed}"),
                                    ocr=command.get("ocr", False) is True,
                                )
                            if park_after:
                                await snapshot("inspection_paused")
                            consumed += 1
                        await parking.check_idle()
                        if control:
                            control.ready = True
                        try:
                            await asyncio.sleep(0.5)
                        finally:
                            if control:
                                control.ready = False
            except TimeoutError:
                print("Inspection time budget reached", flush=True)
            except Exception:
                try:
                    await browser.page.screenshot(path=str(output / "inspection_browser_error.png"))
                except Exception:
                    pass
                raise
            finally:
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path, default=Path(".data"))
    parser.add_argument("--seconds", type=int, default=900)
    parser.add_argument("--pause-on-ready", action="store_true")
    display = parser.add_mutually_exclusive_group()
    display.add_argument("--headed", action="store_true")
    display.add_argument("--view-only", action="store_true",
                         help="Run the game headless and open a separate read-only video window")
    display.add_argument("--control", action="store_true",
                         help="Open the diagnostic window with exclusive manual keyboard/mouse takeover")
    parser.add_argument("--interactive", action="store_true")
    parser.add_argument("--skip-basics", action="store_true")
    parser.add_argument("--no-pointer-lock", action="store_true")
    asyncio.run(inspect(parser.parse_args()))
