"""Fetch dungeon and material icons from ntestation.com wiki into frontend/public/stamina-icons/items/."""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from pathlib import Path

from bs4 import BeautifulSoup

WIKI_BASE = "https://www.ntestation.com"
PAGE_URL = f"{WIKI_BASE}/{urllib.parse.quote('副本关卡')}"
ROOT = Path(__file__).resolve().parents[1]
ICONS_DIR = ROOT / "frontend" / "public" / "stamina-icons"
ITEMS_DIR = ICONS_DIR / "items"
MANIFEST_PATH = ICONS_DIR / "manifest.json"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) CloudNTE-IconSync/1.0"}


def _clean_filename(src: str) -> str:
    """Derive a stable clean filename like CharacterExp1.webp or Mapicon_boss1.png."""
    path = urllib.parse.urlparse(src).path
    base = Path(urllib.parse.unquote(path)).name
    # Strip MediaWiki thumb prefix like '75px-' or '120px-'
    base = re.sub(r"^\d+px-", "", base)
    # Normalize '.png.webp' -> '.webp'
    base = re.sub(r"\.(png|jpg|jpeg)\.webp$", ".webp", base, flags=re.IGNORECASE)
    return base


def fetch_all() -> dict[str, list[dict[str, str]]]:
    req = urllib.request.Request(PAGE_URL, headers=HEADERS)
    html = urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "ignore")
    soup = BeautifulSoup(html, "html.parser")
    content = soup.select_one(".mw-parser-output")
    if content is None:
        raise RuntimeError("Could not locate .mw-parser-output on wiki page")

    ITEMS_DIR.mkdir(parents=True, exist_ok=True)
    dungeons: dict[str, list[dict[str, str]]] = {}
    downloaded: dict[str, str] = {}

    for h2 in content.find_all("h2"):
        name = h2.get_text(strip=True)
        node = h2.parent if "mw-heading" in (h2.parent.get("class") or []) else h2
        entries: list[dict[str, str]] = []
        section = ""
        cur = node.find_next_sibling()
        while cur:
            if cur.name == "h2" or (cur.name == "div" and cur.find("h2")):
                break
            h3 = cur if cur.name == "h3" else cur.find("h3")
            if h3:
                section = h3.get_text(strip=True)
            for img in cur.find_all("img"):
                src = img.get("src") or ""
                if not src or src.startswith("data:"):
                    continue
                full_url = urllib.parse.urljoin(WIKI_BASE, src)
                filename = _clean_filename(src)
                dest = ITEMS_DIR / filename
                if filename not in downloaded:
                    img_req = urllib.request.Request(full_url, headers=HEADERS)
                    data = urllib.request.urlopen(img_req, timeout=20).read()
                    dest.write_bytes(data)
                    downloaded[filename] = full_url
                entries.append({"section": section, "file": f"items/{filename}", "src": full_url})
            cur = cur.find_next_sibling()
        dungeons[name] = entries

    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    manifest["wiki_source"] = "https://www.ntestation.com/副本关卡"
    manifest["items"] = sorted(downloaded.keys())
    MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"Downloaded {len(downloaded)} unique icons across {len(dungeons)} dungeons.")
    for dname, items in dungeons.items():
        summary = ", ".join(f"{x['section']}:{x['file']}" for x in items)
        print(f"  {dname}: {summary}")
    return dungeons


if __name__ == "__main__":
    fetch_all()
