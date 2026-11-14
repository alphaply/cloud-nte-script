"""Download version-pinned full Chrome and CPU OCR models into a relocatable bundle."""

import argparse
import hashlib
import json
import os
import stat
import sys
import urllib.request
import zipfile
from pathlib import Path


def browser(runtime: Path, manifest: dict):
    target = "win64" if sys.platform == "win32" else "linux64"
    archive = runtime / f"chrome-{target}.zip"
    url = f"https://storage.googleapis.com/chrome-for-testing-public/{manifest['chrome_version']}/{target}/chrome-{target}.zip"
    print(f"Downloading full Chrome {manifest['chrome_version']} ({target})", flush=True)
    with urllib.request.urlopen(url, timeout=120) as response, archive.open("wb") as output:
        while chunk := response.read(1024 * 1024):
            output.write(chunk)
    digest = hashlib.file_digest(archive.open("rb"), "sha256").hexdigest()
    with zipfile.ZipFile(archive) as bundle:
        for item in bundle.infolist():
            destination = (runtime / item.filename).resolve()
            if not destination.is_relative_to(runtime.resolve()):
                raise ValueError("Archive member escapes runtime directory")
            bundle.extract(item, runtime)
            if os.name != "nt" and not item.is_dir():
                mode = item.external_attr >> 16
                if mode & stat.S_IXUSR:
                    destination.chmod(0o755)
    archive.unlink()
    manifest["chrome_archive_sha256"] = digest
    manifest["platform"] = target


def models(runtime: Path):
    import rapidocr
    import yaml
    from rapidocr.utils.download_models import download_models

    config = yaml.safe_load((Path(rapidocr.__file__).parent / "config.yaml").read_text())
    config["Global"]["model_root_dir"] = str((runtime / "models").resolve())
    config["Global"]["log_level"] = "warning"
    config["EngineConfig"]["onnxruntime"].update(
        intra_op_num_threads=2, inter_op_num_threads=1, use_cuda=False, use_dml=False
    )
    for task in ("Det", "Cls", "Rec"):
        config[task].update(ocr_version="PP-OCRv4", model_type="mobile")
    config_path = runtime / "ocr-config.yaml"
    config_path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    download_models(config_path)
    # The application resolves this against its bundle directory, not the build machine.
    config["Global"]["model_root_dir"] = "models"
    config_path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path(".runtime"))
    parser.add_argument("--browser-only", action="store_true")
    parser.add_argument("--models-only", action="store_true")
    args = parser.parse_args()
    runtime = args.output.resolve()
    runtime.mkdir(parents=True, exist_ok=True)
    source = Path(__file__).resolve().parents[1] / "runtime-manifest.json"
    manifest = json.loads(source.read_text())
    existing = runtime / "manifest.json"
    if existing.exists():
        previous = json.loads(existing.read_text())
        if previous.get("chrome_version") == manifest["chrome_version"]:
            manifest.update(previous)
    if not args.models_only:
        browser(runtime, manifest)
    if not args.browser_only:
        models(runtime)
        manifest["ocr_models"] = "PP-OCRv4 mobile / CPU"
        manifest["model_sha256"] = {
            path.name: hashlib.file_digest(path.open("rb"), "sha256").hexdigest()
            for path in (runtime / "models").rglob("*.onnx")
        }
    existing.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print("Runtime prepared:", runtime)


if __name__ == "__main__":
    main()
