"""Bounded browser transitions. A timeout never resends the preceding input."""

import asyncio
import re
import time
from dataclasses import dataclass
from typing import Callable

from cloud_nte.core.catalog_schema import normalize_character_name
from cloud_nte.game.common import party
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.game.modules.stamina.treasure import interaction_key_visible
from cloud_nte.runtime.browser import TaskError

from . import gallery
from .config import STATIONS, Lane, Route, TracklessRealmConfig
from .encounter import exit_npc
from .picker import (
    PARTY_X,
    identify_party,
    occupied_slots,
    picker_open,
    portrait_strip,
    read_rows,
    same_party,
    stable_rows,
    verify_catalog,
)
from .snapshot import Preset, RealmSnapshot
from .vision import (
    GUIDE,
    INTERACTION,
    PICKER,
    PREP_START,
    RAIL_TAB,
    TELEPORT,
    TICKET_HEADER,
    TRAVEL,
    RecordPrompt,
    Row,
    Scan,
    Ticket,
    choose_station,
    formation_rows,
    lane_info,
    record_prompt,
    reference_pixels,
    route_label,
    route_period,
    scan,
    station_number,
    supply_items,
    ticket_total,
    visible_tickets,
)


@dataclass
class Preparation:
    number: int
    rows: list[Row]
    start: tuple[float, float]
    supply_station: bool
    terminal: bool = False
    route_name: str | None = None

    def key(self):
        return (
            self.number,
            tuple((row.lane, round(row.y, 2)) for row in self.rows),
            self.supply_station,
            self.terminal,
            self.route_name,
        )


def prepared(screen: Scan) -> Preparation | None:
    start = screen.one("开始挑战", PREP_START, contains=True)
    if not start:
        return None
    numbers = {
        n
        for hit in screen.hits
        if hit.x < 0.83 and hit.y < 0.35 and (n := station_number(hit.text))
    }
    terminal = bool(screen.one("终点站", (0.09, 0.18, 0.12, 0.11)))
    badge = {
        int(normalized_text(h.text))
        for h in screen.hits
        if 0.055 < h.x < 0.094
        and 0.21 < h.y < 0.28
        and h.score >= 0.88
        and re.fullmatch(r"0?[1-9]|1[0-2]", normalized_text(h.text))
    }
    if terminal:
        numbers.update(badge)
    if len(numbers) != 1 or (badge and numbers != badge):
        return None
    rows = formation_rows(reference_pixels(screen.frame), screen.hits)
    if not rows:
        return None
    if terminal != all(r.terminal for r in rows):
        return None
    names = [
        route_label(screen.frame, h)
        for h in screen.hits
        if 0.09 < h.x < 0.24 and 0.13 < h.y < 0.2 and "环线" in h.text
    ]
    if names and (len(names) != 1 or not names[0]):
        return None
    return Preparation(
        numbers.pop(), rows, (start.x, start.y), True, terminal, names[0] if names else None
    )


def route_labels(screen: Scan):
    return [
        (name, hit)
        for hit in screen.hits
        if hit.x < 0.32 and 0.105 < hit.y < 0.56
        if (name := route_label(screen.frame, hit))
    ]


def countdown(screen: Scan, row, *, guide=False):
    region = (0.11, row.y + 0.02, 0.25, 0.08) if guide else (0.01, row.y - 0.10, 0.16, 0.07)
    return screen.text(region)


@dataclass(frozen=True)
class GuideCard:
    name: str
    current: int
    total: tuple[int, int]
    season: str
    expires_at: int | None
    button: tuple[float, float] | None

    def key(self):
        return self.name, self.current, self.total, self.season, bool(self.button)


def guide_card(screen: Scan, route: Route, *, now=None) -> GuideCard | None:
    """Match the route, station range, stamp range and button on the *same* guide card."""
    if not screen.one("探索指南", GUIDE) or not screen.one("轨外之境", RAIL_TAB):
        return None
    entries = []
    for name, hit in route_labels(screen):
        if not 0.11 < hit.x < 0.20 or (name == "节理环线") != (route == "permanent"):
            continue
        timer = countdown(screen, hit, guide=True)
        if route == "limited" and not re.search(r"\d+(?:天|小时|分|月|[./-])", timer):
            continue
        entries.append((name, hit, timer))
    if len(entries) != 1:
        return None
    name, row, timer = entries[0]
    limit = STATIONS[route]
    ordinal = screen.one("当前站序", (0.19, row.y - 0.025, 0.145, 0.05), contains=True)
    stamps = screen.one("印鉴收集", (0.80, row.y - 0.025, 0.18, 0.05), contains=True)
    if not ordinal or not stamps or min(ordinal.score, stamps.score) < 0.88:
        return None
    pos = re.fullmatch(rf"当前站序(\d{{1,2}})/{limit}", normalized_text(ordinal.text))
    marks = ticket_total(stamps.text)
    if not pos or not 0 <= int(pos[1]) <= limit or not marks or marks[1] != 3 * limit:
        return None
    if marks[0] == marks[1] and int(pos[1]) != limit:
        return None
    season, expires_at = route_period(name, timer, now)
    button = screen.one("前往", (TRAVEL[0], row.y + 0.025, TRAVEL[2], 0.055))
    point = (button.x, button.y) if button and button.score >= 0.90 else None
    return GuideCard(name, int(pos[1]), marks, season, expires_at, point)


def map_total(screen: Scan):
    # The top guide card also reports N/30. It must never masquerade as a route map.
    if screen.one("探索指南", GUIDE) or not route_labels(screen):
        return None
    return ticket_total(screen.text(TICKET_HEADER))


def train_prompt(screen: Scan) -> bool:
    row = screen.one("幽灵号", INTERACTION, contains=True)
    return bool(row and interaction_key_visible(screen.frame, ready_row=row.y))


def supply_panel(screen: Scan):
    if not screen.one("异境补给站", (0.01, 0.01, 0.48, 0.18)):
        return None
    if (bottom := gallery.page_bottom(screen)) is not None:
        return gallery.gallery_items(screen, bottom), gallery.feathers(screen)
    items = sorted(supply_items(screen.hits), key=lambda item: item.name)
    equipped = [item.equipped for item in items if item.equipped]
    if len({i.name for i in items}) != len(items) or len(set(equipped)) != len(equipped):
        raise TaskError("trackless_supplies", "补给卡片重复或归属不唯一，未采信库存")
    amounts = [
        int(m[1])
        for hit in screen.hits
        if hit.score >= 0.88 and 0.50 < hit.x < 0.98 and hit.y < 0.135
        if (m := re.fullmatch(r"幽翎羽[×x:]?(\d{1,5})", normalized_text(hit.text)))
    ]
    return items, int(amounts[0]) if len(amounts) == 1 else None


PRESET_PAGES = 12


class RealmNavigator:
    def __init__(self, game, config: TracklessRealmConfig):
        self.game = game
        self.config = config
        self.presets: list[Preset] = []
        self.aliases: dict[str, str] = {}
        self.portraits = {}
        self.route_name = None
        self.season = None
        self.expires_at = None
        self.ticket: Ticket | None = None
        self.prep: Preparation | None = None
        self.total = None
        self.last_frame = None
        self.world_verified = False
        self.collect_samples = False
        self.guide_only = False
        self.protected: dict[int, int] = {}
        self.comparison: RecordPrompt | None = None

    async def sample(self, label: str, screen: Scan):
        # Only an explicit inspection command may retain a full, local calibration frame.
        if self.collect_samples:
            await self.game.capture_evidence(
                "trackless_" + label, frame=screen.frame, required=True
            )

    async def observe(self, *, result=False):
        screen = await scan(self.game, result=True) if result else await scan(self.game)
        if self.last_frame is not None and screen.evidence_id() <= self.last_frame:
            raise TaskError("trackless_stale", "视频帧重复或已换流，未继续")
        self.last_frame = screen.evidence_id()
        return screen

    async def wait(self, detect, description, *, timeout=9, stable=None, result=False):
        previous = None
        deadline = time.monotonic() + timeout
        while True:
            screen = await self.observe(result=True) if result else await self.observe()
            value = detect(screen)
            if value:
                if not stable or stable(value) == previous:
                    return screen, value
                previous = stable(value)
            else:
                previous = None
            if time.monotonic() >= deadline:
                raise TaskError("trackless_unconfirmed", f"未确认{description}，停在当前画面")
            await asyncio.sleep(0.24)

    async def _read_world_presets(self):
        """Focus is read-only. Never press 选择队伍, 编辑 or 快捷编队."""
        self.presets.clear()
        self.portraits.clear()
        await self.game.press("l", settle=0.55)
        active = await party.wait_panel(self.game, active=True, require_slot=True, timeout=6)
        if not active:
            raise TaskError("trackless_party", "未核实原始编队页和启用预设")
        for slot in range(1, 7):
            try:
                observed = await party.inspect_preset(self.game, slot)
            except TaskError as exc:
                if exc.code not in {"party_members_unreadable", "combat_party_unreadable"}:
                    raise
                continue
            members = [
                self.aliases.get(normalize_character_name(name), name)
                for name in observed["members"]
            ]
            if observed["slot"] == slot and len(members) == len(set(members)) == 4:
                self.presets.append(Preset(slot=slot, members=members))
        await party.focus_preset(self.game, active.slot)
        if not await party.wait_panel(self.game, slot=active.slot, active=True):
            raise TaskError("trackless_party", "原始预设启用状态变化，未关闭编队")
        await self.game.press("Escape")
        await self.wait_world()

    async def wait_world(self):
        for _ in range(15):
            await self.observe()
            if await self.game.map_ready():
                self.world_verified = True
                return
            await asyncio.sleep(0.6)
        raise TaskError("trackless_exit", "未确认返回大世界")

    async def _guide(self, screen):
        if not screen.one("探索指南", GUIDE):
            if not await self.game.map_ready():
                raise TaskError(
                    "trackless_start", "请从大世界、手机菜单、探索指南或已核实的站台开始"
                )
            await self.game.press("F1")
            screen, _ = await self.wait(lambda s: s.one("探索指南", GUIDE), "探索指南")
        if not screen.one("轨外之境", RAIL_TAB):
            await self.game.tap(0.055, 0.564)
            screen, _ = await self.wait(
                lambda s: s.one("探索指南", GUIDE) and s.one("轨外之境", RAIL_TAB),
                "轨外之境页签",
            )
        if not route_labels(screen):
            tab = screen.one("轨外之境", RAIL_TAB)
            await self.game.tap(tab.x, tab.y)
        screen, card = await self.wait(
            lambda s: guide_card(s, self.config.route),
            "目标环线的站序、印鉴与赛期",
            stable=GuideCard.key,
        )
        return screen, card

    async def enter(self, *, returning=False):
        # A return journey must prove its own period, even if the route name was reused.
        self.route_name = self.season = self.expires_at = None
        self.guide_only = False
        card = None
        screen = await self.observe()
        if screen.one("环期赏令", (0.67, 0.16, 0.32, 0.59)):
            await self.game.press("Escape", settle=0.7)
            await self.wait_world()
            screen = await self.observe()
        # Reading six presets takes longer than checking the two route cards.
        # Only the platform shortcut and an explicit read-only station need
        # the roster up front. A full route normally exits straight from F1.
        prepare_now = train_prompt(screen) or (
            self.config.start.station and self.config.stop_after == "preview"
        )
        have_presets = False
        if not returning and prepare_now and await self.game.map_ready():
            await self._read_world_presets()
            have_presets = True
            screen = await self.observe()
        self.world_verified = False
        if train_prompt(screen):
            await self.game.press("f")
        elif not map_total(screen):
            screen, card = await self._guide(screen)
            await self.sample("routes", screen)
            self.route_name, self.season, self.expires_at = card.name, card.season, card.expires_at
            if self.config.season and self.config.season != self.season:
                raise TaskError("trackless_season", "赛期与指定配置不一致")
            if (
                not returning
                and card.total[0] == card.total[1]
                and (not self.config.start.station or self.config.stop_after != "preview")
            ):
                self.total = card.total
                self.guide_only = True
                return
            if not card.button:
                raise TaskError("trackless_locked", "未确认本路线同行的前往按钮，请核对是否已解锁")
            if not returning and not have_presets:
                # Close only the verified guide. Reread its exact target after
                # restoring the active world preset before using the portal.
                await self.game.tap(0.958, 0.055)
                await self.wait_world()
                await self._read_world_presets()
                self.world_verified = False
                _, latest = await self._guide(await self.observe())
                if latest.key() != card.key():
                    raise TaskError("trackless_identity", "查看预设后目标环线、印鉴或赛期发生变化")
                card = latest
                self.expires_at = card.expires_at
            await self.game.tap(*card.button)
            _, teleport = await self.wait(
                lambda s: (
                    s.one("轨外之境", (0.64, 0.01, 0.36, 0.25), contains=True)
                    and s.one("传送", TELEPORT)
                ),
                "轨外之境传送点",
            )
            await self.game.tap(teleport.x, teleport.y, settle=1.5)
            screen, reached = await self.wait(
                lambda s: map_total(s) or train_prompt(s),
                "站台幽灵号与交互键同行或路线图",
                timeout=90,
            )
            if reached is True:
                await self.game.press("f")
        screen, total = await self.wait(
            map_total,
            "路线图票头",
            timeout=15,
            stable=lambda n: n,
        )
        name, row = self._route(screen)
        if self.route_name and name != self.route_name:
            raise TaskError("trackless_identity", "入口与路线图的环线名不一致")
        self.route_name = name
        season, expiry = route_period(name, countdown(screen, row))
        if self.season and self.season != season:
            raise TaskError("trackless_season", "路线图与入口的倒计时不在同一赛期")
        self.season = season
        if expiry:
            self.expires_at = min(self.expires_at or expiry, expiry)
        expected = STATIONS[self.config.route] * 3
        if total[1] != expected:
            await self.game.tap(row.x, row.y)
            screen, total = await self.wait(
                lambda s: value if (value := map_total(s)) and value[1] == expected else None,
                "目标路线票头",
                stable=lambda n: n,
            )
        if total[1] != expected or self._route(screen)[0] != name or (card and card.total != total):
            raise TaskError("trackless_identity", "路线图票头与目标环线不符")
        if self.config.season and self.config.season != self.season:
            raise TaskError("trackless_season", "赛期与指定配置不一致")
        await self.sample("tickets", screen)
        self.total = total

    def _route(self, screen):
        matching = [
            (name, hit)
            for name, hit in route_labels(screen)
            if (name == "节理环线") == (self.config.route == "permanent")
            and (
                self.config.route == "permanent"
                or (
                    screen.one("特别路线", (0.005, hit.y - 0.14, 0.19, 0.06))
                    and re.search(r"\d+(?:天|小时|分|月|[./-])", countdown(screen, hit))
                )
            )
        ]
        if len(matching) != 1:
            raise TaskError("trackless_locked", "未识别唯一目标环线，请先核对路线是否解锁")
        return matching[0]

    async def select(self, requested=None, *, read_only=False) -> Ticket | None:
        if not read_only:
            self.protected.clear()
        if self.total[0] == self.total[1] and (not requested or self.guide_only):
            return None
        known = {}
        for _ in range(15):

            def read(screen):
                if map_total(screen) != self.total or self._route(screen)[0] != self.route_name:
                    return None
                return visible_tickets(
                    reference_pixels(screen.frame), screen.hits, self.config.route
                )

            screen, visible = await self.wait(
                read,
                "同一站点印鉴",
                stable=lambda rows: {n: ticket.stars for n, ticket in rows.items()},
            )
            if any(n in known and known[n].stars != t.stars for n, t in visible.items()):
                raise TaskError("trackless_tickets", "滚动前后印鉴不一致")
            known.update(visible)
            # An incorrectly dark mark on a cleared ticket must never authorize
            # a fresh challenge, including when the user explicitly picked a station.
            collected = sum(ticket.stars for ticket in known.values())
            unseen = STATIONS[self.config.route] - len(known)
            if not collected <= self.total[0] <= collected + 3 * unseen:
                raise TaskError("trackless_tickets", "可见印鉴与全线票头矛盾，未选择站点")
            if (
                not read_only
                and not requested
                and self.config.stop_after != "preview"
                and not self.config.policy.allow_record_overwrite
            ):
                # A protected 1/3 must not hide a later unplayed 0/3.
                self.protected.update({n: t.stars for n, t in visible.items() if 0 < t.stars < 3})
            number = requested or next(
                (
                    n
                    for n in range(1, STATIONS[self.config.route] + 1)
                    if n not in known or (known[n].stars < 3 and n not in self.protected)
                ),
                None,
            )
            if number is None:
                return None
            if number in visible:
                ticket = choose_station(
                    known, self.config.route, requested or (number if self.protected else None)
                )
                if read_only:
                    return ticket
                if self.config.stop_after != "preview" and (
                    ticket.stars == 3
                    or (ticket.stars > 0 and not self.config.policy.allow_record_overwrite)
                ):
                    self.protected[ticket.number] = ticket.stars
                    return None
                self.ticket = ticket
                await self.sample(f"ticket_{ticket.number}", screen)
                await self.game.tap(ticket.x, ticket.y)
                return ticket
            if min(visible) < number < max(visible):
                raise TaskError("trackless_tickets", "目标站票被遮挡，停止选站")
            await self.game.scroll(-600 if number < min(visible) else 360, x=0.925, y=0.6)
        raise TaskError("trackless_tickets", "未找到连续的已核实站票")

    def _read_rows(self, screen, prep):
        pixels = reference_pixels(screen.frame)
        info = {row.lane: lane_info(row, screen.hits, pixels) for row in prep.rows}
        for row in prep.rows:
            xs = (911, 1046, 1180, 1317) if row.terminal else PARTY_X
            y = round(row.y * 1080)
            faces = portrait_strip(pixels, xs, y)
            info[row.lane].occupied_slots = (
                list(range(1, 5)) if faces else occupied_slots(pixels, xs, y)
            )
            if members := identify_party(faces, self.presets, self.portraits):
                info[row.lane].current = members
        return info

    async def preparation(self) -> RealmSnapshot:
        screen, prep = await self.wait(prepared, "站号、开始挑战与开放行", stable=lambda p: p.key())
        if (
            prep.number != self.ticket.number
            or (self.prep and self.prep.key() != prep.key())
            or (prep.route_name and self.route_name != prep.route_name)
        ):
            raise TaskError("trackless_identity", "准备页站号或开放行已变化")
        first = self.prep is None
        self.prep = prep
        await self.sample(f"prepare_{prep.number}", screen)
        if first and self.presets and not prep.terminal:
            pixels = reference_pixels(screen.frame)
            original = {
                row.lane: portrait_strip(pixels, PARTY_X, round(row.y * 1080)) for row in prep.rows
            }
            if (
                self.collect_samples
                or self.config.team_mode == "custom"
                or any(original.values())
                or (self.config.stop_after != "preview" and self.ticket.stars == 0)
            ):
                # Open only the empty margin. Read the picker and close it without
                # selecting a preset. Every later write is compared to this inventory.
                await self._open_picker(prep.rows[0].lane)
                await self._read_catalog()
                await self._close_picker()
                screen, returned = await self.wait(prepared, "返回准备页", stable=lambda p: p.key())
                if returned.key() != prep.key():
                    raise TaskError("trackless_identity", "查看预设后站点或行数变化")
                pixels = reference_pixels(screen.frame)
                if any(
                    original[row.lane]
                    and not same_party(
                        original[row.lane], portrait_strip(pixels, PARTY_X, round(row.y * 1080))
                    )
                    for row in returned.rows
                ):
                    raise TaskError("trackless_party", "查看预设后原队与读取前不一致")
                self.prep = prep = returned
        info = self._read_rows(screen, prep)
        return RealmSnapshot(
            route=self.config.route,
            season=self.season,
            expires_at=self.expires_at,
            station=prep.number,
            stars=self.ticket.stars,
            lanes=list(info),
            info=info,
            presets=self.presets,
            confirmed_presets=sorted(self.portraits),
            supply_station=prep.supply_station,
            terminal=prep.terminal,
        )

    async def inspect_supplies(self, view):
        if not view.supply_station or self.config.buff_mode == "skip":
            return view
        first = view.lanes[0]
        screen = await self._open_supplies(view, first)
        if (bottom := gallery.page_bottom(screen)) is None:
            # Older versions show the item's name and status together.
            items, feathers = supply_panel(screen)
            if not items:
                raise TaskError("trackless_supplies", "未核实补给列表，不猜测可用物品")
            return view.model_copy(update={"supplies": items, "feathers": feathers})
        first_page = gallery.gallery_items(screen, bottom)
        feathers = gallery.feathers(screen, view.route)
        second = await self._supply_page(view, first, screen, not bottom)
        if feathers is None or gallery.feathers(second, view.route) != feathers:
            raise TaskError("trackless_supplies", "路线羽毛类型或余额发生变化")
        items = gallery.combine_items(first_page, gallery.gallery_items(second, not bottom))
        await self.sample("supplies_scroll", second)
        await self._leave_supplies(view)
        return view.model_copy(update={"supplies": items, "feathers": feathers})

    async def _open_supplies(self, view, lane):
        if self.config.buff_mode != "preferences" or lane not in view.lanes:
            raise TaskError("trackless_readonly", "已跳过补给站或本行未开放")
        screen = await self.observe()
        prep = prepared(screen)
        button = screen.one("异境补给站")
        if not prep or prep.key() != self.prep.key() or not prep.supply_station:
            raise TaskError("trackless_supplies", "未确认补给站入口")
        row = next(r for r in prep.rows if r.lane == lane)
        if not button and row.supply_slot == "unknown":
            raise TaskError("trackless_supplies", "未识别补给卡槽，未点击")
        await self.game.tap(*((button.x, button.y) if button else (row.supply_x, row.y)))
        panel, _ = await self.wait(
            lambda s: supply_panel(s) if button or gallery.active_lane(s, view.lanes) else None,
            "补给站、库存与余额",
            stable=lambda p: p,
        )
        if not button and gallery.active_lane(panel, view.lanes) != lane:
            tab = gallery.tabs(panel).get(lane)
            if not tab:
                raise TaskError("trackless_supplies", "补给站开放行与准备页不一致")
            await self.game.tap(tab.x, tab.y)
            panel, _ = await self.wait(
                lambda s: gallery.active_lane(s, view.lanes) == lane, "补给目标行", stable=bool
            )
        await self.sample("supplies", panel)
        return panel

    async def _supply_page(self, view, lane, screen, bottom):
        if gallery.page_bottom(screen) == bottom:
            return screen
        await self.game.scroll(1800 if bottom else -1800, x=0.6, y=0.53)
        page, _ = await self.wait(
            lambda s: (
                supply_panel(s)
                if gallery.page_bottom(s) == bottom and gallery.active_lane(s, view.lanes) == lane
                else None
            ),
            "补给列表滚动位置和目标行",
            stable=lambda p: p,
        )
        return page

    async def _leave_supplies(self, view):
        screen = await self.observe()
        if not gallery.active_lane(screen, view.lanes) or gallery.page_bottom(screen) is None:
            raise TaskError("trackless_supplies", "补给站页面已变化，未发送返回")
        await self.game.tap(1834 / 1920, 66 / 1080)
        observed = await self.preparation()
        if observed.lanes != view.lanes or any(
            observed.lane_info(k).current != view.lane_info(k).current for k in view.lanes
        ):
            raise TaskError("trackless_party", "补给站返回后开放行或原队发生变化")
        return observed

    async def apply_supply(self, view, lane, pick, *, spent, before_submit):
        item = next((i for i in view.supplies if i.name == pick.selected), None)
        policy = self.config.policy
        old = next((i.name for i in view.supplies if i.equipped == lane), None)
        preference = self.config.lanes[lane].buff
        if (
            self.config.stop_after == "preview"
            or self.config.buff_mode != "preferences"
            or view.route != self.config.route
            or view.terminal
            or not view.supply_station
            or lane not in view.lanes
            or preference.mode == "keep"
            or pick.pause
            or pick.selected == "孤胆英雄"
            or pick.selected in preference.exclude
            or (
                preference.on_miss != "next"
                and preference.mode in {"specific", "priority"}
                and pick.selected not in [preference.selected, *preference.order]
            )
            or not policy.allow_replace
            or not item
            or item.equipped
            or item.locked
            or item.used_at
            or pick.previous != old
            or view.lane_info(lane).supply_slot != ("occupied" if old else "empty")
            or view.feathers is None
            or spent < 0
            or pick.cost < 0
            or pick.cost > min(view.feathers, policy.feather_budget - spent)
            or (item.owned and pick.cost != 0)
            or (
                not item.owned
                and (
                    not policy.exchange
                    or not pick.cost
                    or item.price != pick.cost
                    or item.currency != "幽翎羽"
                )
            )
        ):
            raise TaskError("trackless_supplies", "未授权换装、未核对占用或余额不足，未提交")
        panel = await self._open_supplies(view, lane)
        index = list(gallery.DEFINITIONS).index(item.name)
        bottom = index >= 18
        panel = await self._supply_page(view, lane, panel, bottom)
        if (
            item not in gallery.gallery_items(panel, bottom)
            or gallery.feathers(panel, view.route) != view.feathers
        ):
            raise TaskError("trackless_supplies", "补给卡片或余额已变化，未提交")
        x, y = gallery.card_center(index, bottom)
        await self.game.tap(x / 1920, y / 1080)

        def read(s):
            return gallery.detail(s, view, lane, item.name)

        fresh, detail = await self.wait(read, "补给名称、种类、价格及操作", stable=lambda d: d)
        if (
            detail.action != ("装备" if item.owned else "兑换")
            or detail.price != pick.cost
            or detail.balance != view.feathers
            or gallery.page_bottom(fresh) != bottom
            or item not in gallery.gallery_items(fresh, bottom)
        ):
            raise TaskError("trackless_supplies", "补给详情与计划不符，未提交")
        before_submit()
        await self.game.tap(*detail.position)

        # No generic confirm, no retry. Only accept a fresh, lane-specific
        # equipped badge plus the expected exact balance delta.
        def equipped(s):
            after = read(s)
            if not after or after.action != "卸下" or after.balance != view.feathers - pick.cost:
                return None
            items = gallery.gallery_items(s, bottom)
            return after if any(i.name == item.name and i.equipped == lane for i in items) else None

        _, after = await self.wait(equipped, "装备归属和羽毛实际变动", stable=lambda d: d)
        observed = await self._leave_supplies(view)
        if observed.lane_info(lane).supply_slot != "occupied":
            raise TaskError("trackless_supplies", "准备页未复核补给装备，未继续")
        items = [
            i.model_copy(update={"equipped": None})
            if i.equipped == lane
            else i.model_copy(
                update={"equipped": lane, "owned": True, "price": None, "currency": None}
            )
            if i.name == item.name
            else i
            for i in view.supplies
        ]
        return observed.model_copy(update={"supplies": items, "feathers": after.balance})

    async def _open_picker(self, lane: Lane):
        screen = await self.observe()
        current = prepared(screen)
        if not current or current.key() != self.prep.key() or self.prep.terminal:
            raise TaskError("trackless_party", "套队前页面或行数不符")
        row = next(row for row in current.rows if row.lane == lane)
        await self.game.tap(0.449, row.y)
        panel, _ = await self.wait(picker_open, "角色列表和预设编队页签")
        tab = panel.one("预设编队", PICKER)
        await self.game.tap(tab.x, tab.y)
        return row

    async def _close_picker(self):
        if not picker_open(await self.observe()):
            raise TaskError("trackless_party", "关闭编队前页签已变化")
        # The corner X closes the entire station, including the party picker.
        # A tap above the ticket closes just the list and preserves the lineup.
        await self.game.tap(1171 / 1920, 64 / 1080)

    async def _read_catalog(self, target: int | None = None):
        slots = {p.slot for p in self.presets}
        previous = None
        visited = set()
        for page in range(PRESET_PAGES):
            last = {}
            for _ in range(4):
                screen, _ = await self.wait(picker_open, "预设编队列表")
                rows = read_rows(screen, slots, previous)
                if stable_rows(last, rows):
                    break
                last = rows
                await asyncio.sleep(0.2)
            else:
                await self.sample("picker_unreadable", screen)
                if page < 2 and not previous:
                    await self.game.scroll(-1440, x=602 / 1920, y=0.50)
                    continue
                break
            if page == 0 and min(rows) > min(slots) and (target is None or target not in rows):
                await self.game.scroll(-1440, x=602 / 1920, y=0.50)
                continue
            for slot, item in rows.items():
                if slot in self.portraits and not same_party(item.faces, self.portraits[slot]):
                    raise TaskError("trackless_preset", "滚动或切换行后预设头像发生变化")
                self.portraits[slot] = item.faces
            verify_catalog(self.presets, self.portraits)
            await self.sample(f"presets_{min(rows)}_{max(rows)}", screen)
            visited.update(rows)
            if target in rows:
                return rows[target]
            if not target and self.config.team_mode == "game" and self.prep:
                # Direct mode needs identities for the actual rows only.
                info = self._read_rows(screen, self.prep)
                if all(item.current for item in info.values()):
                    break
            if visited == slots or (previous and stable_rows(previous, rows)):
                break
            previous = rows
            if page + 1 < PRESET_PAGES:
                await self.game.scroll(600, x=602 / 1920, y=0.50)
        if target is not None:
            raise TaskError("trackless_preset", f"未读清第 {target} 队的编号和四个头像")

    async def apply_preset(self, lane: Lane, slot: int, *, before_submit: Callable[[], None]):
        if self.config.stop_after == "preview":
            raise TaskError("trackless_readonly", "只读预演不能套用预设")
        if self.config.team_mode != "custom" or self.config.team(lane).mode == "keep":
            raise TaskError("trackless_readonly", "沿用原队模式禁止套用预设")
        if slot not in self.portraits:
            raise TaskError("trackless_preset", "未提前核实拟套用的预设")
        row = await self._open_picker(lane)
        item = await self._read_catalog(target=slot)
        before_submit()
        await self.game.tap(0.057, item.y / 1080)
        await self.wait(
            lambda s: (
                picker_open(s)
                and same_party(
                    portrait_strip(reference_pixels(s.frame), PARTY_X, round(row.y * 1080)),
                    item.faces,
                )
            ),
            "套用后的四个槽位",
            stable=bool,
        )
        await self._close_picker()
        return await self.preparation()

    async def start(self, expected: RealmSnapshot, *, before_submit: Callable[[], None]):
        if self.config.stop_after == "preview":
            raise TaskError("trackless_readonly", "只读预演不能开战")
        if (
            expected.stars is None
            or expected.stars == 3
            or (expected.stars and not self.config.policy.allow_record_overwrite)
        ):
            raise TaskError("trackless_record", "站点满星、旧成绩未获授权或印鉴未读清，未开战")
        self.comparison = None
        screen = await self.observe()
        current = prepared(screen)
        if not current or current.key() != self.prep.key() or current.terminal:
            raise TaskError("trackless_identity", "开战前站点或行数变化")
        info = self._read_rows(screen, current)
        if (
            current.number != expected.station
            or list(info) != expected.lanes
            or any(
                not row.current
                or row.current != expected.lane_info(lane).current
                or row.record_seconds is not None
                or row.supply_slot != expected.lane_info(lane).supply_slot
                and expected.lane_info(lane).supply_slot != "unknown"
                for lane, row in info.items()
            )
        ):
            raise TaskError("trackless_party", "开战前队伍或成绩发生变化")
        before_submit()
        await self.game.tap(*current.start, settle=1)

    async def finish(self):
        """Read fresh station marks after an explicit, speaker-bound return."""
        original, before = self.ticket, self.total
        _, signal = await self.wait(
            lambda s: record_prompt(s) or exit_npc(s),
            "成绩对比或浮游小姐与返程选项",
            timeout=16,
            result=True,
            stable=lambda item: item if isinstance(item, RecordPrompt) else item[0],
        )
        if isinstance(signal, RecordPrompt):
            await self.resolve_comparison(signal)
            _, signal = await self.wait(
                exit_npc, "浮游小姐与交互键或返程选项", timeout=16, stable=lambda item: item[0]
            )
        mode, end = signal
        if mode == "prompt":
            await self.game.press("f")
            _, end = await self.wait(
                lambda s: s.one("浮游小姐", contains=True) and s.one("结束行程"),
                "浮游小姐的结束行程",
            )
        await self.game.tap(end.x, end.y)
        advanced = set()
        for _ in range(3):
            screen = await self.observe()
            if await self.game.map_ready():
                break
            text = screen.text((0.1, 0.6, 0.8, 0.37))
            prompt = next((line for line in ("上车吧", "我们回去") if line in text), None)
            if "浮游小姐" not in text or not prompt or prompt in advanced:
                break
            advanced.add(prompt)
            await self.game.press("Space")
        await self.wait_world()
        await self.enter(returning=True)
        actual = await self.select(original.number, read_only=True)
        if (
            not actual
            or actual.number != original.number
            or actual.stars < original.stars
            or (
                self.comparison
                and actual.stars != max(self.comparison.original, self.comparison.result)
            )
            or before[1] != self.total[1]
            or self.total[0] - before[0] != actual.stars - original.stars
        ):
            raise TaskError("trackless_score", "本站新增印鉴与路线票头变化不符，保留待核对回执")
        await self.leave_map()
        return actual.stars

    async def resolve_comparison(self, prompt: RecordPrompt):
        """With opt-in, keep only strictly better marks at the original station."""
        if (
            self.config.stop_after == "preview"
            or not self.config.policy.allow_record_overwrite
            or not self.ticket
            or self.comparison
            or prompt.route != self.route_name
            or prompt.station != self.ticket.number
            or not 0 < prompt.original < 3
            or prompt.original != self.ticket.stars
            or (self.config.route == "limited" and (self.expires_at or 0) <= time.time())
        ):
            raise TaskError("trackless_record", "覆盖提示未授权或与入站记录不符，未点击任何按钮")
        self.comparison = prompt
        point = prompt.confirm if prompt.result > prompt.original else prompt.cancel
        await self.game.tap(*point, settle=0.8)

    async def leave_map(self):
        screen = await self.observe()
        if self.guide_only:
            card = guide_card(screen, self.config.route)
            if not card or (card.total, card.season) != (self.total, self.season):
                raise TaskError("trackless_exit", "关闭指南前环线信息变化")
        elif map_total(screen) != self.total or self._route(screen)[0] != self.route_name:
            raise TaskError("trackless_exit", "离开前未核对路线图")
        await self.game.tap(0.958, 0.055)
        await self.wait_world()
