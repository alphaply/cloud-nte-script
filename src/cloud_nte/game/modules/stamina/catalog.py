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

COMMON_DROPS = {"console": ["萝卜币", "空幕强化资源"]}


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


RECEIPTS = {"硬币记", "小心鸽子", "钟表把戏", "音霸魔王"}
PANELS = RECEIPTS | {"合订本", "万花筒", "泡影罐头·苹果核"}
# OK-NTE AnomalyTask.do_combat_and_claim uses the same F-to-open sequence
# for all four ordinary categories. A separate panel click spends stamina.
# https://github.com/BnanZ0/ok-nte/blob/c78d58d52b4398715eddfb23eb1e6446f8e464a9/src/tasks/AnomalyTask.py#L353-L375
SAFE_REWARD_PROMPTS = {
    **{
        name: ("领取纪念品",)
        for category in ENTRANCES
        for name, _ in DESTINATIONS[category].values()
    },
    "音霸魔王": ("炭团的谢礼",),
    "讨债人": ("炭团的谢礼",),
}
ROUTE_NOTES = {
    "合订本": "已到领奖提示，松键后的交互距离待复核",
    "万花筒": "已演练到领奖窗口，关闭后返回待复核",
    "扑克茶会": "已到领奖提示，领奖窗口待核对",
    "惊喜派对": "已到领奖提示，领奖窗口待核对",
    "心电感应": "地图面板中的目标与传送按钮待确认",
    "越狱艺术": "地图面板中的目标与传送按钮待确认",
    "泡影罐头·苹果核": "已到领奖提示，松键后的交互距离待复核",
    "泡影罐头·螺旋乐": "已清场，奖励提示的接近路线待适配",
    "泡影罐头·液态梦": "战斗结束凭据待确认",
    "泡影罐头·冷甜点": "地图面板中的目标与传送按钮待确认",
    "泡影罐头·戏剧芯": "地图面板中的目标与传送按钮待确认",
    "雕塑展馆": "已清场，奖励提示的接近路线待适配",
    "纬线织机": "地图面板中的目标与传送按钮待确认",
    "守卫萝卜": "地图面板中的目标与传送按钮待确认",
    "精神图谱": "探索指南中的目标行待识别",
    "轨道之夜": "探索指南中的目标行待识别",
    "无首铁驭": "传送后未确认遇敌，需要适配接敌路线",
    "塞润尼缇": "已确认战斗结束，掉落与收容提示待核对",
    "黑之书": "传送后未确认遇敌，需要适配接敌路线",
    "海囚": "已看到具名入口，停止移动后打开入口的路线待复核",
    "囿巢鸟": "已从具名入口进入 Boss 场地，修正名牌识别后待复验战斗",
    "墨菲克斯": "地图入口已定位，入口交互与领奖边界待确认",
    "永不谢幕的阿拉克涅": "探索指南中的目标行待识别",
    "讨债人": "地图入口已定位，入口交互与领奖边界待确认",
}


def describe_target(category, key, name, drops):
    supported = name in RECEIPTS
    stage = ("历史回执已确认" if supported else "已到领奖窗口" if name in PANELS
             else "已单人通关，正次数领奖窗口待核对" if name == "贵腐巢母" else "待核对具名路线及领奖交互")
    stage = ROUTE_NOTES.get(name, stage)
    aliases = [alias for alias, canonical in TARGET_ALIASES.get(category, {}).items() if canonical == name]
    return {
        "id": f"{category}.{key}", "category": category, "name": name, "aliases": aliases,
        "entrance": ENTRANCES.get(category, name), "support_state": "verified" if supported else
        "unsupported" if category == "hunter" else "unverified",
        "stamina_cost": 60 if category in ("weekly", "hunter") else 40,
        "supports_double": category not in ("weekly", "hunter"),
        "materials": [{"id": "material." + material, "name": material, "icon": category}
                      for material in [*drops, *COMMON_DROPS.get(category, ())]],
        "drops": "、".join(drops), "icon": category, "status_note": stage,
        "panel_verified": name in PANELS, "reward_verified": supported, "runnable": supported,
        "safe_reward_prompts": SAFE_REWARD_PROMPTS.get(name, ()),
    }


TARGET_INFO = {
    category: {name: describe_target(category, key, name, drops) for key, (name, drops) in entries.items()}
    for category, entries in DESTINATIONS.items()
}


def target_info(target):
    name = canonical_target_name(target.category, target.target_name or "")
    # These three guide tabs have a unique named target in the navigation layer.
    if not name and target.category in {"coins", "arc_exp", "character_exp"}:
        name = TARGET_NAMES[target.category][0]
    return TARGET_INFO.get(target.category, {}).get(name)


def production_target(target):
    info = target_info(target)
    return bool(info and info["runnable"])


def material_sources(name):
    name = name.strip().strip("「」『』")
    return [
        info for group in TARGET_INFO.values() for info in group.values()
        if any(item["name"] == name for item in info["materials"])
    ]


def target_catalog():
    return {"target_names": TARGET_NAMES, "target_coverage": TARGET_COVERAGE, "target_info": TARGET_INFO}
