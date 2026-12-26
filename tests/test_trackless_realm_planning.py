"""Planning never opens the browser or sends a game input."""

import random
from itertools import permutations, product
from urllib.parse import urlparse

import pytest
from pydantic import ValidationError

from cloud_nte.game.modules.trackless_realm.config import (
    LANE_LABELS,
    LAYOUTS,
    RealmPolicy,
    TracklessRealmConfig,
)
from cloud_nte.game.modules.trackless_realm.party import (
    PartySolution,
    _allocate,
    _Candidate,
    solve_parties,
)
from cloud_nte.game.modules.trackless_realm.receipts import (
    RealmJournal,
    journal_path,
    latest_snapshot,
    load_ledger,
)
from cloud_nte.game.modules.trackless_realm.snapshot import RealmSnapshot
from cloud_nte.game.modules.trackless_realm.supplies import (
    claim_permitted,
    solve_supplies,
)
from cloud_nte.planning.plans import ModuleInstance, PlanInput, module_config, preset
from cloud_nte.planning.routine import RoutineConfig

PREVIEW = "/api/v1/routine/trackless-realm/preview"
PRESETS = [{"slot": i, "members": [f"角色{i}{j}" for j in range(4)]} for i in range(1, 7)]


def snapshot(count=2, **options):
    return RealmSnapshot.model_validate(
        {
            "route": "permanent",
            "season": "节理环线",
            "station": 1,
            "stars": 0,
            "lanes": list(LAYOUTS[count - 1]),
            "presets": PRESETS,
            **options,
        }
    )


def teams(**settings):
    return TracklessRealmConfig(lanes={lane: {"team": team} for lane, team in settings.items()})


def supplies(**settings):
    return TracklessRealmConfig(lanes={lane: {"buff": buff} for lane, buff in settings.items()})


def test_module_is_opt_in_and_strict():
    assert "trackless_realm" not in RoutineConfig().steps
    assert "trackless_realm" not in {m.kind for m in preset("morning").modules}
    module = ModuleInstance(kind="trackless_realm", params={"trackless_realm": {"max_minutes": 30}})
    config = module_config(RoutineConfig(), module).trackless_realm
    assert config.max_minutes == 30
    assert config.max_stations == 12 and config.stop_after == "route"
    assert not any(config.policy.model_dump().values())
    plan = PlanInput(name="测试", modules=[module])
    assert PlanInput.from_stored(plan.model_dump(mode="json")) == plan
    with pytest.raises(ValidationError):
        ModuleInstance(kind="trackless_realm", params={"combat_team_slot": 1})


@pytest.mark.parametrize(
    "bad",
    [
        {"retest_full_star": True},
        {"policy": {"retest_full_star": True}},
        {"policy": {"allow_record_overwrite": 1}},
        {"version": True},
        {"version": 2},
        {"route": "expired"},
        {"max_minutes": 0},
        {"start": {"mode": "station"}},
        {"start": {"station": 1}},
        {"route": "permanent", "start": {"mode": "station", "station": 11}},
        {"max_attempts": 0},
        {"max_attempts": 3},
        {"max_attempts": True},
        {"team_mode": "wrong"},
        {"buff_mode": "wrong"},
        {"max_stations": 13},
        {"policy": {"feather_budget": -1}},
        {"policy": {"feather_budget": True}},
        {"policy": {"exchange": "true"}},
        {"policy": {"claim": 1}},
        {"policy": {"overwrite": True}},
        {"team_pool": {"presets": [1, 1]}},
        {"lanes": {"left": {}}},
        {"lanes": {"up": {"team": {"members": ["甲", "乙"]}}}},
        {"lanes": {"up": {"team": {"mode": "manual"}}}},
        {"lanes": {"up": {"team": {"mode": "preset", "preset": 7}}}},
        {"lanes": {"up": {"team": {"mode": "auto", "preset": 2}}}},
        {"lanes": {"up": {"team": {"members": ["明音", None, "明音凛", None]}}}},
        {
            "lanes": {
                "up": {"team": {"members": ["甲", "乙", "丙", "丁"], "preferred_main_dps": "戊"}}
            }
        },
        {"lanes": {"up": {"buff": {"mode": "specific"}}}},
        {"lanes": {"up": {"buff": {"mode": "specific", "selected": "异境共鸣"}}}},
        {"lanes": {"up": {"buff": {"mode": "priority", "order": ["核心锚定"] * 2}}}},
        {
            "lanes": {
                "up": {"buff": {"mode": "smart", "prefer": ["核心锚定"], "exclude": ["核心锚定"]}}
            }
        },
    ],
)
def test_reject_inconsistent_or_unsafe_model(bad):
    with pytest.raises(ValidationError):
        TracklessRealmConfig.model_validate(bad)


def test_locks_cross_all_three_lanes_including_alias_and_main():
    with pytest.raises(ValidationError, match="下行与上行角色冲突"):
        teams(up={"members": ["明音", None, None, None]}, down={"preferred_main_dps": "明音凛"})


@pytest.mark.parametrize("count", [1, 2, 3])
def test_layout_not_derived_from_station(count):
    config = teams(middle={"mode": "preset", "preset": 6})
    solution = solve_parties(config, snapshot(count))
    assert tuple(solution.teams) == LAYOUTS[count - 1]
    if count == 3:
        assert solution.teams["middle"].preset == 6
    assert config.lanes.middle.team.preset == 6
    assert len({n for team in solution.teams.values() for n in team.members}) == count * 4


def test_allocation_matches_exhaustive_120_preset_permutations_and_ties():
    rng = random.Random(501)
    for case in range(40):
        members = [tuple(map(str, rng.sample(range(20), 4))) for _ in range(6)]
        candidates = {
            lane: [
                _Candidate(row, i + 1, case % 6 == i, rng.randrange(7))
                for i, row in enumerate(members)
            ]
            for lane in LANE_LABELS
        }

        def quality(rows):
            scores = [c.score for c in rows]
            return min(scores), sum(scores), sum(c.unchanged for c in rows)

        feasible = []
        tries = 0
        for indexes in permutations(range(6), 3):
            rows = [candidates[lane][i] for lane, i in zip(LANE_LABELS, indexes)]
            tries += 1
            if len(set().union(*(r.members for r in rows))) == 12:
                feasible.append(quality(rows))
        assert tries == 120
        result = _allocate(candidates)
        assert (quality(result.values()) if result else None) == max(feasible, default=None)


def test_mixed_and_roster_backtracking_matches_exhaustive_search():
    rng = random.Random(8533)
    for _ in range(120):
        pool = [str(i) for i in range(rng.randrange(11, 23))]
        candidates = {
            lane: [
                _Candidate(
                    tuple(rng.sample(pool, 4)), None, bool(rng.randrange(2)), rng.randrange(4)
                )
                for _ in range(rng.randrange(2, 13))
            ]
            for lane in LANE_LABELS
        }

        def objective(rows):
            scores = [row.score for row in rows]
            return min(scores), sum(scores), sum(row.unchanged for row in rows)

        expected = max(
            (
                objective(rows)
                for rows in product(*candidates.values())
                if len({n for c in rows for n in c.members}) == 12
            ),
            default=None,
        )
        chosen = _allocate(candidates)
        assert (objective(chosen.values()) if chosen else None) == expected


def test_max_min_precedes_total_and_stability():
    a, b = [tuple(p["members"]) for p in PRESETS[:2]]
    result = _allocate(
        {
            "up": [_Candidate(a, 1, True, 100), _Candidate(b, 2, False, 40)],
            "down": [_Candidate(a, 1, False, 45), _Candidate(b, 2, True, 5)],
        }
    )
    assert [result[lane].preset for lane in ("up", "down")] == [2, 1]


def test_later_hard_sustain_gets_only_sustain_team():
    config = teams(up={"prefer": PRESETS[0]["members"]}, down={"require_sustain": True})
    view = snapshot(presets=PRESETS[:2], roster=[{"name": "角色10", "role": "sustain"}])
    result = solve_parties(config, view)
    assert result.teams["down"].preset == 1 and result.teams["up"].preset == 2
    assert result.teams["down"].breakdown["生存"] > 0


def test_hard_sustain_shortage_explains_which_rows_cannot_share_one_character():
    config = teams(up={"require_sustain": True}, down={"require_sustain": True})
    view = snapshot(
        roster=[{"name": "角色10", "role": "sustain"}, {"name": "未入预设", "role": "sustain"}]
    )
    result = solve_parties(config, view)
    assert not result.teams
    assert result.conflicts == ["上行、下行各需生存角色，可用人员仅 1 名（角色10）"]


def test_later_manual_lock_and_current_team_reserve_members_before_auto():
    first, second = PRESETS[0]["members"], PRESETS[1]["members"]
    config = teams(middle={"mode": "keep"}, down={"mode": "manual", "members": first})
    result = solve_parties(config, snapshot(3, info={"middle": {"current": second}}))
    assert result.teams["up"].preset == 3
    assert result.teams["down"].preset == 1
    assert result.teams["middle"].unchanged


def test_fixed_conflicts_and_missing_unowned_data_do_not_generate_partial_teams():
    a = {"mode": "preset", "preset": 2}
    result = solve_parties(teams(up=a, down=a), snapshot())
    assert not result.teams and "下行与上行角色冲突" in result.conflicts[0]
    result = solve_parties(teams(up=a), snapshot(1, roster=[{"name": "角色20", "owned": False}]))
    assert not result.teams and "不可出战" in result.conflicts[0]
    result = solve_parties(teams(up={**a, "preferred_main_dps": "其他人"}), snapshot(1))
    assert not result.teams and "主输出" in result.conflicts[0]
    result = solve_parties(teams(up={"pool": "roster"}), snapshot(1, presets=[]))
    assert not result.teams and result.conflicts


def test_roster_backtracking_handles_slot_locks_role_weakness_ring_and_resonance():
    config = teams(
        up={"pool": "roster", "members": [None, "甲", None, None], "preferred_main_dps": "乙"},
        down={"pool": "roster", "require_sustain": True},
    )
    names = list("甲乙丙丁戊己庚辛壬")
    roster = [
        {
            "name": n,
            "level": 80,
            "element": "暗" if i < 3 else "咒",
            "role": "sustain" if n == "丁" else "balanced",
            "available": n != "壬",
        }
        for i, n in enumerate(names)
    ]
    view = snapshot(
        presets=[], roster=roster, info={"up": {"weaknesses": ["暗"], "resonance": ["暗属性强化"]}}
    )
    result = solve_parties(config, view)
    up, down = result.teams["up"], result.teams["down"]
    assert up.members[1] == "甲" and "乙" in up.members
    assert "丁" in down.members and not set(up.members).intersection(down.members)
    assert "壬" not in [*up.members, *down.members]
    assert all(up.breakdown[k] > 0 for k in ("弱点", "环合", "练度", "共鸣"))
    assert next(p for p in up.rotation.slot_plans if p.character == "乙").role == "main_dps"
    assert len(up.rotation.opening_order) == 4 and up.rotation.summary_lines
    assert not up.preset and result.warnings


def test_zero_budget_falls_back_without_equipping_and_ignores_resonance():
    config = supplies(up={"mode": "priority", "order": ["核心锚定", "顷刻裁决"]})
    config.policy.allow_replace = True
    view = snapshot(
        1,
        supply_station=True,
        feathers=999,
        supplies=[
            {"name": "核心锚定", "price": 200, "currency": "幽翎羽", "owned": False},
            {"name": "顷刻裁决", "equipped": "up", "owned": True},
        ],
    )
    plan = solve_supplies(config, view, PartySolution())
    assert plan.reserved_feathers == 0 and plan.picks["up"].selected == "顷刻裁决"
    assert "预算 0" in " ".join(plan.picks["up"].reasons)
    normal = solve_supplies(
        config, snapshot(1, info={"up": {"resonance": ["核心锚定"]}}), PartySolution()
    )
    assert normal.picks["up"].selected is None


def test_priority_reserves_later_specific_supply_and_invalidates_locked_items():
    config = supplies(
        up={"mode": "priority", "order": ["核心锚定", "顷刻裁决", "零点重启"]},
        down={"mode": "specific", "selected": "核心锚定", "on_miss": "pause"},
    )
    config.policy.allow_replace = True
    view = snapshot(
        supply_station=True,
        supplies=[
            {"name": "核心锚定", "owned": True},
            {"name": "顷刻裁决", "owned": True, "locked": True},
            {"name": "零点重启", "owned": True},
        ],
    )
    result = solve_supplies(config, view, PartySolution())
    assert result.picks["up"].selected == "零点重启"
    assert result.picks["down"].selected == "核心锚定" and not result.conflicts
    assert "为下行预留" in " ".join(result.picks["up"].reasons)
    view.supplies[0].equipped = "up"
    result = solve_supplies(config, view, PartySolution())
    assert result.picks["down"].pause and result.conflicts


def test_smart_choice_and_aggregate_feather_reservations_are_separate_from_authority():
    config = supplies(up={"mode": "smart"}, down={"mode": "specific", "selected": "核心锚定"})
    view = snapshot(
        supply_station=True,
        feathers=300,
        info={"up": {"losses": 1}},
        supplies=[
            {"name": name, "owned": False, "price": 150, "currency": "幽翎羽"}
            for name in ("核心锚定", "零点重启")
        ],
    )
    for exchange, replace, budget, known in product((True, False), repeat=4):
        config.policy = RealmPolicy(
            exchange=exchange, allow_replace=replace, feather_budget=300 if budget else 0
        )
        view.feathers = 300 if known else None
        plan = solve_supplies(config, view, PartySolution())
        assert plan.reserved_feathers == (300 if all((exchange, replace, budget, known)) else 0)
        if plan.reserved_feathers:
            assert plan.picks["up"].selected == "零点重启"
    view.feathers = 300
    config.policy = RealmPolicy(exchange=True, allow_replace=True, feather_budget=300)
    plan = solve_supplies(config, view, PartySolution(), spent=100)
    assert plan.picks["down"].selected == "核心锚定"
    assert not plan.picks["up"].selected and plan.reserved_feathers == 150


def test_smart_prefers_owned_and_explains_only_higher_ranked_items():
    view = snapshot(
        1,
        supply_station=True,
        feathers=450,
        info={"up": {"losses": 1}},
        supplies=[
            {"name": "零点重启", "owned": False, "price": 150, "currency": "幽翎羽"},
            {"name": "核心锚定", "owned": True},
            {"name": "顷刻裁决", "owned": True, "locked": True},
        ],
    )
    config = supplies(up={"mode": "smart"})
    config.policy = RealmPolicy(exchange=True, allow_replace=True, feather_budget=450)
    plan = solve_supplies(config, view, PartySolution())
    assert plan.picks["up"].selected == "核心锚定" and plan.reserved_feathers == 0
    assert "已锁定" not in " ".join(plan.picks["up"].reasons)
    config = supplies(up={"mode": "priority", "order": ["零点重启", "核心锚定"]})
    config.policy = RealmPolicy(exchange=True, allow_replace=True, feather_budget=450)
    plan = solve_supplies(config, view, PartySolution())
    assert plan.picks["up"].selected == "零点重启" and plan.reserved_feathers == 150


def test_legacy_overwrite_flag_is_retired_and_cannot_grant_claim():
    for claim, overwrite in product((True, False), repeat=2):
        policy = RealmPolicy(claim=claim, allow_record_overwrite=overwrite)
        assert "allow_record_overwrite" not in policy.model_dump()
        assert claim_permitted(policy, stars=36, maximum=36) == claim
        assert not claim_permitted(policy, stars=35, maximum=36)
        assert not claim_permitted(policy, stars=None, maximum=None)


def test_journal_history_never_blocks_a_new_observation(tmp_path):
    config = TracklessRealmConfig(route="permanent", stop_after="station")
    path = journal_path(tmp_path, "user-a", "permanent")
    journal = RealmJournal(path, config, snapshot())
    journal.record("challenge")
    restarted = RealmJournal(path, config, snapshot(stars=2))
    restarted.record("challenge")
    assert [r.stage for r in restarted.period.history] == ["prepared", "challenge"] * 2
    assert restarted.period.snapshot.stars == 2
    RealmJournal(path, config, snapshot(season="另一赛期"))
    assert len(load_ledger(path, config.route).seasons) == 2
    assert latest_snapshot(tmp_path, "user-b", config) is None
    assert latest_snapshot(tmp_path, "user-a", TracklessRealmConfig(route="limited")) is None
    path.write_bytes(b"{")
    assert RealmJournal(path, config, snapshot(stars=3)).period.snapshot.stars == 3
    assert latest_snapshot(tmp_path, "user-a", config).snapshot.stars == 3
    # Failure to write diagnostic data cannot prevent challenges either.
    RealmJournal(tmp_path / "missing" / "log.json", config, snapshot()).record("challenge")


def test_limited_seasons_require_a_live_deadline_even_if_route_names_repeat(tmp_path, monkeypatch):
    monkeypatch.setattr("cloud_nte.game.modules.trackless_realm.receipts.time.time", lambda: 1000)
    config = TracklessRealmConfig(route="limited")
    path = journal_path(tmp_path, "user-a", "limited")
    view = snapshot(route="limited", season="启程环线@20261201")
    for deadline in (None, 870, 1000):
        RealmJournal(path, config, view.model_copy(update={"expires_at": deadline}))
        assert latest_snapshot(tmp_path, "user-a", config) is None
    RealmJournal(path, config, view.model_copy(update={"expires_at": 2000}))
    assert latest_snapshot(tmp_path, "user-a", config).snapshot.season == view.season
    monkeypatch.setattr("cloud_nte.game.modules.trackless_realm.receipts.time.time", lambda: 2001)
    assert latest_snapshot(tmp_path, "user-a", config) is None
    next_period = view.model_copy(update={"expires_at": 3000, "season": "启程环线@20261214"})
    RealmJournal(path, config, next_period)
    assert latest_snapshot(tmp_path, "user-a", config).snapshot == next_period
    assert len(load_ledger(path, "limited").seasons) == 2


def test_old_journal_fields_are_harmless_after_hot_reload(tmp_path):
    from cloud_nte.game.modules.trackless_realm.receipts import Period

    journal = RealmJournal(
        tmp_path / "test.json", TracklessRealmConfig(route="permanent"), snapshot()
    )
    journal.record("stopped", pending_action=True)
    old = journal.period.model_dump()
    old["pending"] = {"kind": "challenge"}
    old["history"][0]["pending_action"] = True
    assert Period.model_validate(old) == journal.period


def test_preview_api_is_read_only_and_shares_catalogue_defaults(client, account, settings):
    catalogue = client.get("/api/v1/modules").json()
    entry = next(m for m in catalogue["modules"] if m["kind"] == "trackless_realm")
    assert entry["name"] == "轨外之境" and entry["available"]
    assert catalogue["defaults"]["trackless_realm"]["stop_after"] == "route"
    body = {
        "account_id": account["id"],
        "config": {"route": "permanent", "team_mode": "custom"},
        "snapshot": snapshot().model_dump(mode="json"),
    }
    response = client.post(PREVIEW, json=body)
    assert response.status_code == 200, response.text
    plan = response.json()
    assert plan["source"] == "sample"
    assert list(plan["parties"]["teams"]) == ["up", "down"]
    assert not plan["conflicts"] and plan["supplies"]["reserved_feathers"] == 0
    assert not list(settings.data_dir.rglob("trackless-*.json"))
    assert client.post(PREVIEW, json={"account_id": "missing"}).status_code == 404
    assert client.post(PREVIEW, json={**body, "config": {"route": "limited"}}).status_code == 422
    assert client.post(PREVIEW, json={"config": {"policy": {"claim": "true"}}}).status_code == 422
    assert client.post(PREVIEW, json={"lane_count": 3}).json()["snapshot"]["lanes"] == list(
        LANE_LABELS
    )


def test_preview_api_uses_account_partition_and_no_wrong_station_inventory(
    client, account, settings
):
    path = journal_path(settings.data_dir / "profiles" / account["id"], "10001", "permanent")
    path.parent.mkdir(parents=True, exist_ok=True)
    RealmJournal(path, TracklessRealmConfig(route="permanent"), snapshot(3))
    body = {"account_id": account["id"], "config": {"route": "permanent"}}
    assert client.post(PREVIEW, json=body).json()["source"] == "observed"
    body["config"] = {"route": "permanent", "start": {"mode": "station", "station": 3}}
    simulation = client.post(PREVIEW, json=body).json()
    assert simulation["source"] == "simulation"
    assert simulation["snapshot"]["station"] == 3 and simulation["snapshot"]["stars"] is None


def test_preview_preserves_corrupt_account_receipt_and_supports_separate_samples(
    client, account, settings
):
    profile = settings.data_dir / "profiles" / account["id"]
    profile.mkdir(parents=True, exist_ok=True)
    path = journal_path(profile, account["expected_uid"], "permanent")
    path.write_text("invalid")
    response = client.post(
        PREVIEW, json={"account_id": account["id"], "config": {"route": "permanent"}}
    )
    assert response.status_code == 200 and response.json()["source"] == "simulation"
    sample = {
        "account_id": account["id"],
        "config": {"route": "permanent", "team_mode": "custom"},
        "snapshot": snapshot().model_dump(mode="json"),
    }
    assert client.post(PREVIEW, json=sample).json()["source"] == "sample"
    assert path.read_text() == "invalid"


def test_preview_scoped_session_never_reads_another_account(client, account):
    other = client.post("/api/v1/accounts", json={"name": "第二个测试账号"}).json()
    link = client.post(f"/api/v1/accounts/{account['id']}/share").json()
    secret = urlparse(link["url"]).fragment.removeprefix("key=")
    response = client.post(f"/api/v1/shares/{link['id']}/session", json={"token": secret})
    assert response.status_code == 200
    path = f"/api/v1/s/{link['id']}" + PREVIEW.removeprefix("/api/v1")
    assert client.post(path, json={"account_id": account["id"]}).status_code == 200
    assert client.post(path, json={"account_id": other["id"]}).status_code == 403
    assert client.post(path, json={}).status_code == 403


def test_hot_reloaded_journal_rebinds_the_observed_snapshot(tmp_path):
    from types import SimpleNamespace

    config = TracklessRealmConfig(route="permanent")
    viewed = snapshot(stars=2)
    previous_class = SimpleNamespace(model_dump=viewed.model_dump)
    journal = RealmJournal(journal_path(tmp_path, "user-a", "permanent"), config, previous_class)
    assert journal.period.snapshot == viewed
