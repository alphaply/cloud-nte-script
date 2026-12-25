"""Named guide destinations, structured support tiers, and evidence catalogue."""

# Display data only. The game guide and reward panel are checked at runtime.
# Guide and drop groups: https://www.ntestation.com/index.php?title=副本关卡&oldid=5749
# Simplified Chinese material names: https://wiki.mysqil.com/database/
# The keys are persistent catalogue IDs, independent of display order or game list position.
DESTINATIONS = {
    "character_exp": {"anthology": ("合订本", ["新锐猎人攻略", "资深猎人攻略", "特级猎人攻略"])},
    "arc_exp": {"kaleidoscope": ("万花筒", ["淡色染剂", "无彩染剂", "混沌染剂"])},
    "coins": {"coin_story": ("硬币记", ["甲硬币"])},
    "ability": {
        "dove": ("小心鸽子", ["雏鸟的希冀", "白鸽的振翅", "橄榄枝"]),
        "tea_party": ("扑克茶会", ["新兵的怯懦", "尉官的谨慎", "白蔷薇"]),
        "surprise": ("惊喜派对", ["初次的期许", "已知的倦怠", "黑帽子"]),
        "telepathy": ("心电感应", ["思维的同频", "信仰的共鸣", "心跳夜"]),
        "escape": ("越狱艺术", ["水波的迟疑", "倒悬的轻响", "第二人"]),
    },
    "arc": {
        "apple": ("泡影罐头·苹果核", ["铁制苹果核", "银质苹果核", "金色苹果核"]),
        "spiral": ("泡影罐头·螺旋乐", ["螺旋乐碎屑", "螺旋乐小节", "螺旋乐齐奏"]),
        "dream": ("泡影罐头·液态梦", ["液态梦试用装", "液态梦旅行装", "罐装液态梦"]),
        "dessert": ("泡影罐头·冷甜点", ["无味冷点心", "原味冷点心", "特制冷点心"]),
        "theatre": ("泡影罐头·戏剧芯", ["入门级戏剧芯", "大师级戏剧芯", "典藏级戏剧芯"]),
    },
    "console": {
        "clock": ("钟表把戏", ["失落光芒", "迪亚波罗斯"]),
        "sculpture": ("雕塑展馆", ["恶魔之血：诅咒", "街头拳王"]),
        "loom": ("纬线织机", ["森林萤火之心", "真红：双生蝶"]),
        "carrot": ("守卫萝卜", ["缇娅的夜间酒馆", "守卫王国"]),
        "mind": ("精神图谱", ["音速蓝刺猬", "静谧山庄"]),
        "rail": ("轨道之夜", ["影之信条", "小小大冒险"]),
    },
    "hunter": {
        "music": ("音霸魔王", ["水月色拨片"]),
        "rider": ("无首铁驭", ["上膛骑士火花塞"]),
        "serenity": ("塞润尼缇", ["倾诉花种"]),
        "book": ("黑之书", ["妄想彼端的一页"]),
        "whale": ("海囚", ["海之泪"]),
        "nest": ("囿巢鸟", ["护巢残片"]),
        "butterfly": ("斑蝶", ["斑斓的票根"]),
    },
    "weekly": {
        "morphix": ("墨菲克斯", ["好狗狗印章"]),
        "arachne": ("永不谢幕的阿拉克涅", ["名为炫耀的裙袂"]),
        "debt": ("讨债人", ["记忆的永恒"]),
        "brood": ("贵腐巢母", ["空心花籽"]),
        "inquisitor": ("审判官", ["未熄的燃枝"]),
    },
}

ENTRANCES = {
    "character_exp": "胡迪尼的魔术舞台", "arc_exp": "胡迪尼的魔术舞台", "coins": "胡迪尼的魔术舞台",
    "ability": "胡迪尼的诡计舞台", "arc": "泡影罐头工厂", "console": "兔子洞",
}
TARGET_NAMES = {key: [name for name, _ in rows.values()] for key, rows in DESTINATIONS.items()}

# Compatibility for this previously published display name. The map's arena
# name (兔子洞) is still read independently from the selected destination panel.
# Do not split every middle dot: it can be part of another target's real name.
TARGET_ALIASES = {
    "console": {"兔子洞·钟表把戏": "钟表把戏"},
    "hunter": {"围巢鸟": "囿巢鸟"},
}

# Recognition variants never change saved target names or the public catalogue.
_TARGET_OCR_ALIASES = {
    "囿巢鸟": ("圈巢鸟",),
    "名为炫耀的裙袂": ("名为炫耀的裙诀",),
    "永不谢幕的阿拉克涅": ("永不谢幕的阿拉克湿",),
}


def target_labels(name: str) -> list[str]:
    aliases = [alias for group in TARGET_ALIASES.values()
               for alias, canonical in group.items() if canonical == name]
    return [name, *aliases, *_TARGET_OCR_ALIASES.get(name, ())]


COMMON_DROPS = {"console": ["萝卜币", "空幕强化资源"]}
# Extra rewards observed on the named map panel. They are useful for display
# but must not turn a currency or XP deficit into a weekly boss selection.
TARGET_COMMON_DROPS = {
    "weekly.inquisitor": ["猎人等级经验", "资深猎人攻略", "无彩染剂", "甲硬币"],
}

MATERIAL_ICONS: dict[str, str] = {
    # 经验与货币
    "猎人等级经验": "items/Hunterexp.webp",
    "新锐猎人攻略": "items/CharacterExp1.webp",
    "资深猎人攻略": "items/CharacterExp2.webp",
    "特级猎人攻略": "items/CharacterExp3.webp",
    "淡色染剂": "items/ForkExp1.webp",
    "无彩染剂": "items/ForkExp2.webp",
    "混沌染剂": "items/ForkExp3.webp",
    "甲硬币": "items/Jiayingbi.webp",
    # 技能本（胡迪尼的诡计舞台）
    "雏鸟的希冀": "items/Skill1_1.webp",
    "白鸽的振翅": "items/Skill1_2.webp",
    "橄榄枝": "items/Skill1_3.webp",
    "新兵的怯懦": "items/Skill2_1.webp",
    "尉官的谨慎": "items/Skill2_2.webp",
    "白蔷薇": "items/Skill2_3.webp",
    "初次的期许": "items/Skill3_1.webp",
    "已知的倦怠": "items/Skill3_2.webp",
    "黑帽子": "items/Skill3_3.webp",
    "思维的同频": "items/Skill4_1.webp",
    "信仰的共鸣": "items/Skill4_2.webp",
    "心跳夜": "items/Skill4_3.webp",
    "水波的迟疑": "items/Skill5_1.webp",
    "倒悬的轻响": "items/Skill5_2.webp",
    "第二人": "items/Skill5_3.webp",
    # 泡影罐头工厂
    "铁制苹果核": "items/Fork1_1.webp",
    "银质苹果核": "items/Fork1_2.webp",
    "金色苹果核": "items/Fork1_3.webp",
    "螺旋乐碎屑": "items/Fork2_1.webp",
    "螺旋乐小节": "items/Fork2_2.webp",
    "螺旋乐齐奏": "items/Fork2_3.webp",
    "液态梦试用装": "items/Fork3_1.webp",
    "液态梦旅行装": "items/Fork3_2.webp",
    "罐装液态梦": "items/Fork3_3.webp",
    "无味冷点心": "items/Fork4_1.webp",
    "原味冷点心": "items/Fork4_2.webp",
    "特制冷点心": "items/Fork4_3.webp",
    "入门级戏剧芯": "items/Fork5_1.webp",
    "大师级戏剧芯": "items/Fork5_2.webp",
    "典藏级戏剧芯": "items/Fork5_3.webp",
    # 兔子洞（空幕）
    "失落光芒": "items/Core_Guang.webp",
    "迪亚波罗斯": "items/Core_An.webp",
    "恶魔之血：诅咒": "items/Core_Hun.webp",
    "街头拳王": "items/Core_Xiang.webp",
    "森林萤火之心": "items/Core_Ling.webp",
    "真红：双生蝶": "items/Core_Zhou.webp",
    "缇娅的夜间酒馆": "items/Core_Heal.webp",
    "守卫王国": "items/Core_Def.webp",
    "音速蓝刺猬": "items/Core_Buff.webp",
    "静谧山庄": "items/Core_Heart.webp",
    "影之信条": "items/Core_Atk.webp",
    "小小大冒险": "items/Core_HP.webp",
    "萝卜币": "items/Jinbi.webp",
    "空幕强化资源": "items/KongmuExp3.webp",
    # 异象追猎（角色突破）
    "水月色拨片": "items/Break1.webp",
    "上膛骑士火花塞": "items/Break2.webp",
    "倾诉花种": "items/Break3.webp",
    "妄想彼端的一页": "items/Break4.webp",
    "海之泪": "items/Break5.webp",
    "护巢残片": "items/Break6.webp",
    "斑斓的票根": "items/Break7.webp",
    # 异象巡礼（周本）
    "好狗狗印章": "items/Weekly1.webp",
    "名为炫耀的裙袂": "items/Weekly2.webp",
    "记忆的永恒": "items/Weekly3.webp",
    "空心花籽": "items/Weekly4.webp",
    "未熄的燃枝": "items/Weekly5.webp",
}

TARGET_ICONS: dict[str, str] = {
    "合订本": "items/CharacterExp3.webp",
    "万花筒": "items/ForkExp3.webp",
    "硬币记": "items/Jiayingbi.webp",
    "小心鸽子": "items/Skill1_3.webp",
    "扑克茶会": "items/Skill2_3.webp",
    "惊喜派对": "items/Skill3_3.webp",
    "心电感应": "items/Skill4_3.webp",
    "越狱艺术": "items/Skill5_3.webp",
    "泡影罐头·苹果核": "items/Fork1_3.webp",
    "泡影罐头·螺旋乐": "items/Fork2_3.webp",
    "泡影罐头·液态梦": "items/Fork3_3.webp",
    "泡影罐头·冷甜点": "items/Fork4_3.webp",
    "泡影罐头·戏剧芯": "items/Fork5_3.webp",
    "钟表把戏": "items/Core_Guang.webp",
    "雕塑展馆": "items/Core_Hun.webp",
    "纬线织机": "items/Core_Ling.webp",
    "守卫萝卜": "items/Core_Heal.webp",
    "精神图谱": "items/Core_Buff.webp",
    "轨道之夜": "items/Core_Atk.webp",
    "音霸魔王": "items/Mapicon_boss1.png",
    "无首铁驭": "items/Mapicon_boss2.png",
    "塞润尼缇": "items/Mapicon_boss3.png",
    "黑之书": "items/Mapicon_boss4.png",
    "海囚": "items/Mapicon_boss5.png",
    "囿巢鸟": "items/Mapicon_boss6.png",
    "斑蝶": "items/Mapicon_boss7.png",
    "墨菲克斯": "items/Mapicon_wboss1.png",
    "永不谢幕的阿拉克涅": "items/Mapicon_wboss2.png",
    "讨债人": "items/Mapicon_wboss3.png",
    "贵腐巢母": "items/Weekly4.webp",
    "审判官": "items/Mapicon_wboss5.png",
}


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
        "name": "审判官",
        "status": "单人模拟领奖已实测",
        "detail": "macOS 单人难度 VII 通关。本周剩余 0/3，已核对 60 体力领奖框并退出，未提交领奖。",
    },
    {
        "name": "音霸魔王",
        "status": "完整领奖已实测",
        "detail": "Windows 无头：自动战斗、收容获得物品、体力 251→191、传送撤离。其余追猎 Boss 尚未实测。",
    },
]


RECEIPTS = {"硬币记", "小心鸽子", "钟表把戏", "音霸魔王"}
PANELS = RECEIPTS | {"合订本", "万花筒", "泡影罐头·苹果核", "审判官"}
# OK-NTE AnomalyTask.do_combat_and_claim uses the same F-to-open sequence
# for all four ordinary categories. A separate panel click spends stamina.
# https://github.com/BnanZ0/ok-nte/blob/c78d58d52b4398715eddfb23eb1e6446f8e464a9/src/tasks/AnomalyTask.py#L353-L375
CATEGORY_REWARD_PROMPTS = {
    **{category: ("领取纪念品", "领取奖励", "收取奖励") for category in ENTRANCES},
    "weekly": ("炭团的谢礼", "领取纪念品", "领取奖励", "收取奖励"),
    "hunter": ("炭团的谢礼", "收容"),
}
SAFE_REWARD_PROMPTS = {
    name: CATEGORY_REWARD_PROMPTS[category]
    for category, names in TARGET_NAMES.items() for name in names
}
ROUTE_NOTES: dict[str, str] = {}


def describe_target(category, key, name, drops):
    aliases = [alias for alias, canonical in TARGET_ALIASES.get(category, {}).items() if canonical == name]
    target_id = f"{category}.{key}"
    common = TARGET_COMMON_DROPS.get(target_id, COMMON_DROPS.get(category, ()))
    return {
        "id": target_id, "category": category, "name": name, "aliases": aliases,
        "entrance": ENTRANCES.get(category, name), "support_state": "verified",
        "stamina_cost": 60 if category in ("weekly", "hunter") else 40,
        "supports_double": category not in ("weekly", "hunter"),
        "materials": [
            {
                "id": "material." + material,
                "name": material,
                "icon": MATERIAL_ICONS.get(material, category),
                "common": material in common,
            }
            for material in [*drops, *common]
        ],
        "drops": "、".join(drops), "icon": TARGET_ICONS.get(name, category), "status_note": "",
        "panel_verified": name in PANELS, "reward_verified": name in RECEIPTS, "runnable": True,
        "safe_reward_prompts": CATEGORY_REWARD_PROMPTS[category],
    }


TARGET_INFO = {
    category: {name: describe_target(category, key, name, drops) for key, (name, drops) in entries.items()}
    for category, entries in DESTINATIONS.items()
}


def target_info(target):
    name = canonical_target_name(target.category, target.target_name or "")
    group = TARGET_INFO.get(target.category)
    if not name or not group:
        return None
    if name in group:
        return group[name]
    # Never inherit verification or interaction permissions from another
    # category, even if a new stage happens to share an existing name.
    return {
        **describe_target(target.category, f"dynamic.{name}", name, []),
        "dynamic": True, "support_state": "dynamic",
        "panel_verified": False, "reward_verified": False,
    }


def production_target(target):
    info = target_info(target)
    return bool(info and info["runnable"])


def material_sources(name):
    name = name.strip().strip("「」『』")
    return [
        info for group in TARGET_INFO.values() for info in group.values()
        if any(not item["common"] and name in target_labels(item["name"]) for item in info["materials"])
    ]


def target_catalog():
    return {"target_names": TARGET_NAMES, "target_coverage": TARGET_COVERAGE, "target_info": TARGET_INFO}
