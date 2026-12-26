import hashlib
import json
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from cloud_nte.core.catalog_schema import (
    CatalogFileEntry,
    CharacterProfileV2,
    CodesCatalog,
    NoticesCatalog,
    PresetsCatalog,
    ProfilesV2Pack,
    RemoteManifest,
    RemoteRedeemCodeItem,
    SynergiesCatalog,
    build_alias_map,
    normalize_character_name,
    to_combat_profile,
)
from cloud_nte.planning.combat_profiles import CharacterProfile, builtin_profiles

NOW = "2026-12-12T00:00:00+08:00"
HEADER = {"schema": 2, "version": "2026.12.12.1", "updated_at": NOW}
CHARACTER = {
    "id": "future-1",
    "character": "未来角色",
    "rarity": "A",
    "element": "光",
    "arc": "固态",
    "verified": "community",
    "summary": "技能后快速切出",
    "guide_path": "strategies/future-1.html",
    "role": "buffer",
    "aliases": ["未来", "Future"],
    "ocr_fixes": ["未耒角色"],
    "tags": ["instant_cycle", "team_buff"],
}
CODE = {
    "region": "国服",
    "code": "Ns_2026-A",
    "event": "前瞻",
    "rewards": "环晶",
    "verified_at": "2026-12-12",
    "expires_at": None,
    "status": "checked",
    "sources": [{"name": "官网", "url": "https://example.org/news?id=42"}],
}


def manifest():
    files = {}
    for key, filename, count in [
        ("profiles_v2", "profiles-v2", 5),
        ("synergies", "synergies", 8),
        ("codes", "codes", 0),
        ("strategies_legacy", "strategies", 2),
    ]:
        files[key] = {
            "path": f"downloads/{filename}.json",
            "sha256": hashlib.sha256(b"{}").hexdigest(),
            "bytes": 2,
            "count": count,
            "updated_at": NOW,
        }
    return {**HEADER, "min_app_version": "0.1.4.50", "files": files}


def synergies():
    return {
        **HEADER,
        "element_ring": list("光灵咒暗魂相"),
        "element_color_map": dict(zip("光灵咒暗魂相", "白绿红紫蓝黄", strict=True)),
        "reactions": [
            {"name": name, "elements": list(elements)}
            for name, elements in zip(
                ["创生", "覆纹", "浊燃", "黯星", "浸染", "延滞", "盈蓄", "失谐"],
                ["光灵", "灵咒", "咒暗", "暗魂", "魂相", "相光", "光咒魂", "灵暗相"],
                strict=True,
            )
        ],
        "team_rules": {
            "demote_extra_main_dps": True,
            "prioritize_sustain": True,
            "prioritize_buffer": True,
            "instant_cycle_weight": 1.5,
        },
    }


def test_contract_examples_form_a_consistent_snapshot():
    contract = Path(__file__).parents[1] / "docs/contracts/remote-catalog-v2.md"
    samples = re.findall(r"```json\n(.*?)```", contract.read_text(encoding="utf-8"), re.DOTALL)
    header, profiles, reactions, codes, legacy, presets, notices = samples
    snapshot = RemoteManifest.model_validate_json(header)
    for key, raw, model, field in [
        ("profiles_v2", profiles, ProfilesV2Pack, "profiles"),
        ("synergies", reactions, SynergiesCatalog, "reactions"),
        ("codes", codes, CodesCatalog, "codes"),
        ("presets", presets, PresetsCatalog, "presets"),
        ("notices", notices, NoticesCatalog, "notices"),
    ]:
        entry = snapshot.files[key]
        entry.verify_bytes(raw.encode())
        document = model.model_validate_json(raw)
        assert document.version == snapshot.version
        assert document.updated_at == entry.updated_at
        assert len(getattr(document, field)) == entry.count
    entry = snapshot.files["strategies_legacy"]
    entry.verify_bytes(legacy.encode())
    data = json.loads(legacy)
    assert data["schema"] == 1 and len(data["teams"]) == entry.count


def test_manifest_uses_wire_names_and_checks_actual_payload():
    data = manifest()
    result = RemoteManifest.model_validate(data)
    assert result.model_dump() == data
    entry = result.files["profiles_v2"]
    entry.verify_bytes(b"{}")
    for payload in [b"[]", b"{}\n"]:
        with pytest.raises(ValueError):
            entry.verify_bytes(payload)


@pytest.mark.parametrize(
    ("model", "data", "kib"),
    [
        (RemoteManifest, manifest(), 32),
        (ProfilesV2Pack, {**HEADER, "profiles": [CHARACTER]}, 512),
        (SynergiesCatalog, synergies(), 64),
        (CodesCatalog, {**HEADER, "codes": [CODE]}, 128),
    ],
)
def test_json_limits_count_original_utf8_bytes_including_whitespace(model, data, kib):
    raw = json.dumps(data, ensure_ascii=False).encode().ljust(kib * 1024)
    assert model.model_validate_json(raw).model_dump()["schema"] == 2
    for oversized in (raw + b" ", raw.decode() + " "):
        with pytest.raises(ValueError, match="字节上限"):
            model.model_validate_json(oversized)


@pytest.mark.parametrize(
    "change",
    [
        {"schema": 1},
        {"schema": "2"},
        {"schema": 2.0},
        {"version": " "},
        {"updated_at": "2026-12-12"},
        {"updated_at": "2026-02-30T00:00:00Z"},
        {"updated_at": "2026-12-12T12:00:00"},
        {"updated_at": "2026-12-12T12:00:00+01:60"},
        {"min_app_version": "latest"},
        {"executable": "run"},
    ],
)
def test_manifest_rejects_invalid_header(change):
    with pytest.raises(ValidationError):
        RemoteManifest.model_validate({**manifest(), **change})


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("profiles_v2", {"path": "../profiles-v2.json"}),
        ("profiles_v2", {"path": "https://example.org/profiles-v2.json"}),
        ("profiles_v2", {"path": "downloads/strategies.json", "count": 2}),
        ("profiles_v2", {"count": 101}),
        ("profiles_v2", {"bytes": 512 * 1024 + 1}),
        ("synergies", {"bytes": 64 * 1024 + 1}),
        ("synergies", {"count": 7}),
        ("codes", {"bytes": 128 * 1024 + 1}),
        ("codes", {"bytes": 0}),
        ("codes", {"count": -1}),
        ("codes", {"count": False}),
        ("codes", {"count": 513}),
        ("codes", {"sha256": "z" * 64}),
        ("codes", {"sha256": "0" * 63}),
        ("strategies_legacy", {"bytes": 32 * 1024 + 1}),
        ("strategies_legacy", {"count": 25}),
    ],
)
def test_manifest_validates_every_file(key, bad):
    data = manifest()
    data["files"][key].update(bad)
    with pytest.raises(ValidationError):
        RemoteManifest.model_validate(data)


def test_manifest_requires_exact_key_set():
    data = manifest()
    legacy = data["files"].pop("strategies_legacy")
    with pytest.raises(ValidationError):
        RemoteManifest.model_validate(data)
    with pytest.raises(ValidationError):
        CatalogFileEntry.model_validate({**legacy, "path": "downloads/other.json"})
    data["files"].update(strategies_legacy=legacy, other=legacy)
    with pytest.raises(ValidationError):
        RemoteManifest.model_validate(data)


def test_v2_defaults_and_conversion_retain_every_legacy_tuning_field():
    profiles = [
        {**CHARACTER, "aliases": [], "ocr_fixes": [], "id": f"builtin-{i}", **old.model_dump()}
        for i, old in enumerate(builtin_profiles().profiles)
    ]
    pack = ProfilesV2Pack.model_validate({**HEADER, "profiles": [*profiles, CHARACTER]})
    assert [to_combat_profile(p) for p in pack.profiles[:-1]] == builtin_profiles().profiles
    added = pack.profiles[-1]
    assert not added.is_protagonist and added.e_mode == added.q_mode == "tap"
    assert (
        not added.jump_attack
        and not added.quick_swap_after_skills
        and not added.prefer_reaction_entry
    )
    assert added.heavy_attack is None and added.burst_macro == [] and added.role_variants == {}
    assert added.role == "buffer" and to_combat_profile(added).role == "support"


def test_safe_variants_preserve_sparse_overrides_and_do_not_change_base_profile():
    data = {
        **CHARACTER,
        "role": "sustain",
        "priority": 88,
        "e_mode": "hold",
        "e_hold_seconds": 1.25,
        "heavy_attack": {"after_attacks": 20, "hold_seconds": 2},
        "jump_attack": True,
        "quick_swap_after_skills": True,
        "prefer_reaction_entry": True,
        "burst_macro": ["e", "q", "attack", "heavy", "jump_attack", "dodge"],
        "mechanics": {"e": {"kind": "selection", "interface": "party", "preferred_slots": [2, 1]}},
        "role_variants": {
            "as_main_dps": {"priority": 100, "skill_order": ["q", "e"], "heavy_attack": None},
            "as_sub_dps": {"role": "sub_dps", "burst_macro": ["q"], "field_seconds": 0.5},
        },
    }
    profile = CharacterProfileV2.model_validate(data)
    assert CharacterProfileV2.model_validate_json(profile.model_dump_json()) == profile
    main = to_combat_profile(profile, "as_main_dps")
    assert isinstance(main, CharacterProfile) and main.role == "main_dps"
    assert main.skill_order == ["q", "e"] and main.priority == 100
    assert main.e_hold_seconds == 1.25 and main.mechanics["e"].preferred_slots == [2, 1]
    sub = to_combat_profile(profile, "as_sub_dps")
    assert sub.role == "sub_dps" and sub.priority == 88 and sub.field_seconds == 0.5
    assert profile.heavy_attack.hold_seconds == 2 and profile.role == "sustain"
    assert to_combat_profile(profile).role == "support"
    with pytest.raises(ValueError):
        to_combat_profile(profile, "as_support")


@pytest.mark.parametrize(
    "change",
    [
        {"character": " \n"},
        {"id": "../a"},
        {"element": "火"},
        {"arc": "未知"},
        {"verified": "yes"},
        {"role": "tank"},
        {"rarity": "B"},
        {"is_protagonist": True},
        {"is_protagonist": "false"},
        {"character": "零", "is_protagonist": False},
        {"aliases": [" "]},
        {"aliases": ["a"] * 17},
        {"ocr_fixes": [None]},
        {"ocr_fixes": ["a" * 41]},
        {"tags": ["a()"]},
        {"guide_path": "../escape"},
        {"guide_path": "//example.com/x"},
        {"guide_path": "javascript:alert(1)"},
        {"e_mode": "spam"},
        {"q_mode": "click"},
        {"jump_attack": 1},
        {"priority": "1"},
        {"priority": 101},
        {"skill_order": ["e", "e"]},
        {"e_hold_seconds": float("nan")},
        {"heavy_attack": {"after_attacks": True, "hold_seconds": 1}},
        {"heavy_attack": {"after_attacks": 0, "hold_seconds": 1}},
        {"heavy_attack": {"after_attacks": 21, "hold_seconds": 1}},
        {"heavy_attack": {"after_attacks": 2, "hold_seconds": 0}},
        {"heavy_attack": {"after_attacks": 2, "hold_seconds": 2.1}},
        {"heavy_attack": {"after_attacks": 2, "hold_seconds": 1, "script": "x"}},
        {"burst_macro": ["e", "sleep(100)"]},
        {"burst_macro": ["attack"] * 17},
        {"burst_macro": [{"key": "q"}]},
        {"script": "run"},
        {"mechanics": {"e": {"kind": "selection", "interface": "party", "max_stages": "2"}}},
    ],
)
def test_invalid_profiles_are_rejected(change):
    with pytest.raises(ValidationError):
        ProfilesV2Pack.model_validate({**HEADER, "profiles": [{**CHARACTER, **change}]})


@pytest.mark.parametrize(
    "variant",
    [
        {"unknown": {"priority": 80}},
        {"as_tank": {"priority": 80}},
        {"as_main_dps": {}},
        {"as_main_dps": {"role": "support"}},
        {"as_main_dps": {"id": "altered"}},
        {"as_main_dps": {"aliases": ["其他"]}},
        {"as_main_dps": {"character": "劫持"}},
        {"as_main_dps": {"role_variants": {}}},
        {"as_main_dps": {"field_seconds": 31}},
        {"as_main_dps": {"burst_macro": ["exec"]}},
        {"as_main_dps": {"q_mode": "unsafe"}},
        {"as_main_dps": {"mechanics": {"q": {"kind": "staged", "interface": "shell()"}}}},
        {"as_main_dps": {"heavy_attack": {"after_attacks": 1, "hold_seconds": 10}}},
    ],
)
def test_variant_rejects_metadata_injection_and_unsafe_tuning(variant):
    with pytest.raises(ValidationError):
        CharacterProfileV2.model_validate({**CHARACTER, "role_variants": variant})


@pytest.mark.parametrize("name", ["零", "异能者·零"])
def test_alias_map_normalizes_canonical_names_ocr_aliases_and_protagonist(name):
    zero = {
        **CHARACTER,
        "character": name,
        "is_protagonist": True,
        "id": "zero",
        "aliases": [],
        "ocr_fixes": [],
    }
    old = {**CHARACTER, "character": "明音", "id": "mingyinlin", "aliases": [], "ocr_fixes": []}
    pack = ProfilesV2Pack.model_validate({**HEADER, "profiles": [zero, old, CHARACTER]})
    lookup = build_alias_map(pack.profiles)
    assert lookup["零"] == lookup["异能者·零"] == name
    assert lookup["明音"] == lookup["明音凛"] == "明音凛"
    assert lookup["未耒角色"] == lookup["未来"] == lookup["未来角色"] == "未来角色"
    assert lookup[normalize_character_name(" ＦＵ ture ")] == "未来角色"


@pytest.mark.parametrize(
    "change",
    [
        {"id": "future-1"},
        {"character": "未来角色"},
        {"character": "未来 角色"},
        {"aliases": ["未来角色"]},
        {"ocr_fixes": ["Ｆuture"]},
        {"aliases": ["未耒角色"]},
    ],
)
def test_duplicate_and_ambiguous_profile_keys_are_rejected(change):
    other = {
        **CHARACTER,
        "id": "other",
        "character": "另一角色",
        "aliases": [],
        "ocr_fixes": [],
        **change,
    }
    with pytest.raises(ValidationError):
        ProfilesV2Pack.model_validate({**HEADER, "profiles": [CHARACTER, other]})


def test_profile_pack_boundaries():
    profiles = [
        {**CHARACTER, "id": f"f-{i}", "character": f"角色{i}", "aliases": [], "ocr_fixes": []}
        for i in range(101)
    ]
    assert len(ProfilesV2Pack.model_validate({**HEADER, "profiles": profiles[:-1]}).profiles) == 100
    for invalid in ([], profiles):
        with pytest.raises(ValidationError):
            ProfilesV2Pack.model_validate({**HEADER, "profiles": invalid})


def test_synergies_require_complete_unique_reactions_and_bounded_team_rules():
    data = synergies()
    assert SynergiesCatalog.model_validate(data).model_dump() == data
    reactions, rules = data["reactions"], data["team_rules"]
    for changes in [
        {"element_ring": list("灵光咒暗魂相")},
        {"element_color_map": {"光": "红"}},
        {"reactions": reactions[:-1]},
        {"reactions": [*reactions[:-1], reactions[6]]},
        {"reactions": [{"name": "创生", "elements": ["灵", "灵"]}, *reactions[1:]]},
        {"reactions": [{"name": "创生", "elements": list("光灵咒")}, *reactions[1:]]},
        {"reactions": [*reactions[:-1], {"name": "失谐", "elements": list("光灵")}]},
        {"reactions": [*reactions[:-1], {"name": "其他", "elements": list("光灵暗")}]},
        {"team_rules": {**rules, "script": "x"}},
        {"team_rules": {**rules, "prioritize_buffer": 1}},
        {"team_rules": {**rules, "instant_cycle_weight": -1}},
    ]:
        with pytest.raises(ValidationError):
            SynergiesCatalog.model_validate({**data, **changes})


def test_codes_retain_casing_and_are_unique_within_region():
    other = {**CODE, "region": "国际服", "status": "expired", "expires_at": NOW, "verified_at": NOW}
    pending = {**CODE, "code": "XX", "status": "unconfirmed"}
    data = {**HEADER, "codes": [CODE, other, pending]}
    assert CodesCatalog.model_validate(data).model_dump() == data
    with pytest.raises(ValidationError):
        CodesCatalog.model_validate(
            {**HEADER, "codes": [CODE, {**CODE, "code": CODE["code"].lower()}]}
        )


@pytest.mark.parametrize(
    "change",
    [
        {"region": "未知服"},
        {"code": " "},
        {"code": "A" * 65},
        {"code": "x\n!"},
        {"rewards": " "},
        {"event": "x" * 121},
        {"status": "redeemed"},
        {"verified_at": "2026-02-29"},
        {"expires_at": "2026-12-11T01:02:03"},
        {"expires_at": "2026-02-30T00:00:00Z"},
        {"sources": []},
        {"sources": [{"name": "官网", "url": "javascript:bad()"}]},
        {"sources": [{"name": "官网", "url": "http://example.org"}]},
        {"sources": [{"name": "官网", "url": "https://user:pw@example.org"}]},
        {"sources": [{"name": "官网", "url": "https://example.org", "script": "x"}]},
    ],
)
def test_invalid_redeem_code(change):
    with pytest.raises(ValidationError):
        RemoteRedeemCodeItem.model_validate({**CODE, **change})
