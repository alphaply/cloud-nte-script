"""Shared native build entry point; run on the target operating system."""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(*command):
    subprocess.run(command, cwd=ROOT, check=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-web", action="store_true")
    args = parser.parse_args()
    if sys.platform not in {"win32", "darwin"}:
        raise SystemExit("Native releases target Windows/macOS; use Docker on Linux")
    if not args.skip_web:
        npm = shutil.which("npm")
        if not npm:
            raise SystemExit("npm is required to build the WebUI")
        run(sys.executable, "scripts/export_openapi.py")
        run(npm, "--prefix", "frontend", "ci", "--no-audit", "--no-fund")
        run(npm, "--prefix", "frontend", "run", "generate:api")
        run(npm, "--prefix", "frontend", "run", "build")
    run(sys.executable, "scripts/prepare_runtime.py")
    run(sys.executable, "-m", "PyInstaller", "--noconfirm", "packaging/cloud-nte.spec")
    if sys.platform == "darwin":
        bundle = ROOT / "dist/CloudNTE.app"
        shutil.copytree(ROOT / ".runtime", bundle / "Contents/Resources/.runtime",
                        symlinks=True)
        # Re-seal only our outer app; retain the vendor's nested Chrome signatures.
        run("codesign", "--force", "--sign", "-", str(bundle))
        run("codesign", "--verify", "--deep", "--strict", str(bundle))
    run(sys.executable, "scripts/native_bundle_smoke.py")
    if sys.platform == "win32":
        archive = Path(shutil.make_archive(str(ROOT / "dist/CloudNTE-Windows-x64"), "zip",
                                           ROOT / "dist", "CloudNTE"))
    else:
        archive = ROOT / "dist/CloudNTE-macOS-arm64.dmg"
        staging = ROOT / "build/dmg-content"
        staging.mkdir(parents=True, exist_ok=True)
        app = staging / "CloudNTE.app"
        if app.exists():
            if app.resolve().parent != staging.resolve():
                raise ValueError("Invalid DMG staging directory")
            shutil.rmtree(app)
        shutil.copytree(ROOT / "dist/CloudNTE.app", app, symlinks=True)
        applications = staging / "Applications"
        if not applications.exists():
            applications.symlink_to("/Applications", target_is_directory=True)
        run("hdiutil", "create", "-volname", "Cloud NTE", "-srcfolder", str(staging),
            "-ov", "-format", "UDZO", str(archive))
    with archive.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    archive.with_suffix(archive.suffix + ".sha256").write_text(
        f"{digest}  {archive.name}\n", encoding="utf-8")
    metadata = json.loads((ROOT / "build/build-info.json").read_text())
    archive.with_suffix(archive.suffix + ".json").write_text(
        json.dumps({**metadata, "artifact": archive.name, "sha256": digest}, indent=2), encoding="utf-8")
    print(f"Release ready: {archive}")


if __name__ == "__main__":
    main()
