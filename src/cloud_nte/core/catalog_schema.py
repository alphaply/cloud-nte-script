"""Data-only contracts shared with cloud-nte-docs. See docs/contracts/remote-catalog-v2.md."""

import hashlib
import re
import unicodedata
from collections.abc import Iterable
from datetime import date, datetime
from typing import Annotated, ClassVar, Literal, Self

from pydantic import (
    AfterValidator,
    Field,
    HttpUrl,
    StringConstraints,
    field_validator,
    model_validator,
)

from cloud_nte.core.schemas import StrictModel
from cloud_nte.planning.combat_profiles import CharacterProfile, RoleTuning, SkillMechanic

# Paths are relative to the handbook root, never arbitrary URLs supplied by a manifest.
_FILE_PATHS = {
    "profiles_v2": "downloads/profiles-v2.json",
    "synergies": "downloads/synergies.json",
    "codes": "downloads/codes.json",
    "strategies_legacy": "downloads/strategies.json",
}
_MAX_PROFILES = 100  # Keep the whole pack importable by the existing ProfilePack.
_MAX_CODES = 512
_FILE_LIMITS = {
    "profiles_v2": (512 * 1024, 1, _MAX_PROFILES),
    "synergies": (64 * 1024, 8, 8),
    "codes": (128 * 1024, 0, _MAX_CODES),
    "strategies_legacy": (32 * 1024, 1, 24),
}


def _timestamp(value: str) -> str:
    if not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?"
        r"(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)",
        value,
    ):
        raise ValueError("时间须为带时区的 ISO-8601 时间戳")
    datetime.fromisoformat(value)
    return value


Timestamp = Annotated[str, AfterValidator(_timestamp)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
Element = Literal["光", "灵", "咒", "暗", "魂", "相"]
Role = Literal["sustain", "buffer", "support", "sub_dps", "main_dps", "balanced"]
MacroAction = Literal["e", "q", "attack", "heavy", "jump_attack", "dodge"]
_PROTAGONIST_NAMES = {"异能者·零", "零"}


class _CatalogData(StrictModel, strict=True, allow_inf_nan=False):
    """Reject coercion, unexpected fields and non-finite numbers in remote documents."""


class _Document(_CatalogData, serialize_by_alias=True):
    max_bytes: ClassVar[int]
    schema_version: int = Field(alias="schema", ge=2, le=2)
    version: str = Field(min_length=1, max_length=80, pattern=r"^\S+$")
    updated_at: Timestamp

    @classmethod
    def model_validate_json(cls, json_data: str | bytes | bytearray, **kwargs) -> Self:
        # Whitespace and UTF-8 multibyte characters count, even if parsing discards them.
        raw = json_data.encode("utf-8") if isinstance(json_data, str) else json_data
        if len(raw) > cls.max_bytes:
            raise ValueError(f"目录文件超过 {cls.max_bytes} 字节上限")
        return super().model_validate_json(raw, **kwargs)


class CatalogFileEntry(_CatalogData):
    path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    bytes: int = Field(gt=0)
    count: int = Field(ge=0)
    updated_at: Timestamp

    @model_validator(mode="after")
    def check_file(self) -> Self:
        for key, path in _FILE_PATHS.items():
            if self.path == path:
                size, minimum, maximum = _FILE_LIMITS[key]
                if self.bytes > size or not minimum <= self.count <= maximum:
                    raise ValueError(f"{path} 大小或条目数不符")
                return self
        raise ValueError("目录文件路径不在允许列表中")

    def verify_bytes(self, payload: bytes) -> None:
        if len(payload) != self.bytes or hashlib.sha256(payload).hexdigest() != self.sha256:
            raise ValueError(f"{self.path} 长度或 SHA-256 与清单不符")


class RemoteManifest(_Document):
    max_bytes = 32 * 1024
    min_app_version: str = Field(max_length=40, pattern=r"^[0-9]+(?:\.[0-9]+){2,3}$")
    files: dict[str, CatalogFileEntry]

    @field_validator("files")
    @classmethod
    def check_paths(cls, files: dict[str, CatalogFileEntry]) -> dict[str, CatalogFileEntry]:
        if {key: entry.path for key, entry in files.items()} != _FILE_PATHS:
            raise ValueError("清单必须包含四个固定文件且路径与键匹配")
        return files


class HeavyAttackSpec(_CatalogData):
    after_attacks: int = Field(ge=1, le=20)
    hold_seconds: float = Field(ge=0.01, le=2)


class _RemoteMechanic(SkillMechanic, strict=True, allow_inf_nan=False):
    # Only an adapter identifier can be dispatched locally. No arguments or expressions.
    interface: str = Field(min_length=1, max_length=60, pattern=r"^[\w.-]+$")


class _TuningV2(RoleTuning, strict=True, allow_inf_nan=False):
    role: Role = Field(...)
    mechanics: dict[Literal["e", "q"], _RemoteMechanic] = Field(default_factory=dict)
    e_mode: Literal["tap", "hold"] = "tap"
    q_mode: Literal["tap", "hold"] = "tap"
    heavy_attack: HeavyAttackSpec | None = None
    jump_attack: bool = False
    quick_swap_after_skills: bool = False
    prefer_reaction_entry: bool = False
    burst_macro: list[MacroAction] = Field(default_factory=list, max_length=16)


class CharacterProfileV2(_TuningV2):
    id: str = Field(max_length=64, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    character: Name
    rarity: Literal["S", "A"]
    element: Element
    arc: Literal["固态", "液态", "气态", "等离子", "聚合"]
    is_protagonist: bool = False
    aliases: list[Name] = Field(default_factory=list, max_length=16)
    ocr_fixes: list[Name] = Field(default_factory=list, max_length=16)
    verified: Literal["live", "community"]
    summary: str = Field(min_length=1, max_length=240, pattern=r"\S")
    guide_path: str = Field(
        max_length=200, pattern=r"^[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*(?:\.html|/)?$"
    )
    tags: list[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")]] = Field(
        default_factory=list, max_length=32
    )
    role_variants: dict[str, dict[str, object]] = Field(default_factory=dict, max_length=6)

    @field_validator("character")
    @classmethod
    def canonical_name(cls, value: str) -> str:
        return "明音凛" if value == "明音" else value

    @model_validator(mode="after")
    def check_protagonist(self) -> Self:
        if self.is_protagonist != (self.character in _PROTAGONIST_NAMES):
            raise ValueError("仅异能者·零或零必须标记为主角")
        return self

    @field_validator("role_variants")
    @classmethod
    def check_variants(cls, variants: dict[str, dict[str, object]]) -> dict[str, dict[str, object]]:
        for key, changes in variants.items():
            role = key.removeprefix("as_")
            if not key.startswith("as_") or not changes or changes.get("role", role) != role:
                raise ValueError("变体名须为 as_目标定位，且只能覆盖该定位的调优字段")
            # Reuse every tuning bound without injecting defaults into the sparse patch.
            _TuningV2.model_validate({"role": role, **changes})
        return variants


def to_combat_profile(profile: CharacterProfileV2, variant: str | None = None) -> CharacterProfile:
    """Project only legacy tuning fields, revalidating even user-selected variants."""
    values = profile.model_dump(include=set(_TuningV2.model_fields))
    if variant is not None:
        if variant not in profile.role_variants:
            raise ValueError(f"未定义的角色变体 {variant}")
        values.update(role=variant.removeprefix("as_"))
        values.update(profile.role_variants[variant])
    tuning = _TuningV2.model_validate(values)
    legacy = tuning.model_dump(include=set(RoleTuning.model_fields))
    if tuning.role in ("sustain", "buffer"):
        legacy["role"] = "support"
    return CharacterProfile(character=profile.character, **legacy)


def normalize_character_name(name: str) -> str:
    """Normalize OCR lookup keys without changing the canonical display name."""
    return "".join(unicodedata.normalize("NFKC", name).split()).casefold()


def build_alias_map(profiles: Iterable[CharacterProfileV2]) -> dict[str, str]:
    result = {}
    for profile in profiles:
        names = [profile.character, *profile.aliases, *profile.ocr_fixes]
        if profile.is_protagonist:
            names.extend(_PROTAGONIST_NAMES)
        if profile.character == "明音凛":
            names.append("明音")
        for name in names:
            key = normalize_character_name(name)
            if result.setdefault(key, profile.character) != profile.character:
                raise ValueError(f"角色名、别名或 OCR 纠错有歧义：{name}")
    return result


class ProfilesV2Pack(_Document):
    max_bytes = _FILE_LIMITS["profiles_v2"][0]
    profiles: list[CharacterProfileV2] = Field(min_length=1, max_length=_MAX_PROFILES)

    @field_validator("profiles")
    @classmethod
    def check_profiles(cls, profiles: list[CharacterProfileV2]) -> list[CharacterProfileV2]:
        if len({p.id for p in profiles}) != len(profiles):
            raise ValueError("角色 id 不能重复")
        if len({p.character for p in profiles}) != len(profiles):
            raise ValueError("同一角色只能配置一个策略档案")
        build_alias_map(profiles)
        return profiles


_ELEMENT_COLORS = {"光": "白", "灵": "绿", "咒": "红", "暗": "紫", "魂": "蓝", "相": "黄"}
_ADVANCED_REACTIONS = {"盈蓄", "失谐"}


class ReactionRule(_CatalogData):
    name: Literal["创生", "覆纹", "浊燃", "黯星", "浸染", "延滞", "盈蓄", "失谐"]
    elements: list[Element] = Field(min_length=2, max_length=3)

    @model_validator(mode="after")
    def check_elements(self) -> Self:
        size = 3 if self.name in _ADVANCED_REACTIONS else 2
        if len(self.elements) != size or len(set(self.elements)) != size:
            raise ValueError(f"{self.name} 必须包含 {size} 种不同属性")
        return self


class TeamRules(_CatalogData):
    demote_extra_main_dps: bool
    prioritize_sustain: bool
    prioritize_buffer: bool
    instant_cycle_weight: float = Field(ge=0, le=100)


class SynergiesCatalog(_Document):
    max_bytes = _FILE_LIMITS["synergies"][0]
    element_ring: list[Element]
    element_color_map: dict[Element, str]
    reactions: list[ReactionRule] = Field(min_length=8, max_length=8)
    team_rules: TeamRules

    @model_validator(mode="after")
    def check_synergies(self) -> Self:
        if self.element_ring != list(_ELEMENT_COLORS) or self.element_color_map != _ELEMENT_COLORS:
            raise ValueError("属性环顺序或颜色不符")
        if len({r.name for r in self.reactions}) != 8:
            raise ValueError("须完整提供六种基础反应与两种进阶反应")
        return self


class CodeSource(_CatalogData):
    name: str = Field(min_length=1, max_length=120, pattern=r"\S")
    url: str = Field(max_length=2048, pattern=r"^https://[^\s\\]+$")

    @field_validator("url")
    @classmethod
    def check_url(cls, value: str) -> str:
        url = HttpUrl(value)
        if not url.host or url.username is not None or url.password is not None:
            raise ValueError("兑换码来源须为无凭据的 HTTPS 链接")
        return value


class RemoteRedeemCodeItem(_CatalogData):
    code: str = Field(pattern=r"^[A-Za-z0-9_-]{2,64}$")
    region: Literal["国服", "国际服"]
    event: str = Field(min_length=1, max_length=120, pattern=r"\S")
    rewards: str = Field(min_length=1, max_length=2000, pattern=r"\S")
    verified_at: str = Field(max_length=32)
    expires_at: Timestamp | None
    status: Literal["checked", "unconfirmed", "expired"]
    sources: list[CodeSource] = Field(min_length=1, max_length=16)

    @field_validator("verified_at")
    @classmethod
    def check_verified_at(cls, value: str) -> str:
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            date.fromisoformat(value)
            return value
        return _timestamp(value)


class CodesCatalog(_Document):
    max_bytes = _FILE_LIMITS["codes"][0]
    codes: list[RemoteRedeemCodeItem] = Field(max_length=_MAX_CODES)

    @field_validator("codes")
    @classmethod
    def check_codes(cls, codes: list[RemoteRedeemCodeItem]) -> list[RemoteRedeemCodeItem]:
        if len({(item.region, item.code.casefold()) for item in codes}) != len(codes):
            raise ValueError("同一区服的兑换码不能重复")
        return codes
