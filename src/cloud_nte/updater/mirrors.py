"""Multi-mirror release discovery and SHA256-verified archive downloads."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import urlsplit

import httpx

from cloud_nte.updater.models import (
    DEFAULT_DOCS_BASES,
    DEFAULT_GITHUB_MIRRORS,
    DOCS_LATEST_PATH,
    DOCS_MIRRORS_PATH,
    GITHUB_API_LATEST_URL,
    GITHUB_LATEST_JSON_URL,
    DownloadSource,
    ReleaseInfo,
    normalize_docs_override,
    validate_optional_http_url,
)

SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
MAX_METADATA_BYTES = 256 * 1024
MAX_ARCHIVE_BYTES = 256 * 1024 * 1024
PROBE_BYTES = 16 * 1024
FIRST_BYTE_TIMEOUT = 5.
SLOW_WINDOW = 5.
MIN_BYTES_PER_SECOND = 64 * 1024


class ChecksumError(ValueError):
    """Raised when a downloaded release archive fails SHA256 verification."""


@dataclass
class DiscoveryResult:
    ok: bool
    release: ReleaseInfo | None = None
    source_url: str | None = None
    mirror_used: str | None = None
    dynamic_mirrors: list[str] = field(default_factory=list)
    direct_mirrors: list[str] = field(default_factory=list)
    error: str | None = None


@dataclass
class DownloadResult:
    path: Path
    sha256: str
    size: int
    url_used: str
    mirror_used: str | None = None


def apply_mirror_prefix(prefix: str, github_url: str) -> str:
    """Rewrite a GitHub URL through a mirror prefix or {url} template."""
    clean = prefix.strip()
    if not clean:
        return github_url
    if "{url}" in clean:
        return clean.replace("{url}", github_url)
    return f"{clean.rstrip('/')}/{github_url}"


def github_mirror_candidates(
    candidates: Iterable[str] = (), *, custom_mirror: str = ""
) -> list[str]:
    """Honor explicit overrides, then try usable automatic mirrors in order."""
    result: list[str] = []
    seen: set[str] = set()
    for raw in (custom_mirror, *candidates):
        if not raw or not isinstance(raw, str):
            continue
        try:
            normalized = validate_optional_http_url(raw, allow_template=True)
            # Older mirrors.json files and cached lists still advertise this failing TLS host.
            if raw != custom_mirror and urlsplit(normalized).hostname == "ghfast.top":
                continue
        except ValueError:
            continue
        if normalized and normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
    return result


def _read_limited_json(client: httpx.Client, url: str, *, max_bytes: int = MAX_METADATA_BYTES) -> dict:
    with client.stream("GET", url) as response:
        response.raise_for_status()
        buf = bytearray()
        for chunk in response.iter_bytes():
            if len(buf) + len(chunk) > max_bytes:
                raise ValueError("更新元数据体积超出限制")
            buf.extend(chunk)
    parsed = json.loads(bytes(buf).decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("更新元数据必须是 JSON 对象")
    return parsed


def direct_mirror_candidates(roots: Iterable[str]) -> list[str]:
    result = []
    for raw in roots:
        if not isinstance(raw, str):
            continue
        try:
            root = validate_optional_http_url(raw)
            if root and not urlsplit(root).query and not root.endswith(".json") and root not in result:
                result.append(root)
        except ValueError:
            continue
    return result


def _parse_mirrors_doc(data: dict, key="mirrors") -> list[str]:
    items = data.get(key)
    if not isinstance(items, list):
        return []
    extracted: list[str] = []
    for entry in items:
        if isinstance(entry, str):
            extracted.append(entry)
        elif isinstance(entry, dict) and entry.get("enabled", True):
            url = entry.get("url") or entry.get("prefix")
            if isinstance(url, str):
                extracted.append(url)
    if key == "direct_mirrors":
        return direct_mirror_candidates(extracted)
    return github_mirror_candidates(extracted)


def _parse_release_info(data: dict) -> ReleaseInfo:
    if not data.get("version") and not data.get("tag"):
        raise ValueError("更新清单缺少 version/tag")
    version = str(data.get("version") or data.get("tag") or "").strip().removeprefix("v")
    tag = str(data.get("tag") or f"v{version}").strip()
    if not tag.startswith("v"):
        tag = f"v{tag}"
    info = ReleaseInfo.model_validate({**data, "version": version, "tag": tag})
    if not info.version:
        raise ValueError("更新清单版本号无效")
    return info


def _parse_github_api_release(client: httpx.Client, data: dict) -> ReleaseInfo:
    tag = str(data.get("tag_name") or "").strip()
    if not tag:
        raise ValueError("GitHub Release 响应缺少 tag_name")
    assets = data.get("assets") or []
    latest_asset = next(
        (a for a in assets if isinstance(a, dict) and a.get("name") == "latest.json"),
        None,
    )
    if latest_asset and latest_asset.get("browser_download_url"):
        try:
            manifest = _read_limited_json(client, str(latest_asset["browser_download_url"]))
            return _parse_release_info(manifest)
        except Exception:
            pass

    zip_asset = next(
        (
            a
            for a in assets
            if isinstance(a, dict)
            and str(a.get("name") or "").endswith("-prebuilt.zip")
            and a.get("browser_download_url")
        ),
        None,
    )
    sha256 = ""
    sums_asset = next(
        (a for a in assets if isinstance(a, dict) and a.get("name") == "SHA256SUMS.txt"),
        None,
    )
    if zip_asset and sums_asset and sums_asset.get("browser_download_url"):
        try:
            resp = client.get(str(sums_asset["browser_download_url"]))
            resp.raise_for_status()
            target_name = str(zip_asset["name"])
            for line in resp.text.splitlines():
                parts = line.strip().split()
                if len(parts) >= 2 and parts[-1].lstrip("*") == target_name and SHA256_HEX_RE.fullmatch(parts[0]):
                    sha256 = parts[0].lower()
                    break
        except Exception:
            pass

    return ReleaseInfo(
        version=tag.removeprefix("v"),
        tag=tag,
        published_at=data.get("published_at"),
        asset_name=str(zip_asset.get("name") or "") if zip_asset else "",
        sha256=sha256,
        size=int(zip_asset.get("size") or 0) if zip_asset else 0,
        download_url=str(zip_asset.get("browser_download_url") or "") if zip_asset else "",
        notes=str(data.get("body") or "").strip(),
    )


def _docs_candidate_bases(docs_manifest_url: str) -> tuple[list[str], list[str]]:
    """Return (mirrors_json_urls, latest_json_urls) in priority order."""
    mirrors_urls: list[str] = []
    latest_urls: list[str] = []
    try:
        custom = normalize_docs_override(docs_manifest_url)
    except ValueError:
        custom = ""
    if custom:
        if custom.endswith(".json"):
            if custom.endswith("mirrors.json"):
                mirrors_urls.append(custom)
            else:
                latest_urls.append(custom)
        else:
            base = custom.rstrip("/") + "/"
            mirrors_urls.append(base + DOCS_MIRRORS_PATH)
            latest_urls.append(base + DOCS_LATEST_PATH)
    # Default docs sites only publish mirrors.json. Explicit roots still support latest.json.
    for base in DEFAULT_DOCS_BASES:
        norm = base.rstrip("/") + "/"
        m_url = norm + DOCS_MIRRORS_PATH
        if m_url not in mirrors_urls:
            mirrors_urls.append(m_url)
    return mirrors_urls, latest_urls


def discover_latest_release(
    *,
    custom_mirror: str = "",
    docs_manifest_url: str = "",
    builtin_mirrors: Iterable[str] = DEFAULT_GITHUB_MIRRORS,
    github_latest_url: str = GITHUB_LATEST_JSON_URL,
    github_api_url: str = GITHUB_API_LATEST_URL,
    timeout: float = 4.0,
    client: httpx.Client | None = None,
) -> DiscoveryResult:
    """Discover the latest release via custom mirror -> docs manifest -> builtin mirrors -> GitHub direct."""
    owns_client = client is None
    http = client or httpx.Client(
        timeout=httpx.Timeout(timeout, connect=min(timeout, 3.0)),
        follow_redirects=True,
        headers={
            "Accept": "application/json",
            "User-Agent": "CloudNTE-Updater/1",
        },
    )
    errors: list[str] = []
    dynamic_mirrors: list[str] = []
    direct_mirrors: list[str] = []
    try:
        # 1. User custom mirror first if explicitly configured.
        custom_list = github_mirror_candidates(custom_mirror=custom_mirror)
        if custom_list:
            prefix = custom_list[0]
            url = apply_mirror_prefix(prefix, github_latest_url)
            try:
                release = _parse_release_info(_read_limited_json(http, url))
                return DiscoveryResult(
                    ok=True,
                    release=release,
                    source_url=url,
                    mirror_used=prefix,
                    dynamic_mirrors=[],
                )
            except Exception as exc:
                errors.append(f"custom({prefix}): {type(exc).__name__}")

        # 2. Get both kinds of source from one small document.
        mirrors_urls, latest_urls = _docs_candidate_bases(docs_manifest_url)
        for m_url in mirrors_urls:
            try:
                doc = _read_limited_json(http, m_url)
                dynamic_mirrors = _parse_mirrors_doc(doc)
                direct_mirrors = _parse_mirrors_doc(doc, "direct_mirrors")
                if dynamic_mirrors or direct_mirrors:
                    break
            except Exception as exc:
                errors.append(f"docs-mirrors({m_url}): {type(exc).__name__}")

        for l_url in dict.fromkeys([*latest_urls, *(root + "latest.json" for root in direct_mirrors)]):
            try:
                release = _parse_release_info(_read_limited_json(http, l_url))
                return DiscoveryResult(
                    ok=True,
                    release=release,
                    source_url=l_url,
                    mirror_used=l_url,
                    dynamic_mirrors=dynamic_mirrors,
                    direct_mirrors=direct_mirrors,
                )
            except Exception as exc:
                errors.append(f"docs-latest({l_url}): {type(exc).__name__}")

        # 3. Dynamic mirrors + built-in domestic GitHub acceleration mirrors.
        mirror_pool = github_mirror_candidates([*dynamic_mirrors, *builtin_mirrors])
        for prefix in mirror_pool:
            if prefix in custom_list:
                continue
            url = apply_mirror_prefix(prefix, github_latest_url)
            try:
                release = _parse_release_info(_read_limited_json(http, url))
                return DiscoveryResult(
                    ok=True,
                    release=release,
                    source_url=url,
                    mirror_used=prefix,
                    dynamic_mirrors=dynamic_mirrors,
                    direct_mirrors=direct_mirrors,
                )
            except Exception as exc:
                errors.append(f"mirror({prefix}): {type(exc).__name__}")

        # 4. Direct GitHub release latest.json -> GitHub Releases API fallback.
        try:
            release = _parse_release_info(_read_limited_json(http, github_latest_url))
            return DiscoveryResult(
                ok=True,
                release=release,
                source_url=github_latest_url,
                mirror_used="direct",
                dynamic_mirrors=dynamic_mirrors,
                direct_mirrors=direct_mirrors,
            )
        except Exception as exc:
            errors.append(f"github-direct: {type(exc).__name__}")

        try:
            api_doc = _read_limited_json(http, github_api_url)
            release = _parse_github_api_release(http, api_doc)
            return DiscoveryResult(
                ok=True,
                release=release,
                source_url=github_api_url,
                mirror_used="github-api",
                dynamic_mirrors=dynamic_mirrors,
                direct_mirrors=direct_mirrors,
            )
        except Exception as exc:
            errors.append(f"github-api: {type(exc).__name__}")

        return DiscoveryResult(
            ok=False,
            dynamic_mirrors=dynamic_mirrors,
            direct_mirrors=direct_mirrors,
            error="所有更新源均不可达（" + "; ".join(errors[:4]) + "）",
        )
    finally:
        if owns_client:
            http.close()


@dataclass(frozen=True)
class _ArchiveSource:
    label: str
    url: str
    name: str


def _rank_sources(http, sources, timeout):
    """Time the first data from a small request. Range-averse servers stay as fallbacks."""
    if len(sources) < 2:
        return sources

    def probe(source):
        start = time.monotonic()
        headers = {"Range": f"bytes=0-{PROBE_BYTES - 1}", "Accept-Encoding": "identity"}
        try:
            with http.stream("GET", source.url, headers=headers, timeout=timeout) as response:
                if response.status_code in (200, 206) and next(response.iter_bytes(), b""):
                    return time.monotonic() - start
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, OSError):
            pass
        return float("inf")

    with ThreadPoolExecutor(max_workers=min(8, len(sources))) as pool:
        timings = pool.map(probe, sources)
        return [src for _, src in sorted(zip(timings, sources), key=lambda item: item[0])]


def _archive_sources(release, custom_mirror, dynamic_mirrors, builtin_mirrors, direct_mirrors):
    custom = github_mirror_candidates(custom_mirror=custom_mirror)
    priority = []
    automatic = []
    for root in direct_mirror_candidates(direct_mirrors):
        if url := release.direct_archive_url(root):
            automatic.append(_ArchiveSource(root, url, "直连源"))
    original = release.download_url
    if original.startswith("https://github.com/"):
        for prefix in github_mirror_candidates(
            [*dynamic_mirrors, *builtin_mirrors], custom_mirror=custom_mirror
        ):
            url = apply_mirror_prefix(prefix, original)
            if prefix in custom:
                priority.append(_ArchiveSource(prefix, url, "自定义镜像"))
            else:
                automatic.append(_ArchiveSource(prefix, url, "加速源"))
    if original and not any(source.url == original for source in automatic):
        label = "GitHub" if original.startswith("https://github.com/") else "原始源"
        automatic.append(_ArchiveSource("direct", original, label))
    return priority, automatic


def _stream_archive(http, url, out, *, timeout, declared_size, report, allow_switch):
    digest = hashlib.sha256()
    received = 0
    started = window_start = time.monotonic()
    window_bytes = 0
    with http.stream("GET", url, timeout=timeout) as response:
        response.raise_for_status()
        size = declared_size or int(response.headers.get("Content-Length") or 0)
        # Do not buffer a fixed chunk before checking the clock. A trickling
        # server may keep a socket alive indefinitely without producing 64 KiB.
        for chunk in response.iter_bytes():
            now = time.monotonic()
            if not received and now - started > FIRST_BYTE_TIMEOUT:
                raise httpx.ReadTimeout("首字节超时")
            received += len(chunk)
            if received > MAX_ARCHIVE_BYTES:
                raise ValueError("安装包体积超过安全上限")
            digest.update(chunk)
            out.write(chunk)
            report(received, size)
            elapsed = now - window_start
            if allow_switch and elapsed >= 1. and (not size or received < size):
                if received - window_bytes >= MIN_BYTES_PER_SECOND * elapsed:
                    window_start, window_bytes = now, received
                elif elapsed >= SLOW_WINDOW:
                    raise TimeoutError("下载速度过低")
    if received and not size:
        report(received, received)
    return digest.hexdigest(), received


def download_release_archive(
    release: ReleaseInfo,
    dest_path: Path,
    *,
    custom_mirror: str = "",
    dynamic_mirrors: Iterable[str] = (),
    builtin_mirrors: Iterable[str] = DEFAULT_GITHUB_MIRRORS,
    direct_mirrors: Iterable[str] = (),
    connect_timeout: float = 5.0,
    read_timeout: float = 60.0,
    client: httpx.Client | None = None,
    progress: Callable[[int, int, int], None] | None = None,
    transfer_progress: Callable[[DownloadSource, int, int], None] | None = None,
) -> DownloadResult:
    """Download a prebuilt ZIP through mirror fallback and verify its SHA256."""
    expected_sha = (release.sha256 or "").strip().lower()
    if not SHA256_HEX_RE.fullmatch(expected_sha):
        raise ChecksumError("发布清单缺少有效的 SHA256 校验值，已拒绝下载")
    priority, automatic = _archive_sources(
        release, custom_mirror, dynamic_mirrors, builtin_mirrors, direct_mirrors
    )
    count = len(priority) + len(automatic)
    if not count:
        raise ValueError("发布清单缺少预构建包下载地址")

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    owns_client = client is None
    timeout = httpx.Timeout(min(read_timeout, FIRST_BYTE_TIMEOUT), connect=connect_timeout)
    http = client or httpx.Client(
        timeout=timeout,
        follow_redirects=True,
        headers={"User-Agent": "CloudNTE-Updater/1"},
    )
    errors: list[str] = []
    checksum_failures = 0
    retry_reason = ""

    def candidates():
        # A working user override needs no network traffic to automatic mirrors.
        yield from priority
        yield from _rank_sources(http, automatic, min(1.8, connect_timeout, read_timeout))

    try:
        for attempt, source in enumerate(candidates(), 1):
            info = DownloadSource(source.name, attempt, count, release.archive_name, retry_reason)

            def report(received, size):
                if transfer_progress:
                    transfer_progress(info, received, size)
                if progress:  # Legacy desktop launchers use this three-number callback.
                    progress(attempt, received, size)

            report(0, release.size)
            fd, tmp_name = tempfile.mkstemp(dir=dest_path.parent, prefix=".dl-", suffix=".zip")
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "wb") as out:
                    actual_sha, total = _stream_archive(
                        http, source.url, out, timeout=timeout, declared_size=release.size,
                        report=report, allow_switch=attempt < count,
                    )
                if actual_sha != expected_sha:
                    checksum_failures += 1
                    retry_reason = "校验失败"
                    errors.append(f"{source.name}: SHA256 mismatch")
                    continue
                tmp_path.replace(dest_path)
                return DownloadResult(
                    path=dest_path,
                    sha256=actual_sha,
                    size=total,
                    url_used=source.url,
                    mirror_used=source.label,
                )
            except (httpx.HTTPError, httpx.InvalidURL, ValueError, OSError) as exc:
                retry_reason = ("速度过低" if isinstance(exc, TimeoutError) else
                                "连接超时" if isinstance(exc, httpx.TimeoutException) else "下载失败")
                errors.append(f"{source.name}: {type(exc).__name__}")
            finally:
                tmp_path.unlink(missing_ok=True)
        if checksum_failures == count:
            raise ChecksumError("下载文件 SHA256 校验失败，已中止更新并清理临时文件")
        if checksum_failures > 0:
            raise ChecksumError(
                "所有可用源均未通过 SHA256 校验或下载失败：" + "; ".join(errors[:4])
            )
        raise RuntimeError("所有下载镜像均失败：" + "; ".join(errors[:4]))
    finally:
        if owns_client:
            http.close()
