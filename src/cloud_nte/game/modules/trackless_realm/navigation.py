"""Bounded browser transitions. A timeout never resends the preceding input."""

import asyncio
import inspect
import re
import time
from dataclasses import dataclass
from typing import Callable

from cloud_nte.core.catalog_schema import normalize_character_name
from cloud_nte.game.common import party
from cloud_nte.game.common.targets import turn
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.game.modules.stamina.treasure import interaction_key_visible
from cloud_nte.runtime.browser import TaskError

from . import gallery
from .config import STATIONS, Lane, Route, TracklessRealmConfig
from .encounter import (
    distant_conductor,
    distant_platform,
    entry_reading,
    exit_npc,
    goal_checked,
    return_switch,
)
from .picker import (
    PARTY_X,
    focused_member,
    grid_open,
    grid_portrait,
    identify_party,
    lineup_faces,
    occupied_slots,
    original_team,
    picker_open,
    portrait_strip,
    profile_open,
    read_rows,
    same_party,
    stable_rows,
    verify_catalog,
)
from .snapshot import Preset, RealmSnapshot
from .supplies import supply_refusal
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
    comparison_dialog,
    focused_terminal_lane,
    formation_rows,
    lane_info,
    reference_pixels,
    route_label,
    route_period,
    scan,
    station_number,
    supply_items,
    ticket_thumb,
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
        name
        for h in screen.hits
        if 0.09 < h.x < 0.24 and 0.13 < h.y < 0.2 and "环线" in h.text
        if (name := route_label(screen.frame, h))
    ]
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
    current: int | None
    total: tuple[int, int] | None
    season: str
    expires_at: int | None
    button: tuple[float, float] | None

    def key(self):
        return self.name, bool(self.button)


def guide_card(screen: Scan, route: Route, *, now=None) -> GuideCard | None:
    """The countdown and travel button distinguish the limited card. Totals are optional."""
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
    pos = (
        re.fullmatch(rf"当前站序(\d{{1,2}})/{limit}", normalized_text(ordinal.text))
        if ordinal
        else None
    )
    marks = ticket_total(stamps.text) if stamps else None
    if marks and marks[1] != 3 * limit:
        marks = None
    season, expires_at = route_period(name, timer, now)
    button = screen.one("前往", (TRAVEL[0], row.y + 0.025, TRAVEL[2], 0.055))
    point = (button.x, button.y) if button and button.score >= 0.90 else None
    return GuideCard(name, int(pos[1]) if pos else None, marks, season, expires_at, point)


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
        self.extra_faces = []
        self.route_name = None
        self.season = None
        self.expires_at = None
        self.ticket: Ticket | None = None
        self.prep: Preparation | None = None
        self.total = None
        self.last_frame = None
        self.world_verified = False
        self.collect_samples = False
        self.retest_full_star = False
        self.guide_only = False
        self.protected: dict[int, int] = {}
        self.comparison: RecordPrompt | None = None
        self.comparison_saved = False
        self.terminal_lane: Lane | None = None
        self.original_seconds: int | None = None
        self.settlement_seconds: int | None = None
        self.submitted_supply = None
        self.equip_sent = False

    async def sample(self, label: str, screen: Scan):
        # Only an explicit inspection command may retain a full, local calibration frame.
        if self.collect_samples:
            await self.game.capture_evidence(
                "trackless_" + label, frame=screen.frame, required=True
            )

    async def observe(self, *, result=False):
        # Re-read an occasional duplicate without replaying the previous input.
        for retry in (False, True):
            try:
                screen = await scan(self.game, result=True) if result else await scan(self.game)
                if self.last_frame is not None and screen.evidence_id() <= self.last_frame:
                    raise TaskError("trackless_stale", "视频帧重复或已换流，未继续")
                self.last_frame = screen.evidence_id()
                return screen
            except TaskError as exc:
                if retry or exc.code != "trackless_stale":
                    raise
                await asyncio.sleep(0.18)

    async def wait(self, detect, description, *, timeout=9, stable=None, result=False):
        previous = None
        deadline = time.monotonic() + timeout
        while True:
            screen = await self.observe(result=True) if result else await self.observe()
            value = detect(screen)
            if inspect.isawaitable(value):
                value = await value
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
                await self._preset_name(index, name)
                for index, name in enumerate(observed["members"])
            ]
            if observed["slot"] == slot and len(members) == len(set(members)) == 4:
                self.presets.append(Preset(slot=slot, members=members))
        await party.focus_preset(self.game, active.slot)
        if not await party.wait_panel(self.game, slot=active.slot, active=True):
            raise TaskError("trackless_party", "原始预设启用状态变化，未关闭编队")
        await self.game.press("Escape")
        await self.wait_world()

    async def _preset_name(self, index, name):
        key = normalize_character_name(name)
        if key in self.aliases:
            return self.aliases[key]
        if not self.aliases or not re.fullmatch(r"[\u4e00-\u9fff]{2,8}", key):
            return name
        # The world preset and the character sheet can both misread 曳 as
        # 鬼. Re-crop only the same slot on the current verified panel.
        left, right = party.PARTY_COLUMNS[index]
        hits = await self.game.texts((left + 0.03, 0.65, right - left - 0.08, 0.095))
        resolved = {
            self.aliases[other]
            for h in hits
            if left < h.x < right
            and 0.70 < h.y < 0.75
            and h.score >= 0.93
            and (other := normalize_character_name(h.text)) in self.aliases
            and len(key) == len(other)
            and sum(a != b for a, b in zip(key, other)) == 1
        }
        return resolved.pop() if len(resolved) == 1 else name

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
            # Immediately after an automatic defeat return, F1 can still be
            # animating. Re-select this non-toggle tab once, only if two fresh
            # frames both show the unchanged activity page.
            remaining_reads = 2

            async def railway_tab(current):
                nonlocal remaining_reads
                if not current.one("探索指南", GUIDE):
                    return None
                if tab := current.one("轨外之境", RAIL_TAB):
                    return tab
                if remaining_reads and current.one("活跃度", (0.13, 0.2, 0.19, 0.1)):
                    remaining_reads -= 1
                    if not remaining_reads:
                        await self.game.tap(0.055, 0.564)
                return None

            await self.game.tap(0.055, 0.564)
            screen, _ = await self.wait(railway_tab, "轨外之境页签")
        if not route_labels(screen):
            tab = screen.one("轨外之境", RAIL_TAB)
            await self.game.tap(tab.x, tab.y)
        screen, card = await self.wait(
            lambda s: guide_card(s, self.config.route),
            "目标环线与前往按钮",
            stable=GuideCard.key,
        )
        return screen, card

    async def enter(self, *, returning=False):
        # A missing day or hour is common on the map. Retain the better guide reading.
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
        prepare_now = self.config.team_mode == "custom" and (
            self.retest_full_star
            or train_prompt(screen)
            or (self.config.start.station and self.config.stop_after == "preview")
        )
        # Reuse the verified, unchanged world preset list within one route.
        have_presets = bool(self.presets)
        if not returning and not have_presets and prepare_now and await self.game.map_ready():
            await self._read_world_presets()
            have_presets = True
            screen = await self.observe()
        self.world_verified = False
        if train_prompt(screen):
            await self.game.press("f")
        elif not self._map(screen):
            screen, card = await self._guide(screen)
            await self.sample("routes", screen)
            self.route_name, self.season, self.expires_at = card.name, card.season, card.expires_at
            if self.config.season and self.expires_at and self.config.season != self.season:
                raise TaskError("trackless_season", "赛期与指定配置不一致")
            if (
                not returning
                and not self.retest_full_star
                and card.total
                and card.total[0] == card.total[1]
                and (not self.config.start.station or self.config.stop_after != "preview")
            ):
                self.total = card.total
                self.guide_only = True
                return
            if not card.button:
                raise TaskError("trackless_locked", "未确认本路线同行的前往按钮，请核对是否已解锁")
            if not returning and not have_presets and self.config.team_mode == "custom":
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
                lambda s: self._map(s) or train_prompt(s),
                "站台幽灵号与交互键同行或路线图",
                timeout=90,
            )
            if reached is True:
                await self.game.press("f")
        screen, total = await self.wait(self._map, "路线图与站票", timeout=15)
        name, row = self._route(screen, guided=card.name if card else None)
        self.route_name = name
        season, expiry = route_period(name, countdown(screen, row))
        if expiry or not self.season or not self.season.startswith(name):
            self.season, self.expires_at = season, expiry
        expected = STATIONS[self.config.route] * 3
        if total[1] != expected or total[0] is None:
            # If the counter is hidden, select the requested route explicitly.
            await self.game.tap(row.x, row.y)
            screen, total = await self.wait(
                lambda s: value if (value := self._map(s)) and value[1] == expected else None,
                "目标路线站票",
            )
        if self.config.season and self.expires_at and self.config.season != self.season:
            raise TaskError("trackless_season", "赛期与指定配置不一致")
        await self.sample("tickets", screen)
        self.total = total if total[0] is not None else (card and card.total) or total

    def _map(self, screen):
        if total := map_total(screen):
            return total
        if screen.one("探索指南", GUIDE) or not route_labels(screen):
            return None
        if visible_tickets(reference_pixels(screen.frame), screen.hits, self.config.route):
            return None, STATIONS[self.config.route] * 3
        return None

    def _route(self, screen, *, guided=None):
        matching = [
            (name, hit)
            for name, hit in route_labels(screen)
            if (name == "节理环线") == (self.config.route == "permanent")
            and (
                self.config.route == "permanent"
                # The matching guide card already supplied the countdown.
                or name == guided
                or re.search(r"\d+(?:天|小时|分|月|[./-])", countdown(screen, hit))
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
                return visible_tickets(
                    reference_pixels(screen.frame), screen.hits, self.config.route
                )

            screen, visible = await self.wait(
                read,
                "同一站点印鉴",
                stable=lambda rows: {n: ticket.stars for n, ticket in rows.items()},
            )
            known.update(visible)
            # In route mode the requested ticket is a lower bound. Never turn a
            # previously attempted non-full station into the next target again.
            exact = (
                read_only
                or self.retest_full_star
                or (requested and self.config.stop_after != "route")
            )
            if exact:
                number = requested
            else:
                number = None
                for n in range(requested or 1, STATIONS[self.config.route] + 1):
                    if n not in known or known[n].stars != 3:
                        number = n
                        break
                    self.protected[n] = 3
            if number is None:
                return None
            if number in visible:
                ticket = choose_station(known, self.config.route, number)
                if read_only:
                    return ticket
                if self.config.stop_after != "preview":
                    if self.retest_full_star and ticket.stars != 3:
                        raise TaskError("trackless_record", "调试重测仅允许已满星站，未开始挑战")
                    if not self.retest_full_star and ticket.stars == 3:
                        self.protected[ticket.number] = 3
                        return None
                self.ticket = ticket
                await self.sample(f"ticket_{ticket.number}", screen)
                await self.game.tap(ticket.x, ticket.y)
                return ticket
            if min(visible) < number < max(visible):
                raise TaskError("trackless_tickets", "目标站票被遮挡，停止选站")
            earlier = number < min(visible)
            thumb = ticket_thumb(reference_pixels(screen.frame))
            if thumb is not None:
                offset = min(3, min(abs(number - n) for n in visible) + 1) * 52
                target = max(360, min(780, thumb + (-offset if earlier else offset)))
                await self.game.drag((1850 / 1920, thumb / 1080), (1850 / 1920, target / 1080))
            else:
                await self.game.scroll(-600 if earlier else 360, x=0.925, y=0.6)
        raise TaskError("trackless_tickets", "未找到连续的已核实站票")

    def _read_rows(self, screen, prep):
        pixels = reference_pixels(screen.frame)
        info = {row.lane: lane_info(row, screen.hits, pixels) for row in prep.rows}
        for row in prep.rows:
            xs = (911, 1046, 1180, 1317) if row.terminal else PARTY_X
            y = round(row.y * 1080)
            if self.config.team_mode == "game":
                members = original_team(pixels, xs, y, row.lane)
                info[row.lane].occupied_slots = list(range(1, len(members) + 1))
                info[row.lane].current = members or None
                continue
            faces = lineup_faces(pixels, xs, y)
            info[row.lane].occupied_slots = (
                list(range(1, len(faces) + 1)) if faces else occupied_slots(pixels, xs, y)
            )
            if members := identify_party(faces, self.presets, self.portraits, self.extra_faces):
                info[row.lane].current = members
        return info

    async def _read_extra_faces(self, screen, prep):
        """Open only 角色 → 信息 → 角色列表. Never tap cards in the team editor."""
        entry = screen.one("角色", (0.61, 0.87, 0.18, 0.10))
        # Custom lineups can also match station-only characters missing
        # from every preset. Verify those before deciding that a swap is needed.
        if not entry or not self.aliases:
            return screen
        xs = (911, 1046, 1180, 1317) if prep.terminal else PARTY_X
        pixels = reference_pixels(screen.frame)
        missing = [
            face
            for row in prep.rows
            for face in lineup_faces(pixels, xs, round(row.y * 1080)) or []
            if not identify_party([face], self.presets, self.portraits, self.extra_faces)
        ]
        if not missing:
            return screen
        await self.game.tap(entry.x, entry.y)
        await self.wait(profile_open, "角色信息页")
        await self.game.tap(1834 / 1920, 986 / 1080)
        for page in range(5):
            grid, _ = await self.wait(grid_open, "信息页角色列表")
            for face in missing.copy():
                if not (point := grid_portrait(grid, face)):
                    continue
                await self.game.tap(point[0] / 1920, point[1] / 1080)
                grid, name = await self.wait(
                    lambda s: focused_member(s, face), "高亮角色卡与姓名", stable=lambda name: name
                )
                key = normalize_character_name(name)
                if key in self.aliases:
                    self.extra_faces.append((self.aliases[key], face))
                    # NumPy equality is pixelwise. The next match can come
                    # from a later row before an earlier face scrolls into view.
                    missing = [candidate for candidate in missing if candidate is not face]
            if not missing or page == 4:
                break
            await self.game.drag((0.20, 0.70), (0.20, 0.35))
            await asyncio.sleep(0.42)
        await self.game.tap(1834 / 1920, 63 / 1080)
        await self.wait(profile_open, "关闭信息页角色列表", stable=bool)
        after, returned = await self._close_profile()
        if returned.key() != prep.key():
            raise TaskError("trackless_identity", "查看角色后站号或开放行变化")
        return after

    async def _close_profile(self):
        # Closing the roster and the character profile share a corner. The
        # latter can ignore input while the roster animation is still ending.
        for _ in range(2):
            await self.game.tap(1834 / 1920, 63 / 1080)
            await asyncio.sleep(0.45)
            screen, page = await self.wait(
                lambda s: (
                    prepared(s) or ("profile" if profile_open(s) and not grid_open(s) else None)
                ),
                "从角色信息返回准备页",
                stable=lambda p: p if p == "profile" else p.key(),
            )
            if page != "profile":
                return screen, page
        raise TaskError("trackless_party", "角色信息仍未关闭，未继续")

    async def preparation(self) -> RealmSnapshot:
        screen, prep = await self.wait(prepared, "站号、开始挑战与开放行", stable=lambda p: p.key())
        if prep.number != self.ticket.number:
            raise TaskError("trackless_identity", "准备页站号与当前站票不符")
        first = self.prep is None
        self.prep = prep
        await self.sample(f"prepare_{prep.number}", screen)
        if first and self.presets and self.config.team_mode == "custom":
            xs = (911, 1046, 1180, 1317) if prep.terminal else PARTY_X
            pixels = reference_pixels(screen.frame)
            original = {
                row.lane: portrait_strip(pixels, xs, round(row.y * 1080)) for row in prep.rows
            }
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
                    original[row.lane], portrait_strip(pixels, xs, round(row.y * 1080))
                )
                for row in returned.rows
            ):
                raise TaskError("trackless_party", "查看预设后原队与读取前不一致")
            self.prep = prep = returned
        if self.config.team_mode == "custom" and (first or self.collect_samples):
            screen = await self._read_extra_faces(screen, prep)
        info = self._read_rows(screen, prep)
        if self.config.team_mode == "game" and any(not row.current for row in info.values()):
            screen, prep = await self.wait(prepared, "原队头像载入")
            info = self._read_rows(screen, prep)
        return RealmSnapshot(
            route=self.config.route,
            season=self.season,
            expires_at=self.expires_at,
            station=prep.number,
            stars=self.ticket.stars,
            lanes=list(info),
            info=info,
            presets=[preset.model_dump() for preset in self.presets],
            confirmed_presets=sorted(self.portraits),
            supply_station=prep.supply_station,
            terminal=prep.terminal,
        )

    async def inspect_supplies(self, view):
        if not view.supply_station or self.config.buff_mode == "skip":
            return view
        first = view.lanes[0]
        screen = await self._open_supplies(view, first)
        if gallery.tabs(screen) and gallery.page_bottom(screen) is None:
            screen = await self._supply_page(view, first, screen, False)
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
        if gallery.tabs(screen) and gallery.active_lane(screen, view.lanes) == lane:
            return screen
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
        # Welink caps a wheel burst at twelve notches. On the two-row
        # station this leaves the last price row 62 px below the viewport.
        direction = 1 if bottom else -1
        await self.game.scroll(1440 * direction, x=0.6, y=0.53)
        current = await self.observe()
        if (
            gallery.active_lane(current, view.lanes) == lane
            and gallery.page_bottom(current) != bottom
        ):
            await self.game.scroll(600 * direction, x=0.6, y=0.53)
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
        if (
            observed.lanes != view.lanes
            or self.config.team_mode == "custom"
            and any(observed.lane_info(k).current != view.lane_info(k).current for k in view.lanes)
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
            or not self.config.use_supplies([lane])
            or view.route != self.config.route
            or view.terminal
            or not view.supply_station
            or lane not in view.lanes
            or not item
            or pick.pause
            or pick.selected in preference.exclude
            or (
                preference.on_miss != "next"
                and preference.mode in {"specific", "priority"}
                and pick.selected not in [preference.selected, *preference.order]
            )
        ):
            raise TaskError("trackless_supplies", "本行补给与确认的偏好不符")
        if self.retest_full_star and old is not None:
            raise TaskError("trackless_supplies", "调试对照只使用空位，未授权换装")
        if (
            item.equipped
            or pick.previous != old
            or view.lane_info(lane).supply_slot != ("occupied" if old else "empty")
            or view.feathers is None
            or spent < 0
            or pick.cost != (0 if item.owned else item.price)
        ):
            raise TaskError("trackless_supplies", "当前补给位、价格或所属行已变化")
        if reason := supply_refusal(
            item, lane, policy, view.feathers, policy.feather_budget - spent
        ):
            raise TaskError("trackless_supplies", reason)
        # A same-session verification retry observes the previous input. New
        # runs start from the game's current ownership and balance.
        requested = (
            view.route,
            view.season,
            view.station,
            lane,
            item.name,
            view.feathers,
            pick.cost,
        )
        if self.submitted_supply and self.submitted_supply != requested:
            raise TaskError("trackless_supplies", "当前页面与刚提交的补给不同")
        if not self.submitted_supply:
            detail = await self._supply_action(view, lane, item, pick.cost)
            before_submit()
            self.submitted_supply = requested
            self.equip_sent = item.owned
            await self.game.tap(*detail.position)
        elif self.equip_sent and prepared(await self.observe()):
            # A retry can begin back on the roster if the slot icon was
            # temporarily obscured. Re-open details only, never the action.
            panel = await self._open_supplies(view, lane)
            index = list(gallery.DEFINITIONS).index(item.name)
            bottom = index >= 18
            await self._supply_page(view, lane, panel, bottom)
            x, y = gallery.card_center(index, bottom)
            await self.game.tap(x / 1920, y / 1080)

        updated = await self._verify_supply(view, lane, item, pick.cost)
        self.submitted_supply = None
        self.equip_sent = False
        return updated

    async def _supply_action(self, view, lane, item, cost):
        panel = await self._open_supplies(view, lane)
        index = list(gallery.DEFINITIONS).index(item.name)
        bottom = index >= 18
        panel = await self._supply_page(view, lane, panel, bottom)
        if (
            not gallery.matches_card(panel, bottom, item)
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
            or detail.price != cost
            or detail.balance != view.feathers
            or gallery.page_bottom(fresh) != bottom
            or not gallery.matches_card(fresh, bottom, item)
        ):
            raise TaskError("trackless_supplies", "补给详情与计划不符，未提交")
        await self.sample(f"supply_selected_{view.station}_{lane}", fresh)
        return detail

    async def _verify_supply(self, view, lane, item, cost):
        bottom = list(gallery.DEFINITIONS).index(item.name) >= 18

        def changed(s):
            after = gallery.detail(s, view, lane, item.name)
            if (
                not after
                or after.balance != view.feathers - cost
                or after.price
                or gallery.page_bottom(s) != bottom
            ):
                return None
            card = next((i for i in gallery.gallery_items(s, bottom) if i.name == item.name), None)
            if not card or not card.owned or card.locked or card.used_at:
                return None
            if after.action == "卸下" and card.equipped == lane:
                return after
            # Some versions add a purchase to inventory first. A separate
            # free equip is valid only after an exact, already settled debit.
            if not card.equipped and after.action == "装备":
                return after
            return None

        screen, after = await self.wait(changed, "装备归属和羽毛实际变动", stable=lambda d: d)
        # An exchange animation can swallow the first free 使用 tap.
        # Retry only on two fresh readings of the same unused, owned item
        # and the settled balance. Never repeat an exchange.
        for _ in range(1 if self.equip_sent else 2):
            if after.action == "卸下":
                break
            self.equip_sent = True
            await self.game.tap(*after.position, settle=1.2)
            screen, after = await self.wait(changed, "目标行的已装备标记", stable=lambda d: d)
        if after.action != "卸下":
            raise TaskError("trackless_supplies", "补给仍未使用，已保留库存")
        await self.sample(f"supply_equipped_{view.station}_{lane}", screen)
        observed = await self._leave_supplies(view)
        if observed.lane_info(lane).supply_slot != "occupied" or any(
            observed.lane_info(k).supply_slot != view.lane_info(k).supply_slot
            for k in view.lanes
            if k != lane
        ):
            raise TaskError(
                "trackless_supplies", "准备页未复核目标行装备或其他行补给发生变化，未继续"
            )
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
        if not current or current.key() != self.prep.key():
            raise TaskError("trackless_party", "套队前页面或行数不符")
        row = next(row for row in current.rows if row.lane == lane)
        await self.game.tap(1398 / 1920 if current.terminal else 0.449, row.y)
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
                    portrait_strip(
                        reference_pixels(s.frame),
                        (911, 1046, 1180, 1317) if row.terminal else PARTY_X,
                        round(row.y * 1080),
                    ),
                    item.faces,
                )
            ),
            "套用后的四个槽位",
            stable=bool,
        )
        await self._close_picker()
        return await self.preparation()

    async def reopen_terminal(self, expected: RealmSnapshot, *, first_clear: Lane | None = None):
        """Each terminal lane starts back at the station after the previous exit."""
        self.prep = None
        await self.enter()
        ticket = await self.select(expected.station)
        if not ticket or ticket.number != expected.station:
            raise TaskError("trackless_score", "终点站换线前未找到本站")
        current = await self.preparation()
        if not current.terminal or current.lanes != expected.lanes:
            raise TaskError("trackless_lane", "终点站换线前开放行变化")
        if self.config.team_mode == "custom" and any(
            current.lane_info(k).current != expected.lane_info(k).current for k in current.lanes
        ):
            raise TaskError("trackless_party", "切换行线前自定义阵容发生变化")
        return current

    async def _select_terminal_lane(self, current, expected, lane):
        # Tapping the blank strip selects the lane. Closing the picker would
        # deselect the lane. The silver strip is distinct from the pink hover.
        row = next(row for row in current.rows if row.lane == lane)
        await self.game.tap(1398 / 1920, row.y)

        def selected(screen):
            if not picker_open(screen):
                return None
            pixels = reference_pixels(screen.frame)
            rows = formation_rows(pixels, screen.hits)
            start = screen.one("开始挑战", PREP_START, contains=True)
            if start and focused_terminal_lane(pixels, rows) == lane:
                return start.x, start.y
            return None

        screen, start = await self.wait(selected, "终点站选中的线路与开始挑战")
        await self.sample(f"selected_{expected.station}_{lane}", screen)
        return start

    async def start(
        self,
        expected: RealmSnapshot,
        *,
        before_submit: Callable[[], None],
        lane: Lane | None = None,
    ):
        if self.config.stop_after == "preview":
            raise TaskError("trackless_readonly", "只读预演不能开战")
        if expected.stars is None or (expected.stars == 3) != self.retest_full_star:
            raise TaskError("trackless_record", "印鉴未读清或不符合本次挑战范围，未开战")
        self.comparison = None
        self.comparison_saved = False
        self.settlement_seconds = None
        current = self.prep
        if self.config.team_mode == "custom" or current is None:
            screen, current = await self.wait(prepared, "开始挑战与队伍")
            self._verify_lineup(screen, current, expected)
        start = current.start
        self.terminal_lane = (lane or expected.lanes[0]) if current.terminal else None
        self.original_seconds = None
        if self.terminal_lane:
            self.original_seconds = expected.lane_info(self.terminal_lane).record_seconds
            start = await self._select_terminal_lane(current, expected, self.terminal_lane)
        before_submit()
        await self.game.tap(*start, settle=1)

    def _verify_lineup(self, screen, current, expected):
        if self.config.team_mode == "game":
            return
        info = self._read_rows(screen, current)
        if (
            current.number != expected.station
            or list(info) != expected.lanes
            or any(
                not row.current
                or row.current != expected.lane_info(lane).current
                or row.record_seconds != expected.lane_info(lane).record_seconds
                or row.supply_slot != expected.lane_info(lane).supply_slot
                and expected.lane_info(lane).supply_slot != "unknown"
                for lane, row in info.items()
            )
        ):
            raise TaskError("trackless_party", "开战前队伍或成绩发生变化")

    async def return_after_defeat(self):
        """Let the game's exit timer elapse. Never press restart or reset."""

        async def returned(screen):
            return "map" if self._map(screen) else "world" if await self.game.map_ready() else None

        screen, destination = await self.wait(returned, "战败倒计时自动返程", timeout=52)
        await self.sample(f"defeat_return_{self.ticket.number}", screen)
        if destination == "world":
            self.world_verified = True
        else:
            await self.leave_map()

    async def _settled_hud(self, screen):
        return await entry_reading(
            self.game,
            screen,
            bool(self.prep and len(self.prep.rows) == 1),
            self.ticket.number if self.prep and self.prep.terminal else None,
            station=self.ticket.number,
        )

    async def finish(self):
        """Read fresh station marks after an explicit, speaker-bound return."""
        original = self.ticket
        signal = None
        if not self.comparison:
            screen, signal = await self.wait(
                lambda s: (
                    comparison_dialog(s)
                    or exit_npc(s)
                    or (
                        ("cleared", None)
                        if self.original_seconds is None
                        and original.stars == 0
                        and (
                            goal_checked(s)
                            or self.terminal_lane
                            and distant_conductor(reference_pixels(s.frame)) is not None
                        )
                        else None
                    )
                ),
                "成绩对比或浮游小姐与返程选项",
                timeout=20,
                result=True,
                stable=lambda item: "comparison" if isinstance(item, RecordPrompt) else item[0],
            )
            suffix = f"_{self.terminal_lane}" if self.terminal_lane else ""
            await self.sample(f"result_{original.number}{suffix}", screen)
            if isinstance(signal, RecordPrompt):
                await self.resolve_comparison(signal)
        if signal is None or isinstance(signal, RecordPrompt) or signal[0] == "cleared":
            screen, signal = await self._find_return()
        mode, end = signal
        if mode in {"prompt", "attendant"}:
            # The post-comparison arena freezes at the result time; the last
            # in-combat sample can be a second or two earlier.
            timer = await self._settled_hud(screen)
            if (
                timer
                and timer.station == original.number
                and timer.wave[0] == timer.wave[1]
                and (not self.terminal_lane or timer.lane == self.terminal_lane)
            ):
                self.settlement_seconds = timer.seconds
                await self.sample(f"settled_{original.number}", screen)
        if mode != "map":
            try:
                await self._exit_with_npc(mode, end)
            except TaskError as exc:
                if exc.code not in {"trackless_unconfirmed", "trackless_exit"}:
                    raise
                # A lingering skill can carry the character away between the
                # prompt and F. Reacquire from the arena, never repeat scoring.
                if not await self._end_lingering_skill():
                    raise
                _, (mode, end) = await self._find_return()
                if mode != "map":
                    await self._exit_with_npc(mode, end)
        # The comparison already tells us the retained ordinary grade. Avoid
        # opening F1 and paging through the old ticket again on every return.
        if self.comparison and (not self.terminal_lane or original.stars == 3):
            if mode == "map":
                await self.leave_map()
            return self.comparison.result if self.comparison_saved else original.stars
        await self.enter(returning=True)
        actual = await self.select(original.number, read_only=True)
        await self.leave_map()
        return actual.stars if actual else original.stars

    async def _end_lingering_skill(self):
        screen = await self.observe()
        if not goal_checked(screen):
            return False
        await self.game.browser.input.release()
        if slot := return_switch(reference_pixels(screen.frame)):
            await self.game.press(str(slot), settle=0.7)
        return True

    async def _find_return(self):
        """Cancelling can leave the conductor behind the camera in a cleared arena."""

        async def detect(screen):
            if self._map(screen):
                return "map", None
            if npc := exit_npc(screen):
                return npc
            if self.settlement_seconds is not None:
                return "cleared", None
            hud = await self._settled_hud(screen)
            if (
                hud
                and hud.station == self.ticket.number
                and hud.wave[0] == hud.wave[1]
                and (not self.terminal_lane or hud.lane == self.terminal_lane)
            ):
                return "cleared", hud
            return None

        located = False
        for step in range(30):
            screen, signal = await self.wait(
                detect,
                "返回路线图或浮游小姐的返程选项",
                timeout=12,
                stable=(lambda item: item if item[0] == "cleared" else item[0])
                if self.settlement_seconds is None
                else None,
            )
            if signal[0] != "cleared":
                return screen, signal
            if step == 0 and signal[1]:
                self.settlement_seconds = signal[1].seconds
                await self.sample(f"settled_{self.ticket.number}", screen)
            if step == 0 and goal_checked(screen):
                # A skill can leave the camera aimed at the grass. Recenter
                # once in the cleared arena, clear of combat inputs.
                await self.game.tap(0.5, 0.5, button="middle", settle=0.35)
                continue
            pixels = reference_pixels(screen.frame)
            locator = distant_conductor(pixels) or distant_platform(pixels)
            if locator is not None:
                # An edge arrow is off screen. Turn toward it before walking.
                distance = (locator - 0.5) * 1920
                if abs(distance) > 560:
                    await turn(self.game, 120 if distance > 0 else -120, bursts=4)
                elif abs(distance) > 54:
                    await turn(
                        self.game,
                        max(-120, min(120, distance * 0.4)),
                        bursts=2 if abs(distance) > 310 else 1,
                    )
                if abs(distance) < 285:
                    await self.game.browser.input.hold("w", 1.7)
                located = True
            elif located:
                # One compressed frame can lose the small icon while walking.
                located = False
                continue
            else:
                await turn(self.game, 120, bursts=4)
            await asyncio.sleep(0.3)
        raise TaskError("trackless_exit", "结算后未找到乘务员，停在清场画面")

    async def _exit_with_npc(self, mode, end):
        # Cancelling a comparison leaves the character where combat ended.
        # The conductor may spawn a few metres off to either side.
        for _ in range(14):
            if mode != "attendant":
                break
            if abs(end.x - 0.5) > 0.13:
                await self.game.browser.input.hold("a" if end.x < 0.5 else "d", 0.36)
            else:
                await self.game.browser.input.hold(
                    "w", 0.7 if end.y < 0.27 or end.width < 0.085 else 0.38
                )
            await asyncio.sleep(0.28)
            _, (mode, end) = await self.wait(exit_npc, "浮游小姐与返程交互", timeout=7)
        if mode == "attendant":
            raise TaskError("trackless_exit", "已找到乘务员，尚未出现交互提示")
        if mode == "prompt":
            await self.game.press("f")
            _, end = await self.wait(
                lambda s: pair[1] if (pair := exit_npc(s)) and pair[0] == "dialog" else None,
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

    async def resolve_comparison(self, prompt: RecordPrompt):
        """Save only an unambiguous increase. Every other comparison can be dismissed."""
        if self.config.stop_after == "preview" or self.comparison:
            return
        self.comparison = prompt
        self.comparison_saved = bool(
            not self.retest_full_star
            and self.ticket
            and self.ticket.stars < 3
            and prompt.confirm
            and prompt.station == self.ticket.number
            and prompt.route == self.route_name
            and prompt.lane == self.terminal_lane
            and prompt.original is not None
            and prompt.result is not None
            and 0 <= prompt.original < prompt.result <= 3
        )
        point = prompt.confirm if self.comparison_saved else prompt.cancel
        await self.game.tap(*point, settle=0.8)

    async def leave_map(self):
        if self.world_verified:
            return
        await self.wait(
            lambda s: s.one("探索指南", GUIDE) if self.guide_only else self._map(s),
            "指南或路线图",
        )
        await self.game.tap(0.958, 0.055)
        await self.wait_world()
