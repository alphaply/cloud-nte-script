import numpy as np

from cloud_nte.game.modules.city.city_party import (
    PortraitScope,
    StaffPortraitCatalog,
    StaffScanBudget,
    choose_staff,
    staff_name,
)


def portrait(seed):
    return np.random.default_rng(seed).integers(0, 255, (80, 80, 3), dtype=np.uint8)


def test_staff_selection_preserves_supported_team_and_requires_every_member():
    available = ["白 藏", "海月", "早雾", "娜娜莉", "新角色"]
    assert choose_staff(available, ["白藏", "海月", "娜娜莉"]) == ("白藏", "娜娜莉", "海月")
    assert choose_staff(["白藏", "早雾"]) is None
    assert staff_name("明 音") == "明音凛"
    assert staff_name("白臧") != "白藏"


def test_only_confirmed_names_can_seed_portrait_cache():
    catalog = StaffPortraitCatalog(PortraitScope("account", 1920, 1080))
    assert not catalog.remember("白藏", "早雾", portrait(1), name_score=1, confirmation_score=1)
    assert not catalog.remember("白藏", "白藏", portrait(1), name_score=0.8, confirmation_score=1)
    assert not catalog.remember(
        "白藏", "白藏", np.zeros((80, 80, 3), dtype=np.uint8), name_score=1, confirmation_score=1
    )
    assert not catalog.portraits


def test_cached_portraits_match_and_unknown_or_ambiguous_ones_remain_unknown():
    catalog = StaffPortraitCatalog(PortraitScope("account", 1920, 1080))
    for name, seed in (("白藏", 1), ("早雾", 2)):
        assert catalog.remember(name, name, portrait(seed), name_score=1, confirmation_score=1)
    assert catalog.match(portrait(1)).name == "白藏"
    assert catalog.match(portrait(3)).name is None
    catalog.remember("新角色", "新角色", portrait(1), name_score=1, confirmation_score=1)
    assert catalog.match(portrait(1)).name is None


def test_persisted_cache_invalidates_for_account_resolution_or_interface_change():
    scope = PortraitScope("account", 1920, 1080)
    catalog = StaffPortraitCatalog(scope)
    catalog.remember("白藏", "白藏", portrait(1), name_score=1, confirmation_score=1)
    saved = catalog.snapshot()
    assert StaffPortraitCatalog.restore(scope, saved).match(portrait(1)).name == "白藏"
    for changed in (
        PortraitScope("other", 1920, 1080),
        PortraitScope("account", 1280, 720),
        PortraitScope("account", 1920, 1080, "new"),
    ):
        assert not StaffPortraitCatalog.restore(changed, saved).portraits
    saved["portraits"]["损坏"] = ["invalid", "dGVzdA=="]
    assert "损坏" not in StaffPortraitCatalog.restore(scope, saved).portraits


def test_scanning_ends_on_repeated_pages_and_only_retries_once():
    budget = StaffScanBudget(max_pages=2)
    assert budget.visit("page1") and not budget.visit("page1")
    assert budget.visit("page2") and not budget.visit("page3")
    assert budget.rescan() and budget.visit("page1")
    assert not budget.rescan()
