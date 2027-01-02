"""The shell may change its display name without changing upgrades or download URLs."""

import json
import plistlib
import runpy
import tomllib
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pytest

from desktop import release_assets, windows_smoke

DESKTOP = Path(__file__).resolve().parents[1] / "desktop"
NAME = "云异环助手"
BINARY = "cloud-nte-desktop"
IDENTIFIER = "io.github.alphaply.cloud-nte"


def test_app_version_matches_all_package_manifests(monkeypatch):
    root = DESKTOP.parent
    version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
    assert version == "1.0.8" == release_assets.SHELL_VERSION
    assert f"ARG APP_VERSION={version}\n" in (root / "Dockerfile").read_text()
    monkeypatch.delenv("CLOUD_NTE_APP_VERSION", raising=False)
    assert runpy.run_path(str(root / "src/cloud_nte/__init__.py"))["__version__"] == version
    for folder in (DESKTOP, root / "frontend"):
        assert json.loads((folder / "package.json").read_bytes())["version"] == version
        lock = json.loads((folder / "package-lock.json").read_bytes())
        assert lock["version"] == lock["packages"][""]["version"] == version
    for lockfile, name in [(root / "uv.lock", "cloud-nte"), (DESKTOP / "Cargo.lock", BINARY)]:
        packages = tomllib.loads(lockfile.read_text())["package"]
        assert next(p["version"] for p in packages if p["name"] == name) == version


def test_display_name_is_independent_of_the_executable_and_linux_resources():
    base = json.loads((DESKTOP / "tauri.conf.json").read_bytes())
    assert base["productName"] == NAME
    assert base["version"] == release_assets.SHELL_VERSION
    assert base["bundle"]["publisher"] == NAME
    assert base["identifier"] == IDENTIFIER
    assert tomllib.loads((DESKTOP / "Cargo.toml").read_text())["package"]["name"] == BINARY
    assert base.get("mainBinaryName", BINARY) == BINARY
    assert f"<title>{NAME}</title>" in (DESKTOP / "ui/index.html").read_text("utf-8")
    linux = json.loads((DESKTOP / "tauri.linux.conf.json").read_bytes())
    # Tauri generates both the DEB package name and /usr/lib/<productName> from this.
    assert linux["productName"] == "Cloud NTE"
    entry = DESKTOP / linux["bundle"]["linux"]["deb"]["desktopTemplate"]
    lines = entry.read_text("utf-8").splitlines()
    assert f"Name={NAME}" in lines and f"Name[zh_CN]={NAME}" in lines
    assert "Exec={{exec}}{{exec_arg}}" in lines and "Icon={{icon}}" in lines


def test_windows_both_languages_keep_the_preview_upgrade_code_and_chinese_name():
    config = json.loads((DESKTOP / "tauri.windows.conf.json").read_bytes())
    windows = config["bundle"]["windows"]
    assert windows["nsis"]["installMode"] == "currentUser"
    wix = windows["wix"]
    assert uuid.UUID(wix["upgradeCode"]) == uuid.uuid5(uuid.NAMESPACE_DNS, "Cloud NTE.exe.app.x64")
    assert set(wix["language"]) == {"zh-CN", "en-US"}
    for language, override in wix["language"].items():
        locale = ET.parse(DESKTOP / override["localePath"]).getroot()
        assert locale.get("Culture") == language.lower()
        assert locale.get("Codepage") == "936"
        assert locale.findtext("{*}String[@Id='TauriCodepage']") == "936"
    assert windows_smoke.HOST_EXE == BINARY + ".exe"
    assert windows_smoke.is_main_window(NAME, "TAO")
    assert not windows_smoke.is_main_window("Cloud NTE", "TAO")
    assert not windows_smoke.is_main_window(NAME, "#32770")


def make_app(bundle):
    app = bundle / "macos" / f"{NAME}.app"
    executable = app / "Contents/MacOS" / BINARY
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"host")
    info = plistlib.loads((DESKTOP / "Info.plist").read_bytes())
    info.update(CFBundleName=NAME, CFBundleExecutable=BINARY, CFBundleIdentifier=IDENTIFIER)
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
    config = json.loads((DESKTOP / "tauri.macos.conf.json").read_bytes())
    target = "Resources/zh-Hans.lproj/InfoPlist.strings"
    names = DESKTOP / config["bundle"]["macOS"]["files"][target]
    localized = app / "Contents" / target
    localized.parent.mkdir(parents=True)
    localized.write_bytes(names.read_bytes())
    for key in ("CFBundleDisplayName", "CFBundleName"):
        assert f'"{key}" = "{NAME}";' in localized.read_text("utf-8")
    return app


def test_collect_localized_bundles_preserves_all_nine_english_download_names(tmp_path, monkeypatch):
    def ditto(args, *, check):
        assert check and args[0] == "ditto" and "--keepParent" in args
        assert args[-2].name == f"{NAME}.app"
        # Match ditto's UTF-8 bytes with the encoding bit unset in both ZIP headers.
        raw = Path(args[-1])
        placeholder = "x" * len(NAME.encode())
        with zipfile.ZipFile(raw, "w") as native:
            entry = zipfile.ZipInfo(f"{placeholder}.app/Contents/MacOS/{BINARY}")
            entry.external_attr = 0o100755 << 16
            native.writestr(entry, b"host")
            native.writestr(f"__MACOSX/._{placeholder}.app", b"metadata")
        raw.write_bytes(raw.read_bytes().replace(placeholder.encode(), NAME.encode()))

    monkeypatch.setattr(release_assets.subprocess, "run", ditto)
    output = tmp_path / "desktop-output"
    for target in release_assets.TARGETS:
        bundle = tmp_path / target
        if "windows" in target:
            paths = [
                f"nsis/{NAME}_1.0.8_x64-setup.exe",
                f"msi/{NAME}_1.0.8_x64_en-US.msi",
                f"msi/{NAME}_1.0.8_x64_zh-CN.msi",
            ]
        elif "linux" in target:
            paths = ["deb/Cloud NTE_1.0.8_amd64.deb", "appimage/Cloud NTE_1.0.8_amd64.AppImage"]
        else:
            make_app(bundle)
            paths = [f"dmg/{NAME}_1.0.8_{target.split('-')[0]}.dmg"]
        for path in paths:
            (bundle / path).parent.mkdir(parents=True, exist_ok=True)
            (bundle / path).write_bytes(b"installer")
        release_assets.collect(bundle, target, output)
    tag = f"v{release_assets.SHELL_VERSION}"
    release_assets.index(output, tag, "a" * 40)
    meta = json.loads((output / "desktop-latest.json").read_bytes())
    assert meta["version"] == release_assets.SHELL_VERSION and meta["tag"] == tag
    files = meta["files"]
    suffixes = {
        "macos-arm64.dmg",
        "macos-arm64.app.zip",
        "macos-x64.dmg",
        "macos-x64.app.zip",
        "windows-x64.exe",
        "windows-x64-en-US.msi",
        "windows-x64-zh-CN.msi",
        "linux-x64.deb",
        "linux-x64.AppImage",
    }
    assert set(files) == {f"Cloud-NTE-{release_assets.SHELL_VERSION}-{s}" for s in suffixes}
    for archive in output.glob("*.app.zip"):
        with zipfile.ZipFile(archive) as packaged:
            entry = packaged.getinfo(f"{NAME}.app/Contents/MacOS/{BINARY}")
            assert entry.external_attr >> 16 == 0o100755
            assert packaged.read(entry) == b"host"
            assert packaged.read(f"__MACOSX/._{NAME}.app") == b"metadata"


@pytest.mark.parametrize("key", ["CFBundleName", "CFBundleDisplayName", "CFBundleExecutable"])
def test_mac_export_rejects_a_mismatched_name_or_executable(tmp_path, key):
    app = make_app(tmp_path)
    plist = app / "Contents/Info.plist"
    info = plistlib.loads(plist.read_bytes())
    info[key] = "Cloud NTE"
    plist.write_bytes(plistlib.dumps(info))
    with pytest.raises(ValueError, match="macOS"):
        release_assets.verify_app(app)
