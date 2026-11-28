"""Loopback keyboard pad for a Compose manual_handoff, with a read-only video iframe."""
import json
import secrets
import subprocess
import sys
import threading
import time
from datetime import datetime
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PAGE = """<!doctype html><meta charset=utf-8><title>警车驾驶接管</title>
<style>body{margin:0;background:#111824;color:white;font:16px system-ui;height:100dvh;display:flex;flex-direction:column}header{padding:4px}button,input{font:inherit}img{display:block;min-height:0;max-height:100%;max-width:100%;margin:auto;aspect-ratio:16/9;width:auto;height:100%;object-fit:contain;touch-action:none;user-select:none}main{display:grid;min-height:0;flex:1;place-items:center}</style>
<header><button disabled>等待连接</button> <label>本段 <input id="segment" size="8" maxlength="24" value="回到1"></label> <button id="full">全屏</button>　<span>WASD 驾驶 · 空格刹车 · M 地图 · 拖动平移 · 滚轮缩放 · Esc 返回 · F8 交还</span></header><main>
<img draggable="false" alt="实时游戏画面"><script>
const segment=document.querySelector('#segment');
document.querySelector('#full').onclick=()=>document.fullscreenElement?document.exitFullscreen():document.documentElement.requestFullscreen();
let seq=0;
const picture=document.querySelector('img'),refresh=()=>picture.src='VIEWERframe.jpg?after='+seq++;
picture.onload=()=>setTimeout(refresh,65);picture.onerror=()=>setTimeout(refresh,500);refresh();
let id=null, chain=Promise.resolve(),held=new Set(),button=document.querySelector('button');
function send(type,fields={}) {
 const packet={type,id,segment:segment.value.trim(),...fields};
 const job=chain.then(async()=>{const r=await fetch('api',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(packet)});
 const data=await r.json();if(!data.ok) throw Error(data.error);return data.result});
 chain=job.catch(e=>{document.querySelector('span').textContent='连接异常：'+e.message});return job;
}
async function release(){if(id){await send('return');id=null;held.clear();segment.disabled=false;button.textContent='已交还';button.disabled=true}}
button.onclick=async()=>{if(id)return release();if(!segment.value.trim()){segment.focus();return}button.disabled=true;id=await send('take');if(id){segment.disabled=true;button.disabled=false;button.textContent='已接管 · 点击交还';button.blur()}};
const keys={KeyW:'w',KeyA:'a',KeyS:'s',KeyD:'d',Space:'Space',ShiftLeft:'Shift',KeyM:'m',Escape:'Escape'};
let drag=false,last=0;
function coords(e){const r=picture.getBoundingClientRect();return {x:Math.max(0,Math.min(1,(e.clientX-r.left)/r.width)),y:Math.max(0,Math.min(1,(e.clientY-r.top)/r.height))}}
picture.onpointerdown=e=>{if(!id||e.button!==0)return;drag=true;picture.setPointerCapture(e.pointerId);send('down',{...coords(e),button:'left'})};
picture.onpointermove=e=>{if(id&&drag&&performance.now()-last>75){last=performance.now();send('point',coords(e))}};
picture.onpointerup=picture.onpointercancel=e=>{if(drag&&id)send('up',{...coords(e),button:'left'});drag=false};
picture.onwheel=e=>{if(id){e.preventDefault();send('point',coords(e));send('wheel',{dx:0,dy:Math.sign(e.deltaY)*120})}};
onkeydown=e=>{if(!id)return;if(e.code==='F8'){e.preventDefault();release();return}const key=keys[e.code];if(key){e.preventDefault();if(!held.has(key)){held.add(key);send('key_down',{key})}}};
onkeyup=e=>{const key=keys[e.code];if(id&&held.delete(key)){e.preventDefault();send('key_up',{key})}};
onblur=release;
async function poll(){try{const s=await send('status');if(!id){button.disabled=!s.ready||s.active;button.textContent=s.ready&&!s.active?'接管键盘':'等待接管'}}finally{setTimeout(poll,700)}}
poll();
</script>"""


def main(container, viewer):
    worker = """
import sys,json,urllib.request
for line in sys.stdin.buffer:
    try:
        url=json.load(open('/data/game-inspection/manual_handoff.json'))['url']+'api'
        with urllib.request.urlopen(urllib.request.Request(url,data=line,headers={'Content-Type':'application/json'}),timeout=4) as response:
            print(response.read().decode(),flush=True)
    except Exception as e:
        print(json.dumps({'ok':False,'error':str(e)}),flush=True)
"""
    prefix = "/" + secrets.token_urlsafe(24) + "/"
    folder = Path(__file__).resolve().parents[1] / ".data/game-inspection/recordings"
    folder.mkdir(exist_ok=True, parents=True)
    log = folder / datetime.now().strftime("manual-patrol-%Y%m%d-%H%M%S.jsonl")
    lock = threading.Lock()
    proc = subprocess.Popen(["docker","exec","-i",container,"python","-uc",worker],
                            stdin=subprocess.PIPE,stdout=subprocess.PIPE)

    class Handler(BaseHTTPRequestHandler):
        def reply(self, body, mime):
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control","no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path != prefix:
                return self.send_error(404)
            self.reply(PAGE.replace("VIEWER",escape(viewer)).encode(), "text/html; charset=utf-8")

        def do_POST(self):
            if self.path != prefix+"api" or self.headers.get("Content-Type") != "application/json":
                return self.send_error(403)
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 256:
                return self.send_error(400)
            event = json.loads(self.rfile.read(size))
            kind = event.get("type")
            if kind not in ("take","return","status","key_down","key_up","point","down","up","wheel"):
                return self.send_error(400)
            if kind.startswith("key_") and event.get("key") not in ("w","a","s","d","Space","Shift","m","Escape"):
                return self.send_error(400)
            with lock:
                stamp = time.time()
                proc.stdin.write(json.dumps(event).encode()+b"\n")
                proc.stdin.flush()
                data = proc.stdout.readline()
                if kind != "status":
                    with log.open("a",encoding="utf-8") as f:
                        print(json.dumps(dict(time=stamp,**event,response=json.loads(data))),file=f)
            self.reply(data,"application/json")

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1",0), Handler) as server:
        url = f"http://127.0.0.1:{server.server_port}{prefix}"
        (folder.parent / "manual_drive_url.txt").write_text(url, encoding="utf-8")
        print(url,flush=True)
        try:
            server.serve_forever()
        finally:
            proc.stdin.close()
            proc.wait(timeout=6)


if __name__ == "__main__":
    main(*sys.argv[1:])
