"""Bounded recovery of a recognized pause dialog; unknown overlays receive no input."""

from dataclasses import dataclass

from cloud_nte.game.visual import normalized_text


@dataclass
class CombatResume:
    missing_since: float | None = None
    next_check: float = 0
    seen_battle: bool = False
    dialog_seen: bool = False
    attempts: int = 0
    confirmed: int = 0
    pending_at: float | None = None
    last_frame: float | None = None
    normal_frames: int = 0

    async def update(self, game, tiles, hud, gate, now):
        if gate and tiles and hud and hud.active_slot and hud.health_ratio is not None:
            self.seen_battle = True
            self.missing_since = None
            self.dialog_seen = False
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
        hits = await game.texts((0.2, 0.25, 0.6, 0.5), fresh=True)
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
                and 0.58 < hit.y < 0.75
            ),
            None,
        )
        recognized = heading and cancel is not None
        if not recognized or not self.dialog_seen:
            self.dialog_seen = recognized
            return
        self.dialog_seen = False
        await game.browser.input.release()
        self.attempts += 1
        self.pending_at = now
        await game.tap(cancel.x, cancel.y, settle=0)
        game.ctx.emit(
            {
                "type": "combat_event",
                "message": "已确认退出挑战弹窗，点击取消以返回战斗",
                "details": {"kind": "page_resume_requested", "attempt": self.attempts},
            }
        )
        # The original missing-state deadline is deliberately not extended. A
        # failed click still exits via the observer's bounded failure path.
