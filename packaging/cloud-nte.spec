from pathlib import Path
import json
import subprocess
import sys
from PyInstaller.utils.hooks import collect_all, collect_submodules

root = Path(SPECPATH).parent
try:
    revision = subprocess.check_output(["git", "rev-parse", "--short=12", "HEAD"], cwd=root, text=True).strip()
except (OSError, subprocess.CalledProcessError):
    revision = "development"
metadata = root / "build" / "build-info.json"
metadata.parent.mkdir(exist_ok=True)
metadata.write_text(json.dumps({"build_sha": revision}), encoding="utf-8")
datas = [(str(root / "frontend" / "dist"), "frontend/dist"),
         (str(metadata), "."),
         (str(root / "src" / "cloud_nte" / "game" / "assets"), "cloud_nte/game/assets"),
         (str(root / "src" / "cloud_nte" / "game" / "modules" / "stamina" / "assets"), "cloud_nte/game/modules/stamina/assets"),
         (str(root / "src" / "cloud_nte" / "game" / "inspection" / "control.js"), "cloud_nte/game/inspection"),
         (str(root / "src" / "cloud_nte" / "game" / "modules" / "heist" / "assets"), "cloud_nte/game/modules/heist/assets"),
         (str(root / "src" / "cloud_nte" / "game" / "modules" / "heist" / "routes" / "assets"), "cloud_nte/game/modules/heist/routes/assets"),
         (str(root / "src" / "cloud_nte" / "game" / "modules" / "heist" / "routes" / "LICENSE"), "cloud_nte/game/modules/heist/routes"),
         (str(root / "THIRD_PARTY_NOTICES.md"), "."),
         (str(root / "src" / "cloud_nte" / "migrations"), "cloud_nte/migrations")]
if sys.platform != "darwin":
    datas.append((str(root / ".runtime"), ".runtime"))
binaries = []
hiddenimports = ["uvicorn.logging", "uvicorn.loops.asyncio", "uvicorn.protocols.http.h11_impl",
                 "uvicorn.protocols.websockets.websockets_impl", "uvicorn.lifespan.on",
                 "sqlalchemy.dialects.sqlite"]
for package in ("playwright", "rapidocr", "onnxruntime", "openvino"):
    package_datas, package_binaries, package_imports = collect_all(package)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_imports
hiddenimports += collect_submodules("cloud_nte")
a = Analysis([str(root / "scripts" / "windows_entry.py")], pathex=[str(root / "src")],
             binaries=binaries, datas=datas, hiddenimports=hiddenimports,
             excludes=["torch", "tensorflow", "paddle", "matplotlib", "IPython"])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="CloudNTE", console=sys.platform != "darwin")
coll = COLLECT(exe, a.binaries, a.datas, name="CloudNTE")
if sys.platform == "darwin":
    app = BUNDLE(coll, name="CloudNTE.app", bundle_identifier="com.cloudnte.controller",
                 info_plist={"LSMinimumSystemVersion": "15.0", "NSHighResolutionCapable": True})
