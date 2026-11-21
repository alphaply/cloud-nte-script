import pytest
from pydantic import ValidationError

from cloud_nte.game.combat.combat_hud import CombatHUD, SkillReading
from cloud_nte.game.combat.rotation import RotationPlanner
from cloud_nte.planning.combat_profiles import ProfilePack, resolve_profiles
from cloud_nte.planning.routine import CombatConfig


def reading(slot=1, e=False, q=False, health=1):
    return CombatHUD(
        0,
        slot,
        int(health * 100),
        100,
        (True, True, True, True),
        SkillReading(e, None, 0.2 if e else 0),
        SkillReading(q, None, 0.2 if q else 0),
        (0, 0, 0, 0),
    )


def test_new_character_data_overrides_without_core_code_or_known_name():
    pack = ProfilePack.model_validate(
        {
            "version": "new-role-pack",
            "profiles": [
                {
                    "character": "未来角色",
                    "role": "main_dps",
                    "skill_order": ["q", "e"],
                    "burst_seconds": 10,
                    "priority": 95,
                    "q_hold_seconds": 0.2,
                }
            ],
        }
    )
    rules, meta = resolve_profiles(("未来角色", "陌生队友", "伊洛伊"), pack)
    assert meta["sources"] == {1: "account", 2: "generic", 3: "builtin"}
    assert rules[1].role == "main_dps" and rules[2].character == "陌生队友"
    planner = RotationPlanner(
        ("未来角色",), CombatConfig(character_profiles=pack, auto_dodge=False)
    )
    action = planner.decide(reading(e=True, q=True), 100)
    assert action.key == "q" and action.hold_seconds == 0.2


def test_burst_is_timed_from_late_ultimate_and_low_health_can_interrupt():
    config = CombatConfig(
        auto_dodge=False,
        character_profiles={
            "profiles": [
                {"character": "输出甲", "role": "main_dps", "burst_seconds": 10, "priority": 90},
                {"character": "队友乙", "priority": 0},
            ]
        },
    )
    planner = RotationPlanner(("输出甲", "队友乙"), config)
    assert planner.decide(reading(), 100).kind == "attack"
    q = planner.decide(reading(q=True), 103)
    assert q.key == "q"
    planner.sent(q, 103)
    assert planner.decide(reading(), 110).kind == "attack"
    low = planner.decide(reading(health=0.2), 110.5)
    assert low.kind == "switch" and low.slot == 2
    assert planner.decide(reading(), 114).kind == "switch"


def test_generic_skill_requires_a_new_ready_transition_before_repeating():
    planner = RotationPlanner(("未发布角色",), CombatConfig(auto_dodge=False))
    e = planner.decide(reading(e=True), 100)
    planner.sent(e, 100)
    assert planner.decide(reading(e=True), 101).kind == "attack"
    assert planner.decide(reading(e=False), 102).kind == "attack"
    assert planner.decide(reading(e=True), 108).key == "e"


def test_support_hands_back_to_main_damage_when_no_other_skills_are_due():
    planner = RotationPlanner(
        ("辅助甲", "输出乙"),
        CombatConfig(
            auto_dodge=False,
            character_profiles={
                "profiles": [
                    {"character": "辅助甲", "role": "support", "field_seconds": 0.5},
                    {"character": "输出乙", "role": "main_dps"},
                ]
            },
        ),
    )
    planner.slots[2].last_seen = 98
    planner.slots[2].next_e = planner.slots[2].next_q = 120
    planner.decide(reading(), 100)
    decision = planner.decide(reading(), 101)
    assert decision.kind == "switch" and decision.slot == 2


@pytest.mark.parametrize(
    "profiles",
    [
        [{"character": "新角色", "python": "import os"}],
        [{"character": "新角色", "e_hold_seconds": 10}],
        [{"character": "新角色", "skill_order": ["e", "e"]}],
        [{"character": "明音"}, {"character": "明音凛"}],
    ],
)
def test_import_rejects_executable_unknown_fields_invalid_timings_and_duplicates(profiles):
    with pytest.raises(ValidationError):
        ProfilePack(profiles=profiles)


def test_profile_import_validates_then_account_save_persists(client, account):
    route = f"/api/v1/accounts/{account['id']}/routine"
    before = client.get(route).json()
    pack = {"version": "future-1", "profiles": [{"character": "未来角色", "role": "main_dps"}]}
    checked = client.post("/api/v1/routine/combat-profiles/validate", json=pack)
    assert checked.status_code == 200
    assert client.get(route).json() == before  # Validation alone has no persistent side effects.
    before["combat"]["character_profiles"] = checked.json()
    saved = client.put(route, json=before)
    assert saved.status_code == 200
    assert (
        client.get(route).json()["combat"]["character_profiles"]["profiles"][0]["character"]
        == "未来角色"
    )
    catalog = client.get("/api/v1/routine/catalog").json()
    assert (
        catalog["combat_profiles"]["version"]
        and "cooldown_recheck_seconds" in catalog["default_combat_profile"]
    )
