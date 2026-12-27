"""Verified data-only catalog snapshots shared by the controller and combat workers."""

import hashlib
import json
import logging
import shutil
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from filelock import FileLock, Timeout
from pydantic import Field, HttpUrl, ValidationError, field_validator, model_validator
from sqlalchemy import select

from cloud_nte import __version__
from cloud_nte.core.catalog_schema import (
    CodesCatalog,
    NoticesCatalog,
    PresetsCatalog,
    ProfilesV2Pack,
    RemoteManifest,
    SynergiesCatalog,
    version_parts,
)
from cloud_nte.core.docs_sites import DOCS_SITES, RETIRED_DOCS_BASE
from cloud_nte.core.models import AppPreference, RemoteRedeemCode
from cloud_nte.core.schemas import StrictModel

PREFERENCE = "remote_catalog"
logger = logging.getLogger(__name__)
DEFAULT_SOURCES = tuple({"label": label, "url": url} for label, url in DOCS_SITES)
_DOCUMENTS = {
    "profiles_v2": (ProfilesV2Pack, "profiles"),
    "synergies": (SynergiesCatalog, "reactions"),
    "codes": (CodesCatalog, "codes"),
    "presets": (PresetsCatalog, "presets"),
    "notices": (NoticesCatalog, "notices"),
}


def _http_url(value: str, *, proxy=False) -> str:
    value = value.strip()
    parts = urlsplit(value)
    if (
        not parts.netloc
        or parts.query
        or parts.fragment
        or "\\" in value
        or (not proxy and parts.username is not None)
        or (proxy and parts.path not in ("", "/"))
    ):
        raise ValueError("请填写有效的 HTTP(S) 地址，不带查询参数或片段")
    return str(HttpUrl(value)).rstrip("/") + "/"


class CatalogSource(StrictModel):
    label: str = Field(default="自定义源", min_length=1, max_length=80)
    url: str = Field(max_length=2048)

    @field_validator("url")
    @classmethod
    def valid_url(cls, value):
        return _http_url(value)


def _default_sources():
    return [CatalogSource(**source) for source in DEFAULT_SOURCES]


class RemoteCatalogSettings(StrictModel):
    sources: list[CatalogSource] = Field(
        default_factory=_default_sources,
        min_length=1,
        max_length=8,
    )
    proxy_enabled: bool = False
    proxy_url: str = Field(default="", max_length=2048)
    auto_sync: bool = True

    @field_validator("sources", mode="before")
    @classmethod
    def source_urls(cls, values):
        if isinstance(values, list):
            return [{"url": item} if isinstance(item, str) else item for item in values]
        return values

    @field_validator("sources")
    @classmethod
    def active_sources(cls, sources):
        return [s for s in sources if s.url != RETIRED_DOCS_BASE] or _default_sources()

    @model_validator(mode="after")
    def check_proxy(self):
        if self.proxy_url:
            self.proxy_url = _http_url(self.proxy_url, proxy=True)
        if self.proxy_enabled and not self.proxy_url:
            raise ValueError("请填写代理地址或关闭代理")
        return self


def read_settings(db) -> RemoteCatalogSettings:
    """Read in a transaction so the first reader can retire old entries permanently."""
    row = db.get(AppPreference, PREFERENCE)
    raw = row.value if row else {}
    settings = RemoteCatalogSettings.model_validate(raw)
    if sources := raw.get("sources"):
        # Keep the original strings, labels and proxy settings exactly as saved.
        kept = [
            item for item in sources
            if _http_url(item if isinstance(item, str) else item["url"]) != RETIRED_DOCS_BASE
        ]
        if len(kept) != len(sources):
            row.value = {**raw, "sources": kept or list(DEFAULT_SOURCES)}
    return settings


def _client(settings):
    return httpx.Client(
        proxy=settings.proxy_url if settings.proxy_enabled else None,
        timeout=httpx.Timeout(8, connect=4),
        follow_redirects=False,
        trust_env=False,
        headers={"Accept": "application/json", "Accept-Encoding": "identity"},
    )


def _download(client, url, limit):
    origin = httpx.URL(url)
    target = origin
    deadline = time.monotonic() + 15
    for _ in range(4):
        with client.stream("GET", target) as response:
            if response.has_redirect_location:
                target = target.join(response.headers["location"])
                if (target.scheme, target.host, target.port) != (
                    origin.scheme,
                    origin.host,
                    origin.port,
                ) or target.userinfo:
                    raise ValueError("已拒绝跨站重定向")
                continue
            response.raise_for_status()
            payload = bytearray()
            for chunk in response.iter_bytes():
                if len(payload) + len(chunk) > limit:
                    raise ValueError(f"文件超过 {limit} 字节上限")
                if time.monotonic() > deadline:
                    raise ValueError("下载超时")
                payload.extend(chunk)
            return bytes(payload)
    raise ValueError("重定向次数过多")


def _manifest(raw):
    manifest = RemoteManifest.model_validate_json(raw)
    if version_parts(__version__) < version_parts(manifest.min_app_version):
        raise ValueError(f"目录需要助手 {manifest.min_app_version} 或更新版本")
    return manifest


def _error(exc):
    # Neither proxy credentials nor untrusted response bodies belong in logs or API errors.
    if isinstance(exc, ValidationError):
        return "目录格式不符合 v2 契约"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.TimeoutException):
        return "连接超时"
    if type(exc) is ValueError:
        return str(exc)[:160]
    return f"同步失败（{type(exc).__name__}）"


def _counts(manifest):
    return {
        "version": manifest.version,
        "updated_at": manifest.updated_at,
        "profiles_count": manifest.files["profiles_v2"].count,
        "codes_count": manifest.files["codes"].count,
        "presets_count": manifest.files["presets"].count if "presets" in manifest.files else 0,
        "notices_count": manifest.files["notices"].count if "notices" in manifest.files else 0,
    }


def code_expired(item, now):
    return item.status == "expired" or bool(
        item.expires_at and datetime.fromisoformat(item.expires_at).timestamp() <= now
    )


def probe_sources(settings, *, check_codes=False):
    settings = RemoteCatalogSettings.model_validate(settings)

    def probe(source):
        start = time.monotonic()
        result = {
            **source.model_dump(),
            "ok": False,
            "version": None,
            "updated_at": None,
            "profiles_count": 0,
            "codes_count": 0,
            "error": None,
        }
        try:
            with _client(settings) as client:
                raw = _download(
                    client, source.url + "downloads/manifest.json", RemoteManifest.max_bytes
                )
                manifest = _manifest(raw)
                result.update(
                    _counts(manifest), latency_ms=round((time.monotonic() - start) * 1000)
                )
                if check_codes:
                    entry = manifest.files["codes"]
                    raw = _download(client, source.url + entry.path, entry.bytes)
                    codes = _verify(manifest, "codes", raw)
                    now = time.time()
                    result["valid_codes_count"] = sum(not code_expired(c, now) for c in codes.codes)
                result["ok"] = True
        except Exception as exc:
            result["error"] = _error(exc)
        result.setdefault("latency_ms", round((time.monotonic() - start) * 1000))
        return result

    with ThreadPoolExecutor(max_workers=len(settings.sources)) as pool:
        return list(pool.map(probe, settings.sources))


def _verify(manifest, key, raw):
    entry = manifest.files[key]
    entry.verify_bytes(raw)
    model, collection = _DOCUMENTS[key]
    doc = model.model_validate_json(raw)
    if (
        doc.version != manifest.version
        or doc.updated_at != entry.updated_at
        or len(getattr(doc, collection)) != entry.count
    ):
        raise ValueError(f"{entry.path} 版本、时间或数量与清单不符")
    return doc


def _fetch(settings, source):
    with _client(settings) as client:
        raw = _download(client, source.url + "downloads/manifest.json", RemoteManifest.max_bytes)
        manifest = _manifest(raw)
        files = {"manifest.json": raw}
        docs = {}
        for key in _DOCUMENTS:
            if key not in manifest.files:
                # Unlisted presets are handled separately after the main commit.
                continue
            entry = manifest.files[key]
            raw = _download(client, source.url + entry.path, entry.bytes)
            docs[key] = _verify(manifest, key, raw)
            files[Path(entry.path).name] = raw
        return manifest, files, docs["codes"]


def _snapshot_lock(root):
    return FileLock(str(root / ".remote-catalog.lock"), timeout=5)


def _cache_dir(root):
    current = root / "remote-catalog"
    previous = root / ".remote-catalog.previous"
    # Recover an interrupted directory exchange before opening any of its files.
    if not current.exists() and previous.exists():
        previous.rename(current)
    return current


def load_cached_catalog(data_dir):
    """Pin both documents to one generation, even during a concurrent manual sync."""
    if not data_dir or not Path(data_dir).is_dir():
        return None, None
    root = Path(data_dir)
    try:
        with _snapshot_lock(root):
            cache = _cache_dir(root)
            manifest = _manifest((cache / "manifest.json").read_bytes())
            profiles = _verify(manifest, "profiles_v2", (cache / "profiles-v2.json").read_bytes())
            rules = _verify(manifest, "synergies", (cache / "synergies.json").read_bytes())
            return profiles, rules
    except (OSError, ValueError, Timeout):
        return None, None


def load_cached_profiles_v2(data_dir):
    return load_cached_catalog(data_dir)[0]


def load_cached_synergies(data_dir):
    return load_cached_catalog(data_dir)[1]


def load_player_pack(data_dir, key):
    """Read the pack and its public sync metadata under the same snapshot lock."""
    pack, status, _ = _read_player_pack(data_dir, key)
    return pack, status


def _read_player_pack(data_dir, key):
    if key not in ("presets", "notices"):
        raise ValueError("不支持的玩家目录")
    root = Path(data_dir)
    status = {"version": None, "synced_at": None, "source": "builtin"}
    if not root.is_dir():
        return None, status, None
    try:
        with _snapshot_lock(root):
            cache = _cache_dir(root)
            with (cache / "manifest.json").open("rb") as stream:
                manifest = _manifest(stream.read(RemoteManifest.max_bytes + 1))
            with (cache / "sync_state.json").open("rb") as stream:
                state = json.loads(stream.read(RemoteManifest.max_bytes + 1))
            if isinstance(state, dict) and state.get("version") == manifest.version:
                synced_at = state.get("synced_at")
                status.update(
                    version=manifest.version,
                    synced_at=synced_at if isinstance(synced_at, str) else None,
                )
            entry = manifest.files.get(key)
            if entry:
                with (cache / Path(entry.path).name).open("rb") as stream:
                    raw = stream.read(entry.bytes + 1)
                return _verify(manifest, key, raw), {**status, "source": "remote"}, raw
            if key == "presets" and status["version"] and state.get("presets_sha256"):
                with (cache / "presets.json").open("rb") as stream:
                    raw = stream.read(PresetsCatalog.max_bytes + 1)
                if hashlib.sha256(raw).hexdigest() == state["presets_sha256"]:
                    doc = PresetsCatalog.model_validate_json(raw)
                    return doc, {
                        "source": "remote", "version": doc.version,
                        "synced_at": state.get("presets_synced_at"),
                    }, raw
    except (OSError, ValueError, Timeout):
        pass
    return None, status, None


def load_sync_status(data_dir):
    root = Path(data_dir)
    empty = {"version": None, "profiles_count": 0, "codes_count": 0, "synced_at": None}
    if not root.is_dir():
        return empty
    try:
        with _snapshot_lock(root):
            state = json.loads((_cache_dir(root) / "sync_state.json").read_bytes())
            return state if isinstance(state, dict) else empty
    except (OSError, ValueError, Timeout):
        return empty


def _replace_codes(db, catalog):
    existing = {(r.region, r.code.casefold()): r for r in db.scalars(select(RemoteRedeemCode))}
    added = changed = 0
    for item in catalog.codes:
        row = existing.pop((item.region, item.code.casefold()), None)
        data = item.model_dump()
        if row is None:
            db.add(RemoteRedeemCode(**data))
            added += 1
        elif any(getattr(row, key) != value for key, value in data.items()):
            for key, value in data.items():
                setattr(row, key, value)
            changed += 1
    for row in existing.values():
        db.delete(row)
    return {"added": added, "updated": changed, "removed": len(existing)}


def _stage_presets(stage, raw, pack, synced_at):
    # A local digest detects subsequent cache damage. Never invent or edit a
    # manifest entry for a file the publisher did not include in its checksums.
    (stage / "presets.json").write_bytes(raw)
    return {
        "presets_count": len(pack.presets),
        "presets_sha256": hashlib.sha256(raw).hexdigest(),
        "presets_synced_at": synced_at,
    }


def _refresh_presets(settings, source, root, result):
    """The main catalog is already committed. Only refresh the optional pack."""
    try:
        with _client(settings) as client:
            raw = _download(client, source.url + "downloads/presets.json", PresetsCatalog.max_bytes)
        pack = PresetsCatalog.model_validate_json(raw)
        if pack.version != result["version"]:
            raise ValueError("推荐预设版本与本次清单不符")
        with tempfile.TemporaryDirectory(dir=root, prefix=".presets-") as temp:
            stage = Path(temp)
            fields = _stage_presets(stage, raw, pack, result["synced_at"])
            with _snapshot_lock(root):
                cache = _cache_dir(root)
                state = json.loads((cache / "sync_state.json").read_bytes())
                state.update(fields)
                (stage / "sync_state.json").write_text(
                    json.dumps(state, ensure_ascii=False), encoding="utf-8"
                )
                (stage / "presets.json").replace(cache / "presets.json")
                (stage / "sync_state.json").replace(cache / "sync_state.json")
            result.update(fields)
    except Exception as exc:
        fallback = "上次有效预设" if result["presets_count"] else "内置预设"
        logger.warning("主目录已同步，补取推荐预设失败（%s），沿用%s", _error(exc), fallback)


def _publish(db, root, manifest, files, codes, source):
    previous = root / ".remote-catalog.previous"
    with tempfile.TemporaryDirectory(dir=root, prefix=".catalog-") as temp:
        stage = Path(temp) / "new"
        stage.mkdir()
        state = {
            **_counts(manifest),
            "source": source.url,
            "label": source.label,
            "synced_at": datetime.now(UTC).isoformat(),
        }
        if "presets" not in manifest.files:
            # Keep the last verified pack visible while the optional request
            # is pending, even when the previous manifest listed it explicitly.
            previous_pack, status, raw = _read_player_pack(root, "presets")
            if previous_pack:
                try:
                    state.update(_stage_presets(stage, raw, previous_pack, status["synced_at"]))
                except OSError:
                    logger.warning("未能保留旧推荐预设，将在主目录同步完成后重新获取")
        files["sync_state.json"] = json.dumps(state, ensure_ascii=False).encode()
        for name, data in files.items():
            (stage / name).write_bytes(data)
        changes = _replace_codes(db, codes)
        db.flush()
        with _snapshot_lock(root):
            cache = _cache_dir(root)
            if previous.exists():
                shutil.rmtree(previous)
            if cache.exists():
                cache.rename(previous)
            try:
                stage.rename(cache)
                db.commit()
            except BaseException:
                if cache.exists():
                    cache.rename(stage)
                if previous.exists():
                    previous.rename(cache)
                raise
            shutil.rmtree(previous, ignore_errors=True)
    return {"ok": True, **state, "changes": changes}


def sync_now(db, data_dir, settings):
    """Use a dedicated session. Commit the code table only when the snapshot is in place."""
    errors = []
    root = Path(data_dir)
    try:
        settings = RemoteCatalogSettings.model_validate(settings)
        root.mkdir(parents=True, exist_ok=True)
        with FileLock(str(root / ".remote-catalog.sync.lock"), timeout=0):
            for source in settings.sources:
                try:
                    batch = _fetch(settings, source)
                except Exception as exc:
                    errors.append(f"{source.label}：{_error(exc)}")
                    continue
                result = _publish(db, root, *batch, source)
                if "presets" not in batch[0].files:
                    _refresh_presets(settings, source, root, result)
                return result
    except Exception as exc:
        db.rollback()
        errors.append("已有同步正在进行" if isinstance(exc, Timeout) else _error(exc))
    return {**load_sync_status(root), "ok": False, "error": "；".join(errors)}
