"""Use alternative Chrome CDNs only with an independent, version-specific archive digest."""

import json
import sys
import urllib.request
from collections import deque
from http.client import HTTPException

from launcher import file_sha, progress, ranked_sources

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
    while candidates:
        _, name, base = candidates.popleft()
        try:
            with urllib.request.urlopen(base + suffix, timeout=90) as response:
                if not response.url.startswith("https://"):
                    raise ValueError("浏览器下载来源无效")
                size = int(response.headers.get("Content-Length") or 0)
                if size > 512 * 1024 * 1024:
                    raise ValueError("浏览器文件过大")
                total = 0
                percent = -1
                with destination.open("wb") as out:
                    while chunk := response.read(1024 * 1024):
                        total += len(chunk)
                        if total > 512 * 1024 * 1024:
                            raise ValueError("浏览器文件过大")
                        out.write(chunk)
                        done = min(100, total * 100 // size) if size else 0
                        if done != percent:
                            percent = done
                            progress(
                                54 + percent // 8, f"正在下载浏览器 · {name} · {total >> 20} MB"
                            )
                if size and total != size:
                    raise OSError("下载中断")
            if digest and file_sha(destination) != digest:
                raise ValueError("浏览器压缩包校验失败")
            return
        except (OSError, ValueError, HTTPException) as exc:
            print(f"{name} 下载失败 · {type(exc).__name__}", file=sys.stderr)
            destination.unlink(missing_ok=True)
            if not retried and not isinstance(exc, ValueError):
                retried = True
                candidates.append((99999, name, base))
    raise ValueError("无法获取经校验的浏览器文件")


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
