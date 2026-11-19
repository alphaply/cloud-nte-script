"""Bounded failure snapshots, taken before leaving the failed heist scene."""

import asyncio
import json
from datetime import datetime, timezone
from uuid import uuid4


async def record_failure(game, error, *, label, phase):
    """Keep the failed checkpoint and one fresh scene; never OCR under attack.

    The screenshot can be inspected/OCR'd offline after retreat. Diagnostic
    failures must not mask the route error or delay recovery indefinitely.
    """
    await game.browser.input.release()
    # Keep separate attempts even when the diagnostic helper reuses run_id.
    snapshot_label = f"{label[:27]}_{uuid4().hex}"
    report = {"schema": 1, "captured_at": datetime.now(timezone.utc).isoformat(),
              "code": getattr(error, "code", "heist_route_timeout"),
              "message": str(error), "phase": phase,
              "context": dict(getattr(error, "details", {})),
              "inputs_released": True, "screenshot": None,
              "capture_before_retreat": True}
    try:
        async with asyncio.timeout(2):
            report["screenshot"] = await game.capture_evidence(snapshot_label)
        report["image_status"] = "captured" if report["screenshot"] else "disabled"
    except Exception as capture_error:
        report["image_status"] = "unavailable"
        report["image_error"] = type(capture_error).__name__
    folder = getattr(game.ctx, "artifact_dir", None)
    if folder is not None:
        name = f"{game.ctx.run_id}_{snapshot_label}.json"
        report["state_file"] = name
        try:
            (folder / name).write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n",
                                      encoding="utf-8")
        except (OSError, TypeError, ValueError) as write_error:
            report.pop("state_file")
            report["state_error"] = type(write_error).__name__
    if hasattr(error, "details"):
        error.details["failure_snapshot"] = {
            key: report[key] for key in ("state_file", "screenshot", "image_status") if key in report}
    location = report["context"].get("route", {})
    step = location.get("segment") or phase
    game.ctx.emit({"type": "task_phase", "message": f"粉爪 · {step} · {report['message']}（{report['code']}）",
                   "details": {**report, "phase": "heist_failure", "failure_phase": phase}})
    return report
