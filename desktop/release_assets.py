"""Collect only desktop installers. Never replace the prebuilt ZIP update channel."""

import argparse
import copy
import hashlib
import json
import plistlib
import re
import shutil
import subprocess
import tempfile
import tomllib
import zipfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent
SHELL_VERSION = tomllib.loads((PROJECT / "Cargo.toml").read_text("utf-8"))["package"]["version"]
TARGETS = {
    "aarch64-apple-darwin": ("macos-arm64", ("dmg", "app")),
    "x86_64-apple-darwin": ("macos-x64", ("dmg", "app")),
    "x86_64-pc-windows-msvc": ("windows-x64", ("exe", "msi")),
    "x86_64-unknown-linux-gnu": ("linux-x64", ("deb", "AppImage")),
}


def verify_app(path):
    """Do not publish an English-named bundle inside the compatibility ZIP."""
    with (path / "Contents/Info.plist").open("rb") as stream:
        info = plistlib.load(stream)
    expected = {
        "CFBundleDisplayName": "云异环助手",
        "CFBundleName": "云异环助手",
        "CFBundleExecutable": "cloud-nte-desktop",
        "CFBundleIdentifier": "io.github.alphaply.cloud-nte",
        "LSHasLocalizedDisplayName": True,
    }
    if path.name != "云异环助手.app" or any(info.get(k) != v for k, v in expected.items()):
        raise ValueError(f"macOS 应用名称或标识不符：{path}")
    if not (path / "Contents/MacOS" / info["CFBundleExecutable"]).is_file():
        raise ValueError(f"macOS 应用缺少宿主程序：{path}")
    if not (path / "Contents/Resources/zh-Hans.lproj/InfoPlist.strings").is_file():
        raise ValueError(f"macOS 应用缺少简体中文名称：{path}")


def archive_app(app, dest):
    verify_app(app)
    # ditto preserves macOS resource forks but writes UTF-8 names without the ZIP UTF-8 flag.
    # Re-emit its entries with standard filename metadata, retaining modes and __MACOSX.
    with tempfile.TemporaryDirectory() as tmp:
        raw = Path(tmp) / "app.zip"
        subprocess.run(
            ["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", app, raw], check=True
        )
        with (
            zipfile.ZipFile(raw, metadata_encoding="utf-8") as src,
            zipfile.ZipFile(dest, "w") as out,
        ):
            for entry in src.infolist():
                with src.open(entry) as reader, out.open(copy.copy(entry), "w") as writer:
                    shutil.copyfileobj(reader, writer)


def collect(bundle, target, output):
    platform, extensions = TARGETS[target]
    output.mkdir(parents=True, exist_ok=True)
    for ext in extensions:
        # Tauri writes bundle/{macos,dmg,msi,nsis,appimage,deb}/... .
        files = sorted(bundle.glob(f"*/*.{ext}"))
        if not files:
            raise FileNotFoundError(f"{target} 缺少 {ext} 安装包")
        for src in files:
            suffix = ""
            if len(files) > 1:
                if ext != "msi" or not re.fullmatch("[a-z]{2}-[A-Z]{2}", src.stem.split("_")[-1]):
                    raise ValueError(f"无法区分同类安装包 {src}")
                suffix = "-" + src.stem.split("_")[-1]
            dest = output / f"Cloud-NTE-{SHELL_VERSION}-{platform}{suffix}.{ext}"
            if ext == "app":
                archive_app(src, f"{dest}.zip")
            else:
                shutil.copyfile(src, dest)


def index(output, tag, commit):
    stable = re.fullmatch(r"v[0-9]+(\.[0-9]+){2,3}", tag)
    preview = re.fullmatch(rf"desktop-v{re.escape(SHELL_VERSION)}-preview\.[1-9][0-9]*", tag)
    if not (stable or preview):
        raise ValueError("需要正式脚本版本标签或当前桌面壳的独立预发布标签")
    if not re.fullmatch("[0-9a-f]{40}", commit):
        raise ValueError("需要完整构建提交 SHA")
    assets = sorted(output.glob(f"Cloud-NTE-{SHELL_VERSION}-*"))
    for platform, extensions in TARGETS.values():
        for ext in extensions:
            suffix = ".app.zip" if ext == "app" else f".{ext}"
            if not any(
                item.name.startswith(f"Cloud-NTE-{SHELL_VERSION}-{platform}")
                and item.name.endswith(suffix)
                and item.is_file()
                and item.stat().st_size
                for item in assets
            ):
                raise ValueError(f"{platform} 缺少 {suffix} 安装包")
    meta = output / "desktop-latest.json"
    meta.write_text(
        json.dumps(
            {
                "version": SHELL_VERSION,
                "tag": tag,
                "commit": commit,
                "files": [item.name for item in assets],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    with (output / "desktop-SHA256SUMS.txt").open("w", encoding="utf-8", newline="\n") as out:
        for item in [*assets, meta]:
            with item.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            out.write(f"{digest}  {item.name}\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("collect")
    build.add_argument("--target", choices=TARGETS, required=True)
    build.add_argument("--bundle", type=Path, required=True)
    publish = sub.add_parser("index")
    publish.add_argument("--tag", required=True)
    publish.add_argument("--commit", required=True)
    args = parser.parse_args()
    if args.command == "collect":
        collect(args.bundle, args.target, args.output)
    else:
        index(args.output, args.tag, args.commit)
