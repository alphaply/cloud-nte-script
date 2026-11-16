import pytest

from cloud_nte.target_catalog import canonical_target_name, target_catalog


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
    ],
)
def test_canonical_name_only_maps_the_known_category_and_alias(category, name, expected):
    assert canonical_target_name(category, name) == expected


def test_catalog_options_and_evidence_use_the_actual_guide_destination():
    catalog = target_catalog()
    assert catalog["target_names"]["console"] == ["钟表把戏"]
    assert any(item["name"] == "钟表把戏" for item in catalog["target_coverage"])
    assert not any(item["name"] == "兔子洞·钟表把戏" for item in catalog["target_coverage"])
