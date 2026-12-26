"""Observed station gift descriptions. Prices here are for display, never authorization."""

from typing import Literal

from .config import RealmModel, SupplyId


class SupplyDefinition(RealmModel):
    name: SupplyId
    kind: Literal["特异激活", "常态增益", "被动加持"]
    reference_price: int
    effect: str


# Row-major order in the six-column gallery. A purchase also needs a fresh
# matching name, type, price, currency, balance and lane on the detail panel.
def _definition(name, kind, price, effect):
    return SupplyDefinition(name=name, kind=kind, reference_price=price, effect=effect)


SUPPLY_CATALOG = (
    _definition("原质盈涌", "特异激活", 200, "当前角色的终结能量立即充满"),
    _definition(
        "核心锚定",
        "特异激活",
        200,
        "标记生命上限最高的敌人 30 秒。其输出降低 30%，队伍对其增伤 30%",
    ),
    _definition("顷刻裁决", "特异激活", 200, "对场内所有敌人各造成其生命上限 10% 的伤害"),
    _definition("同调重启", "特异激活", 200, "重置全队变轨技能冷却"),
    _definition("万向涡流", "特异激活", 200, "聚怪 30 秒，每 3 秒造成 5000 点固定暗属性伤害"),
    _definition("零点重启", "特异激活", 100, "重置当前角色的变轨技能冷却"),
    *(
        _definition(
            f"异能协奏-{stat}", "常态增益", 100, f"激活后全队{stat}提高 {value}，持续 60 秒"
        )
        for stat, value in (
            ("攻击力", "20%"),
            ("防御力", "25%"),
            ("生命值", "20%"),
            ("暴击率", "16%"),
            ("暴击伤害", "32%"),
            ("伤害增加", "20%"),
            ("倾陷强度", "100"),
            ("环合强度", "100"),
        )
    ),
    _definition("乘虚而入", "被动加持", 100, "对处于倾陷状态的敌人增伤 25%"),
    _definition("孤胆英雄", "被动加持", 100, "限单人队，伤害和最大生命值各提高 50%。四人队不生效"),
    *(
        _definition(f"轨外谐音-{element}", "被动加持", 50, f"全队{element}属性异能伤害提高 8%")
        for element in "光暗灵咒魂相"
    ),
    *(
        _definition(f"轨外谐音-{stat}", "被动加持", 50, f"全队{stat}提高 {value}")
        for stat, value in (
            ("暴击率", "6%"),
            ("攻击力", "8%"),
            ("防御力", "15%"),
            ("生命值", "8%"),
            ("倾陷强度", "40"),
            ("环合强度", "40"),
            ("暴击伤害", "16%"),
        )
    ),
)
DEFINITIONS = {item.name: item for item in SUPPLY_CATALOG}
