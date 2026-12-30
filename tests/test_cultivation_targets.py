from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from cloud_nte.game import runner
from cloud_nte.game.common.visual import GameFrame, TextHit, load_template
from cloud_nte.game.modules.stamina import catalog, farming
from cloud_nte.game.modules.stamina.cultivation import (
    parse_fraction,
    read_cultivation,
    source_target,
    weekly_only,
)
from cloud_nte.planning.routine import FarmTarget, RoutineConfig
from cloud_nte.runtime.vision import Vision


@pytest.mark.parametrize("category", ["hunter", "weekly"])
def test_boss_sources_are_canonical_even_when_ocr_drops_one_bracket(category):
    prefix = "异象追猎" if category == "hunter" else "异象巡礼"
    for name in catalog.TARGET_NAMES[category]:
        expected = FarmTarget(category=category, target_name=name)
        for label in catalog.target_labels(name):
            for source in (
                label,
                f"{prefix}{label}】",
                f"{prefix}【{label}】",
                f"{prefix}[{label}]",
            ):
                assert source_target(source, "突破材料") == expected


def test_boss_prefix_wins_over_a_nearby_console_heading():
    target = source_target("异象追猎·【圈巢鸟】", "角色突破材料 空幕养成")
    assert target == FarmTarget(category="hunter", target_name="囿巢鸟")


def test_catalog_names_are_safe_with_and_without_their_entrance():
    for category, names in catalog.TARGET_NAMES.items():
        for name in names:
            expected = FarmTarget(category=category, target_name=name)
            assert source_target(name, "材料") == expected
            if entrance := catalog.ENTRANCES.get(category):
                assert source_target(f"{entrance}·{name}", "材料") == expected


@pytest.mark.parametrize(
    "source,category,name",
    [
        ("异象追猎「圈巢鸟」", "hunter", "囿巢鸟"),
        ("异象追猎【围巢鸟]", "hunter", "囿巢鸟"),
        ("异象巡礼：永不谢幕的阿拉克湿】", "weekly", "永不谢幕的阿拉克涅"),
        ("胡迪尼的诡计舞台·【心电感应】", "ability", "心电感应"),
        ("泡影罐头·苹果核", "arc", "泡影罐头·苹果核"),
        ("胡迪尼的魔术舞台·硬币记", "coins", "硬币记"),
        ("兔子洞·[钟表把戏]", "console", "钟表把戏"),
        ("异象追猎【新首领】", "hunter", "新首领"),
    ],
)
def test_route_names_keep_real_middle_dots_and_dynamic_targets(source, category, name):
    assert source_target(source, "材料") == FarmTarget(category=category, target_name=name)


@pytest.mark.parametrize(
    "source",
    [
        "异象追猎【】",
        "异象追猎黑之书】乱码",
        "异象巡礼材料自选箱II",
        "异象巡礼材料白选箱川",
        "异象巡礼材料选箱",
        "异象巡礼白选材料",
        "异象追猎·宝箱",
        "异象追猎·转换",
        "异象界域·猎人交易所",
    ],
)
def test_empty_names_and_boxes_are_never_routes(source):
    assert source_target(source, "养成材料") is None


@pytest.mark.parametrize(
    "text,expected",
    [
        ("4825843/544000", (4825843, 544000)),
        ("１２３４５６７８ ／ ９９９９９９９９", (12345678, 99999999)),
        ("100000000/999999999", (100000000, 999999999)),
        ("1234567890/1", None),
        ("1/1234567890", None),
        ("1234567/2余", None),
    ],
)
def test_large_counts_require_a_complete_fraction(text, expected):
    assert parse_fraction(text) == expected


def hit(text, x, y, score=0.99):
    return TextHit(text, score, x, y, 0.04, 0.02)


def panel(counts, tooltips=(), *, card=None, header=None):
    """A stable final page with distinct icons and one tooltip per expected tap."""
    frame = GameFrame(np.zeros((720, 1280, 3), np.uint8), b"", 1280, 720, 0)
    if card is None:
        card = [hit("培养目标", 0.173, 0.798), hit("薄荷", 0.168, 0.831)]
    pages = [card]
    if header is not None:
        pages.append(header)
    items = []
    for i, (text, color) in enumerate(counts):
        x = 0.73 + i * 0.055
        items.append(hit(text, x, 0.4))
        cx = round(1280 * x)
        frame.pixels[238:268, cx - 16 : cx + 16, i % 3] = 220
        frame.pixels[284:292, cx - 20 : cx + 20 : 2] = color
    pages.append(items)
    for name, sources in tooltips:
        pages.append([hit(name, 0.52, 0.26), *(hit(s, 0.48, 0.73) for s in sources)])
    pages.append(items)
    return SimpleNamespace(
        ctx=SimpleNamespace(log=Mock(), emit=Mock()),
        vision=Vision(Path()),
        guide=AsyncMock(),
        find=AsyncMock(return_value=None),
        tap=AsyncMock(),
        frame=AsyncMock(return_value=frame),
        texts=AsyncMock(side_effect=pages),
        wait_text=AsyncMock(return_value=hit("获取途径", 0.4, 0.65)),
        capture_evidence=AsyncMock(),
        press=AsyncMock(),
        scroll=AsyncMock(),
    )


GREEN = (20, 210, 35)
WHITE = (255, 255, 255)


async def test_mint_green_coin_ocr_loss_does_not_open_tooltip_or_steal_weekly_target():
    game = panel(
        [("482545/544000", GREEN), ("26/60", WHITE), ("1/3", WHITE)],
        [("妄想彼端的一页", ["异象追猎黑之书】"]), ("好狗狗印章", ["异象巡礼材料白选箱川"])],
    )
    result = await read_cultivation(game)
    assert result.character == "薄荷"
    assert result.targets == [
        FarmTarget(category="hunter", target_name="黑之书"),
        FarmTarget(category="weekly", target_name="墨菲克斯"),
    ]
    assert result.materials[1]["source_reason"] == "副本目录中可核对的唯一掉落来源"
    assert [call.args[0] for call in game.tap.await_args_list] == pytest.approx([0.785, 0.84])
    assert not result.blocked


async def test_all_green_is_a_valid_configured_plan_without_taps():
    game = panel([("25843/500000", GREEN), ("482545/544000", GREEN), ("8/8", WHITE)])
    result = await read_cultivation(game)
    assert result.state == "configured"
    assert not result.targets and not result.materials and not result.blocked
    game.tap.assert_not_awaited()


@pytest.mark.parametrize("count", ["9/60", "8/76", "9/40", "38/86", "0/86", "9999999/10000000"])
async def test_white_shortages_survive_nearby_green_pixels(count):
    game = panel([(count, WHITE)], [("护巢残片", ["异象追猎圈巢鸟】"])])
    pixels = game.frame.return_value.pixels
    pixels[270:280, 908:960] = GREEN
    pixels[288, 925:929] = GREEN  # Isolated compression noise inside the count.
    result = await read_cultivation(game)
    assert result.targets == [FarmTarget(category="hunter", target_name="囿巢鸟")]
    assert (result.materials[0]["owned"], result.materials[0]["needed"]) == parse_fraction(count)
    game.tap.assert_awaited_once()


@pytest.mark.parametrize(
    "sources",
    [
        ["异象巡礼未识别字符串"],
        ["异象巡礼【讨债人】"],
        ["转换", "猎人交易所"],
        [],
    ],
)
async def test_unique_material_drop_wins_over_spurious_or_missing_source(sources):
    result = await read_cultivation(panel([("1/3", WHITE)], [("「好狗狗印章」", sources)]))
    assert result.targets == [FarmTarget(category="weekly", target_name="墨菲克斯")]
    assert not result.blocked


async def test_unlisted_material_keeps_a_new_explicit_route_beside_a_box():
    game = panel([("0/1", WHITE)], [("新材料", ["材料自选箱", "异象追猎【新首领】"])])
    result = await read_cultivation(game)
    assert result.targets == [FarmTarget(category="hunter", target_name="新首领")]
    assert result.materials[0]["source_reason"] == "游戏内材料获取途径"


@pytest.mark.parametrize("name", ["曳尔沐", "「零」", "Exe", "翳", "达芙蒂尔"])
async def test_two_line_character_card_uses_only_the_aligned_name(name):
    card = [hit("培养目标", 0.173, 0.798), hit(name, 0.17, 0.831), hit("其他", 0.28, 0.831)]
    result = await read_cultivation(panel([("1/1", GREEN)], card=card))
    assert result.character == name


async def test_ambiguous_card_does_not_guess_a_character():
    card = [hit("培养目标", 0.173, 0.798), hit("薄荷", 0.17, 0.831), hit("白藏", 0.17, 0.832)]
    assert (await read_cultivation(panel([("1/1", GREEN)], card=card))).character is None


@pytest.mark.parametrize(
    "text,name",
    [
        ("培养目标：安魂曲", "安魂曲"),
        ("当前角色:「零」", "「零」"),
        ("培养角色：白藏", "白藏"),
        ("未标注的队友", None),
    ],
)
async def test_old_labelled_header_and_unanchored_text(text, name):
    game = panel([("1/1", GREEN)], card=[hit("队友", 0.17, 0.831)], header=[hit(text, 0.2, 0.3)])
    assert (await read_cultivation(game)).character == name


async def test_missing_single_glyph_requires_an_actual_template_match():
    card = [hit("培养目标", 0.173, 0.798), hit("醫", 0.17, 0.831, 0.51)]
    blank = panel([("1/1", GREEN)], card=card)
    assert (await read_cultivation(blank)).character is None
    game = panel([("1/1", GREEN)], card=card)
    template = Path(__file__).parents[1] / "src/cloud_nte/game/assets/party_name_yi.png"
    game.frame.return_value.pixels[585:609, 194:218] = load_template(template)
    assert (await read_cultivation(game)).character == "翳"


async def test_world_material_does_not_block_weekly_console_fallback_or_legacy(monkeypatch):
    game = panel(
        [("1/3", WHITE), ("1/10", WHITE)],
        [
            ("好狗狗印章", ["异象巡礼【墨菲克斯】"]),
            (
                "失落絮语",
                ["大世界小怪掉落", "商店", "猎人交易所", "开启材料自选箱", "合成", "转换"],
            ),
        ],
    )
    read = await read_cultivation(game)
    assert weekly_only(read) and not read.blocked
    assert read.materials[1]["source"] is None
    assert read.materials[1]["source_reason"] == "非体力获取途径"
    game.capture_evidence.assert_not_awaited()
    for module in (runner, farming):
        monkeypatch.setattr(module, "read_cultivation", AsyncMock(return_value=read))
        monkeypatch.setattr(module, "read_allowance", AsyncMock(return_value=0))
    console = FarmTarget(category="console", target_name="钟表把戏")
    recommendation = AsyncMock(return_value={"target": console.model_dump()})
    monkeypatch.setattr(runner, "read_recommended_console", recommendation)
    config = RoutineConfig(execution_style="legacy")
    inspected = await runner.inspect_plan(game, config)
    assert inspected["plan"]["targets"] == [console.model_dump()]
    assert (await farming.stamina(game, config)).status == "skipped"


@pytest.mark.parametrize("sources", [[], ["合成", "未辨认的体力副本"], ["异象巡礼【】"]])
async def test_unresolved_material_still_blocks_and_keeps_evidence(sources):
    game = panel([("0/4", WHITE)], [("未知材料", sources)])
    result = await read_cultivation(game)
    assert result.blocked == ["未知材料"]
    game.capture_evidence.assert_awaited_once_with("cultivation_source_1")
