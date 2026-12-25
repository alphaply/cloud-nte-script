"""Prepare a cloned checkout and run its local WebUI. Called by the platform launchers."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

from filelock import FileLock
from open_running import desktop_available, open_running
from prepare_runtime import chrome_binary, file_sha, move_prepared_directory, platform_target

from cloud_nte import cli
from cloud_nte.core.config import Settings

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "frontend"
CACHE = ROOT / ".bootstrap"
NODE_VERSION = "22.14.0"  # Same Node version as the Docker frontend build stage.
# Official SHASUMS256.txt at https://nodejs.org/dist/v22.14.0/
NODE_ARCHIVES = {
    "win64": ("win-x64.zip", "55b639295920b219bb2acbcfa00f90393a2789095b7323f79475c9f34795f217"),
    "linux64": ("linux-x64.tar.gz", "9d942932535988091034dc94cc5f42b6dc8784d6366df3a36c4c9ccb3996f0c2"),
    "mac-arm64": ("darwin-arm64.tar.gz", "e9404633bc02a5162c5c573b1e2490f5fb44648345d64a958b17e325729a5e42"),
}


def checked(command, **kwargs):
    subprocess.run(command, check=True, **kwargs)


def node_toolchain(target):
    npm_name = "npm.cmd" if target == "win64" else "npm"
    node, npm = shutil.which("node"), shutil.which(npm_name)
    if node and npm:
        version = subprocess.run([node, "--version"], capture_output=True, text=True)
        major = version.stdout.strip().lstrip("v").split(".")[0]
        if version.returncode == 0 and major.isdigit() and int(major) >= 22:
            return npm, Path(node).parent

    suffix, digest = NODE_ARCHIVES[target]
    filename = f"node-v{NODE_VERSION}-{suffix}"
    dirname = filename.removesuffix(".tar.gz").removesuffix(".zip")
    install = CACHE / dirname
    bindir = install if target == "win64" else install / "bin"
    binary = "node.exe" if target == "win64" else "node"
    if not all((bindir / name).is_file() for name in (binary, npm_name)):
        print(f"正在下载项目使用的 Node.js {NODE_VERSION}…", flush=True)
        with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
            archive = Path(tmp) / filename
            url = f"https://nodejs.org/dist/v{NODE_VERSION}/{filename}"
            with urllib.request.urlopen(url, timeout=120) as source, archive.open("wb") as out:
                shutil.copyfileobj(source, out)
            if file_sha(archive) != digest:
                raise ValueError("Node.js 下载校验失败，请重新运行启动命令")
            if target == "win64":
                with zipfile.ZipFile(archive) as bundle:
                    bundle.extractall(tmp)
            else:
                with tarfile.open(archive) as bundle:
                    bundle.extractall(tmp, filter="data")
            # Only replace our versioned tool directory once the download has verified.
            backup = Path(tmp) / "previous-node"
            if install.exists():
                move_prepared_directory(install, backup)
            try:
                move_prepared_directory(Path(tmp) / dirname, install)
            except OSError:
                if backup.exists():
                    move_prepared_directory(backup, install)
                raise
    return str(bindir / npm_name), bindir


def fingerprint(root, files):
    digest = hashlib.sha256()
    for path in sorted(files):
        if path.is_file():
            digest.update(path.relative_to(root).as_posix().encode() + b"\0")
            digest.update(bytes.fromhex(file_sha(path)))
    return digest.hexdigest()


def _has_prebuilt_frontend(root: Path, dist: Path) -> bool:
    if not (dist / "index.html").is_file():
        return False
    if not (WEB / "src").is_dir():
        return True
    meta_path = root / ".release_meta.json"
    if not meta_path.is_file():
        return False
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(meta, dict) or not meta.get("prebuilt_frontend"):
        return False
    recorded_hash = str(meta.get("frontend_dist_sha256") or "").strip()
    if recorded_hash:
        return fingerprint(dist, dist.rglob("*")) == recorded_hash
    return not (root / ".git").exists()


def build_frontend(target):
    dist = WEB / "dist"
    if _has_prebuilt_frontend(ROOT, dist):
        print("WebUI 已使用预构建静态产物，无需 Node.js。", flush=True)
        return
    sources = [path for path in WEB.iterdir() if path.is_file()]
    for directory in (WEB / "src", WEB / "public"):
        if directory.is_dir():
            sources.extend(directory.rglob("*"))
    source_hash = fingerprint(WEB, sources)
    stamp = CACHE / "frontend.json"
    try:
        cache = json.loads(stamp.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        cache = {}
    if not isinstance(cache, dict):
        cache = {}
    if (cache.get("source") == source_hash and (dist / "index.html").is_file()
            and cache.get("output") == fingerprint(dist, dist.rglob("*"))):
        print("WebUI 已就绪，使用上次构建。", flush=True)
        return

    npm, bindir = node_toolchain(target)
    env = {**os.environ, "PATH": str(bindir) + os.pathsep + os.environ.get("PATH", "")}
    dependency_hash = fingerprint(WEB, [WEB / "package.json", WEB / "package-lock.json"])
    installed = WEB / "node_modules" / ".cloud-nte-deps"
    if (not installed.exists() or installed.read_text() != dependency_hash
            or not (WEB / "node_modules" / "vite" / "bin" / "vite.js").is_file()):
        print("正在安装 WebUI 构建依赖…", flush=True)
        checked([npm, "ci", "--include=dev", "--no-audit", "--no-fund"], cwd=WEB, env=env)
        installed.write_text(dependency_hash)
    print("正在构建 WebUI…", flush=True)
    with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
        built = Path(tmp) / "dist"
        checked([npm, "run", "build", "--", "--outDir", os.path.relpath(built, WEB), "--emptyOutDir"], cwd=WEB, env=env)
        if not (built / "index.html").is_file():
            raise ValueError("WebUI 构建缺少 index.html")
        backup = Path(tmp) / "previous-dist"
        if dist.exists():
            move_prepared_directory(dist, backup)
        try:
            move_prepared_directory(built, dist)
        except OSError:
            if backup.exists():
                move_prepared_directory(backup, dist)
            raise
    stamp.write_text(json.dumps({"source": source_hash, "output": fingerprint(dist, dist.rglob("*"))}))


def linux_libraries(chrome):
    if sys.platform != "linux" or not shutil.which("ldd"):
        return
    output = subprocess.run(["ldd", str(chrome)], capture_output=True, text=True,
                            env={**os.environ, "LC_ALL": "C"}, check=True)
    missing = [line.split()[0] for line in output.stdout.splitlines() if "=> not found" in line]
    if missing:
        install = [sys.executable, "-m", "playwright", "install-deps", "chromium"]
        print("Chrome 缺少系统库：" + "、".join(missing), flush=True)
        if not sys.stdin.isatty():
            raise ValueError("请在交互终端执行 .venv/bin/playwright install-deps chromium，或使用 Docker")
        print("正在调用 Playwright 安装 Chromium 系统依赖，系统可能要求 sudo 密码。", flush=True)
        checked(install)


def _reexec_launcher() -> None:
    env = {**os.environ, "CLOUD_NTE_UPDATED_REEXEC": "1"}
    cmd = [sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]]
    if os.name == "nt":
        raise SystemExit(subprocess.call(cmd, env=env))
    os.execve(sys.executable, cmd, env)


def main():
    parser = cli.argument_parser()
    parser.add_argument("--prepare-only", action="store_true", help="Prepare dependencies without starting the service")
    desktop = desktop_available()
    parser.set_defaults(open=desktop, data_dir=os.getenv("CLOUD_NTE_DATA_DIR") or str(ROOT / ".data"))
    args = parser.parse_args()
    if not sys.argv[1:] and open_running():
        return
    data_dir = Path(args.data_dir).resolve()
    if not args.prepare_only:
        from cloud_nte.updater.service import UpdaterService

        outcome = UpdaterService(ROOT, data_dir).run_startup_update(
            no_update=bool(getattr(args, "no_update", False)),
        )
        if outcome.message and outcome.action not in {"up_to_date", "disabled", "reexec_guard"}:
            print(f"[自动更新] {outcome.message}", flush=True)
        if outcome.needs_reexec:
            print("[自动更新] 正在重新拉起新版本启动器…", flush=True)
            _reexec_launcher()
        # Prevent cli.serve from running a second startup check in the same launch.
        os.environ["CLOUD_NTE_UPDATED_REEXEC"] = "1"
    target = platform_target()
    platforms = json.loads((ROOT / "runtime-manifest.json").read_text())["platforms"]
    if target not in platforms or target not in NODE_ARCHIVES:
        raise ValueError("此架构请使用 Docker 的 linux/amd64 启动方式")
    runtime = Path(args.runtime_dir or Settings().runtime_dir).resolve()
    CACHE.mkdir(exist_ok=True)
    with FileLock(CACHE / "prepare.lock"):
        checked([sys.executable, str(ROOT / "scripts" / "prepare_runtime.py"), "--output", str(runtime)])
        if not args.prepare_only:
            linux_libraries(chrome_binary(runtime, target))
        build_frontend(target)
    if args.prepare_only:
        return
    if not os.getenv("CLOUD_NTE_BUILD_SHA") and (ROOT / ".git").exists() and shutil.which("git"):
        revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True)
        if revision.returncode == 0:
            os.environ["CLOUD_NTE_BUILD_SHA"] = revision.stdout.strip()
    cli.serve(args)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        print(f"启动失败：{Path(error.cmd[0]).name} 返回 {error.returncode}，请查看上方输出后重试。", file=sys.stderr)
        sys.exit(error.returncode)
    except (OSError, ValueError) as error:
        sys.exit(f"启动失败：{error}")
