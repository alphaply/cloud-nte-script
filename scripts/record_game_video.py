"""Explicit developer recording only; private frames never enter the normal task path."""

import asyncio
import base64
import json
import re
import time


async def record_video(browser, output, label, seconds):
    if not re.fullmatch(r"[a-z0-9_]{1,60}", label):
        raise ValueError("Invalid recording label")
    folder = output / label
    folder.mkdir(exist_ok=True)
    start = time.monotonic()
    frames = []
    while time.monotonic() - start < seconds:
        tick = time.monotonic()
        data = await browser.page.evaluate("""() => {
          const v=document.querySelector('#gameVideo video');if(!v||v.readyState<2)return null;
          const c=document.createElement('canvas');c.width=1920;c.height=1080;
          c.getContext('2d').drawImage(v,0,0,1920,1080);
          return {data:c.toDataURL('image/jpeg',0.92).split(',')[1],mediaTime:v.currentTime};
        }""")
        if data:
            filename = f"{len(frames):04}.jpg"
            (folder / filename).write_bytes(base64.b64decode(data["data"]))
            frames.append({"file": filename, "at": tick - start, "media_time": data["mediaTime"]})
        await asyncio.sleep(max(0.01, 0.125 - (time.monotonic() - tick)))
    (folder / "frames.json").write_text(json.dumps(frames), encoding="utf-8")
    print(json.dumps({"recording": label, "frames": len(frames)}), flush=True)
