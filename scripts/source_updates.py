"""Select a released source tree for ZIP installations at launcher startup."""

import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.request
from pathlib import Path

from filelock import FileLock

REPO = "alphaply/cloud-nte-script"
TAG = re.compile(r"v\d+\.\d+\.\d+\.\d+")
SHA = re.compile(r"[0-9a-f]{40}")


def version_key(tag):
    return tuple(map(int, tag[1:].split(".")))


def source_tag(directory):
    with (directory / "pyproject.toml").open("rb") as stream:
        return "v" + tomllib.load(stream)["project"]["version"]


def latest_release():
    with urllib.request.urlopen(f"https://api.github.com/repos/{REPO}/tags?per_page=100", timeout=8) as reply:
        tags = json.load(reply)
    stable = [(item["name"], item["commit"]["sha"]) for item in tags
              if TAG.fullmatch(item["name"]) and SHA.fullmatch(item["commit"]["sha"])]
    return max(stable, key=lambda item: version_key(item[0]))


def stage_release(cache, tag, sha):
    destination = cache / f"{tag}-{sha}"
    if destination.is_dir() and source_tag(destination) == tag:
        return destination
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        stage = Path(tmp)
        archive = stage / "source.tar.gz"
        url = f"https://codeload.github.com/{REPO}/tar.gz/{sha}"
        with urllib.request.urlopen(url, timeout=60) as source, archive.open("wb") as out:
            shutil.copyfileobj(source, out)
        prefix = f"cloud-nte-script-{sha}"
        with tarfile.open(archive, "r:gz") as bundle:
            for entry in bundle:
                if (entry.name.split("/")[0] != prefix or not (entry.isfile() or entry.isdir())
                        or ".." in entry.name.split("/") or "\\" in entry.name or ":" in entry.name):
                    raise ValueError("源码归档路径无效")
                bundle.extract(entry, stage, filter="data")
        tree = stage / prefix
        if source_tag(tree) != tag or not (tree / "scripts/start_source.py").is_file():
            raise ValueError("源码与发布标签不符")
        tree.rename(destination)
    return destination


def launch(tree, sha, args, install_root):
    if sys.platform == "win32":
        command = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "RemoteSigned",
                   "-File", str(tree / "scripts/start_windows.ps1")]
    else:
        command = ["sh", str(tree / "start.sh")]
    env = {**os.environ, "CLOUD_NTE_RELEASE_CHILD": "1", "CLOUD_NTE_BUILD_SHA": sha,
           "PATH": str(install_root / ".bootstrap/uv") + os.pathsep + os.environ.get("PATH", "")}
    return subprocess.run([*command, *args], cwd=tree, env=env).returncode


def run_archive_update(root, args, paths):
    """Return a child exit code, or None to continue running the original tree."""
    if (root / ".git").exists() or os.getenv("CLOUD_NTE_RELEASE_CHILD") == "1":
        return None
    cache = root / ".bootstrap/releases"
    cache.mkdir(parents=True, exist_ok=True)
    active = cache / "active"
    with FileLock(cache / "update.lock"):
        current = source_tag(root)
        tree = None
        sha = ""
        if active.exists():
            name = active.read_text(encoding="ascii").strip()
            tag, _, revision = name.partition("-")
            if (TAG.fullmatch(tag) and SHA.fullmatch(revision) and (cache / name).is_dir()
                    and version_key(tag) > version_key(current)):
                tree, current, sha = cache / name, tag, revision
        if os.getenv("CLOUD_NTE_AUTO_UPDATE", "1") != "0":
            try:
                tag, revision = latest_release()
                if version_key(tag) > version_key(current):
                    print(f"发现新版 {tag}，正在下载源码并准备运行环境…", flush=True)
                    candidate = stage_release(cache, tag, revision)
                    if launch(candidate, revision, ["--prepare-only", *paths], root):
                        raise ValueError("新版环境准备失败")
                    pending = active.with_suffix(".tmp")
                    pending.write_text(candidate.name, encoding="ascii")
                    pending.replace(active)
                    tree, current, sha = candidate, tag, revision
            except (OSError, ValueError, KeyError, TypeError, EOFError, tarfile.TarError,
                    http.client.HTTPException) as exc:
                print(f"更新未完成，继续使用 {current}（{type(exc).__name__}）。", flush=True)
    if tree is not None:
        print(f"从已准备的源码启动 {current}", flush=True)
        return launch(tree, sha, [*args, *paths], root)
    return None
