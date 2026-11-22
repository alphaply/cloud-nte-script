"""Bounded recovery of a recognized pause dialog; unknown overlays receive no input."""

from dataclasses import dataclass

from cloud_nte.game.common.account_guard import stop_if_account_in_use
from cloud_nte.game.common.visual import normalized_text
from cloud_nte.runtime.browser import TaskError


@dataclass
class CombatResume:
    missing_since: float | None = None
    next_check: float = 0
    seen_battle: bool = False
    dialog_seen: bool = False
    dialog_kind: str | None = None
    attempts: int = 0
    confirmed: int = 0
    pending_at: float | None = None
    last_frame: float | None = None
    normal_frames: int = 0
    continue_combat: bool = False

    async def update(self, game, tiles, hud, gate, now):
        if gate and tiles and hud and hud.active_slot and hud.health_ratio is not None:
            self.seen_battle = True
            self.missing_since = None
            self.dialog_seen = False
            self.dialog_kind = None
            if self.pending_at is not None and tiles.captured_at > self.pending_at:
                if tiles.frame_id != self.last_frame:
                    self.last_frame = tiles.frame_id
                    self.normal_frames += 1
                if self.normal_frames >= 2:
                    self.confirmed += 1
                    self.pending_at = None
                    game.ctx.emit(
                        {
                            "type": "combat_event",
                            "message": "连续新帧确认已返回战斗，恢复排轴",
                            "details": {"kind": "page_resumed", "attempt": self.attempts},
                        }
                    )
            return
        self.normal_frames = 0
        if not self.seen_battle:
            return
        self.missing_since = now if self.missing_since is None else self.missing_since
        if now - self.missing_since < 3 or now < self.next_check or self.attempts >= 2:
            return
        self.next_check = now + 1
        if tiles is None or now - tiles.captured_at > 0.9:
            return
        hits = await game.texts((0.2, 0.18, 0.6, 0.6), fresh=True)
        await stop_if_account_in_use(game, hits)
        # This is the already measured domain exit confirmation. Only cancel it;
        # never guess the selection/cancel key of an unfamiliar skill interface.
        heading = any(
            hit.score >= 0.9
            and hit.y < 0.57
            and normalized_text(hit.text).rstrip("？?")
            in {
                "是否退出异象空间",
                "退出挑战",
                "是否退出挑战",
                "放弃挑战",
            }
            for hit in hits
        )
        cancel = next(
            (
                hit
                for hit in hits
                if hit.score >= 0.9
                and normalized_text(hit.text) == "取消"
                and 0.2 < hit.x < 0.5
                and 0.58 < hit.y < 0.78
            ),
            None,
        )
        revive = any(
            hit.score >= 0.9 and normalized_text(hit.text) == "使用复活道具" and 0.18 < hit.y < 0.3
            for hit in hits
        )
        kind = "revive" if revive else "exit" if heading else None
        recognized = kind is not None and cancel is not None
        if not recognized or not self.dialog_seen or self.dialog_kind != kind:
            self.dialog_seen = recognized
            self.dialog_kind = kind if recognized else None
            return
        self.dialog_seen = False
        self.dialog_kind = None
        await game.browser.input.release()
        self.attempts += 1
        self.pending_at = now
        await game.tap(cancel.x, cancel.y, settle=0)
        if kind == "revive":
            game.ctx.emit(
                {
                    "type": "combat_event",
                    "message": "已取消道具复活，等待存活队员的战斗画面" if self.continue_combat else "已取消道具复活，交由传送恢复流程处理",
                    "details": {"kind": "revive_item_declined"},
                }
            )
            if self.continue_combat:
                return "revive_declined"
            await game.wait_map(timeout=5)
            raise TaskError("combat_party_down", "换人弹窗已确认队友倒下，未使用复活道具")
        game.ctx.emit(
            {
                "type": "combat_event",
                "message": "已确认退出挑战弹窗，点击取消以返回战斗",
                "details": {"kind": "page_resume_requested", "attempt": self.attempts},
            }
        )
        # The original missing-state deadline is deliberately not extended. A
        # failed click still exits via the observer's bounded failure path.
