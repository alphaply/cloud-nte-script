"""Grouped console workflows. Only operator presets are mutable."""

import json
from pathlib import Path


def _survey(label, stage, **params):
    return label, [{"name": "overworld_v2_survey", "stage": stage, "execute": True, **params}]


BUILTINS = {
    "常用诊断": [
        ("重载+状态", [{"name": "reload"}, {"name": "session_status"}]),
    ],
    "日常与体力": [
        ("查看养成资源", [{"name": "cultivation"}]),
        ("核对每周额度", [{"name": "weekly_allowance"}]),
    ],
    "轨外之境": [
        ("常驻路线 · 只读预演", [{"name": "trackless_realm_preview", "label": "trackless_permanent",
                                 "trackless_realm": {"route": "permanent"}}]),
        ("特别路线（限时） · 只读预演", [{"name": "trackless_realm_preview", "label": "trackless_limited",
                                 "trackless_realm": {"route": "limited"}}]),
    ],
    "即刻落槌": [
        ("即刻落槌：从大世界核对大厅", [{"name": "auction_lobby", "snapshot": False}]),
        ("即刻落槌：从大厅核对竞拍历史并返回", [{"name": "auction_history", "snapshot": False}]),
        ("即刻落槌：只读观察当前画面", [{"name": "auction_observe", "snapshot": False}]),
        (
            "即刻落槌：海贝场免费分红一局（会匹配）",
            [
                {
                    "name": "auction_live",
                    "auction": {"mode": "dividend"},
                    "record_batch": "auction-sea",
                    "snapshot": False,
                }
            ],
        ),
        (
            "即刻落槌：首轮试填，停在确认前",
            [{"name": "auction_prefill", "auction": {"spend_limit": 8000}, "snapshot": False}],
        ),
    ],
    "异象竞逐": [
        ("异象竞逐：热重载模块与标定配置", [{"name": "reload_anomaly_chess", "snapshot": False}]),
        ("异象竞逐：只读观察当前画面（HUD/商店/网格）", [{"name": "anomaly_chess_observe", "snapshot": False}]),
        ("异象竞逐：从大世界查找并进入活动", [{"name": "anomaly_chess_enter", "snapshot": False}]),
        ("异象竞逐：单步试跑一轮备战采购与摆放", [{"name": "anomaly_chess_step", "snapshot": False}]),
    ],
    "锄大地警车": [
        _survey("出拘留所", "detention", teleport=True),
        _survey("警车: F1消星", "tutorial"),
        _survey("残虹连续刷星（停车点起步）", "wanted"),
        _survey("零星公路：验证镜头和步行", "camera_motion_probe"),
        _survey("飞鸟身旁：连跳 A → 隐身上警车", "stealth_probe"),
        _survey("停车点：刷星并取车", "acquire", pause_after=True),
        _survey("警车驾驶位：进南门，巡场后消星", "driving", clear_after_patrol=True),
        _survey(
            "电话亭：取警车到示范门口并录像",
            "accept_boarding",
            gate_only=True,
            gate_target="doorstep",
            measure_gate=True,
            hold_at_gate=True,
            record_rounds=True,
        ),
        _survey(
            "电话亭：五轮示范门口停车并录像",
            "accept_boarding",
            gate_only=True,
            gate_target="doorstep",
            measure_gate=True,
            rounds=5,
            hold_last_at_gate=True,
            record_rounds=True,
        ),
        _survey("示范门口：接管录制营内路线", "camp_reference", snapshot=False),
        _survey("示范门口：实测营内路线并录像", "camp_circuit", snapshot=False),
        _survey(
            "出狱或电话亭：取警车到南门内固定点",
            "accept_boarding",
            target_camp_hour=12,
            weather="晴",
            gate_only=True,
            hold_at_gate=True,
        ),
        _survey(
            "电话亭：五轮定点停车，末轮接管",
            "accept_boarding",
            target_camp_hour=12,
            weather="晴",
            gate_only=True,
            measure_gate=True,
            rounds=5,
            hold_last_at_gate=True,
        ),
        _survey(
            "电话亭：连续十轮进门停车",
            "accept_boarding",
            target_camp_hour=12,
            weather="晴",
            gate_only=True,
            measure_gate=True,
            rounds=10,
            hold_last_at_gate=True,
        ),
        _survey(
            "门口：沿示范路线巡营并消星", "driving", start="camp_stop", clear_after_patrol=True
        ),
        _survey("门内岔口：只验第 1–2 段", "driving", start="fork", end_leg_index=2),
        _survey(
            "电话亭：上警车并巡营",
            "accept_boarding",
            target_camp_hour=12,
            weather="晴",
            patrol=True,
            pause_after=True,
        ),
        _survey(
            "电话亭：五轮完整巡营并录像",
            "accept_boarding",
            patrol=True,
            gate_target="doorstep",
            camp_route="demonstration",
            rounds=5,
            record_rounds=True,
            snapshot=False,
        ),
        _survey(
            "电话亭三轮巡营并消星",
            "accept_boarding",
            rounds=3,
            target_camp_hour=12,
            weather="晴",
            patrol=True,
            continue_on_failure=True,
        ),
        _survey(
            "电话亭三轮取车计时，上车即试用消星",
            "accept_boarding",
            rounds=3,
            target_camp_hour=12,
            weather="晴",
        ),
    ],
    "专项草稿": [
        (
            "点击/按键宏示例",
            [
                {
                    "type": "sequence",
                    "steps": [
                        {"type": "click", "x": 0.5, "y": 0.5, "button": "middle"},
                        {"type": "hold", "key": "w", "seconds": 0.5},
                        {"type": "key", "key": "Space"},
                        {"type": "wait", "seconds": 0.3},
                    ],
                }
            ],
        ),
    ],
}


def _custom(output):
    path = Path(output) / "custom-presets.json"
    if not path.is_file():
        return {}
    presets = json.loads(path.read_text("utf-8"))
    if not isinstance(presets, dict):
        raise ValueError("自定义预设文件格式错误")
    return presets


def load_presets(output):
    return {
        **{group: dict(entries) for group, entries in BUILTINS.items()},
        "自定义": _custom(output),
    }


def save_preset(output, name, steps):
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 64:
        raise ValueError("预设名称需为 1–64 个字符")
    presets = _custom(output)
    presets[name.strip()] = steps
    path = Path(output) / "custom-presets.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(presets, ensure_ascii=False, indent=2), "utf-8")
    temp.replace(path)
    return load_presets(output)
