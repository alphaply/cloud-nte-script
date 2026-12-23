"""Local benchmark using a recorded HUD in a throwaway, offline game page."""

import argparse
import asyncio
import base64
import json
import statistics
import tempfile
import time
from pathlib import Path

import httpx

from cloud_nte.core.config import Settings
from cloud_nte.game.agent.model import AgentError, Provider, Request, Stop, Turn, decide
from cloud_nte.game.agent.perception import SCENE_LABELS, Observer, model_image, recognize
from cloud_nte.game.agent.runtime import describe, run_agent
from cloud_nte.game.common.visual import VisualGame
from cloud_nte.game.inspection.viewer import InspectionViewer
from cloud_nte.orchestration.tasks import TaskContext
from cloud_nte.runtime.browser import BrowserSession

FIXTURE = Path(__file__).parents[1] / "tests/fixtures/overworld_v2/patrol_left_edge.jpg"


async def load_fixture(page):
    await page.set_content("""
        <style>body{margin:0}</style>
        <div class="login-after-panel" hidden><div class="uid-panel"><span>1</span></div></div>
        <div id="gameVideo"><video muted autoplay></video></div>
    """)
    await page.evaluate(
        """async jpeg => {
        const image = new Image();
        image.src = "data:image/jpeg;base64," + jpeg;
        await image.decode();
        const canvas = document.createElement("canvas");
        canvas.width = image.width; canvas.height = image.height;
        const ctx = canvas.getContext("2d");
        const draw = () => ctx.drawImage(image, 0, 0);
        draw(); setInterval(draw, 50);
        const video = document.querySelector("video");
        video.srcObject = canvas.captureStream(20);
        await video.play();
    }""",
        base64.b64encode(FIXTURE.read_bytes()).decode("ascii"),
    )


async def load_dialogue(page):
    icon = Path(__file__).parents[1] / "src/cloud_nte/game/assets/dialog_skip.png"
    await page.set_content("""
        <style>body{margin:0}</style>
        <div class="login-after-panel" hidden><div class="uid-panel"><span>1</span></div></div>
        <div id="gameVideo"><video width="1280" height="720" autoplay muted></video></div>
    """)
    # Test both the legacy body-only path and YOLO's skip button on the
    # same offline video, with an optional shot change during inference.
    await page.evaluate(
        """async icon => {
        const image = new Image();
        image.src = "data:image/png;base64," + icon;
        await image.decode();
        const canvas = document.createElement("canvas");
        canvas.width = 1920; canvas.height = 1080;
        const ctx = canvas.getContext("2d");
        window.clicks = [];
        let reverse = false;
        window.cutShot = () => { reverse = !reverse; draw(); };
        function draw() {
            const n = Math.min(2, clicks.length);
            const background = ctx.createLinearGradient(0,0,0,1080);
            background.addColorStop(0, reverse ? "#b6a190" : "#1b3a46");
            background.addColorStop(1, reverse ? "#96816b" : "#0a141c");
            ctx.fillStyle = background;
            ctx.fillRect(0, 0, 1920, 1080);
            if (clicks[0]?.[0] > 1190 && clicks[0]?.[1] < 72) {
                ctx.fillStyle = "#172934";
                ctx.fillRect(560, 320, 800, 470);
                ctx.textAlign = "center";
                ctx.fillStyle = "white";
                ctx.font = "44px sans-serif";
                ctx.fillText(n === 1 ? "是否跳过剧情？" : "已离开对白", 960, 465);
                if (n === 1) {
                    ctx.fillText("取消", 735, 680);
                    ctx.fillText("确认", 1185, 680);
                }
                return;
            }
            ctx.drawImage(image, 1830, 38);
            ctx.textAlign = "left";
            ctx.fillStyle = "#a4c7ce";
            ctx.font = "32px sans-serif";
            ctx.fillText("CLOUD NTE    /    本地对白测试", 86, 100);
            ctx.fillStyle = "#ffffff";
            ctx.font = "600 64px sans-serif";
            ctx.fillText(["第一句", "第二句", "剧情分支"][n], 84, 218);
            for (let i=0; i<3; i++) {
                ctx.fillStyle = i<=n ? "#80dfbf" : "#405762";
                ctx.fillRect(86+162*i, 270, 144, 8);
            }
            ctx.textAlign = "center";
            ctx.fillStyle = "#80dfbf";
            ctx.font = "bold 38px sans-serif";
            ctx.fillText("站台向导", 960, 825);
            ctx.fillStyle = "white";
            ctx.font = "44px sans-serif";
            ctx.fillText(["欢迎来到中央车站。", "从这里换乘就能到达海边。", "你想先去哪里？"][n], 960, 915);
            if (n === 2) {
                for (const [i, label] of ["去海边", "留在车站"].entries()) {
                    ctx.fillStyle = "#284451";
                    ctx.fillRect(1340, 535+i*110, 480, 92);
                    ctx.fillStyle = "white";
                    ctx.font = "36px sans-serif";
                    ctx.fillText(label, 1580, 595+i*110);
                }
            }
        }
        draw(); setInterval(draw, 50);
        const video = document.querySelector("video");
        video.onclick = e => clicks.push([e.offsetX,e.offsetY]);
        video.srcObject = canvas.captureStream(20);
        await video.play();
    }""",
        base64.b64encode(icon.read_bytes()).decode("ascii"),
    )


async def check_directions(page, client, provider):
    """Keep the prompt identical. The only clue to the answer is in the test card."""
    goal = (
        "只测试镜头方向，画面中有一个橙色圆形标记时，若在左半屏调用 turn(dx=-90,dy=0)，"
        "右半屏调用 turn(dx=90,dy=0)。这里是鼠标相对位移，请精确使用这些整数。"
        "没有橙色圆形时停止并报告 unclear。只调用一个工具。"
    )
    cases = [
        ("右", "#4e93e2", "#ff9900", Turn(dx=90, dy=0)),
        ("无", "#4e93e2", "#36c58f", Stop(reason="unclear")),
        ("左", "#ff9900", "#4e93e2", Turn(dx=-90, dy=0)),
    ]
    correct = 0
    for label, left, right, expected in cases:
        await page.set_content(f"""
            <style>body{{margin:0;display:flex;justify-content:space-around;align-items:center;
                background:#263346}}span{{border-radius:50%;width:120px;height:120px}}</style>
            <span style="background:{left}"></span><span style="background:{right}"></span>
        """)
        jpeg = await page.screenshot(type="jpeg", quality=85)
        start = time.monotonic()
        async with asyncio.timeout(provider.timeout):
            action = await decide(client, provider, goal, "world", jpeg, [])
        correct += action == expected
        print(f"目标{label} · {describe(action)} · {(time.monotonic() - start) * 1000:.0f} ms")
    if correct != len(cases):
        raise AgentError(f"方向及参数精确匹配 {correct}/{len(cases)}")


async def probe(args):
    config = Settings()
    provider = Provider.load("env") if args.send_sample else None
    times = {"capture_ms": [], "recognize_ms": [], "jpeg_ms": [], "model_ms": []}
    with tempfile.TemporaryDirectory() as profile:
        async with (
            BrowserSession(
                config.chrome_path, Path(profile) / "probe", fast_game_capture=True
            ) as browser,
            httpx.AsyncClient(trust_env=False) as client,
        ):
            await browser.context.set_offline(True)
            if args.directions:
                await browser.page.set_viewport_size({"width": 960, "height": 540})
                await check_directions(browser.page, client, provider)
                return
            game = VisualGame(
                TaskContext(browser, "1", print, lambda event: None, runtime_dir=config.runtime_dir)
            )
            if args.dialogue:
                await load_dialogue(browser.page)
                request = Request(
                    goal="连续推进普通对白，最多四句，遇到选项停下", execute=True, steps=1
                )
                async with InspectionViewer(browser, Path(profile), enabled=args.show) as viewer:

                    def report(message):
                        viewer.log(message)
                        print(message, flush=True)

                    report("离线对白测试 · 使用真实模型，仅操作本机测试页")
                    start = time.monotonic()
                    reason = await run_agent(game, provider, request, report)
                    clicks = await browser.page.evaluate("clicks")
                    report(
                        f"测试页点击 {len(clicks)} 次 · {reason} · 总耗时 {time.monotonic() - start:.2f} s"
                    )
                    if args.show:
                        await asyncio.sleep(4)
                if len(clicks) != 2 or "选项" not in reason:
                    raise AgentError("未完成预期的两次对白推进及分支停止")
                return
            await load_fixture(browser.page)
            observer = Observer(game)
            for i in range(args.samples):
                start = time.monotonic()
                frame = await observer.read()
                captured = time.monotonic()
                # Exclude the repeated-fixture cache hit from the OCR estimate.
                game.vision._text_cache.clear()
                observation = await recognize(game, frame)
                recognized = time.monotonic()
                jpeg = model_image(frame.pixels)
                encoded = time.monotonic()
                times["capture_ms"].append((captured - start) * 1000)
                times["recognize_ms"].append((recognized - captured) * 1000)
                times["jpeg_ms"].append((encoded - recognized) * 1000)
                label = "离线回放"
                if provider:
                    async with asyncio.timeout(provider.timeout):
                        action = await decide(
                            client,
                            provider,
                            "沿公路走一段，遇到异常停下",
                            observation.scene,
                            jpeg,
                            [],
                        )
                    times["model_ms"].append((time.monotonic() - encoded) * 1000)
                    label = "仅建议 · " + describe(action)
                print(
                    f"{i + 1} · {SCENE_LABELS[observation.scene]} · 帧 {frame.video_frames}"
                    f" · {len(jpeg)} 字节 · {label}"
                )
    print(
        json.dumps(
            {
                key: {"median": round(statistics.median(values), 1), "max": round(max(values), 1)}
                for key, values in times.items()
                if values
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, choices=range(1, 31), default=1, metavar="1..30")
    parser.add_argument(
        "--send-sample",
        action="store_true",
        help="Send a masked fixture or dialogue card to the configured model (billable)",
    )
    parser.add_argument(
        "--show", action="store_true", help="Watch the dialogue test in a local window"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--offline-eval",
        action="store_true",
        help="Run six deterministic agent scenarios without a browser, account or model service",
    )
    mode.add_argument(
        "--dialogue",
        action="store_true",
        help="Try a single real decision on two offline dialogue cards and a choice",
    )
    mode.add_argument(
        "--directions",
        action="store_true",
        help="Check left/right/absent on three synthetic cards (3 API calls)",
    )
    args = parser.parse_args()
    if args.offline_eval:
        if args.send_sample or args.show or args.samples != 1:
            parser.error("--offline-eval runs alone without samples, Chrome or a real model")
        from cloud_nte.game.agent.eval_harness import run_offline_eval

        report = asyncio.run(run_offline_eval())
        print(json.dumps(report, ensure_ascii=False, indent=2))
        raise SystemExit(0 if report["passed"] == report["total"] else 1)
    if args.show and not args.dialogue:
        parser.error("--show requires --dialogue")
    if (args.dialogue or args.directions) and (not args.send_sample or args.samples != 1):
        parser.error("Test cards require --send-sample and --samples 1")
    try:
        asyncio.run(probe(args))
    except TimeoutError:
        raise SystemExit("测试请求或读取视频超时") from None
    except AgentError as exc:
        raise SystemExit(str(exc)) from None
