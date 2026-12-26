"""Stage a verified uv binary and the existing prebuilt ZIP for Tauri, never a Python tree."""

import argparse
import hashlib
import json
import platform
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
UV_VERSION = "0.13.14"
# SHA-256 of the published PyPI wheels, pinned independently of the download host.
WHEELS = {
    "aarch64-apple-darwin": (
        "macosx_11_0_arm64",
        "a1d70549ff14511278c6617326c3e19e4e27c4715c0573bdcb2e672f119cbda0",
    ),
    "x86_64-apple-darwin": (
        "macosx_10_12_x86_64",
        "4e5768e68ca3eabea1be2b44d19e0c0d5cf8336b27399da18f787dcc7ecd8563",
    ),
    "x86_64-unknown-linux-gnu": (
        "manylinux2014_x86_64.manylinux_2_17_x86_64",
        "85c4e2d5f0523ada5960ac12795462083e0b5a28a32498637563704d7bff4632",
    ),
    "x86_64-pc-windows-msvc": (
        "win_amd64",
        "b52376a09340fb7dd62a62bff6a506477b7fdedc43f93ddc95c746954844b0fc",
    ),
}


def native_target():
    machine = platform.machine().lower()
    if sys.platform == "darwin" and machine in ("aarch64", "arm64"):
        return "aarch64-apple-darwin"
    suffix = {"linux": "unknown-linux-gnu", "win32": "pc-windows-msvc", "darwin": "apple-darwin"}
    if machine not in ("amd64", "x86_64") or sys.platform not in suffix:
        raise ValueError("请选择受支持的桌面平台")
    return "x86_64-" + suffix[sys.platform]


def stage_uv(target, destination, wheel=None):
    tag, digest = WHEELS[target]
    name = f"uv-{UV_VERSION}-py3-none-{tag}.whl"
    if wheel is None:
        with urllib.request.urlopen(f"https://pypi.org/pypi/uv/{UV_VERSION}/json", timeout=30) as r:
            url = next(item["url"] for item in json.load(r)["urls"] if item["filename"] == name)
        if not url.startswith("https://files.pythonhosted.org/"):
            raise ValueError("uv 下载来源不符")
        with urllib.request.urlopen(url, timeout=90) as response:
            content = response.read(50 * 1024 * 1024)
    else:
        content = wheel.read_bytes()
    if hashlib.sha256(content).hexdigest() != digest:
        raise ValueError("uv wheel SHA-256 不匹配")
    from io import BytesIO

    binary = "uv.exe" if "windows" in target else "uv"
    with zipfile.ZipFile(BytesIO(content)) as archive:
        (destination / binary).write_bytes(archive.read(f"uv-{UV_VERSION}.data/scripts/{binary}"))
        (destination / binary).chmod(0o755)
        for license_name in ("LICENSE-APACHE", "LICENSE-MIT"):
            path = f"uv-{UV_VERSION}.dist-info/licenses/{license_name}"
            (destination / ("uv-" + license_name)).write_bytes(archive.read(path))


def prepare(target, wheel=None):
    sys.path.insert(0, str(ROOT / "scripts"))
    from build_release_zip import build_release_bundle, verify_bundle_zip

    resources = HERE / "resources"
    # Never ship host-specific bytecode from a local smoke test in an installer.
    if (resources / "__pycache__").is_dir():
        shutil.rmtree(resources / "__pycache__")
    with tempfile.TemporaryDirectory(dir=HERE) as tmp:
        stage = Path(tmp) / "stage"
        stage.mkdir()
        stage_uv(target, stage, wheel)
        (stage / "target.txt").write_text(target, encoding="ascii")
        bundle = build_release_bundle(ROOT, Path(tmp))
        errors = verify_bundle_zip(bundle.zip_path)
        if errors:
            raise ValueError(errors)
        bundle.zip_path.rename(stage / "application.zip")
        (stage / "application.sha256").write_text(bundle.sha256, encoding="ascii")
        destination = resources / "dist"
        if destination.exists():
            shutil.rmtree(destination)
        stage.rename(destination)
    print(
        f"{target} · uv {UV_VERSION} · {bundle.tag} · {bundle.file_count} files · {bundle.sha256}"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", choices=WHEELS)
    parser.add_argument(
        "--uv-wheel", type=Path, help="Use a cached PyPI wheel with the pinned hash"
    )
    args = parser.parse_args()
    prepare(args.target or native_target(), args.uv_wheel)
