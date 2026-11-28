"""Local driving pad for a running Compose manual_handoff inspection action."""
import io
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
import threading
import tkinter as tk
import urllib.request

from PIL import Image, ImageTk


def main(container, viewer):
    # Keep the control URL on container loopback. Forward only pad events over stdin.
    worker = """
import json, sys, urllib.request
url=json.load(open('/data/game-inspection/manual_handoff.json'))['url']+'api'
for line in sys.stdin:
    try:
        request=urllib.request.Request(url,data=line.encode(),headers={'Content-Type':'application/json'})
        with urllib.request.urlopen(request,timeout=4) as response:
            print(response.read().decode(),flush=True)
    except Exception as exc:
        print(json.dumps({'error':str(exc)}),flush=True)
"""
    proc = subprocess.Popen(["docker", "exec", "-i", container, "python", "-uc", worker],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    root = tk.Tk()
    root.title("警车手动驾驶")
    image = tk.Label(root)
    image.pack()
    status = tk.StringVar(value="点击接管后，用 W A S D 驾驶，空格刹车，F8 交还")
    tk.Label(root, textvariable=status).pack()
    owner = None
    pressed = set()
    folder = Path(__file__).resolve().parents[1] / ".data/game-inspection/recordings"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / datetime.now().strftime("manual-patrol-%Y%m%d-%H%M%S.jsonl")
    started = time.monotonic()

    def event(kind, **fields):
        proc.stdin.write(json.dumps(dict(type=kind, id=owner, **fields))+"\n")
        proc.stdin.flush()
        result = json.loads(proc.stdout.readline()).get("result")
        if kind != "status":
            with path.open("a", encoding="utf-8") as log:
                print(json.dumps(dict(time=time.time(), elapsed=time.monotonic()-started,
                                      event=kind, result=result, **fields)), file=log)
        return result

    def take():
        nonlocal owner
        if owner:
            return
        owner = event("take")
        if owner:
            status.set("已接管 · WASD 驾驶 · 空格刹车 · 停稳后按 F8 交还")
            root.focus_force()

    def finish(*_):
        if owner:
            event("return")
        root.destroy()

    def key(e, down):
        name = {"space":"Space", "shift_l":"Shift"}.get(e.keysym.lower(), e.keysym.lower())
        if owner and name in ("w","a","s","d","Space","Shift") and down != (name in pressed):
            event("key_down" if down else "key_up", key=name)
            if down:
                pressed.add(name)
            else:
                pressed.discard(name)

    def focus_lost(_):
        for name in tuple(pressed):
            event("key_up", key=name)
            pressed.remove(name)

    def heartbeat():
        if owner:
            event("status")
        root.after(700, heartbeat)

    def video():
        while True:
            try:
                with urllib.request.urlopen(viewer+"frame.jpg",timeout=3) as res:
                    frame = Image.open(io.BytesIO(res.read())).resize((800,450))
                def show(frame=frame):
                    img = ImageTk.PhotoImage(frame)
                    image.configure(image=img)
                    image.image = img
                root.after(0, show)
                threading.Event().wait(.09)
            except Exception:
                return

    tk.Button(root, text="接管键盘", command=take).pack(side="left")
    tk.Button(root, text="交还控制", command=finish).pack(side="right")
    root.bind("<KeyPress>", lambda e:key(e,True))
    root.bind("<KeyRelease>", lambda e:key(e,False))
    root.bind("<FocusOut>", focus_lost)
    root.bind("<F8>", finish)
    root.protocol("WM_DELETE_WINDOW", finish)
    root.after(100, heartbeat)
    threading.Thread(target=video, daemon=True).start()
    try:
        root.mainloop()
    finally:
        proc.stdin.close()
        proc.wait(timeout=6)


if __name__ == "__main__":
    main(*sys.argv[1:])
