"""Named guide destinations and evidence, independent of the game's list order.

Hunter/weekly names were checked against OK-NTE on 2026-11-16; this is a
selection catalogue, not a statement that its Windows executor works here.
See docs/acceptance.md for this project's own headless test evidence.
"""

TARGET_NAMES = {
    "character_exp": ["合订本"],
    "arc_exp": ["万花筒"],
    "coins": ["硬币记"],
    "ability": ["小心鸽子"],
    "arc": ["泡影罐头·苹果核", "泡影罐头·螺旋乐", "泡影罐头·液态梦", "泡影罐头·冷甜点"],
    "console": ["钟表把戏"],
    "weekly": ["墨菲克斯", "永不谢幕的阿拉克涅", "讨债人", "贵腐巢母"],
    "hunter": ["音霸魔王", "无首铁驭", "塞润尼缇", "黑之书", "海囚", "围巢鸟", "斑蝶"],
}

# Compatibility for this previously published display name. The map's arena
# name (兔子洞) is still read independently from the selected destination panel.
# Do not split every middle dot: it can be part of another target's real name.
TARGET_ALIASES = {"console": {"兔子洞·钟表把戏": "钟表把戏"}}


def canonical_target_name(category: str, name: str) -> str:
    name = name.strip()
    return TARGET_ALIASES.get(category, {}).get(name, name)


TARGET_COVERAGE = [
    {
        "name": "小心鸽子",
        "status": "完整领奖已实测",
        "detail": "Windows 无头：导航、战斗、40 体力单次领奖、退出；橄榄枝缺口消失。",
    },
    {
        "name": "钟表把戏",
        "status": "完整领奖已实测",
        "detail": "Linux 无头：培养推荐失落光芒、通关、40 体力领奖、退出。",
    },
    {
        "name": "贵腐巢母",
        "status": "仅单人通关",
        "detail": "Linux 无头：单人挑战成功；当时周次数为 0，领奖未验证。匹配仅验证到入场。",
    },
    {
        "name": "音霸魔王",
        "status": "完整领奖已实测",
        "detail": "Windows 无头：自动战斗、收容获得物品、体力 251→191、传送撤离。其余追猎 Boss 尚未实测。",
    },
]


def target_catalog():
    return {"target_names": TARGET_NAMES, "target_coverage": TARGET_COVERAGE}
