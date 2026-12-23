"""Retention for explicitly registered, disposable console outputs only.

The console and controller share the exclusive controller lock. Never discover
deletion candidates by walking an existing user's screenshot directory.
"""

import json
import os
import re
import stat
import tempfile
import time
from pathlib import Path

from cloud_nte.orchestration.recording_cleanup import inspection_folders, reported_files

LIMIT = 512 * 1024**2
LOG_CHUNK = 8 * 1024**2
MANIFEST = ".inspection-cache.json"
AUTOMATIC = re.compile(
    r"(?:stream|progress)-[0-9]{16,20}\.jsonl|"
    r"(?:world|phone|guide|characters|city|inspection_[a-z0-9_]{1,60})\.png|"
    r"command_[0-9]+\.(?:png|json)"
)


def signature(path):
    try:
        info = path.lstat()
        if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            return [info.st_mtime_ns, info.st_size]
    except OSError:
        pass
    return None


class InspectionCache:
    def __init__(self, directory: Path, days: int):
        self.enabled = (
            directory.is_dir() and not directory.is_symlink() and not directory.is_junction()
        )
        self.root = directory.resolve()
        self.manifest = self.root / MANIFEST
        self.days = days
        self.entries = {}
        self.logs = []
        if self.enabled and (info := signature(self.manifest)) and info[1] <= 8 * 1024**2:
            try:
                entries = json.loads(self.manifest.read_text(encoding="utf-8"))
                if isinstance(entries, dict):
                    self.entries = {
                        k: v
                        for k, v in entries.items()
                        if AUTOMATIC.fullmatch(k)
                        and isinstance(v, list)
                        and len(v) == 2
                        and all(type(i) is int and i >= 0 for i in v)
                    }
            except (OSError, ValueError, RecursionError):
                pass

    def remember(self, name):
        if self.enabled and AUTOMATIC.fullmatch(name) and (info := signature(self.root / name)):
            self.entries[name] = info

    def log_path(self, kind):
        path = self.root / f"{kind}-{time.time_ns()}.jsonl"
        self.logs.append(path.name)
        return path

    def log_writer(self, kind):
        """Roll at a record boundary so long sessions also run normal retention."""
        path = self.log_path(kind)
        size = 0

        def write(event):
            nonlocal path, size
            line = (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")
            if size and size + len(line) > LOG_CHUNK:
                self.remember(path.name)
                self.logs.remove(path.name)
                self.trim()
                path = self.log_path(kind)
                size = 0
            with path.open("ab") as stream:
                size += stream.write(line)

        return write

    def _save(self):
        if not self.entries and not self.manifest.exists():
            return
        tmp = None
        try:
            with tempfile.NamedTemporaryFile("w", dir=self.root, delete=False) as stream:
                tmp = Path(stream.name)
                json.dump(self.entries, stream)
            tmp.replace(self.manifest)
        except OSError:
            if tmp:
                tmp.unlink(missing_ok=True)

    def trim(self, *, now=None, limit=LIMIT):
        if not self.enabled or self.root.is_symlink() or self.root.is_junction():
            return
        cutoff = int(((time.time() if now is None else now) - self.days * 86400) * 1e9)
        if not self.entries:
            return
        protected = reported_files(
            self.root, inspection_folders(self.root), {".png", ".json", ".jsonl"}
        )
        eligible = {}
        for name, info in list(self.entries.items()):
            path = self.root / name
            if signature(path) != info:
                # A manual edit or replacement no longer belongs to this cache.
                del self.entries[name]
            elif path not in protected and not os.path.lexists(str(path) + ".keep"):
                eligible[name] = info
        size = sum(v[1] for v in eligible.values())
        for name, info in sorted(eligible.items(), key=lambda item: item[1][0]):
            if info[0] > cutoff and size <= limit:
                break
            path = self.root / name
            if os.path.lexists(self.root / ".keep"):
                break
            try:
                if signature(path) == info and not os.path.lexists(str(path) + ".keep"):
                    path.unlink()
                    size -= info[1]
                    del self.entries[name]
            except OSError:
                continue
        self._save()

    def summary(self):
        try:
            total = sum(info[1] for p in self.root.iterdir() if (info := signature(p)))
        except OSError:
            return None
        return dict(
            root_bytes=total,
            tracked_bytes=sum(v[1] for v in self.entries.values()),
            days=self.days,
            limit_bytes=LIMIT,
        )

    def close(self):
        # Log sizes are final only after the browser and stream monitor have stopped.
        for name in self.logs:
            self.remember(name)
        self.trim()
