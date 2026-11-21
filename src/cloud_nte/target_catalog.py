"""Named guide destinations, structured support tiers, and evidence catalogue."""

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
        "name": "硬币记",
        "status": "完整领奖已实测",
        "detail": "Linux 无头：连续 3 轮 40 体力完整领奖、通关退出核对通过。",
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


def _entry(
    state: str,
    cost: int,
    drops: str,
    note: str,
    *,
    supports_double: bool = True,
) -> dict:
    return {
        "support_state": state,  # "verified" | "unverified" | "unsupported"
        "stamina_cost": cost,
        "supports_double": supports_double,
        "drops": drops,
        "status_note": note,
    }


TARGET_INFO = {
    "coins": {
        "硬币记": _entry("verified", 40, "甲硬币（通用养成货币）", "已实测完整通关与领奖，支持单倍 40 / 双倍 80 体力。"),
    },
    "ability": {
        "小心鸽子": _entry("verified", 40, "角色能力与共鸣养成素材", "已实测完整通关与领奖，支持单倍 40 / 双倍 80 体力。"),
    },
    "console": {
        "钟表把戏": _entry("verified", 40, "空幕套装与磁带养成素材（兼顾旧别名 兔子洞·钟表把戏）", "已实测完整通关与领奖，支持单倍 40 / 双倍 80 体力。"),
    },
    "hunter": {
        "音霸魔王": _entry("verified", 60, "异象收容核心与高阶突破素材", "已实测收容与 60 体力领奖；不支持普通双倍弹窗。", supports_double=False),
        "无首铁驭": _entry("unsupported", 60, "异象追猎收容掉落", "缺少专属入场与收容执行逻辑，暂不可选。", supports_double=False),
        "塞润尼缇": _entry("unsupported", 60, "异象追猎收容掉落", "缺少专属入场与收容执行逻辑，暂不可选。", supports_double=False),
        "黑之书": _entry("unsupported", 60, "异象追猎收容掉落", "缺少专属入场与收容执行逻辑，暂不可选。", supports_double=False),
        "海囚": _entry("unsupported", 60, "异象追猎收容掉落", "缺少专属入场与收容执行逻辑，暂不可选。", supports_double=False),
        "围巢鸟": _entry("unsupported", 60, "异象追猎收容掉落", "缺少专属入场与收容执行逻辑，暂不可选。", supports_double=False),
        "斑蝶": _entry("unsupported", 60, "异象追猎收容掉落", "缺少专属入场与收容执行逻辑，暂不可选。", supports_double=False),
    },
    "character_exp": {
        "合订本": _entry("unverified", 40, "角色经验素材", "已有通用副本执行逻辑，待实机完成领奖验收后开放。"),
    },
    "arc_exp": {
        "万花筒": _entry("unverified", 40, "弧光升级经验素材", "已有通用副本执行逻辑，待实机完成领奖验收后开放。"),
    },
    "arc": {
        "泡影罐头·苹果核": _entry("unverified", 40, "弧光进阶突破素材", "已有通用副本执行逻辑，待实机完成领奖验收后开放。"),
        "泡影罐头·螺旋乐": _entry("unverified", 40, "弧光进阶突破素材", "已有通用副本执行逻辑，待实机完成领奖验收后开放。"),
        "泡影罐头·液态梦": _entry("unverified", 40, "弧光进阶突破素材", "已有通用副本执行逻辑，待实机完成领奖验收后开放。"),
        "泡影罐头·冷甜点": _entry("unverified", 40, "弧光进阶突破素材", "已有通用副本执行逻辑，待实机完成领奖验收后开放。"),
    },
    "weekly": {
        "贵腐巢母": _entry("unverified", 60, "周本高阶技能与突破材料", "已验证单人通关，本周领奖与退出尚待实机有次数复测。", supports_double=False),
        "墨菲克斯": _entry("unverified", 60, "周本高阶技能与突破材料", "已有周本通用流程，尚未实机领奖验证。", supports_double=False),
        "永不谢幕的阿拉克涅": _entry("unverified", 60, "周本高阶技能与突破材料", "已有周本通用流程，尚未实机领奖验证。", supports_double=False),
        "讨债人": _entry("unverified", 60, "周本高阶技能与突破材料", "已有周本通用流程，尚未实机领奖验证。", supports_double=False),
    },
}


def target_catalog():
    return {
        "target_names": TARGET_NAMES,
        "target_coverage": TARGET_COVERAGE,
        "target_info": TARGET_INFO,
    }
