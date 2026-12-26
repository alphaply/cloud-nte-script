"""Offline browser replays use synthetic 1080p geometry and fictional teams."""

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game.common.visual import FULL, GameFrame, TextHit
from cloud_nte.game.modules.trackless_realm import encounter, navigation, picker, task, vision
from cloud_nte.game.modules.trackless_realm.config import LAYOUTS
from cloud_nte.planning.plans import ModuleInstance, module_config
from cloud_nte.planning.routine import RoutineConfig
from cloud_nte.runtime.browser import TaskError

STAMP = datetime(2026, 12, 26, 19, 22, tzinfo=vision.ZONE)
MOMENT = STAMP.timestamp()


def label(text, x, y, score=0.99):
    return TextHit(text, score, x / 1920, y / 1080, 0.055, 30 / 1080)


GUIDE = [label("探索指南", 179, 61), label("环石获取：55%", 522, 60)]
DAILY = GUIDE + [
    label("活跃度", 414, 283),
    label("累计消耗180点本性像素", 772, 657),
    label("累计消耗10点都市活力", 1400, 657),
]
TABS = GUIDE + [label("轨外之境", 1514, 163), label("异象巡礼", 1276, 163)]


def cards(full=True):
    return TABS + [
        label("节理环线", 301, 269),
        label("当前站序10/10", 474, 269),
        label("印鉴收集30/30" if full else "印鉴收集27/30", 1719, 272),
        label("前往", 1727, 326),
        label("缄默环线", 301, 411, 0.82),
        label("当前站序12/12", 473, 411),
        label("印鉴收集36/36", 1720, 414),
        label("前往", 1727, 466),
        label("12天9小时", 326, 493),
    ]


def test_live_guide_consumption_language_does_not_mask_any_real_dialog():
    vision.Scan(GameFrame(None, b"", 1920, 1080, 0), DAILY).guard()
    for messages in (
        [*DAILY, label("消耗50幽翎羽", 950, 540)],
        [*DAILY, label("确认（4）", 950, 730)],
        [*DAILY, label("支付", 960, 550)],
        [label("累计消耗10点都市活力", 1400, 657)],
        [*DAILY, label("累计消耗10点都市活力", 1080, 475)],
    ):
        with pytest.raises(TaskError) as exc:
            vision.Scan(GameFrame(None, b"", 1920, 1080, 0), messages).guard()
        assert exc.value.code == "trackless_dialog"


def test_guide_pairs_route_station_and_ticket_with_exactly_its_own_button():
    screen = vision.Scan(None, cards())
    assert navigation.map_total(screen) is None
    permanent = navigation.guide_card(screen, "permanent", now=MOMENT)
    limited = navigation.guide_card(screen, "limited", now=MOMENT)
    assert permanent.total == (30, 30) and permanent.current == 10
    assert permanent.button == (1727 / 1920, 326 / 1080)
    assert limited.total == (36, 36) and limited.current == 12
    assert limited.button == (1727 / 1920, 466 / 1080)
    assert limited.season == "缄默环线@20270108"
    assert limited.expires_at == (STAMP + timedelta(days=12, hours=9)).timestamp()
    screen.hits.remove(label("前往", 1727, 326))
    assert navigation.guide_card(screen, "permanent", now=MOMENT).button is None
    screen.hits.append(label("印鉴收集27/30", 1718, 268))
    assert navigation.guide_card(screen, "permanent", now=MOMENT).total is None


@pytest.mark.parametrize(
    "old,new",
    [
        ("当前站序10/10", "当前站序4/10"),
        ("当前站序10/10", "当前站序10/12"),
        ("印鉴收集30/30", "印鉴收集30/36"),
        ("印鉴收集30/30", "印鉴收集3030"),
        ("节理环线", "解锁后开放"),
        ("探索指南", "其他页面"),
    ],
)
def test_guide_tolerates_noisy_subtitles_and_does_not_select_foreign_route(old, new):
    hits = [label(new, h.x * 1920, h.y * 1080) if h.text == old else h for h in cards()]
    card = navigation.guide_card(vision.Scan(None, hits), "permanent", now=MOMENT)
    if old in {"节理环线", "探索指南"}:
        assert card is None
    else:
        assert card.button == (1727 / 1920, 326 / 1080)
        if "印鉴" in old:
            assert card.total is None


def test_countdown_date_must_be_stable_across_the_uncertainty_window():
    early = vision.route_period("缄默环线", "12天9小时", MOMENT)
    late = vision.route_period("缄默环线", "12天8小时", MOMENT + 3600)
    assert early == late
    assert vision.route_period("缄默环线", "9小时38分", MOMENT)[0] == "缄默环线@20261227"
    for text in (
        "12天4小时",
        "12天24小时",
        "12天9小时11天8小时",
        "当前站序1/12印鉴收集3/36",
        "0分0秒",
    ):
        assert vision.route_period("缄默环线", text, MOMENT) == ("缄默环线", None)


PICKER_TABS = [label("角色列表", 156, 153), label("预设编队", 440, 153)]


def paint_faces(image, slot, y, *, xs=picker.PRESET_X):
    random = np.random.default_rng(slot)
    for x in xs:
        image[y - 35 : y + 35, x - 35 : x + 35] = random.integers(
            0, 255, (70, 70, 3), dtype=np.uint8
        )


def picker_frame(offset=0):
    image = np.zeros((1080, 1920, 3), dtype=np.uint8)
    if offset == 0:
        image[222:265, 601:607] = 232
    for slot in range(1, 7):
        y = 309 + (slot - 1) * 182 - offset
        if 250 <= y <= 870:
            paint_faces(image, slot, y)
    return image


def as_picker(image, extra=()):
    return vision.Scan(GameFrame(image, b"", 1920, 1080, 0), [*PICKER_TABS, *extra])


def test_scroll_requires_verified_top_and_two_distinct_overlapping_rows():
    slots = set(range(1, 7))
    top = as_picker(picker_frame())
    first = picker.read_rows(top, slots)
    assert list(first) == [1, 2, 3, 4]
    assert not picker.read_rows(top, {1, 2, 3, 4})
    second = as_picker(picker_frame(182))
    assert not picker.read_rows(second, slots)
    middle = picker.read_rows(second, slots, first)
    assert list(middle) == [2, 3, 4, 5]
    assert picker.same_party(first[3].faces, middle[3].faces)
    last = as_picker(picker_frame(364))
    assert not picker.read_rows(last, slots, {4: middle[4]})
    end = picker.read_rows(last, slots, middle)
    assert list(end) == [3, 4, 5, 6] and end[6].y == 855
    assert not picker.stable_rows(middle, end)
    assert picker.stable_rows(end, picker.read_rows(last, slots, middle))
    detached = as_picker(picker_frame(364))
    paint_faces(detached.frame.pixels, 11, 309)
    paint_faces(detached.frame.pixels, 12, 491)
    assert not picker.read_rows(detached, slots, middle)


def test_picker_rejects_duplicate_ordinals_and_empty_placeholders():
    image = picker_frame()
    rows = picker.read_rows(as_picker(image, [label("编队01", 155, 235)]), {1})
    assert list(rows) == [1] and rows[1].y == 310
    with pytest.raises(TaskError, match="编号重复"):
        picker.read_rows(
            as_picker(image, [label("预设1", 154, 235), label("第1队", 154, 417)]), {1}
        )
    image[274:344, 210:280] = image[274:344, 75:145]
    assert not picker.portrait_strip(image, picker.PRESET_X, 309)
    assert not picker.read_rows(as_picker(image), set(range(1, 7)))


def test_picker_aliases_and_order_are_cross_checked_across_presets():
    rows = picker.read_rows(as_picker(picker_frame()), set(range(1, 7)))
    teams = [SimpleNamespace(slot=i, members=[f"{i}{j}" for j in range(4)]) for i in (1, 2)]
    picker.verify_catalog(teams, {n: r.faces for n, r in rows.items()})
    assert not picker.ambiguous_slots(teams, {n: r.faces for n, r in rows.items()})
    assert picker.ambiguous_slots(teams, {1: rows[1].faces, 2: rows[1].faces}) == {1, 2}
    with pytest.raises(TaskError, match="无法区分"):
        picker.verify_catalog(teams, {1: rows[1].faces, 2: rows[1].faces})
    teams[1].members[0] = teams[0].members[1]
    with pytest.raises(TaskError, match="同一名"):
        picker.verify_catalog(teams, {1: rows[1].faces, 2: rows[2].faces})


class Replay:
    """A browser double that rejects any undocumented input instead of swallowing it."""

    def __init__(self, path, *, opened=1, full=False, interrupted=False):
        self.ctx = SimpleNamespace(
            emit=Mock(), expected_uid="fiction", combat_party=None, combat_party_slot=None
        )
        self.browser = SimpleNamespace(profile=path, input=SimpleNamespace(release=AsyncMock()))
        self.page = "phone"
        self.frames = 0
        self.events = []
        self.opened = opened
        self.full = full
        self.interrupted = interrupted
        self.samples = []
        self.offset = 0
        self.existing = False
        self.image = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.hits = {
            "phone": [label("环期赏令", 1740, 525)],
            "world": [],
            "activity": DAILY,
            "domains": TABS,
            "guide": cards(full),
            "portal": [label("轨外之境", 1620, 124), label("传送", 1620, 956)],
            "train": [label("幽灵号", 1270, 574)],
            "route": [
                label("节理环线", 270, 255),
                label("27/30" if not full else "30/30", 1750, 183),
                label("01", 1693, 313),
            ],
            "preparation": [label("第1站", 704, 199), label("开始挑战", 1610, 978)],
            "picker": PICKER_TABS,
            "catalog": PICKER_TABS,
            "interrupted": [
                label("账号已在其他设备登陆，此客户端被强制下线", 960, 554, 0.97),
                label("确认（4）", 955, 725, 0.95),
            ],
        }

    async def frame(self, *, fresh):
        assert fresh
        self.frames += 1
        pixels = self.image.copy()
        if self.page == "catalog":
            pixels = picker_frame(self.offset)
        if self.page == "preparation":
            for y in [[619], [619, 793], [354, 574, 794]][self.opened - 1]:
                cv2.line(pixels, (1591, y), (1641, y), (240, 240, 240), 5)
                cv2.line(pixels, (1616, y - 25), (1616, y + 25), (240, 240, 240), 5)
                if self.existing:
                    paint_faces(pixels, 6, y, xs=picker.PARTY_X)
        if self.page == "route":
            for x in (1647, 1703, 1759):
                cv2.circle(pixels, (x, 394), 11, (30, 180, 245) if self.full else (70, 70, 70), -1)
        self.current = GameFrame(pixels, b"", 1920, 1080, self.frames, video_frames=self.frames)
        return self.current

    async def texts(self, region):
        hits = self.hits[self.page]
        if region == vision.GUIDE_CARDS:
            assert self.page == "guide"
            return [h for h in hits if vision.inside(h, region)]
        assert region == FULL
        # The first glyph went missing in the full-frame OCR of this title.
        return [label("默环线", 301, 411) if h.text == "缄默环线" else h for h in hits]

    async def map_ready(self):
        return self.page == "world"

    async def capture_evidence(self, label, *, frame, required):
        assert frame is self.current and required
        self.samples.append(label)

    async def press(self, key, **kwargs):
        self.events.append((self.page, key))
        self.page = {
            ("phone", "Escape"): "world",
            ("world", "l"): "party",
            ("party", "Escape"): "world",
            ("world", "F1"): "activity",
            ("train", "f"): "route",
        }[self.page, key]

    async def tap(self, x, y, **kwargs):
        self.events.append((self.page, "tap"))
        px, py = round(x * 1920), round(y * 1080)
        self.page = {
            ("activity", 106, 609): "domains",
            ("domains", 1514, 163): "guide",
            ("guide", 1727, 326): "interrupted" if self.interrupted else "portal",
            ("guide", 1839, 59): "world",
            ("portal", 1620, 956): "train",
            ("route", 1693, 357): "preparation",
            ("preparation", 862, 620): "picker",
            ("preparation", 862, 354): "picker",
            ("picker", 440, 153): "catalog",
            ("catalog", 1171, 64): "preparation",
        }[self.page, px, py]

    async def scroll(self, delta, *, x, y):
        assert self.page == "catalog" and (x, y) == (602 / 1920, 0.5) and delta == 600
        self.offset += 182
        assert self.offset <= 364


@pytest.fixture
def whitebox(monkeypatch):
    async def inspect(game, slot):
        assert game.page == "party"
        return {"slot": slot, "members": [f"队员{slot}{n}" for n in range(4)]}

    team = SimpleNamespace(
        wait_panel=AsyncMock(return_value=SimpleNamespace(slot=2, active=True)),
        focus_preset=AsyncMock(),
        inspect_preset=AsyncMock(side_effect=inspect),
    )
    monkeypatch.setattr(navigation, "party", team)
    monkeypatch.setattr(navigation, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    monkeypatch.setattr(
        navigation, "interaction_key_visible", lambda frame, ready_row: ready_row == 574 / 1080
    )
    return team


@pytest.mark.parametrize("opened", [1, 2, 3])
async def test_preflight_replay_reaches_preparation_with_no_team_change(tmp_path, whitebox, opened):
    game = Replay(tmp_path, opened=opened)
    result = await task.trackless_realm(
        game,
        RoutineConfig(
            trackless_realm={"route": "permanent", "team_mode": "custom", "stop_after": "preview"}
        ),
        collect_samples=True,
    )
    assert result.verified and game.page == "preparation"
    assert result.details["ticket_total"] == [27, 30]
    assert result.details["open_lanes"] == list(LAYOUTS[opened - 1])
    assert len(result.details["parties"]["teams"]) == opened
    assert game.events[-3:] == [("preparation", "tap"), ("picker", "tap"), ("catalog", "tap")]
    assert game.samples == [
        "trackless_routes",
        "trackless_tickets",
        "trackless_ticket_1",
        "trackless_prepare_1",
        "trackless_presets_1_4",
        "trackless_presets_2_5",
        "trackless_presets_3_6",
    ]
    assert whitebox.inspect_preset.await_count == 6
    whitebox.focus_preset.assert_awaited_once_with(game, 2)


class StationReplay(Replay):
    """Simulate only the documented clicks and reveal all earlier rows after each choice."""

    def __init__(self, path, opened):
        super().__init__(path, opened=opened)
        self.assignments = {}
        self.focus = None
        self.hits["combat"] = []
        self.hits["return"] = [label("浮游小姐", 490, 781), label("结束行程", 1550, 696)]

    async def frame(self, *, fresh):
        current = await super().frame(fresh=fresh)
        if self.page in {"preparation", "catalog"}:
            for y, slot in self.assignments.items():
                paint_faces(current.pixels, slot, y, xs=picker.PARTY_X)
        return current

    async def tap(self, x, y, **kwargs):
        px, py = round(x * 1920), round(y * 1080)
        if self.page == "preparation" and px == 862:
            assert py in (354, 574, 620, 794)
            self.offset = 0
            self.page = "picker"
            self.focus = py
            self.events.append(("open", py))
        elif self.page == "catalog" and px == 109:
            assert self.focus not in self.assignments
            slot = (py + self.offset - 309) // 182 + 1
            assert py + self.offset == 309 + 182 * (slot - 1)
            self.assignments[self.focus] = slot
            self.events.append(("select", slot))
        elif self.page == "preparation" and (px, py) == (1610, 978):
            assert len(self.assignments) == self.opened
            self.page = "combat"
            self.events.append(("start", self.opened))
        elif self.page == "return" and (px, py) == (1550, 696):
            self.page = "world"
            self.full = True
            self.hits["guide"] = cards(True)
            self.hits["route"][1] = label("30/30", 1750, 183)
            self.events.append(("return", 1))
        elif self.page == "route" and (px, py) == (1839, 59) and self.full:
            self.events.append(("leave", 1))
            self.page = "world"
        else:
            await super().tap(x, y, **kwargs)


@pytest.mark.parametrize("opened", [1, 2, 3])
async def test_station_replay_applies_real_picker_and_verifies_return_without_reopening_ticket(
    tmp_path, whitebox, monkeypatch, opened
):
    game = StationReplay(tmp_path, opened)
    lanes = LAYOUTS[opened - 1]

    async def fight(game, combat, strategy, station, lane, team, *, solo, following):
        assert station == 1 and game.page == "combat" and solo == (opened == 1)
        assert team.preset == list(game.assignments.values())[lanes.index(lane)]
        game.events.append(("battle", lane))
        if not following:
            game.page = "return"
        return encounter.LaneResult(1, 320, 10.5)

    monkeypatch.setattr(task, "fight_lane", fight)
    config = RoutineConfig(
        trackless_realm={
            "route": "permanent",
            "team_mode": "custom",
            "stop_after": "station",
            "lanes": {
                # The last preset can only be confirmed after scrolling.
                "up": {"team": {"mode": "preset", "preset": 6}},
            },
        }
    )
    result = await task.trackless_realm(game, config)
    assert result.verified and game.page == "world" and result.details["world_verified"]
    assert result.details["completed_stations"] == [{"station": 1, "stars": 3}]
    assert len(game.assignments) == len(set(game.assignments.values())) == opened
    assert list(game.assignments.values())[0] == 6
    assert game.events.count(("route", "tap")) == 1
    assert [e for e in game.events if e[0] == "battle"] == [("battle", lane) for lane in lanes]
    assert game.events[game.events.index(("return", 1)) :] == [
        ("return", 1),
        ("world", "F1"),
        ("activity", "tap"),
        ("domains", "tap"),
        ("guide", "tap"),
        ("portal", "tap"),
        ("train", "f"),
        ("leave", 1),
    ]
    assert not game.samples


class TimedStationReplay(StationReplay):
    """Only the timed card leads to the requested map. A wrong click fails the test."""

    def __init__(self, path, stars):
        super().__init__(path, opened=2)
        self.awarded = stars
        self.show_result(0)

    def show_result(self, marks):
        countdown = f"12天{(6 - datetime.now(vision.ZONE).hour) % 24}小时"
        self.hits["guide"] = [
            *cards()[:8],
            label("晴空环线", 301, 411),
            label("当前站序1/12", 473, 411),
            label(f"印鉴收集{marks}/36", 1720, 414),
            label("前往", 1727, 466),
            label(countdown, 326, 493),
        ]
        self.hits["route"] = [
            label("节理环线", 122, 272),
            label("特别路线", 88, 353),
            label(countdown, 118, 398),
            label("晴空环线", 121, 471),
            label(f"{marks}/36", 1750, 183),
            label("01", 1693, 313),
        ]
        self.hits["preparation"] = [
            label("晴空环线", 267, 175),
            label("始发站", 239, 258),
            label("开始挑战", 1610, 978),
        ]

    async def tap(self, x, y, **kwargs):
        if self.page == "guide" and round(x * 1920) == 1727:
            assert round(y * 1080) == 466
            self.events.append(("timed", "tap"))
            self.page = "portal"
            return
        prior = self.page
        await super().tap(x, y, **kwargs)
        if prior == "return":
            self.show_result(self.awarded)

    async def frame(self, *, fresh):
        page = await super().frame(fresh=fresh)
        if self.page == "route" and self.full:
            for x in [1647, 1703, 1759][self.awarded :]:
                cv2.circle(page.pixels, (x, 394), 11, (70, 70, 70), -1)
        return page


@pytest.mark.parametrize("stars,expected", [(2, "skipped"), (3, "succeeded")])
async def test_webui_module_to_timed_two_team_challenge_and_fresh_return_ticket(
    tmp_path, whitebox, monkeypatch, stars, expected
):
    game = TimedStationReplay(tmp_path, stars)
    up = [f"队员6{i}" for i in range(4)]
    down = [f"队员2{i}" for i in range(4)]
    step = ModuleInstance(
        kind="trackless_realm",
        params={
            "trackless_realm": {
                "team_mode": "custom",
                "buff_mode": "skip",
                "max_attempts": 1,
                "stop_after": "station",
                "lanes": {
                    "up": {"team": {"mode": "manual", "members": up, "preferred_main_dps": up[2]}},
                    "middle": {"team": {"mode": "preset", "preset": 3}},
                    "down": {"team": {"mode": "preset", "preset": 2}},
                },
            }
        },
    )
    routine = module_config(
        RoutineConfig(), ModuleInstance.model_validate_json(step.model_dump_json())
    )
    confirmed = []

    async def fight(game, combat, strategy, station, lane, team, *, solo, following):
        assert station == 1 and not solo and game.page == "combat"
        confirmed.append((lane, team.members, team.main, following))
        if not following:
            game.page = "return"
        return encounter.LaneResult(2, 298, 62.1)

    monkeypatch.setattr(task, "fight_lane", fight)
    result = await task.trackless_realm(game, routine)
    assert result.status == expected and result.verified and result.details["world_verified"]
    assert result.details["record_before"] == 0 and result.details["record_after"] == stars
    assert result.details["season"].startswith("晴空环线@")
    assert game.page == "world" and game.events.count(("timed", "tap")) == 2
    assert game.assignments == {620: 6, 794: 2} and game.events.count(("start", 2)) == 1
    assert confirmed == [("up", up, up[2], "down"), ("down", down, None, None)]
    assert result.details["feathers_spent"] == 0 and not result.details["record_overwritten"]


async def test_existing_team_six_is_verified_and_kept_without_a_selection(tmp_path, whitebox):
    game = Replay(tmp_path)
    game.existing = True
    config = RoutineConfig(
        trackless_realm={
            "route": "permanent",
            "team_mode": "custom",
            "stop_after": "preview",
            "lanes": {"up": {"team": {"mode": "keep"}}},
        }
    )
    result = await task.trackless_realm(game, config)
    team = result.details["parties"]["teams"]["up"]
    assert result.verified and team["unchanged"] and team["preset"] == 6
    assert game.events.count(("catalog", "tap")) == 1 and game.page == "preparation"


async def test_guide_fully_complete_skips_teleport_and_never_opens_rewards(tmp_path, whitebox):
    game = Replay(tmp_path, full=True)
    result = await task.trackless_realm(
        game, RoutineConfig(trackless_realm={"route": "permanent", "team_mode": "custom"})
    )
    assert result.verified and result.status == "skipped" and game.page == "world"
    assert result.details["ticket_total"] == [30, 30] and result.details["world_verified"]
    assert not game.samples and game.events[-1] == ("guide", "tap")
    whitebox.inspect_preset.assert_not_awaited()


@pytest.mark.parametrize("target", [None, 2])
async def test_default_timed_route_skips_at_guide_without_touching_presets_or_travel(
    tmp_path, whitebox, target, monkeypatch
):
    # Keep the synthetic countdown on its recorded date in every CI time zone.
    monkeypatch.setattr(vision, "time", SimpleNamespace(time=lambda: MOMENT))
    game = Replay(tmp_path)
    params = {"stop_after": "station"}
    if target:
        params["start"] = {"mode": "station", "station": target}
    result = await task.trackless_realm(game, RoutineConfig(trackless_realm=params))
    assert result.verified and result.status == "skipped" and game.page == "world"
    assert result.details["ticket_total"] == [36, 36] and result.details["world_verified"]
    assert result.details["season"].startswith("缄默环线@") and not result.details["attempts"]
    assert game.events == [
        ("phone", "Escape"),
        ("world", "F1"),
        ("activity", "tap"),
        ("domains", "tap"),
        ("guide", "tap"),
    ]
    whitebox.inspect_preset.assert_not_awaited()


async def test_custom_mode_reads_all_six_presets_even_on_empty_preparation(tmp_path, whitebox):
    game = Replay(tmp_path)
    result = await task.trackless_realm(
        game,
        RoutineConfig(
            trackless_realm={
                "route": "permanent",
                "team_mode": "custom",
                "stop_after": "preview",
                "lanes": {
                    "up": {"team": {"mode": "manual", "members": [f"队员6{j}" for j in range(4)]}}
                },
            }
        ),
    )
    assert result.verified and result.details["verified_presets"] == list(range(1, 7))
    assert result.details["parties"]["teams"]["up"]["verification"] == "preset"
    assert game.page == "preparation" and game.events.count(("catalog", "tap")) == 1
    assert game.events.index(("domains", "tap")) < game.events.index(("world", "l"))
    whitebox.focus_preset.assert_awaited_once_with(game, 2)


async def test_explicit_station_still_previews_full_route_without_overwriting(tmp_path, whitebox):
    game = Replay(tmp_path, full=True)
    config = RoutineConfig(
        trackless_realm={
            "route": "permanent",
            "team_mode": "custom",
            "start": {"mode": "station", "station": 1},
            "stop_after": "preview",
        }
    )
    result = await task.trackless_realm(game, config)
    assert result.verified and result.details["stars"] == 3 and game.page == "preparation"
    assert not result.details["record_overwritten"] and not result.details["claim_submitted"]


@pytest.mark.parametrize("total,full", [(30, False), (2, True)])
async def test_explicit_station_uses_visible_stamps_when_header_is_noisy(
    tmp_path, whitebox, total, full
):
    game = Replay(tmp_path, full=full)
    game.page = "route"
    game.hits["route"][1] = label(f"{total}/30", 1750, 183)
    config = RoutineConfig(
        trackless_realm={
            "route": "permanent",
            "team_mode": "custom",
            "start": {"mode": "station", "station": 1},
            "stop_after": "station",
        }
    )
    nav = navigation.RealmNavigator(game, config.trackless_realm)
    nav.total = (total, 30)
    nav.route_name = nav.season = "节理环线"
    ticket = await nav.select(1)
    if full:
        assert ticket is None and not game.events and nav.protected[1] == 3
    else:
        assert ticket.number == 1 and ticket.stars == 0 and game.page == "preparation"


async def test_forced_logout_after_travel_disarms_without_another_input(tmp_path, whitebox):
    game = Replay(tmp_path, interrupted=True)
    with pytest.raises(TaskError) as err:
        await task.trackless_realm(
            game, RoutineConfig(trackless_realm={"route": "permanent", "team_mode": "custom"})
        )
    assert err.value.code == "account_in_use" and err.value.status == "waiting_login"
    assert game.events[-1] == ("guide", "tap") and game.page == "interrupted"
    game.browser.input.release.assert_awaited()


@pytest.mark.parametrize("unchanged,presses", [(0, 1), (1, 1), (2, 2), (4, 2)])
async def test_guide_reselects_only_the_left_activity_tab_once_after_defeat(
    monkeypatch, unchanged, presses
):
    game = SimpleNamespace(tap=AsyncMock(), press=AsyncMock())
    nav = navigation.RealmNavigator(game, RoutineConfig().trackless_realm)
    monkeypatch.setattr(navigation.asyncio, "sleep", AsyncMock())
    nav.observe = AsyncMock(
        side_effect=[
            *(vision.Scan(None, DAILY) for _ in range(unchanged)),
            vision.Scan(None, TABS),
            vision.Scan(None, cards()),
            vision.Scan(None, cards()),
        ]
    )
    _, guide = await nav._guide(vision.Scan(None, DAILY))
    assert guide.total == (36, 36)
    assert [c.args for c in game.tap.await_args_list] == [
        *[(0.055, 0.564)] * presses,
        (1514 / 1920, 163 / 1080),
    ]
    game.press.assert_not_awaited()


def test_lane_badge_can_cover_preset_corner_but_not_change_identity():
    rng = np.random.default_rng(712)
    portrait = rng.integers(45, 210, (70, 70, 3), dtype=np.uint8)
    assigned = portrait.copy()
    assigned[:17, :36] = (220, 10, 180)
    assert picker.same_face(portrait, assigned) and picker.same_face(assigned, portrait)
    assigned[22:46, 22:46] = (220, 10, 180)
    assert not picker.same_face(portrait, assigned)
    assigned = rng.integers(45, 210, portrait.shape, dtype=np.uint8)
    assigned[17:53, 17:53] = portrait[17:53, 17:53]
    assert not picker.same_face(portrait, assigned)
