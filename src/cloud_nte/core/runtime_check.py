"""Offline release check, executed inside a spawned frozen worker."""

import asyncio
import json
import multiprocessing
import tempfile
import traceback
from pathlib import Path


async def check_runtime():
    from cloud_nte.core.config import Settings
    from cloud_nte.runtime.browser import BrowserSession
    from cloud_nte.runtime.vision import Vision

    settings = Settings()
    with tempfile.TemporaryDirectory(prefix="cloud-nte-runtime-check-") as folder:
        async with BrowserSession(settings.chrome_path, Path(folder) / "profile") as browser:
            await browser.page.set_content(
                '<body style="background:white;color:black;font:48px Arial;padding:80px">'
                'CLOUD NTE 12345</body>')
            vision = Vision(settings.runtime_dir, profile=settings.ocr_profile)
            pixels = vision.decode(await browser.page.screenshot())
            result = await asyncio.to_thread(vision.text, pixels)
            if "12345" not in " ".join(result["texts"]):
                raise RuntimeError("Bundled OCR did not recognize the browser test image")
            return {"ok": True, "build_sha": settings.build_sha,
                    "browser": browser.context.browser.version, "ocr": True,
                    "spawned_worker": True}


def runtime_worker(report):
    try:
        result = asyncio.run(check_runtime())
    except Exception:
        Path(report).write_text(json.dumps({"ok": False, "error": traceback.format_exc()}),
                                encoding="utf-8")
        raise
    Path(report).write_text(json.dumps(result), encoding="utf-8")


def self_test(report):
    process = multiprocessing.get_context("spawn").Process(target=runtime_worker, args=(report,))
    process.start()
    process.join(120)
    if process.is_alive():
        process.kill()
        process.join(10)
        raise SystemExit("Bundled runtime check timed out")
    if process.exitcode != 0:
        raise SystemExit("Bundled runtime check failed; inspect the report")
