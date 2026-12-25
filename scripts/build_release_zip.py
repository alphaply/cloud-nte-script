#!/usr/bin/env python3
"""Build a minimal prebuilt release ZIP, SHA256SUMS.txt, and latest.json.

This script packages only runtime-required code, launcher scripts, compiled
frontend static assets (`frontend/dist` and `src/cloud_nte/game/inspection/static`),
and dependency manifests (`pyproject.toml`, `uv.lock`) while strictly excluding
development, user-data, and cache artifacts.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import posixpath
import subprocess
import tomllib
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterable

DEFAULT_REPO = "alphaply/cloud-nte-script"
META_FILENAME = ".release_meta.json"

# Exact root files to include if present.
ROOT_FILES: tuple[str, ...] = (
    "pyproject.toml",
    "uv.lock",
    "runtime-manifest.json",
    "start.sh",
    "start.bat",
    "Start.command",
    "Start-CloudNTE.cmd",
    "Start-CloudNTE.desktop",
    "README.md",
    "THIRD_PARTY_NOTICES.md",
    ".python-version",
)

# Relative directories to include recursively (subject to strict exclusion rules).
INCLUDED_DIRS: tuple[str, ...] = (
    "src",
    "scripts",
    "frontend/dist",
)

# Top-level names that must NEVER appear in a release bundle.
EXCLUDED_TOP_LEVEL: frozenset[str] = frozenset(
    {
        ".git",
        ".github",
        ".venv",
        "venv",
        "node_modules",
        "data",
        ".data",
        ".runtime",
        ".bootstrap",
        ".update_backup",
        ".update_state.json",
        "tests",
        "docs",
        "build",
        "dist",
        "artifacts",
        "profiles",
        "logs",
        "config",
        "test-results",
        "playwright-report",
        ".pytest_cache",
        ".ruff_cache",
        "htmlcov",
        ".coverage",
        "admin-token",
    }
)

# Path segment names excluded at any depth.
EXCLUDED_DIR_NAMES: frozenset[str] = frozenset(
    {
        "__pycache__",
        ".git",
        ".venv",
        "venv",
        "node_modules",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
    }
)

# File suffixes / exact names excluded at any depth.
EXCLUDED_FILE_NAMES: frozenset[str] = frozenset(
    {
        ".DS_Store",
        "Thumbs.db",
        "admin-token",
        ".env",
    }
)
EXCLUDED_SUFFIXES: tuple[str, ...] = (
    ".pyc",
    ".pyo",
    ".pyd",
    ".db",
    ".db-shm",
    ".db-wal",
    ".sqlite",
    ".sqlite3",
    ".log",
    ".spec.local",
)


@dataclass(frozen=True)
class ReleaseBundleResult:
    version: str
    tag: str
    asset_name: str
    zip_path: Path
    sha256: str
    size: int
    checksums_path: Path
    latest_json_path: Path
    latest_manifest: dict
    release_meta: dict
    file_count: int


def read_pyproject(root: Path) -> tuple[str, str]:
    with (root / "pyproject.toml").open("rb") as fh:
        data = tomllib.load(fh)
    project = data.get("project", {})
    version = str(project.get("version") or "").strip().removeprefix("v")
    if not version:
        raise ValueError("pyproject.toml is missing [project].version")
    requires_python = str(project.get("requires-python") or ">=3.12,<3.13")
    return version, requires_python


def detect_git_commit(root: Path) -> str:
    env_sha = (os.environ.get("GITHUB_SHA") or os.environ.get("BUILD_SHA") or "").strip()
    if env_sha:
        return env_sha
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except OSError:
        pass
    return "unknown"


def is_excluded_relpath(rel_posix: str) -> bool:
    """Return True if a POSIX relative path must never be packaged."""
    normalized = posixpath.normpath(rel_posix).lstrip("/")
    if not normalized or normalized == "." or normalized.startswith(".."):
        return True
    parts = normalized.split("/")
    top = parts[0]
    if top in EXCLUDED_TOP_LEVEL or top == ".env" or top.startswith(".env."):
        return True
    # Exclude frontend source/tooling directories; only frontend/dist is shipped.
    if top == "frontend" and (len(parts) < 2 or parts[1] != "dist"):
        return True
    for segment in parts[:-1]:
        if segment in EXCLUDED_DIR_NAMES:
            return True
    filename = parts[-1]
    if filename in EXCLUDED_FILE_NAMES or filename.startswith(".env."):
        return True
    if any(filename.endswith(suffix) for suffix in EXCLUDED_SUFFIXES):
        return True
    return False


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def compute_directory_sha256(directory: Path) -> str:
    digest = hashlib.sha256()
    if not directory.is_dir():
        return ""
    for path in sorted(p for p in directory.rglob("*") if p.is_file()):
        rel = path.relative_to(directory).as_posix()
        digest.update(rel.encode("utf-8") + b"\0")
        digest.update(bytes.fromhex(file_sha256(path)))
    return digest.hexdigest()


def collect_bundle_files(
    root: Path,
    *,
    allow_missing_frontend: bool = False,
) -> list[tuple[Path, str]]:
    """Collect (absolute_path, archive_posix_path) tuples for the prebuilt release."""
    root = root.resolve()
    entries: dict[str, Path] = {}

    for filename in ROOT_FILES:
        candidate = root / filename
        if candidate.is_file() and not is_excluded_relpath(filename):
            entries[filename] = candidate

    frontend_index = root / "frontend" / "dist" / "index.html"
    if not allow_missing_frontend and not frontend_index.is_file():
        raise FileNotFoundError(
            f"Compiled frontend not found at {frontend_index}. "
            "Run `npm --prefix frontend run build` first."
        )

    console_js = root / "src" / "cloud_nte" / "game" / "inspection" / "static" / "control.js"
    if not allow_missing_frontend and not console_js.is_file():
        raise FileNotFoundError(
            f"Compiled console UI not found at {console_js}. "
            "Run `npm --prefix frontend run build:console` first."
        )

    for rel_dir in INCLUDED_DIRS:
        base = root / rel_dir
        if not base.is_dir():
            continue
        for item in sorted(base.rglob("*")):
            if not item.is_file() or item.is_symlink():
                continue
            rel = item.relative_to(root).as_posix()
            if is_excluded_relpath(rel):
                continue
            entries[rel] = item

    # Sanity check critical runtime entrypoints.
    required = ("pyproject.toml", "src/cloud_nte/__init__.py", "src/cloud_nte/cli.py")
    missing = [req for req in required if req not in entries]
    if missing:
        raise FileNotFoundError(f"Missing required runtime files: {', '.join(missing)}")

    return [(entries[rel], rel) for rel in sorted(entries)]


def _write_zip_entry(
    archive: zipfile.ZipFile,
    source: Path,
    arcname: str,
    *,
    fixed_time: tuple[int, int, int, int, int, int] = (2025, 1, 1, 0, 0, 0),
) -> None:
    st = source.stat()
    info = zipfile.ZipInfo(filename=arcname, date_time=fixed_time)
    info.compress_type = zipfile.ZIP_DEFLATED
    # Preserve executable bit for shell launchers (e.g. start.sh, Start.command).
    mode = (st.st_mode & 0o777) or 0o644
    info.external_attr = (0o100000 | mode) << 16
    archive.writestr(info, source.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)


def build_release_bundle(
    root: Path,
    output_dir: Path,
    *,
    tag: str | None = None,
    commit: str | None = None,
    notes: str = "",
    repo: str = DEFAULT_REPO,
    published_at: str | None = None,
    allow_missing_frontend: bool = False,
) -> ReleaseBundleResult:
    root = root.resolve()
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    pyproject_version, requires_python = read_pyproject(root)
    if tag:
        clean_tag = tag.strip()
        if not clean_tag.startswith("v"):
            clean_tag = f"v{clean_tag}"
        version = clean_tag.removeprefix("v")
    else:
        version = pyproject_version
        clean_tag = f"v{version}"

    resolved_commit = (commit or "").strip() or detect_git_commit(root)
    timestamp = published_at or datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    files = collect_bundle_files(root, allow_missing_frontend=allow_missing_frontend)

    frontend_dist = root / "frontend" / "dist"
    has_prebuilt_frontend = (frontend_dist / "index.html").is_file()
    release_meta = {
        "schema_version": 1,
        "version": version,
        "tag": clean_tag,
        "commit": resolved_commit,
        "built_at": timestamp,
        "prebuilt_frontend": has_prebuilt_frontend,
        "frontend_dist_sha256": compute_directory_sha256(frontend_dist) if has_prebuilt_frontend else "",
    }

    asset_name = f"cloud-nte-script-{clean_tag}-prebuilt.zip"
    zip_path = output_dir / asset_name
    tmp_zip = output_dir / f".{asset_name}.tmp"

    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for src_path, arcname in files:
                _write_zip_entry(zf, src_path, arcname)
            meta_info = zipfile.ZipInfo(filename=META_FILENAME, date_time=(2025, 1, 1, 0, 0, 0))
            meta_info.compress_type = zipfile.ZIP_DEFLATED
            meta_info.external_attr = (0o100644) << 16
            zf.writestr(
                meta_info,
                (json.dumps(release_meta, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
                compress_type=zipfile.ZIP_DEFLATED,
            )
        tmp_zip.replace(zip_path)
    finally:
        if tmp_zip.exists():
            tmp_zip.unlink()

    sha256 = file_sha256(zip_path)
    size = zip_path.stat().st_size

    checksums_path = output_dir / "SHA256SUMS.txt"
    checksums_path.write_text(f"{sha256}  {asset_name}\n", encoding="utf-8")

    download_url = f"https://github.com/{repo}/releases/download/{clean_tag}/{asset_name}"
    latest_manifest = {
        "schema_version": 1,
        "version": version,
        "tag": clean_tag,
        "published_at": timestamp,
        "asset_name": asset_name,
        "sha256": sha256,
        "size": size,
        "download_url": download_url,
        "notes": notes.strip(),
        "requires_python": requires_python,
    }
    latest_json_path = output_dir / "latest.json"
    latest_json_path.write_text(
        json.dumps(latest_manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    return ReleaseBundleResult(
        version=version,
        tag=clean_tag,
        asset_name=asset_name,
        zip_path=zip_path,
        sha256=sha256,
        size=size,
        checksums_path=checksums_path,
        latest_json_path=latest_json_path,
        latest_manifest=latest_manifest,
        release_meta=release_meta,
        file_count=len(files) + 1,
    )


def verify_bundle_zip(zip_path: Path) -> list[str]:
    """Return a list of validation errors for a built release zip (empty means OK)."""
    errors: list[str] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = zf.namelist()
        name_set = set(names)
        for required in (
            "pyproject.toml",
            "src/cloud_nte/__init__.py",
            "src/cloud_nte/cli.py",
            META_FILENAME,
        ):
            if required not in name_set:
                errors.append(f"missing required entry: {required}")
        for name in names:
            if name == META_FILENAME:
                continue
            if is_excluded_relpath(name):
                errors.append(f"excluded path leaked into bundle: {name}")
    return errors


def _parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build Cloud NTE prebuilt release ZIP and metadata")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output-dir", type=Path, default=Path("dist/release"))
    parser.add_argument("--tag", default="", help="Release tag, e.g. v0.1.5.8 (defaults to pyproject version)")
    parser.add_argument("--commit", default="", help="Git commit SHA embedded in .release_meta.json")
    parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub owner/repo for download_url")
    parser.add_argument("--notes", default="", help="Inline release notes summary")
    parser.add_argument("--notes-file", type=Path, default=None, help="Read release notes from UTF-8 file")
    parser.add_argument("--allow-missing-frontend", action="store_true", help="Skip frontend dist check (testing only)")
    return parser.parse_args(list(argv) if argv is not None else None)


def main(argv: Iterable[str] | None = None) -> int:
    args = _parse_args(argv)
    notes = args.notes
    if args.notes_file and args.notes_file.is_file():
        notes = args.notes_file.read_text(encoding="utf-8")
    result = build_release_bundle(
        root=args.root,
        output_dir=args.output_dir,
        tag=args.tag or None,
        commit=args.commit or None,
        notes=notes,
        repo=args.repo,
        allow_missing_frontend=args.allow_missing_frontend,
    )
    errors = verify_bundle_zip(result.zip_path)
    if errors:
        raise SystemExit("Release bundle verification failed:\n" + "\n".join(errors))
    print(
        json.dumps(
            {
                "tag": result.tag,
                "version": result.version,
                "asset_name": result.asset_name,
                "size_mb": round(result.size / (1024 * 1024), 2),
                "sha256": result.sha256,
                "file_count": result.file_count,
                "output_dir": str(result.zip_path.parent),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
