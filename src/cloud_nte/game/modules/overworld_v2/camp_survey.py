"""Record a camp circuit from a freshly measured gate stop in the inspection console."""

import asyncio
import json
import time
from importlib import import_module

from cloud_nte.runtime.browser import BrowserPageCrashed, TaskError, game_page_crashed

from .parking import DOORSTEP
from .recording import parked_pose
from .routes import DEMO_CIRCUIT_REVISION, build_demo_route
from .vehicle_control import resume_segment_stop


class CircuitReceipt:
    def __init__(self, directory, record):
        self.path = directory / "receipt.json"
        self.record = record

    async def commit(self):
        self.record["updated_at"] = time.time()
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.record, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.path)


async def record_circuit(game, settings):
    from .workflow import _wanted_driver, stage_clear_wanted_via_tutorial, stage_drive_to_gate_and_patrol

    name = f"camp-circuit-{time.time_ns()}"
    recorder = import_module("record_game_video")
    async with recorder.record_game_round(game, name, "drive", viewer=getattr(game.browser, "inspection_viewer", None)) as directory:
        record = {"stage": "start", "route_revision": DEMO_CIRCUIT_REVISION, "recording": f"{name}/drive.webm",
                  "section": "full",
                  "started_at": time.time(), "visited_legs": [], "passed": False}
        receipt = CircuitReceipt(directory, record)
        game.camp_drive_trace = []
        game.camp_peak_speed = 0
        game.camp_waits = []
        game.camp_ramp_detour = None
        await receipt.commit()
        try:
            await game.browser.input.release()
            handoff = getattr(game.browser, "camp_gate_handoff", None)
            game.browser.camp_gate_handoff = None
            recent = None
            if handoff and 0 <= time.monotonic() - handoff[0] <= 20.:
                recent = await resume_segment_stop(game, "camp_doorstep")
            if recent:
                (x, y), heading = recent
                record["start_map"] = handoff[1]
            else:
                try:
                    x, y, heading = await parked_pose(game, camp_start=True)
                except ValueError as error:
                    raise TaskError("overworld_v2_camp_stop", str(error)) from error
                record["start_map"] = await game.capture_evidence(f"camp_circuit_start_{time.time_ns()}",
                                                                   frame=game.last_parked_world_map[2], required=True)
            record["start"] = [x, y, heading]
            if not DOORSTEP.accepts((x, y), heading):
                raise TaskError("overworld_v2_camp_stop", "警车未停在两次示范的起点", details={"pose": record["start"]})
            record["stage"] = "driving"
            await receipt.commit()
            driven = await stage_drive_to_gate_and_patrol(
                game, settings, journal=receipt, current_round=record,
                parked_gate={"gate": (x, y), "heading": heading, "stopped": True}, demonstrated=True)
            record["driving"] = driven
            if driven["legs_completed"] != len(build_demo_route()) or not driven["map_evidence"]:
                raise TaskError("overworld_v2_camp_incomplete", "未确认营内全部路段和终点停车地图")
            record["stage"] = "tutorial"
            await receipt.commit()
            record["tutorial"] = await stage_clear_wanted_via_tutorial(game, from_driver=True)
            if not record["tutorial"].get("wanted_cleared"):
                raise TaskError("overworld_v2_wanted_not_cleared", "巡场后未确认零星")
            record.update(stage="complete", passed=True)
        except asyncio.CancelledError:
            record.update(stage="interrupted", interrupted_stage=record["stage"])
            raise
        except Exception as problem:
            if isinstance(problem, BrowserPageCrashed):
                error = problem
            elif game_page_crashed(game.browser, problem):
                error = BrowserPageCrashed()
            else:
                error = problem if isinstance(problem, TaskError) else TaskError("overworld_v2_camp_error", str(problem))
            record.update(stage="failed", failed_stage=record["stage"], failure={"code": error.code, "message": error.message, **error.details})
            error.details["report"] = f"{name}/receipt.json"
            await game.browser.input.release()
            await receipt.commit()
            if error.code not in ("account_in_use", "no_video", "browser_page_crashed"):
                try:
                    if not record["failure"].get("evidence"):
                        record["failure"]["evidence"] = await game.capture_evidence(f"camp_circuit_failure_{time.time_ns()}", fresh=True)
                    if record["failed_stage"] in ("start", "driving") and await _wanted_driver(game):
                        record["recovery"] = await stage_clear_wanted_via_tutorial(game, from_driver=True)
                except TaskError as recovery_error:
                    record["recovery_error"] = {"code": recovery_error.code, "message": recovery_error.message}
            if error is problem:
                raise
            raise error from problem
        finally:
            await game.browser.input.release()
            trace = directory / "driving.json"
            trace.write_text(json.dumps(game.camp_drive_trace, ensure_ascii=False), encoding="utf-8")
            record.update(trace=trace.name, peak_speed_kmh=game.camp_peak_speed, waits=game.camp_waits)
            record["ramp_detour"] = game.camp_ramp_detour
            game.camp_drive_trace = None
            await receipt.commit()
    return {**record, "report": f"{name}/receipt.json"}
