"""Pure staff-selection policy and verified portrait cache for Owner Selection.

The UI adapter must confirm names after clicking, and confirm the final staff
row before starting business. A cached portrait is only a search hint. No game
input is sent here; unknown portraits request one bounded rescan.
"""

import base64
import binascii
import math
import re
import unicodedata
from dataclasses import asdict, dataclass, field

AFK_TEAMS = (
    ("达芙蒂尔", "安魂曲", "海月"),
    ("白藏", "娜娜莉", "海月"),
    ("白藏", "早雾", "海月"),
)
CACHE_VERSION = 1


def staff_name(value: str) -> str:
    """Exact canonical names; never guess a short name from fuzzy OCR."""
    name = re.sub(r"\s+", "", unicodedata.normalize("NFKC", value))
    return "明音凛" if name == "明音" else name


def choose_staff(available, current=(), *, prefer_fast=False):
    available = {staff_name(name) for name in available}
    current = {staff_name(name) for name in current}
    candidates = [team for team in AFK_TEAMS if set(team) <= available]
    if prefer_fast and candidates:
        return candidates[0]
    # Preserve an already verified supported team, otherwise minimize changes.
    return max(candidates, key=lambda team: len(set(team) & current), default=None)


@dataclass(frozen=True)
class PortraitScope:
    account_id: str
    width: int
    height: int
    interface_version: str = "owner-staff-v1"


@dataclass(frozen=True)
class PortraitMatch:
    name: str | None
    confidence: float
    margin: float


def descriptor(pixels):
    import cv2
    import numpy as np

    if pixels is None or pixels.ndim != 3 or pixels.shape[2] != 3 or min(pixels.shape[:2]) < 20:
        raise ValueError("需要完整的 BGR 头像局部画面")
    # Ignore the selection border and name/level overlays outside the portrait.
    height, width = pixels.shape[:2]
    crop = pixels[height // 8 : height * 7 // 8, width // 8 : width * 7 // 8]
    gray = cv2.cvtColor(
        cv2.resize(crop, (32, 32), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY
    )
    if float(np.std(gray)) < 5:
        raise ValueError("头像缺少足够特征，不能写入缓存")
    return gray


class StaffPortraitCatalog:
    def __init__(self, scope: PortraitScope):
        self.scope = scope
        self.portraits = {}

    def remember(self, name, confirmed_name, pixels, *, name_score, confirmation_score):
        name = staff_name(name)
        if (
            not name
            or name != staff_name(confirmed_name)
            or not all(
                math.isfinite(value) and value >= 0.9 for value in (name_score, confirmation_score)
            )
        ):
            return False
        try:
            sample = descriptor(pixels)
        except ValueError:
            return False
        samples = self.portraits.setdefault(name, [])
        samples.append(sample)
        del samples[:-3]
        return True

    def match(self, pixels) -> PortraitMatch:
        import cv2

        try:
            sample = descriptor(pixels)
        except ValueError:
            return PortraitMatch(None, 0, 0)
        ranked = []
        for name, portraits in self.portraits.items():
            score = max(
                float(cv2.matchTemplate(sample, image, cv2.TM_CCOEFF_NORMED)[0, 0])
                for image in portraits
            )
            if math.isfinite(score):
                ranked.append((score, name))
        ranked.sort(reverse=True)
        if not ranked:
            return PortraitMatch(None, 0, 0)
        best, name = ranked[0]
        margin = best - ranked[1][0] if len(ranked) > 1 else best
        accepted = best >= 0.92 and margin >= 0.08
        return PortraitMatch(name if accepted else None, round(best, 4), round(margin, 4))

    def snapshot(self):
        return {
            "version": CACHE_VERSION,
            "scope": asdict(self.scope),
            "portraits": {
                name: [base64.b64encode(sample.tobytes()).decode("ascii") for sample in samples]
                for name, samples in self.portraits.items()
            },
        }

    @classmethod
    def restore(cls, scope, payload):
        import numpy as np

        catalog = cls(scope)
        if (
            not isinstance(payload, dict)
            or payload.get("version") != CACHE_VERSION
            or payload.get("scope") != asdict(scope)
        ):
            return catalog
        records = payload.get("portraits")
        if not isinstance(records, dict) or len(records) > 200:
            return catalog
        for name, samples in records.items():
            if (
                not isinstance(name, str)
                or not name
                or len(name) > 40
                or not isinstance(samples, list)
            ):
                continue
            for encoded in samples[-3:]:
                try:
                    if not isinstance(encoded, str) or len(encoded) > 1400:
                        continue
                    raw = base64.b64decode(encoded, validate=True)
                    if len(raw) != 1024:
                        continue
                    sample = np.frombuffer(raw, dtype=np.uint8).reshape((32, 32))
                    if float(np.std(sample)) >= 5:
                        catalog.portraits.setdefault(staff_name(name), []).append(sample)
                except (TypeError, ValueError, binascii.Error):
                    continue
        return catalog


@dataclass
class StaffScanBudget:
    """Stop on repeated pages or a fixed limit; allow one fresh full scan."""

    max_pages: int = 12
    rescans: int = 0
    pages: set[str] = field(default_factory=set)

    def visit(self, page_key: str) -> bool:
        if not page_key or page_key in self.pages or len(self.pages) >= self.max_pages:
            return False
        self.pages.add(page_key)
        return True

    def rescan(self) -> bool:
        if self.rescans:
            return False
        self.rescans += 1
        self.pages.clear()
        return True
