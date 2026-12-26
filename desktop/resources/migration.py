"""Copy a trusted local installation without opening its SQLite files for writing."""

import contextlib
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import uuid
from pathlib import Path

SLOT = re.compile(r"data-[0-9a-f]{32}")
SECRETS = (
    ".access.json",
    "admin-token",
    ".session-secret",
    ".share-secret",
    "taygedo-secret.key",
    ".agent-secret",
    "agent_profiles.json",
)
BUSY = "旧目录仍在使用，请先退出旧服务、诊断台和浏览器，再重新导入。"
UNSAFE = "目录中含有链接、挂载点或特殊文件，已停止导入。"
INVALID = "请选择包含云异环助手数据库和 profiles 的完整 .data 目录。"


def info(path):
    item = path.lstat()
    if (
        stat.S_ISLNK(item.st_mode)
        or getattr(item, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError(UNSAFE)
    if stat.S_ISDIR(item.st_mode):
        if path.is_mount():
            raise ValueError(UNSAFE)
    elif not stat.S_ISREG(item.st_mode) or item.st_nlink != 1:
        raise ValueError(UNSAFE)
    return item


def active_data(home, marker=".active-data"):
    flag = home / marker
    if marker == ".active-data" and not os.path.lexists(flag):
        return home / "data"
    if info(flag).st_size > 64:
        raise ValueError("桌面数据目录标记异常。")
    name = flag.read_text("ascii").strip()
    if not SLOT.fullmatch(name) or not stat.S_ISDIR(info(home / name).st_mode):
        raise ValueError("桌面数据目录标记异常。")
    return home / name


def activate(home, data):
    """Called by the new backend only after its startup and health checks succeed."""
    if active_data(home, ".pending-data") != data:
        raise ValueError("导入副本已变化，已保留之前的数据。")
    os.replace(home / ".pending-data", home / ".active-data")


@contextlib.contextmanager
def idle(lock):
    """Match filelock on each platform without truncating existing source lock files."""
    created = False
    flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(lock, flags | os.O_CREAT | os.O_EXCL, 0o600)
        created = True
    except FileExistsError:
        if not stat.S_ISREG(info(lock).st_mode):
            raise ValueError(UNSAFE)
        fd = os.open(lock, flags)
    try:
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError(BUSY) from exc
        yield
    finally:
        original = os.fstat(fd)
        os.close(fd)
        if created:
            with contextlib.suppress(OSError):
                if os.path.samestat(original, lock.lstat()):
                    lock.unlink()


def inventory(source):
    result = {}
    pending = [source / "profiles"]
    for name in (
        *SECRETS,
        "cloud-nte.db",
        "auction.sqlite3",
        "cloud-nte.db-wal",
        "auction.sqlite3-wal",
    ):
        if os.path.lexists(source / name):
            pending.append(source / name)
    while pending:
        path = pending.pop()
        if path.name in {"SingletonLock", "SingletonCookie", "SingletonSocket"}:
            raise ValueError(BUSY)
        meta = info(path)
        if path.parent == source / "profiles" and path.suffix == ".lock":
            continue
        folder = stat.S_ISDIR(meta.st_mode)
        if folder:
            if path.parent == source and path.name != "profiles":
                raise ValueError(INVALID)
            pending.extend(path.iterdir())
        result[path.relative_to(source)] = (
            folder,
            meta.st_dev,
            meta.st_ino,
            meta.st_size,
            meta.st_mtime_ns,
        )
    return result


def verify_database(path):
    # SQLite replays a copied WAL into the copy. Never touch the original SHM or journal.
    with contextlib.closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("数据库自检失败，请检查旧目录后再试。")
        if path.name == "cloud-nte.db":
            tables = {
                row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if not {"accounts", "runs", "schedules", "alembic_version"} <= tables:
                raise ValueError(INVALID)
            if db.execute(
                "SELECT 1 FROM runs WHERE status IN ('running','queued') LIMIT 1"
            ).fetchone():
                raise ValueError(BUSY)
            for (account_id,) in db.execute("SELECT id FROM accounts"):
                if not isinstance(account_id, str) or not re.fullmatch("[0-9a-f]{32}", account_id):
                    raise ValueError(INVALID)
        if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
            raise ValueError(BUSY)


def copy_snapshot(source, dest):
    files = inventory(source)
    for relative, (folder, dev, inode, size, modified) in files.items():
        out = dest / relative
        if folder:
            out.mkdir(mode=0o700)
            continue
        fd = os.open(
            source / relative,
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0),
        )
        with os.fdopen(fd, "rb") as stream:
            item = os.fstat(stream.fileno())
            if (item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns) != (
                dev,
                inode,
                size,
                modified,
            ):
                raise ValueError(BUSY)
            with out.open("xb") as target:
                out.chmod(0o600)
                shutil.copyfileobj(stream, target)
    if inventory(source) != files:
        raise ValueError(BUSY)
    for name in ("cloud-nte.db", "auction.sqlite3"):
        if (dest / name).exists():
            verify_database(dest / name)


def stage(source, home, work, assets):
    """Publish only a pending pointer. Leave the previous selection intact on any failure."""
    if not source.is_absolute() or not source.is_dir() or not (source / "profiles").is_dir():
        raise ValueError(INVALID)
    info(source)
    source = source.resolve(strict=True)
    home = home.resolve(strict=True)
    active = active_data(home).resolve()
    if home.is_relative_to(source):
        raise ValueError(
            f"旧目录「{source}」和桌面版根目录「{home}」需要分开。"
            "请先把旧数据复制到单独的目录，再选择副本导入。"
        )
    for base, label in ((active, "当前账号数据"), (work, "运行环境"), (assets, "浏览器缓存")):
        if source.is_relative_to(base) or base.is_relative_to(source):
            raise ValueError(
                f"旧目录「{source}」和{label}目录「{base}」需要分开。"
                "请先把旧数据复制到单独的目录，再选择副本导入。"
            )
    if not (source / "cloud-nte.db").is_file():
        raise ValueError(INVALID)
    if any(
        os.path.lexists(source / f"{name}-journal") for name in ("cloud-nte.db", "auction.sqlite3")
    ):
        raise ValueError(BUSY)
    dest = home / f"data-{uuid.uuid4().hex}"
    for base, key in ((work, "CLOUD_NTE_DESKTOP_RUNTIME"), (assets, "CLOUD_NTE_RUNTIME_DIR")):
        if dest.is_relative_to(base) or base.is_relative_to(dest):
            raise ValueError(
                f"新数据副本「{dest}」和运行目录「{base}」需要分开。"
                f"请取消设置 {key}，重启云异环助手后再导入。"
            )
    with contextlib.ExitStack() as stack:
        for name in (".controller.lock", ".inspection.lock"):
            stack.enter_context(idle(source / name))
        info(source / "profiles")
        for lock in (source / "profiles").glob("*.lock"):
            stack.enter_context(idle(lock))
        dest.mkdir(mode=0o700)
        try:
            copy_snapshot(source, dest)
            with tempfile.NamedTemporaryFile(
                "w", dir=home, delete=False, encoding="ascii"
            ) as marker:
                marker.write(dest.name)
            try:
                os.replace(marker.name, home / ".pending-data")
            finally:
                Path(marker.name).unlink(missing_ok=True)
        except BaseException:
            shutil.rmtree(dest, ignore_errors=True)
            raise
    return dest
