import pytest

from cloud_nte.game.modules.stamina.catalog import canonical_target_name, target_catalog


@pytest.mark.parametrize(
    "category,name,expected",
    [
        ("console", "兔子洞·钟表把戏", "钟表把戏"),
        ("console", " 兔子洞·钟表把戏 ", "钟表把戏"),
        ("console", "钟表把戏", "钟表把戏"),
        ("console", "兔子洞", "兔子洞"),
        ("console", "兔子洞·另一目标", "兔子洞·另一目标"),
        ("console", "其他场景·钟表把戏", "其他场景·钟表把戏"),
        ("console", "新目标·二阶段", "新目标·二阶段"),
        ("arc", "兔子洞·钟表把戏", "兔子洞·钟表把戏"),
        ("ability", "胡迪尼的诡计舞台·小心鸽子", "胡迪尼的诡计舞台·小心鸽子"),
        ("hunter", "围巢鸟", "囿巢鸟"),
    ],
)
def test_canonical_name_only_maps_the_known_category_and_alias(category, name, expected):
    assert canonical_target_name(category, name) == expected


def test_catalog_options_and_evidence_use_the_actual_guide_destination():
    catalog = target_catalog()
    assert catalog["target_names"]["console"] == ["钟表把戏", "雕塑展馆", "纬线织机", "守卫萝卜", "精神图谱", "轨道之夜"]
    assert any(item["name"] == "钟表把戏" for item in catalog["target_coverage"])
    assert not any(item["name"] == "兔子洞·钟表把戏" for item in catalog["target_coverage"])



def test_target_info_exposes_support_tiers_and_double_claim_metadata():
    catalog = target_catalog()
    info = catalog["target_info"]
    coin = info["coins"]["硬币记"]
    assert coin["support_state"] == "verified"
    assert coin["stamina_cost"] == 40
    assert coin["supports_double"] is True
    assert info["hunter"]["音霸魔王"]["support_state"] == "verified"
    assert info["hunter"]["音霸魔王"]["supports_double"] is False
    for category_targets in info.values():
        for entry in category_targets.values():
            assert entry["runnable"] is True
            assert entry["support_state"] == "verified"
            assert entry["status_note"] == ""


def test_target_and_material_icons_exist_in_frontend_public_dir():
    from pathlib import Path

    icons_root = Path(__file__).resolve().parents[1] / "frontend" / "public" / "stamina-icons"
    catalog = target_catalog()
    for group in catalog["target_info"].values():
        for entry in group.values():
            icon = entry["icon"]
            icon_path = icons_root / (icon if "." in icon else f"{icon}.png")
            assert icon_path.is_file(), f"missing target icon: {icon_path}"
            for mat in entry["materials"]:
                mat_icon = mat["icon"]
                mat_path = icons_root / (mat_icon if "." in mat_icon else f"{mat_icon}.png")
                assert mat_path.is_file(), f"missing material icon: {mat_path}"
