"""Download version-pinned full Chrome and CPU OCR models into a relocatable bundle."""

import argparse
import hashlib
import json
import os
import platform
import shutil
import stat
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path


def platform_target(system=None, machine=None):
    system, machine = system or sys.platform, (machine or platform.machine()).lower()
    if system == "darwin":
        return "mac-arm64" if machine in {"arm64", "aarch64"} else "mac-x64"
    if system == "linux" and machine in {"arm64", "aarch64"}:
        return "linux-arm64"
    if machine not in {"amd64", "x86_64"}:
        raise ValueError("This Chrome bundle requires Windows/Linux x64 or macOS Apple Silicon")
    return "win64" if system == "win32" else "linux64"


def chrome_binary(runtime, target):
    if target == "linux-arm64":
        return Path(os.getenv("CLOUD_NTE_CHROME_PATH") or "/usr/bin/chromium")
    name = ("Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
            if target.startswith("mac-") else "chrome.exe" if target == "win64" else "chrome")
    return runtime / f"chrome-{target}" / name


def file_sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def move_prepared_directory(source, destination):
    # Windows may briefly hold newly extracted executables open for scanning.
    for delay in (0.1, 0.25, 0.5, 1, 2, 4):
        try:
            return source.rename(destination)
        except PermissionError as error:
            if getattr(error, "winerror", None) not in {5, 32, 33}:
                raise
            time.sleep(delay)
    return source.rename(destination)


def extract_browser(archive, destination):
    root = destination.resolve()
    with zipfile.ZipFile(archive) as bundle:
        links = []
        for item in bundle.infolist():
            path = (root / item.filename).resolve()
            if not path.is_relative_to(root):
                raise ValueError("Archive member escapes runtime directory")
            mode = item.external_attr >> 16
            if stat.S_ISLNK(mode):
                target = bundle.read(item).decode("utf-8")
                if Path(target).is_absolute() or not (path.parent / target).resolve().is_relative_to(root):
                    raise ValueError("Archive symlink escapes runtime directory")
                links.append((path, target))
                continue
            bundle.extract(item, root)
            if os.name != "nt" and not item.is_dir() and mode & stat.S_IXUSR:
                path.chmod(0o755)
        for path, target in links:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.symlink_to(target)


def browser(runtime: Path, manifest: dict, *, download=None):
    target = platform_target()
    executable = chrome_binary(runtime, target)
    if target == "linux-arm64":
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise FileNotFoundError(f"Install Chromium or set CLOUD_NTE_CHROME_PATH: {executable}")
        manifest.update(platform=target, system_chromium=str(executable),
                        chrome_binary_sha256=file_sha(executable))
        return
    if (manifest.get("platform") == target and executable.is_file()
            and manifest.get("chrome_binary_sha256") == file_sha(executable)):
        print(f"Using verified Chrome cache ({target})", flush=True)
        return
    url = f"https://storage.googleapis.com/chrome-for-testing-public/{manifest['chrome_version']}/{target}/chrome-{target}.zip"
    print(f"Downloading full Chrome {manifest['chrome_version']} ({target})", flush=True)
    with tempfile.TemporaryDirectory(prefix=".chrome-download-", dir=runtime) as folder:
        stage = Path(folder)
        archive = stage / "chrome.zip"
        if download is not None:
            download(url, archive)
        else:
            with urllib.request.urlopen(url, timeout=120) as response, archive.open("wb") as output:
                shutil.copyfileobj(response, output, 1024 * 1024)
        digest = file_sha(archive)
        unpacked = stage / "unpacked"
        unpacked.mkdir()
        extract_browser(archive, unpacked)
        if not chrome_binary(unpacked, target).is_file():
            raise ValueError("Chrome archive does not contain the expected executable")
        destination = (runtime / f"chrome-{target}").resolve()
        if destination.parent != runtime.resolve():
            raise ValueError("Invalid browser destination")
        backup = stage / "previous-browser"
        if destination.exists():
            move_prepared_directory(destination, backup)
        try:
            move_prepared_directory(unpacked / f"chrome-{target}", destination)
        except BaseException:
            if backup.exists() and not destination.exists():
                move_prepared_directory(backup, destination)
            raise
    manifest.update(chrome_archive_sha256=digest, platform=target,
                    chrome_binary_sha256=file_sha(executable))


def download_ocr_models(config_path, download):
    """Resolve the pinned ONNX files with RapidOCR's own model registry and digests."""
    from rapidocr.inference_engine.base import FileInfo, InferSession
    from rapidocr.utils.parse_parameters import ParseParams

    cfg = ParseParams.load(config_path)
    root = Path(cfg.Global.model_root_dir)
    root.mkdir(parents=True, exist_ok=True)
    tasks = (cfg.Det, cfg.Cls, cfg.Rec)
    for number, task in enumerate(tasks, 1):
        info = InferSession.get_model_url(FileInfo(
            task.engine_type, task.ocr_version, task.task_type, task.lang_type, task.model_type,
        ))
        url, digest = info["model_dir"], info["SHA256"]
        destination = root / Path(url).name
        if destination.is_file() and file_sha(destination) == digest:
            continue
        with tempfile.TemporaryDirectory(dir=root) as folder:
            staged = Path(folder) / destination.name
            download(url, staged, number, len(tasks))
            if file_sha(staged) != digest:
                raise ValueError(f"识别模型校验失败：{destination.name}")
            staged.replace(destination)


def models(runtime: Path, *, download=None):
    import rapidocr
    import yaml
    from rapidocr.utils.download_models import download_models

    config = yaml.safe_load((Path(rapidocr.__file__).parent / "config.yaml").read_text("utf-8"))
    config["Global"]["model_root_dir"] = str((runtime / "models").resolve())
    config["Global"]["log_level"] = "warning"
    config["EngineConfig"]["onnxruntime"].update(
        intra_op_num_threads=2, inter_op_num_threads=1, use_cuda=False, use_dml=False
    )
    for task in ("Det", "Cls", "Rec"):
        config[task].update(ocr_version="PP-OCRv4", model_type="mobile")
    config_path = runtime / "ocr-config.yaml"
    config_path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    if download is None:
        download_models(config_path)
    else:
        download_ocr_models(config_path, download)
    # The application resolves this against its bundle directory, not the build machine.
    config["Global"]["model_root_dir"] = "models"
    config_path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")


def main(*, browser_download=None, model_download=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path(".runtime"))
    parser.add_argument("--browser-only", action="store_true")
    parser.add_argument("--models-only", action="store_true")
    args = parser.parse_args()
    runtime = args.output.resolve()
    runtime.mkdir(parents=True, exist_ok=True)
    source = Path(__file__).resolve().parents[1] / "runtime-manifest.json"
    manifest = json.loads(source.read_text("utf-8"))
    existing = runtime / "manifest.json"
    try:
        previous = json.loads(existing.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        previous = {}
    if isinstance(previous, dict):
        if (previous.get("chrome_version") == manifest["chrome_version"]
                and previous.get("platform") == platform_target()):
            for key in ("chrome_archive_sha256", "chrome_binary_sha256", "platform"):
                if key in previous:
                    manifest[key] = previous[key]
        if all(previous.get(key) == manifest[key] for key in ("resource_version", "ocr_engine")):
            for key in ("model_sha256", "ocr_models"):
                if key in previous:
                    manifest[key] = previous[key]
    if not args.models_only:
        if browser_download is None:
            browser(runtime, manifest)
        else:
            browser(runtime, manifest, download=browser_download)
    if not args.browser_only:
        checksums = manifest.get("model_sha256", {})
        valid = (
            isinstance(checksums, dict) and bool(checksums) and (runtime / "ocr-config.yaml").is_file()
            and all(
                (runtime / "models" / name).is_file() and file_sha(runtime / "models" / name) == digest
                for name, digest in checksums.items()
            )
        )
        if not valid:
            models(runtime, download=model_download)
        else:
            print("Using verified CPU OCR model cache", flush=True)
        manifest["ocr_models"] = "PP-OCRv4 mobile / CPU"
        manifest["model_sha256"] = {
            path.relative_to(runtime / "models").as_posix(): file_sha(path)
            for path in (runtime / "models").rglob("*.onnx")
        }
    with tempfile.NamedTemporaryFile(mode="w", dir=runtime, encoding="utf-8", delete=False) as out:
        pending = Path(out.name)
        json.dump(manifest, out, indent=2)
    try:
        # This public build metadata is read by the non-root service in the Docker image.
        pending.chmod(0o644)
        pending.replace(existing)
    finally:
        pending.unlink(missing_ok=True)
    print("Runtime prepared:", runtime)


if __name__ == "__main__":
    main()
