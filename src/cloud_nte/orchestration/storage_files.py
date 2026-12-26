"""Enumerate files owned by Cloud NTE. Unknown files and links are never cleanup targets."""

import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path

from cloud_nte.orchestration.inspection_cache import InspectionCache, signature
from cloud_nte.orchestration.preferences import ARTIFACT_NAME
from cloud_nte.orchestration.recording_cleanup import (
    expire_inspection_recordings,
    inspection_folders,
    reported_files,
)

UV_BUCKET = re.compile(
    r"(?:archive|wheels|simple|sdists|interpreter|flat-index|builds|environments|git)-v\d+"
)
ROTATED_LOG = re.compile(r"desktop\.previous\.log|(?:cloud-nte|desktop)\.log\.\d+")
TEMPORARY = re.compile(r"\.(?:update-dl|update-stage)-[a-z0-9_]{8}")
UV_TAG = b"Signature: 8a477f597d28d172789f06886806bc55"


def regular(info):
    return stat.S_ISREG(info.st_mode) and not reparse(info)


def reparse(info):
    return getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT


def directory(path):
    try:
        info = path.lstat()
        return stat.S_ISDIR(info.st_mode) and not reparse(info)
    except OSError:
        return False


def cache_pointer(path, info, cache):
    """uv uses wheel-index symlinks on Unix. Only unlink the index entry, never its target."""
    if not cache or not stat.S_ISLNK(info.st_mode) or path.is_junction():
        return False
    try:
        target = (path.parent / path.readlink()).resolve().relative_to(cache)
        return len(target.parts) == 2 and bool(re.fullmatch(r"archive-v\d+", target.parts[0]))
    except (OSError, ValueError, RuntimeError):
        return False


def walk(root, *, cache=None):
    """Use lstat at every level, skipping mounts, symlinks and Windows junctions."""
    if not directory(root):
        return
    try:
        device = root.lstat().st_dev
        stack = [(root, True)]
        while stack:
            folder, allowed = stack.pop()
            if not directory(folder):
                continue
            allowed = allowed and not os.path.lexists(folder / ".keep")
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        try:
                            # DirEntry.stat on Windows can zero out device, inode and link count.
                            info = (
                                os.lstat(entry.path)
                                if os.name == "nt"
                                else entry.stat(follow_symlinks=False)
                            )
                        except OSError:
                            continue
                        path = Path(entry.path)
                        if info.st_dev != device:
                            continue
                        if cache_pointer(path, info, cache):
                            yield path, info, allowed
                        elif reparse(info):
                            continue
                        elif regular(info):
                            yield path, info, allowed
                        elif stat.S_ISDIR(info.st_mode) and not path.is_mount():
                            stack.append((path, allowed))
            except OSError:
                continue
    except OSError:
        return


def inspection_files(root):
    if not directory(root) or os.path.lexists(root / ".keep"):
        return set()
    root = root.resolve()
    automated = InspectionCache(root, days=1).entries
    protected = reported_files(root, inspection_folders(root), {".png", ".json", ".jsonl"})
    files = {
        root / name
        for name, stamp in automated.items()
        if signature(root / name) == stamp and root / name not in protected
    }
    for name, _ in expire_inspection_recordings(root, time.time()):
        if "recordings" not in Path(name).parts:
            files.add(root / name)
    return files


def managed_folders(work):
    if not work or not directory(work) or os.path.lexists(work / ".keep"):
        return
    cache = work / "uv-cache"
    tag = cache / "CACHEDIR.TAG"
    if directory(cache) and not os.path.lexists(cache / ".keep"):
        try:
            if (
                regular(tag.lstat())
                and tag.stat().st_size <= 4096
                and tag.read_bytes().startswith(UV_TAG)
            ):
                for bucket in cache.iterdir():
                    if UV_BUCKET.fullmatch(bucket.name):
                        yield bucket
        except OSError:
            pass
    for root, pattern in (
        (work, re.compile(r"\.seed-[a-z0-9_]{8}")),
        (work / "app", TEMPORARY),
        (work / "assets", re.compile(r"\.chrome-download-[a-z0-9_]{8}")),
    ):
        if directory(root) and not os.path.lexists(root / ".keep"):
            for path in root.iterdir():
                if pattern.fullmatch(path.name):
                    yield path


def stamp(info):
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size, info.st_nlink


@dataclass(frozen=True)
class Candidate:
    root: Path
    path: Path
    identity: tuple[int, ...]
    category: str

    @property
    def size(self):
        return self.identity[3]

    @property
    def reclaimable(self):
        # On Windows uv can hard-link a cache file into the active environment.
        return self.size if self.identity[4] == 1 else 0

    def remove(self):
        for parent in self.path.parents:
            if not directory(parent) or os.path.lexists(parent / ".keep"):
                return False
            if parent == self.root:
                break
        else:
            return False
        if os.path.lexists(str(self.path) + ".keep"):
            return False
        info = self.path.lstat()
        pointer = self.category == "downloads" and cache_pointer(
            self.path, info, self.root / "uv-cache"
        )
        if (not regular(info) and not pointer) or stamp(info) != self.identity:
            return False
        self.path.unlink()
        return True


def inventory(data, work, categories):
    candidates = []
    protected = 0
    data = data.resolve()
    diagnostics = (
        inspection_files(data / "game-inspection") if "diagnostics" in categories else set()
    )
    for path, info, allowed in walk(data):
        if (
            "diagnostics" in categories
            and allowed
            and info.st_nlink == 1
            and (
                (path.parent == data / "artifacts" and ARTIFACT_NAME.fullmatch(path.name))
                or (path.parent == data / "logs" and ROTATED_LOG.fullmatch(path.name))
                or path in diagnostics
            )
            and not os.path.lexists(str(path) + ".keep")
        ):
            candidates.append(Candidate(data, path, stamp(info), "diagnostics"))
        else:
            protected += info.st_size
    if "downloads" in categories and work:
        for root in managed_folders(work):
            if not directory(root) or root.is_mount():
                continue
            cache = root.parent if root.parent == work / "uv-cache" else None
            for path, info, allowed in walk(root, cache=cache):
                if allowed and not os.path.lexists(str(path) + ".keep"):
                    candidates.append(Candidate(work, path, stamp(info), "downloads"))
    return candidates, protected
