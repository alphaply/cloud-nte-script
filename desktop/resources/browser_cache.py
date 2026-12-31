"""Use alternative Chrome CDNs only with an independent, version-specific archive digest."""

import inspect
import json
import sys
import urllib.request
from collections import deque
from http.client import HTTPException

from launcher import DownloadProgress, file_sha, progress, ranked_sources

GOOGLE = "https://storage.googleapis.com/chrome-for-testing-public/"
MIRROR = "https://cdn.npmmirror.com/binaries/chrome-for-testing/"
# Downloaded from the official Chrome for Testing archive, not the acceleration mirror.
CHROME_SHA256 = {
    "159.0.8154.6": {
        "mac-arm64": "43609676a41e29d1c7667935eb914a422eca98b2e49dcbfd6f3e9794202de12a",
        "mac-x64": "6864109aa423785d5d5d52fd06bc1138e02b002fcd400955a2011358c5a8321f",
        "win64": "3e2514fddb71f6727e2079369e03a6a4e105adcb28f05a6bfd875b782bddc431",
        "linux64": "370601106c1b5619aae5f06f7a3fdc60836486135934779461e2a208d777f596",
    }
}


def stream_asset(url, destination, meter, limit):
    with urllib.request.urlopen(url, timeout=30) as response:
        if not response.url.startswith("https://"):
            raise ValueError("下载来源无效")
        size = int(response.headers.get("Content-Length") or 0)
        if size > limit:
            raise ValueError("下载文件过大")
        received = 0
        with destination.open("wb") as out:
            # HTTPResponse.read1 returns available bytes without waiting for a large buffer.
            while chunk := response.read1(128 * 1024):
                received += len(chunk)
                if received > limit:
                    raise ValueError("下载文件过大")
                out.write(chunk)
                meter.report(received, size)
        if size and received != size:
            raise OSError("下载中断")
        meter.report(received, size, done=True)


def download_chrome(url, destination):
    if not url.startswith(GOOGLE):
        raise ValueError("浏览器下载地址无效")
    suffix = url.removeprefix(GOOGLE)
    version, target, _ = suffix.split("/")
    digest = CHROME_SHA256.get(version, {}).get(target)
    sources = {"Google": GOOGLE}
    if digest:
        sources["国内镜像"] = MIRROR
    candidates = deque(ranked_sources(sources, suffix))
    # Give a transiently interrupted connection one more chance after other CDNs.
    retried = False
    attempt = 0
    reason = ""
    meter = DownloadProgress("browser", "正在下载浏览器", 64, 78)
    while candidates:
        _, name, base = candidates.popleft()
        attempt += 1
        meter.begin(suffix.split("/")[-1], name, attempt, attempt + len(candidates), reason=reason)
        try:
            stream_asset(base + suffix, destination, meter, 512 * 1024 * 1024)
            if digest and file_sha(destination) != digest:
                raise ValueError("浏览器压缩包校验失败")
            progress(78, "正在解压浏览器")
            return
        except (OSError, ValueError, HTTPException) as exc:
            reason = "校验失败" if isinstance(exc, ValueError) else "下载中断"
            print(f"{name} 下载失败 · {type(exc).__name__}", file=sys.stderr)
            destination.unlink(missing_ok=True)
            if not retried and not isinstance(exc, ValueError):
                retried = True
                candidates.append((99999, name, base))
    raise ValueError("无法获取经校验的浏览器文件")


def download_model(url, destination, number, count):
    start = 79 + (number - 1) * 9 // count
    end = 79 + number * 9 // count
    meter = DownloadProgress("ocr", f"正在下载识别模型 {number}/{count}", start, end)
    meter.begin(destination.name, "ModelScope")
    stream_asset(url, destination, meter, 128 * 1024 * 1024)


def prepare_models(runtime):
    sys.path.insert(0, str(runtime.app / "scripts"))
    import prepare_runtime

    sys.argv = ["prepare_runtime.py", "--models-only", "--output", str(runtime.assets)]
    if "model_download" in inspect.signature(prepare_runtime.main).parameters:
        prepare_runtime.main(model_download=download_model)
    else:
        prepare_runtime.main()  # Older managed cores delegate the entire transfer to RapidOCR.


def prepare_browser(runtime):
    sys.path.insert(0, str(runtime.app / "scripts"))
    import prepare_runtime

    manifest = runtime.assets / "manifest.json"
    if manifest.exists():
        # A local cache with a different known digest must not suppress a fresh download.
        try:
            info = json.loads(manifest.read_bytes())
            expected = CHROME_SHA256.get(info["chrome_version"], {}).get(info.get("platform"))
            if expected and expected != info.get("chrome_archive_sha256"):
                info.pop("chrome_binary_sha256", None)
                manifest.write_text(json.dumps(info), encoding="utf-8")
        except (OSError, KeyError, ValueError):
            pass
    sys.argv = ["prepare_runtime.py", "--browser-only", "--output", str(runtime.assets)]
    prepare_runtime.main(browser_download=download_chrome)
