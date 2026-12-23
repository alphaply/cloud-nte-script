"""Expire generated inspection videos inside the configured data directory."""

import os
import re
import stat
from pathlib import Path
from urllib.parse import unquote

VIDEO_SUFFIXES = {".webm", ".mp4", ".m4v", ".mkv", ".avi", ".mov"}
REPORT_LINK = re.compile(r"\]\((?:<([^>\r\n]+)>|([^\s)]+))\)")


def inspection_folders(root):
    for folder, subdirs, names in os.walk(root, followlinks=False):
        path = Path(folder)
        if ".keep" in names:
            subdirs.clear()
            continue
        subdirs[:] = [
            name for name in subdirs
            if not (path / name).is_symlink() and not (path / name).is_junction()
            and not name.startswith(("acceptance-", "验收-", "archive", "inspection-archive"))
        ]
        if not path.resolve().is_relative_to(root):
            subdirs.clear()
            continue
        yield path, set(names)


def reported_files(root, folders, suffixes):
    protected = set()
    for folder, names in folders:
        for name in names:
            if not name.endswith(".md"):
                continue
            path = folder / name
            try:
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_size > 1024 * 1024:
                    continue
                body = path.read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                continue
            for match in REPORT_LINK.finditer(body):
                target = Path(unquote(match[1] or match[2]))
                if target.suffix.lower() in suffixes:
                    reference = (folder / target).resolve()
                    if reference.is_relative_to(root):
                        protected.add(reference)
    return protected


def expire_inspection_recordings(directory: Path, cutoff: float, *, remove: bool = False):
    if directory.is_symlink() or directory.is_junction() or not directory.is_dir():
        return
    root = directory.resolve(strict=True)
    protected = reported_files(root, inspection_folders(root), VIDEO_SUFFIXES)
    for path, names in inspection_folders(root):
        for name in sorted(names):
            candidate = path / name
            video = candidate.with_suffix("") if candidate.suffix == ".part" else candidate
            if (video.suffix.lower() not in VIDEO_SUFFIXES or f"{name}.keep" in names
                or candidate in protected):
                continue
            try:
                info = candidate.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_mtime > cutoff:
                    continue
                if remove:
                    candidate.unlink()
            except OSError:
                # An open recording or download on Windows can be retried next time.
                continue
            yield candidate.relative_to(root).as_posix(), info.st_size
