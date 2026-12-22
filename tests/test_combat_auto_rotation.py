from dataclasses import replace

import pytest

from cloud_nte.core.catalog_schema import ProfilesV2Pack, SynergiesCatalog, build_alias_map
from cloud_nte.core.models import Run
from cloud_nte.game.combat.rotation import RotationPlanner
from cloud_nte.planning.auto_rotation import AutoTeamScheduler, detect_protagonist_candidate
from cloud_nte.planning.combat_profiles import ProfilePack
from cloud_nte.planning.routine import CombatConfig
from tests.test_automatic_combat import hud
from tests.test_catalog_schema import CHARACTER, HEADER, synergies
from tests.test_remote_catalog import SETTINGS, mock_http, snapshot


def character(name, index, **values):
    return {
        **CHARACTER,
        "character": name,
        "id": f"role-{index}",
        "aliases": [],
        "ocr_fixes": [],
        "role": "balanced",
        "tags": [],
        "element": "光灵咒暗魂相"[index % 6],
        **values,
    }


def roster():
    return [
        character(
            "零",
            0,
            is_protagonist=True,
            role="main_dps",
            priority=50,
            field_seconds=10,
            burst_seconds=15,
            role_variants={"as_main_dps": {"priority": 95}},
        ),
        character(
            "Exe",
            1,
            role="main_dps",
            priority=90,
            field_seconds=11,
            role_variants={"as_sub_dps": {"field_seconds": 3, "quick_swap_after_skills": True}},
        ),
        character("法帝娅", 2, role="sustain", ocr_fixes=["法蒂娅"], quick_swap_after_skills=True),
        character("哈尼娅", 3, role="buffer", ocr_fixes=["哈尼亚"], tags=["instant_cycle"]),
        character(
            "明音凛", 4, role="sub_dps", heavy_attack={"after_attacks": 2, "hold_seconds": 0.8}
        ),
        character("新队员", 5, role="support", jump_attack=True, prefer_reaction_entry=True),
        *(character(f"队员{i}", i) for i in range(6, 27)),
    ]


@pytest.fixture
def pack():
    return ProfilesV2Pack.model_validate({**HEADER, "profiles": roster()})


@pytest.fixture
def rules():
    return SynergiesCatalog.model_validate(synergies())


def test_27_profiles_auto_rules_aliases_variants_and_no_mutation(pack, rules):
    plan = AutoTeamScheduler.plan_team
    for p in pack.profiles:
        result = plan([p.character], v2_profiles=pack, synergies=rules)
        assert result.slot_plans[0].source == "remote"
    names = ["玩家01", "ＥＸＥ", "法蒂娅", "哈尼亚"]
    first = plan(names, v2_profiles=pack, synergies=rules, protagonist_name="玩家01")
    a, b, c, d = first.slot_plans
    assert a.character == "零" and a.role == "sub_dps" and a.field_seconds == a.burst_seconds == 4.5
    assert b.character == "Exe" and b.role == "main_dps"
    assert c.character == "法帝娅" and d.character == "哈尼娅"
    assert set(first.opening_order[:2]) == {3, 4} and first.summary_lines
    assert d.reaction_weight == rules.team_rules.instant_cycle_weight
    preferred = plan(
        names,
        v2_profiles=pack,
        synergies=rules,
        protagonist_name="玩家01",
        preferred_main_dps="玩家01",
    )
    a, b, *_ = preferred.slot_plans
    assert a.variant == "as_main_dps" and a.priority == 95
    assert b.variant == "as_sub_dps" and b.field_seconds == 3 and b.quick_swap_after_skills
    assert pack.profiles[1].field_seconds == 11 and not pack.profiles[1].quick_swap_after_skills
    rules.team_rules.demote_extra_main_dps = False
    assert all(
        p.role == "main_dps"
        for p in plan(["异能者·零", "exe"], v2_profiles=pack, synergies=rules).slot_plans
    )


def test_basic_and_advanced_reactions_are_taken_from_catalog_not_constants(pack, rules):
    by_element = {p.element: p.character for p in pack.profiles[:6]}
    for recipe in rules.reactions:
        plan = AutoTeamScheduler.plan_team(
            [by_element[e] for e in recipe.elements], v2_profiles=pack, synergies=rules
        )
        assert recipe.name in plan.active_reactions
    rules.reactions[0].elements = ["光", "暗"]
    assert (
        "创生"
        not in AutoTeamScheduler.plan_team(
            ["零", "exe"], v2_profiles=pack, synergies=rules
        ).active_reactions
    )


def test_resolution_layers_and_exact_protagonist(pack, rules):
    override = ProfilePack(profiles=[{"character": "EXE", "field_seconds": 2.5}])
    plan = AutoTeamScheduler.plan_team(
        ["exe", "明音", "黑羽", ""], v2_profiles=pack, synergies=rules, custom_overrides=override
    )
    assert [p.source for p in plan.slot_plans] == ["account", "remote", "builtin", "generic"]
    assert plan.slot_plans[0].field_seconds == 2.5 and plan.slot_plans[0].priority == 90
    assert plan.slot_plans[1].character == "明音凛" and plan.slot_plans[3].character == "未知槽位4"
    plan = AutoTeamScheduler.plan_team(["nick", "Nick"], v2_profiles=pack, protagonist_name="Nick")
    assert plan.slot_plans[0].source == "generic" and plan.slot_plans[1].character == "零"
    for invalid in ([], ["甲"] * 5):
        with pytest.raises(ValueError):
            AutoTeamScheduler.plan_team(invalid)


def test_only_single_unknown_observed_as_white_can_be_suggested(pack):
    aliases = build_alias_map(pack.profiles)
    names = ["EXE", "我的名"]
    assert detect_protagonist_candidate(names, ["绿", "白"], aliases) == "我的名"
    assert detect_protagonist_candidate(names, ["绿", "光"], aliases) == "我的名"
    assert not detect_protagonist_candidate(names, ["绿", "红"], aliases)
    assert not detect_protagonist_candidate(["甲", "乙"], ["白", "绿"], aliases)
    assert not detect_protagonist_candidate(["未知槽位1"], ["白"], aliases)
    planner = RotationPlanner(
        tuple(names), CombatConfig(), v2_profiles=pack, protagonist_name="其他名"
    )
    planner.decide(replace(hud(), elements=("绿", "白")), 100)
    assert planner.protagonist_suggestion is None


def test_combat_heavy_jump_quick_swap_and_reaction_hint(pack, rules):
    def planner(*names):
        return RotationPlanner(names, CombatConfig(), v2_profiles=pack, synergies=rules)

    basic = hud(e=False)
    p = planner("明音")
    for i in range(2):
        decision = p.decide(basic, 100 + i / 10)
        assert decision.kind == "attack"
        p.sent(decision, 100 + i / 10)
    heavy = p.decide(basic, 100.2)
    assert heavy.kind == "heavy_attack" and heavy.key == "attack" and heavy.hold_seconds == 0.8
    p.sent(heavy, 101)
    assert p.decide(basic, 101.1).kind == "attack"
    p = planner("新队员")
    jump = p.decide(basic, 100)
    assert jump.kind == "jump_attack"
    p.sent(jump, 100)
    assert p.decide(basic, 101).kind == "attack"
    p = planner("法帝娅", "Exe")
    cast = p.decide(hud(e=True, q=True), 100)
    assert cast.key == "e"
    p.sent(cast, 100)
    cast = p.decide(hud(e=False, q=True), 100.7)
    assert cast.key == "q"
    p.sent(cast, 100.7)
    swap = p.decide(basic, 101.6)
    assert swap.kind == "switch" and swap.slot == 2 and swap.cause == "quick_swap"
    p = planner("零", "Exe", "新队员")
    assert p.elements == ("白", "绿", "黄")
    full = replace(basic, cycle_full=True, observed_at=100)
    assert p.decide(full, 100).kind == "wait"
    assert p.decide(replace(full, observed_at=100.2), 100.2).slot == 3
    p.decide(replace(full, elements=(None, None, "红"), observed_at=100.4), 100.4)
    assert p.elements == ("白", "绿", "红") and p.reaction_partners(full) == (2,)


def test_web_preview_nickname_and_account_suggestion(client, account, app, monkeypatch):
    assert client.get("/api/v1/catalog/profiles").json()["source"] == "builtin"
    mock_http(monkeypatch, snapshot(profiles=roster()))
    assert client.post(SETTINGS + "/sync").json()["ok"]
    result = client.get("/api/v1/catalog/profiles").json()
    assert len(result["profiles"]) == 30 and len(result["synergies"]["reactions"]) == 8
    account_id = account["id"]
    url = f"/api/v1/accounts/{account_id}"
    with app.state.sessions.begin() as db:
        db.add(
            Run(
                account_id=account_id,
                task_id="weekly_boss",
                status="succeeded",
                finished_at=100,
                result={"protagonist_suggestion": "玩家01"},
            )
        )
    assert client.get("/api/v1/accounts").json()[0]["protagonist_suggestion"] == "玩家01"
    assert client.put(url, json={"name": "账号", "protagonist_name": "A" * 41}).status_code == 422
    saved = client.put(url, json={"name": "账号", "protagonist_name": " 玩家01 "}).json()
    assert saved["protagonist_name"] == "玩家01"
    assert not client.get("/api/v1/accounts").json()[0]["protagonist_suggestion"]
    endpoint = "/api/v1/catalog/plan-preview"
    body = {
        "account_id": account_id,
        "names": ["玩家01", "EXE", "法蒂娅", "未收录"],
        "preferred_main_dps": "玩家01",
        "custom_overrides": {"profiles": [{"character": "法帝娅", "priority": 99}]},
    }
    result = client.post(endpoint, json=body).json()
    first, second, third, fourth = result["slot_plans"]
    assert first["character"] == "零" and second["role"] == "sub_dps"
    assert third["priority"] == 99 and fourth["source"] == "generic"
    assert result["opening_order"][0] == 3 and "创生" in result["active_reactions"]
    assert client.post(endpoint, json={"names": []}).status_code == 422
    assert client.post(endpoint, json={"names": ["甲"] * 5}).status_code == 422
    assert client.post(endpoint, json={**body, "account_id": "gone"}).status_code == 404
