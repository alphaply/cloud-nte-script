import asyncio
import base64
import math
import os
import re
import sys
import time
from pathlib import Path

import psutil
from filelock import FileLock
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as BrowserTimeoutError
from playwright.async_api import async_playwright

from cloud_nte.runtime.pointer import relative_mouse
from cloud_nte.web.cloud_queue import QueueTracker

GAME_URL = "https://yh.wanmei.com/cloud/"
ENTRY_RESPONSE_SECONDS = 18
ENTRY_ATTEMPTS = 3

# Latch even short-lived provider transitions between queue polls. A new
# document loses the watch, which also disallows further entry clicks.
ENTRY_WATCH = """() => {
    window.__cloudNteEntryWatch?.disconnect();
    const progress = '.queue-popup,.nodelist-popup,.enter-game-popup,.consume-duration-popup,' +
        '.remind-popup,.game-loading-layer,.loading-layer,.game-container,#gameVideo video,#gameVideo canvas';
    const visible = el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden';
    const watch = new MutationObserver(check);
    function check() {
        if (Array.from(document.querySelectorAll(progress)).some(visible)) {
            watch.disconnect();
            delete window.__cloudNteEntryWatch;
        }
    }
    window.__cloudNteEntryWatch = watch;
    watch.observe(document.body, {subtree:true, childList:true, attributes:true,
                                   attributeFilter:['class','style','hidden']});
    check();
}"""
VIEWPORT = {"width": 1920, "height": 1080}
# Match the pinned Playwright persistent-context geometry, including its 46 px
# automation bar, when a user explicitly opts into a visible browser.
WINDOW_INSETS = {
    "win32": {"width": 16, "height": 134},
    "darwin": {"width": 2, "height": 126},
}.get(sys.platform, {"width": 8, "height": 131})


def desktop_work_area() -> tuple[int, int, int, int]:
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        rectangle = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rectangle), 0):
            return rectangle.left, rectangle.top, rectangle.right, rectangle.bottom
    return 0, 0, 1366, 900


def headed_viewport(work_area: tuple[int, int, int, int]) -> dict[str, int]:
    left, top, right, bottom = work_area
    available_width = right - left - WINDOW_INSETS["width"] - 16
    available_height = bottom - top - WINDOW_INSETS["height"]
    for width, height in ((1600, 900), (1280, 720), (960, 540), (640, 360)):
        if width <= available_width and height <= available_height:
            return {"width": width, "height": height}
    width = max(160, min(available_width // 16, available_height // 9) * 16)
    return {"width": width, "height": width * 9 // 16}


LINUX_MIN_SHM_BYTES = 1536 * 1024 * 1024


def linux_shm_bytes(path: str = "/dev/shm") -> int | None:
    if sys.platform != "linux":
        return None
    try:
        stats = os.statvfs(path)
    except OSError:
        return None
    return stats.f_frsize * stats.f_blocks


def linux_has_gpu_device(dri_dir: Path = Path("/dev/dri")) -> bool:
    if sys.platform != "linux":
        return False
    try:
        return any(
            re.fullmatch(r"(?:renderD|card)\d+", entry.name)
            and os.access(entry, os.R_OK | os.W_OK)
            and not entry.is_dir()
            for entry in dri_dir.iterdir()
        )
    except OSError:
        return False


def chromium_launch_args(
    *,
    headless: bool,
    platform_name: str = sys.platform,
    shm_bytes: int | None = None,
    has_gpu: bool = True,
    low_cpu: bool = False,
    window_args: list[str] | tuple[str, ...] = (),
) -> list[str]:
    args = [
        *(["--mute-audio"] if headless else []),
        "--autoplay-policy=no-user-gesture-required",
        "--disable-background-timer-throttling",
        "--disable-renderer-backgrounding",
        "--disable-breakpad",
        "--disable-extensions",
        "--disable-component-update",
        "--no-first-run",
        "--disable-features=Translate,BackForwardCache,MediaRouter",
    ]
    if platform_name == "linux":
        if shm_bytes is not None and shm_bytes < LINUX_MIN_SHM_BYTES:
            args.append("--disable-dev-shm-usage")
        if headless:
            if low_cpu:
                args.append("--num-raster-threads=1")
            if has_gpu:
                # Current Chromium uses AcceleratedVideo* for Linux VA-API decoding.
                args.extend([
                    "--enable-gpu",
                    "--ignore-gpu-blocklist",
                    "--enable-features=AcceleratedVideoDecoder,AcceleratedVideoDecodeLinuxGL",
                ])
            else:
                args.append("--disable-gpu")
    args.extend(window_args)
    return args


def browser_crash_details(browser=None) -> dict:
    details: dict[str, object] = {"platform": sys.platform}
    try:
        details["mem_available_mb"] = psutil.virtual_memory().available // (1024 * 1024)
    except Exception:
        pass
    if sys.platform == "linux":
        try:
            stats = os.statvfs("/dev/shm")
            details["shm_total_mb"] = (stats.f_frsize * stats.f_blocks) // (1024 * 1024)
            details["shm_free_mb"] = (stats.f_frsize * stats.f_bavail) // (1024 * 1024)
        except OSError:
            pass
    launch_args = getattr(browser, "launch_args", None)
    if launch_args is not None:
        details["disable_dev_shm_usage"] = "--disable-dev-shm-usage" in launch_args
        details["disable_gpu"] = "--disable-gpu" in launch_args
    return details


class TaskError(Exception):
    def __init__(
        self, code: str, message: str, status: str = "failed", *, details: dict | None = None
    ):
        self.code, self.message, self.status = code, message, status
        self.details = details or {}
        super().__init__(message)


class BrowserPageCrashed(TaskError):
    def __init__(self, details: dict | None = None):
        super().__init__(
            "browser_page_crashed", "Chromium 游戏页面已崩溃，本轮输入已停止", details=details
        )


class BrowserDisconnected(TaskError):
    def __init__(self):
        super().__init__("browser_disconnected", "游戏浏览器连接已断开，本轮输入已停止")


def game_session_failure(browser, error=None):
    control = getattr(browser, "input", None)
    target_browser = browser or getattr(control, "browser", None)
    if isinstance(error, (BrowserPageCrashed, BrowserDisconnected)):
        if isinstance(control, InputController):
            if isinstance(error, BrowserDisconnected):
                control.mark_disconnected()
            else:
                control.mark_page_crashed()
        if isinstance(error, BrowserPageCrashed) and not error.details:
            error.details.update(browser_crash_details(target_browser))
        return error
    message = str(error).lower() if isinstance(error, PlaywrightError) else ""
    if getattr(control, "page_crashed", False) is True or any(t in message for t in ("target crashed", "page crashed")):
        return BrowserPageCrashed(browser_crash_details(target_browser))
    if getattr(control, "disconnected", False) is True:
        return BrowserDisconnected()
    pipe_closed = type(error) is Exception and error.args == ("Connection closed while reading from the driver",)
    if pipe_closed or (isinstance(error, PlaywrightError) and (type(error).__name__ == "TargetClosedError"
            or "target page, context or browser has been closed" in message
            or "connection closed while reading from the driver" in message)):
        if isinstance(control, InputController):
            control.mark_disconnected()
        return BrowserDisconnected()
    return None


def browser_operation(error):
    match = re.match(r"((?:Page|Locator|Keyboard|Mouse|CDPSession|BrowserContext)\.\w+):", str(error))
    return match[1] if match else None


def browser_read_failure(error):
    if isinstance(error, (BrowserTimeoutError, TimeoutError)):
        return "timeout"
    message = str(error).lower()
    if any(pattern in message for pattern in ("unable to capture screenshot", "screenshot failed")):
        return "screenshot_unavailable"
    if any(pattern in message for pattern in (
        "execution context was destroyed", "cannot find context with specified id", "frame was detached",
    )):
        return "frame_context_changed"
    return None


def browser_task_failure(browser, error):
    stopped = game_session_failure(browser, error)
    if stopped is not None:
        return stopped
    if not isinstance(error, PlaywrightError):
        return None
    timed_out = isinstance(error, BrowserTimeoutError)
    return TaskError(
        "browser_timeout" if timed_out else "browser_command_failed",
        "浏览器操作响应超时，已停止后续输入" if timed_out else "浏览器操作未完成，已停止后续输入",
        details={
            "browser_operation": browser_operation(error) or "unknown",
            "browser_failure": browser_read_failure(error) or "command_error",
        },
    )


class InputController:
    def __init__(self, page, *, browser=None):
        self.page = page
        self.browser = browser
        self.held: set[str] = set()
        self.page_crashed = False
        self.disconnected = False

    def mark_page_crashed(self, *_):
        self.page_crashed = True
        self.held.clear()

    def require_page(self):
        if self.page_crashed:
            raise BrowserPageCrashed(browser_crash_details(self.browser))
        if self.disconnected:
            raise BrowserDisconnected()

    def require_fresh_frame(self):
        if getattr(self.browser, "stale_game_frame", False):
            raise TaskError("stale_game_frame", "最近游戏画面尚未刷新，已禁止继续移动")

    def mark_disconnected(self, *_):
        self.disconnected = True
        self.held.clear()

    async def key_down(self, key: str):
        self.require_page()
        self.require_fresh_frame()
        self.held.add(key)
        await self.page.keyboard.down(key)

    async def key_up(self, key: str):
        self.require_page()
        await self.page.keyboard.up(key)
        self.held.discard(key)

    async def hold(self, key: str, seconds: float):
        await self.key_down(key)
        try:
            await asyncio.sleep(seconds)
        finally:
            await self.key_up(key)

    async def release(self):
        if self.page_crashed or self.disconnected:
            self.held.clear()
            return
        for key in list(self.held):
            try:
                await self.key_up(key)
            except Exception:
                pass
        self.held.clear()
        for button in ("left", "right", "middle"):
            try:
                await self.page.mouse.up(button=button)
            except Exception:
                pass

    async def move_relative(self, dx: float, dy: float):
        self.require_page()
        self.require_fresh_frame()
        # Welink's DOM listener consumes movementX/Y. This is a page input adapter,
        # not a claim that the server camera moved; real-game validation is separate.
        return await relative_mouse(self.page, dx, dy)

    async def command(self, command: dict):
        kind = command["type"]
        if kind != "release":
            self.require_page()
        if kind not in {"release", "key_up", "pointer_up"}:
            self.require_fresh_frame()
        if kind == "click":
            size = self.page.viewport_size or VIEWPORT
            await self.page.mouse.click(command["x"] * size["width"], command["y"] * size["height"])
        elif kind in ("pointer_down", "pointer_move", "pointer_up"):
            size = self.page.viewport_size or VIEWPORT
            await self.page.mouse.move(command["x"] * size["width"], command["y"] * size["height"])
            if kind == "pointer_down":
                await self.page.mouse.down()
            elif kind == "pointer_up":
                await self.page.mouse.up()
        elif kind in ("key_down", "key_up"):
            await getattr(self, kind)(command["key"])
        elif kind == "text":
            await self.page.keyboard.insert_text(command["text"])
        elif kind == "wheel":
            await self.page.mouse.wheel(command["dx"], command["dy"])
        elif kind == "move":
            await self.move_relative(command["dx"], command["dy"])
        elif kind == "release":
            await self.release()


# In headless software rendering, even drawing a small video crop can fill
# Chromium's pool of ~64 full-size shared images (about 500 MiB at 1080p).
# Copy into one reusable buffer per consumer. Keep native drawing on GPU
# hosts, unsupported formats, and any transient WebCodecs failure.
SOFTWARE_VIDEO_INIT = """(() => {
    if (typeof VideoFrame !== 'function' || !VideoFrame.prototype.copyTo) return;
    window.__cloudNteVideoSource = async (video, state, fullFrame = false) => {
        const width = video.videoWidth, height = video.videoHeight;
        let frame;
        try {
            frame = new VideoFrame(video);
            if (frame.visibleRect?.width !== width || frame.visibleRect.height !== height ||
                frame.rotation || frame.flip) return video;
            let buffer = state.readback;
            if (!buffer || buffer.pixels.width !== width || buffer.pixels.height !== height ||
                buffer.canvas.width !== width || buffer.canvas.height !== height) {
                const canvas = fullFrame ? state.canvas : document.createElement('canvas');
                if (!fullFrame) { canvas.width = width; canvas.height = height; }
                buffer = state.readback = {
                    canvas, pixels: new ImageData(width, height),
                    ctx: fullFrame ? state.ctx : canvas.getContext('2d', {willReadFrequently: true}),
                };
            }
            await frame.copyTo(buffer.pixels.data, {format: 'RGBA'});
            buffer.ctx.putImageData(buffer.pixels, 0, 0);
            return buffer.canvas;
        } catch {
            return video;
        } finally {
            frame?.close();
        }
    };
})()"""


VIDEO_FRAME_CAPTURE = """async viewport => {
    const video = document.querySelector('#gameVideo video, #gameVideo canvas');
    if (!(video instanceof HTMLVideoElement) || video.readyState < 2 ||
        !video.videoWidth || !video.videoHeight) return null;
    const rect = video.getBoundingClientRect();
    if (!(rect.width > 0 && rect.height > 0 && rect.left >= -0.5 && rect.top >= -0.5 &&
          rect.right <= viewport.width + 0.5 && rect.bottom <= viewport.height + 0.5)) return null;
    const width = video.videoWidth, height = video.videoHeight;
    let state = window.__cloudNteFrameCapture;
    if (!state) {
        const canvas = document.createElement('canvas');
        canvas.width = width;
        canvas.height = height;
        state = window.__cloudNteFrameCapture = {
            canvas,
            ctx: canvas.getContext('2d', {willReadFrequently: false}),
        };
    } else if (state.canvas.width !== width || state.canvas.height !== height) {
        state.canvas.width = width;
        state.canvas.height = height;
    }
    try {
        const quality = video.getVideoPlaybackQuality?.();
        const frames = quality ? quality.totalVideoFrames - quality.droppedVideoFrames : null;
        const source = window.__cloudNteVideoSource ? await window.__cloudNteVideoSource(video, state, true) : video;
        if (source !== state.canvas) state.ctx.drawImage(source, 0, 0, width, height);
        const url = state.canvas.toDataURL('image/jpeg', 0.92);
        const comma = url.indexOf(',');
        if (comma < 0) return null;
        return {data: url.slice(comma + 1), width, height, frames};
    } catch {
        return null;
    }
}"""


def ensure_png_bytes(data: bytes, pixels=None) -> bytes:
    """Ensure artifact bytes are valid PNG even when hot-path capture returned JPEG."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return data
    import cv2
    import numpy as np

    if pixels is None:
        pixels = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if pixels is None:
        return data
    ok, encoded = cv2.imencode(".png", pixels)
    return encoded.tobytes() if ok else data


class FrameSource:
    def __init__(self, page, *, fast_game_capture=False, input_controller=None):
        self.page = page
        self.input_controller = input_controller
        self.last_latency_ms = 0.0
        self.last_capture_source = "screenshot"
        self.last_game_video_frames = None
        self.last_region = {"x": 0, "y": 0, **self.viewport}
        self.fast_game_capture = fast_game_capture
        self.game_capture_retries = 0
        self._game_capture_lock = asyncio.Lock()
        self._capture_cdp = None

    @property
    def viewport(self):
        return self.page.viewport_size or VIEWPORT

    async def login_region(self):
        # Inspect geometry only. CAPTCHA contents are handled exclusively by the user.
        captcha = await self.page.evaluate("""() => {
            const elements=document.querySelectorAll('.sliderImgBox-sec, .sliderImgBox-sec *, .pickTextBox-sec, .pickTextBox-sec *');
            const boxes=[...elements].filter(e=>e.getClientRects().length).map(e=>e.getBoundingClientRect())
                .filter(r=>r.width>=200&&r.width<=900&&r.height>=180&&r.height<=1000);
            boxes.sort((a,b)=>b.width*b.height-a.width*a.height);
            const r=boxes[0];return r?{x:r.x,y:r.y,width:r.width,height:r.height}:null;
        }""")
        if captcha:
            return self._padded(captcha)
        candidates = self.page.locator(
            "iframe[src*='captcha'], iframe[id*='captcha'], .geetest_panel, "
            ".geetest_holder, #captcha, .captcha-container, .yidun_popup, "
            "#pop-login .pop-login-cont"
        )
        for element in await candidates.all():
            if not await element.is_visible():
                continue
            bounds = await element.bounding_box()
            if (
                bounds
                and 180 <= bounds["width"] < self.viewport["width"] * 0.9
                and 100 <= bounds["height"]
            ):
                return self._padded(bounds)
        return {"x": 0, "y": 0, **self.viewport}

    def _padded(self, bounds):
        margin = 12
        size = self.viewport
        x = max(0, min(size["width"] - 1, bounds["x"] - margin))
        y = max(0, min(size["height"] - 1, bounds["y"] - margin))
        return {
            "x": x,
            "y": y,
            "width": max(1, min(size["width"], bounds["x"] + bounds["width"] + margin) - x),
            "height": max(1, min(size["height"], bounds["y"] + bounds["height"] + margin) - y),
        }

    async def _game_clip(self):
        target = self.page.locator("#gameVideo video, #gameVideo canvas").first
        if not await target.count():
            raise TaskError("no_video", "尚未检测到游戏画面")
        bounds = await target.bounding_box(timeout=8000)
        size = self.viewport
        if (
            not bounds
            or not all(math.isfinite(value) for value in bounds.values())
            or bounds["width"] <= 0
            or bounds["height"] <= 0
            or bounds["x"] < -0.5
            or bounds["y"] < -0.5
            or bounds["x"] + bounds["width"] > size["width"] + 0.5
            or bounds["y"] + bounds["height"] > size["height"] + 0.5
        ):
            raise TaskError("video_layout_unstable", "游戏画面未完整位于固定视口内，停止截图与输入")
        left, top = max(0, math.floor(bounds["x"])), max(0, math.floor(bounds["y"]))
        return {
            "x": left,
            "y": top,
            "width": min(size["width"], math.ceil(bounds["x"] + bounds["width"])) - left,
            "height": min(size["height"], math.ceil(bounds["y"] + bounds["height"])) - top,
        }

    async def _fast_game_png(self, clip):
        if self._capture_cdp is None:
            self._capture_cdp = await self.page.context.new_cdp_session(self.page)
        viewport = (await self._capture_cdp.send("Page.getLayoutMetrics")).get("cssVisualViewport")
        if not viewport or (
            viewport["pageX"] != 0 or viewport["pageY"] != 0 or viewport["scale"] != 1
            or viewport.get("zoom", 1) != 1
            or clip["x"] + clip["width"] > viewport["clientWidth"]
            or clip["y"] + clip["height"] > viewport["clientHeight"]
        ):
            return None
        # Chrome can clip the bottom of an offset fixed canvas when it resizes
        # the capture surface to the clip size. Keep the viewport checks above
        # and use Playwright's document clipping mode for offset captures.
        result = await self._capture_cdp.send("Page.captureScreenshot", {
            "format": "png", "captureBeyondViewport": bool(clip["x"] or clip["y"]), "optimizeForSpeed": True,
            "clip": {**clip, "scale": 1},
        })
        data = base64.b64decode(result["data"])
        width, height = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
        if data.startswith(b"\x89PNG\r\n\x1a\n") and (width, height) == (clip["width"], clip["height"]):
            return data
        return None

    async def _fast_video_frame(self):
        result = await self.page.evaluate(VIDEO_FRAME_CAPTURE, self.viewport)
        if not result or not result.get("data"):
            return None
        data = base64.b64decode(result["data"])
        if data.startswith(b"\xff\xd8\xff"):
            self.last_game_video_frames = result.get("frames")
            return data
        return None

    async def _capture_game(self, *, include_overlay=False, max_attempts=None) -> bytes:
        self.last_game_video_frames = None
        delays = (0.3, 0.8, 1.5)
        attempt_limit = len(delays) + 1 if max_attempts is None else max(1, int(max_attempts))
        for attempt in range(1, attempt_limit + 1):
            fast = False
            try:
                async with asyncio.timeout(12):
                    if attempt == 1 and self.fast_game_capture and not include_overlay:
                        fast = True
                        data = await self._fast_video_frame()
                        if data is not None:
                            self.last_capture_source = "video_canvas"
                            return data
                    clip = await self._game_clip()
                    if fast:
                        data = await self._fast_game_png(clip)
                        if data is not None:
                            self.last_capture_source = "cdp_png"
                            return data
                        fast = False
                    # Keep the screenshot within the game viewport and leave the page layout alone.
                    self.last_capture_source = "screenshot"
                    return await self.page.screenshot(
                        type="png", clip=clip, timeout=8000, full_page=False,
                        caret="initial", animations="allow", scale="css",
                    )
            except TaskError as error:
                if (error.code != "video_layout_unstable" or attempt != 1
                        or attempt >= attempt_limit or getattr(self.input_controller, "held", None)):
                    raise
            except (PlaywrightError, TimeoutError) as error:
                stopped = game_session_failure(None, error)
                if stopped is not None:
                    raise stopped from error
                reason = browser_read_failure(error)
                if attempt >= attempt_limit or not (reason or fast) or getattr(self.input_controller, "held", None):
                    raise TaskError(
                        "game_frame_capture_failed", "浏览器无法取得游戏画面，已停止后续输入",
                        details={"browser_operation": browser_operation(error) or "game_frame",
                                 "browser_failure": reason or "command_error", "capture_attempts": attempt},
                    ) from error
            self.game_capture_retries += 1
            await asyncio.sleep(delays[min(attempt - 1, len(delays) - 1)])

    async def capture(
        self, game_only: bool = False, focus_login: bool = False, freeze_region: bool = False,
        *, include_overlay: bool = False, max_game_capture_attempts=None,
    ) -> bytes:
        start = time.perf_counter()
        if game_only:
            async with self._game_capture_lock:
                data = await self._capture_game(
                    include_overlay=include_overlay, max_attempts=max_game_capture_attempts
                )
        else:
            if not freeze_region:
                self.last_region = (
                    await self.login_region() if focus_login else {"x": 0, "y": 0, **self.viewport}
                )
            data = await self.page.screenshot(
                type="jpeg",
                quality=75,
                timeout=5000,
                clip=self.last_region,
                full_page=False,
                caret="initial",
                animations="allow",
                scale="css",
            )
        self.last_latency_ms = (time.perf_counter() - start) * 1000
        return data


class BrowserSession:
    def __init__(
        self, chrome: Path, profile: Path, headless: bool = True, viewport: dict | None = None,
        *, fast_game_capture: bool = False, low_cpu: bool = False,
    ):
        self.chrome, self.profile, self.headless = chrome, profile, headless
        self.fast_game_capture = fast_game_capture
        self.low_cpu = low_cpu
        self.work_area = desktop_work_area() if not headless else None
        self.viewport = viewport or (
            VIEWPORT.copy() if headless else headed_viewport(self.work_area)
        )
        self.context = self.page = self.playwright = None
        self.recording = None
        self.shm_bytes = None
        self.has_gpu = True
        self.launch_args = []
        self.lock = FileLock(str(profile) + ".lock", timeout=0)

    async def __aenter__(self):
        if not self.chrome.is_file():
            raise TaskError("runtime_missing", "浏览器运行时未安装，请先执行运行时准备脚本")
        self.profile.mkdir(parents=True, exist_ok=True)
        self.lock.acquire()
        try:
            self.playwright = await async_playwright().start()
            window_args = []
            if self.work_area:
                left, top, right, bottom = self.work_area
                outer_width, outer_height = (
                    self.viewport["width"] + WINDOW_INSETS["width"],
                    self.viewport["height"] + WINDOW_INSETS["height"],
                )
                window_args = [
                    f"--window-size={outer_width},{outer_height}",
                    f"--window-position={left + (right - left - outer_width) // 2},{top + (bottom - top - outer_height) // 2}",
                ]
            self.shm_bytes = linux_shm_bytes()
            self.has_gpu = linux_has_gpu_device() if sys.platform == "linux" else True
            self.launch_args = chromium_launch_args(
                headless=self.headless,
                shm_bytes=self.shm_bytes,
                has_gpu=self.has_gpu,
                low_cpu=self.low_cpu,
                window_args=window_args,
            )
            self.context = await self.playwright.chromium.launch_persistent_context(
                str(self.profile),
                executable_path=str(self.chrome),
                headless=self.headless,
                viewport=self.viewport,
                device_scale_factor=1,
                locale="zh-CN",
                timezone_id="Asia/Shanghai",
                accept_downloads=False,
                chromium_sandbox=True,
                args=self.launch_args,
            )
            self.page = (
                self.context.pages[0] if self.context.pages else await self.context.new_page()
            )
            from cloud_nte.game.combat.audio_dodge import OUTPUT_INIT, RTC_INIT
            await self.context.add_init_script(RTC_INIT)
            await self.context.add_init_script(OUTPUT_INIT)
            if self.headless and self.fast_game_capture and not self.has_gpu:
                await self.context.add_init_script(SOFTWARE_VIDEO_INIT)
            # Cloud SDK pointer lock integrates relative cursor offsets; Playwright
            # absolute clicks then miss UI controls. Keep the game surface unlocked
            # and send camera deltas explicitly through InputController.move_relative.
            # Login fields/CAPTCHA and unrelated origins retain their normal behavior.
            await self.context.add_init_script("""(() => {
                const original = Element.prototype.requestPointerLock;
                Element.prototype.requestPointerLock = function(...args) {
                    if (location.hostname === 'yh.wanmei.com' &&
                        (this.id === 'gamePlayLayer' || this.id === 'WelinkGameVideo' ||
                         this.closest('#gameVideo'))) return Promise.resolve();
                    return original.apply(this,args);
                };
            })()""")
            if self.work_area:
                session = await self.context.new_cdp_session(self.page)
                window = await session.send("Browser.getWindowForTarget")
                await session.send(
                    "Browser.setWindowBounds",
                    {
                        "windowId": window["windowId"],
                        "bounds": {
                            "windowState": "normal",
                            "left": left + (right - left - outer_width) // 2,
                            "top": top + (bottom - top - outer_height) // 2,
                            "width": outer_width,
                            "height": outer_height,
                        },
                    },
                )
                await session.detach()
            self.page.set_default_timeout(8000)
            self.page.on("dialog", lambda dialog: dialog.dismiss())
            self.input = InputController(self.page, browser=self)
            self.page.on("crash", self.input.mark_page_crashed)
            self.page.on("close", self.input.mark_disconnected)
            self.frames = FrameSource(self.page, fast_game_capture=self.fast_game_capture,
                                      input_controller=self.input)
            return self
        except BaseException:
            await self.__aexit__(None, None, None)
            raise

    async def __aexit__(self, *_):
        try:
            if hasattr(self, "input"):
                await self.input.release()
            capture_cdp = getattr(getattr(self, "frames", None), "_capture_cdp", None)
            if capture_cdp is not None:
                try:
                    await capture_cdp.detach()
                except Exception:
                    pass
                self.frames._capture_cdp = None
            if self.context:
                try:
                    await self.context.close()
                except Exception as error:
                    if not game_session_failure(self, error):
                        raise
        finally:
            try:
                if self.playwright:
                    await self.playwright.stop()
            except Exception as error:
                if not game_session_failure(self, error):
                    raise
            finally:
                self.lock.release()


class CloudSite:
    def __init__(self, browser: BrowserSession):
        self.browser, self.page = browser, browser.page

    async def open(self):
        await self.page.goto(GAME_URL, wait_until="domcontentloaded", timeout=45000)
        await self.page.locator(
            ".login-before-panel:visible, .login-after-panel:visible"
        ).first.wait_for()
        await self.page.evaluate("""() => document.querySelectorAll('.home-layer .bg-panel video')
            .forEach(video => video.pause())""")

    async def identity(self) -> str | None:
        panel = self.page.locator(".login-after-panel")
        if not await panel.count() or await self.page.locator(".login-before-panel").is_visible():
            return None
        uid = panel.locator(".uid-panel span")
        if not await uid.count():
            return None
        # The official site hides the whole home layer while the game is running.
        # A hidden ancestor must not be interpreted as an expired session.
        text = (await uid.text_content() or "").strip()
        return text if text.isdigit() else None

    async def require_identity(self, expected: str | None) -> str:
        if await self.authentication_challenge():
            raise TaskError(
                "verification_required", "出现登录或验证码界面，请人工接管", "waiting_login"
            )
        await self.raise_service_error()
        identity = await self.identity()
        if not identity:
            raise TaskError("login_required", "登录已失效，请打开登录接管", "waiting_login")
        if not expected:
            raise TaskError("unbound_account", "请先完成登录并绑定 UID", "waiting_login")
        if identity != expected:
            raise TaskError("account_mismatch", "当前登录 UID 与绑定账号不一致", "waiting_login")
        return identity

    async def raise_service_error(self):
        # Only inspect the provider's known notice dialog, never login field contents.
        notice = self.page.locator(".remind-popup:visible .scroll-panel").first
        if not await notice.count():
            return
        text = await notice.inner_text()
        if re.search(
            r"网络(?:错误|异常|故障)|连接(?:失败|断开)|服务(?:器)?繁忙|游戏启动失败", text
        ):
            code = re.search(r"[（(]([A-Z]\d{1,5})[）)]", text)
            suffix = f"（{code[1]}）" if code else ""
            raise TaskError(
                "provider_network_error", f"官方云服务提示网络或连接异常{suffix}，已结束本次运行"
            )
        if re.search(r"时长(?:不足|已用尽|已耗尽)|剩余时长.*不足", text):
            raise TaskError("insufficient_time", "官方提示云时长不足，已停止任务")

    async def authentication_challenge(self):
        return (
            await self.page.locator(
                "#pop-login:visible, .sliderImgBox-sec:visible, .pickTextBox-sec:visible"
            ).count()
            > 0
        )

    async def balance(self, *, expected_uid: str | None = None) -> dict:
        # Take identity and all balances from one visible DOM snapshot. The home
        # panel also exists underneath an active game and can contain old values.
        reading = await self.page.evaluate(r"""() => {
            const visible = el => !!el?.getClientRects().length && getComputedStyle(el).visibility === 'visible';
            const root = [...document.querySelectorAll('.login-after-panel')].find(visible);
            const text = el => visible(el) ? el.innerText.trim() : '';
            const lobbyText = text(root);
            const rows = [...(root?.querySelectorAll('.duration-panel') || [])].filter(visible);
            function duration(label, selector) {
                const row = rows.find(el => el.matches(selector)) || rows.find(el => text(el).includes(label));
                const hour = text(row?.querySelector('[data-name="hour"]'));
                const minute = text(row?.querySelector('[data-name="minute"]'));
                if (/^\d+$/.test(hour) && /^\d+$/.test(minute)) return Number(hour) * 60 + Number(minute);
                // The desktop and compact layouts display the same labelled units.
                const match = lobbyText.match(new RegExp(label + '\\s*(\\d+)\\s*小时\\s*(\\d+)\\s*分钟'));
                return match ? Number(match[1]) * 60 + Number(match[2]) : null;
            }
            const vip = [...(root?.querySelectorAll('.vip-panel') || [])].find(visible);
            const daysLabel = vip?.querySelector('.days');
            // On compact layouts the expiry is a sibling of the card badge.
            const cardHeader = lobbyText.split('畅玩卡')[1]?.split(/月卡特权|剩余时长|免费时长|续费|购买/)[0] || '';
            const vipText = text(vip) + ' ' + cardHeader.slice(0, 160);
            const expiryText = [vipText, visible(daysLabel) ? daysLabel.title : '', vip?.title || ''].join(' ');
            const days = text(daysLabel).match(/(\d+)\s*天/) || vipText.match(/(\d+)\s*天后?到期|剩余\s*(\d+)\s*天/);
            const expiry = expiryText.match(/20\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2}日?(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?/);
            let status = 'unknown';
            if (/未开通|未激活/.test(vipText)) status = 'inactive';
            else if (/已过期|已到期/.test(vipText)) status = 'expired';
            else if (days || expiry || /已开通|生效中|今天到期/.test(vipText)) status = 'active';
            let remainingDays = null;
            if (status === 'active' && days) remainingDays = Number(days[1] || days[2]);
            else if (status === 'active' && /今天到期/.test(vipText)) remainingDays = 0;
            const award = document.querySelector('.first-login-panel');
            return {
                uid: text(root?.querySelector('.uid-panel span')),
                free_minutes: duration('免费时长', '.free'),
                paid_minutes: duration('付费时长', '.paid, .pay, .charge'),
                membership_status: status, membership_days: remainingDays,
                membership_expires_at: expiry?.[0] || null,
                award_notice_observed: visible(award), award_minutes: text(award?.querySelector('.duration')) || null
            };
        }""")
        uid = reading.pop("uid")
        if expected_uid is not None and uid != expected_uid:
            raise TaskError("account_mismatch", "官网余额不属于当前绑定账号", "waiting_login")
        return reading

    async def account_balance(self, expected_uid: str | None) -> dict:
        """Read only the signed-in lobby, without entering a game or redeeming anything."""
        identity = await self.require_identity(expected_uid)
        await self.page.locator(".login-after-panel:visible").first.wait_for(timeout=3000)
        for attempt in range(5):
            value = await self.balance(expected_uid=identity)
            if (value["free_minutes"] is not None and value["paid_minutes"] is not None
                    and value["membership_status"] != "unknown"):
                break
            if attempt < 4:
                await asyncio.sleep(.25)
        else:
            raise TaskError("balance_unknown", "官网尚未完整显示免费时长、付费时长和畅玩卡状态")
        fields = {k: value[k] for k in (
            "free_minutes", "paid_minutes", "membership_status", "membership_days", "membership_expires_at",
        )}
        now = time.time()
        return {"uid": identity, "checked_at": now, "observed_at": now, **fields}

    async def ready_balance(self) -> dict:
        for _ in range(30):
            value = await self.balance()
            if value["free_minutes"] is not None:
                return value
            await asyncio.sleep(0.5)
        raise TaskError("balance_unknown", "无法读取免费时长，已停止启动游戏")

    async def queue_snapshot(self):
        return await self.page.evaluate("""() => {
            const root=document.querySelector('.queue-popup');
            if (!root?.getClientRects().length) return null;
            const text=selector=>root.querySelector(selector)?.textContent.trim() || '';
            const number=name=>{const s=text(`[data-name="${name}"]`);
                return /^\\d+$/.test(s)?Number(s):null;};
            return {node:text('[data-name="node"] .name').slice(0,80),
                position:number('rank'),total:number('queuesize'),
                estimate_minutes:number('estimate')};
        }""")

    async def enter_game(self, timeout: float, log, emit=None):
        tracker = QueueTracker(emit)
        try:
            await self._wait_for_game(timeout, log, tracker)
            tracker.finish("entered")
            if recording := getattr(self.browser, "recording", None):
                await recording.start(self)
        except asyncio.CancelledError:
            tracker.finish("cancelled")
            raise
        except TaskError as exc:
            tracker.finish("timeout" if exc.code == "queue_timeout" else "failed")
            raise
        except Exception:
            tracker.finish("failed")
            raise

    async def _wait_for_game(self, timeout, log, tracker):
        try:
            award = self.page.locator(".first-login-panel:visible").first
            if await award.count():
                await award.locator(".tips-panel").click(timeout=3000)
                await award.wait_for(state="hidden", timeout=3000)
                log("已关闭官方每日免费时长发放提示，继续进入游戏")
            await self.page.evaluate(ENTRY_WATCH)
            start = self.page.locator(".start-game-btn")
            await start.click(timeout=min(10000, timeout * 1000))
        except BrowserTimeoutError as exc:
            await self.raise_service_error()
            if await self.authentication_challenge():
                raise TaskError(
                    "verification_required", "启动游戏时出现登录验证，请人工接管", "waiting_login"
                ) from exc
            raise TaskError(
                "provider_entry_blocked",
                "官网启动按钮或发放提示未能响应，尚未进入排队",
                details={"stage": "start_game"},
            ) from exc
        end = time.monotonic() + timeout
        reported_queue = False
        attempts = 1
        retry_at = time.monotonic() + ENTRY_RESPONSE_SECONDS
        while time.monotonic() < end:
            await self.raise_service_error()
            if not await self.page.evaluate("navigator.onLine"):
                raise TaskError("network_offline", "浏览器检测到网络已断开，已退出当前队列")
            if await self.authentication_challenge():
                raise TaskError(
                    "verification_required", "排队中出现登录验证，请人工接管", "waiting_login"
                )
            if not await self.identity():
                raise TaskError("login_required", "进入游戏时登录失效", "waiting_login")
            nodes = self.page.locator(".nodelist-popup")
            if await nodes.is_visible():
                retry_at = None
                first = nodes.locator(".scroll-panel .item-panel").first
                await first.wait_for(state="visible", timeout=8000)
                await first.dispatch_event("click")
                await nodes.locator(".btn-panel .confirm").dispatch_event("click")
                log("已选择官方节点列表中的首个推荐节点")
            # Only dismiss known entry confirmations; purchase UI is never driven.
            for selector in (
                ".enter-game-popup .btn.confirm",
                ".consume-duration-popup [data-btn='confirm']",
            ):
                button = self.page.locator(selector)
                if await button.is_visible():
                    retry_at = None
                    await button.click()
            snapshot = await self.queue_snapshot()
            if snapshot:
                retry_at = None
                tracker.update(snapshot)
                if not reported_queue:
                    log("正在等待官方云游戏队列；保持当前排队位置，取消或超时后退出")
                    reported_queue = True
            state = await self.video_status()
            if state["width"] > 0 and state["current_time"] > 0:
                return
            if state["width"] or state["current_time"] or state["frames"]:
                retry_at = None
            if retry_at is not None and time.monotonic() >= retry_at:
                # Recheck the actual hit target without waiting for overlays
                # to disappear. Never dispatch through a popup or retry in a queue.
                status = await self.page.evaluate(
                    """retry => {
                    const button = document.querySelector('.start-game-btn');
                    if (!window.__cloudNteEntryWatch || !button?.getClientRects().length ||
                        button.matches(':disabled,.disabled,.loading,[aria-busy=true],[aria-disabled=true]'))
                        return 'progress';
                    const r = button.getBoundingClientRect();
                    if (!button.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)))
                        return 'covered';
                    if (!retry) return 'unresponsive';
                    button.click();
                    return 'clicked';
                }""",
                    attempts < ENTRY_ATTEMPTS,
                )
                if status == "progress":
                    retry_at = None
                elif status == "clicked":
                    attempts += 1
                    log(f"官网首页未响应，已第 {attempts} 次点击「进入游戏」")
                    retry_at = time.monotonic() + ENTRY_RESPONSE_SECONDS
                else:
                    message = (
                        f"官网首页「进入游戏」连续点击 {attempts} 次无响应，尚未进入排队"
                        if status == "unresponsive"
                        else "官网首页「进入游戏」被遮挡，停止点击"
                    )
                    raise TaskError(
                        "provider_entry_blocked",
                        message,
                        details={"stage": "start_game", "attempts": attempts},
                    )
            await asyncio.sleep(1)
        raise TaskError("queue_timeout", "排队或画面加载超时，已退出本次任务")

    async def video_status(self) -> dict:
        return await self.page.evaluate("""() => {
            const v=document.querySelector('#gameVideo video');
            const q=v?.getVideoPlaybackQuality?.();
            return {width:v?.videoWidth||0,height:v?.videoHeight||0,
                current_time:v?.currentTime||0,frames:q?.totalVideoFrames||0,
                dropped_frames:q?.droppedVideoFrames||0,paused:v?.paused??true,
                h264:!!document.createElement('video').canPlayType('video/mp4; codecs="avc1.42E01E"')};
        }""")

    async def exit_game(self):
        if recording := getattr(self.browser, "recording", None):
            await recording.stop()
        if game_session_failure(self.browser):
            return
        try:
            quit_queue = self.page.locator(".queue-popup [data-btn='quit']").last
            if await quit_queue.is_visible():
                await quit_queue.dispatch_event("click")
                await self.page.locator(".queue-popup").wait_for(state="hidden", timeout=3000)
            back = self.page.locator(".setting-container .back-btn")
            if not await back.is_visible():
                helper = self.page.locator(".setting-helper-btn")
                if await helper.is_visible():
                    await helper.click(timeout=2000)
            if await back.is_visible():
                await back.click(timeout=2000)
            confirm = self.page.locator(".exitsetting-popup [data-btn='home']")
            if await confirm.is_visible():
                await confirm.click(timeout=2000)
        except Exception:
            pass  # Browser context closure remains mandatory.
