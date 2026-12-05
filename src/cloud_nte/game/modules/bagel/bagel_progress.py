"""Daily Bagel actions. Commit the intention before changing the game."""

import time
from copy import deepcopy

from cloud_nte.planning.routine import RoutineConfig
from cloud_nte.runtime.browser import TaskError
from cloud_nte.web.account_activity import game_day

LIMIT = 5


def confirmed_bagel_counts(data):
    posts = data.get("posts", {}).values()
    return {
        "photos": len(data.get("photos", [])),
        "published": len(data.get("published", [])),
        "interacted": sum("confirmed" in post.values() for post in posts),
        **{action: sum(post.get(action) == "confirmed" for post in posts)
           for action in ("like", "follow", "comment")},
    }


class BagelJournal:
    def __init__(self, ctx, progress=None):
        self.ctx = ctx
        account = ctx.account_state or {}
        self.clock = RoutineConfig.model_validate(account.get("bagel_clock", {}))
        self.day = game_day(time.time(), self.clock).isoformat()
        self.data = deepcopy(
            account.get("bagel", {}).get(
                self.day,
                {
                    "photos": [],
                    "published": [],
                    "posts": {},
                    "pending": None,
                },
            )
        )
        self.started = self.counts
        self.progress = progress

    @property
    def counts(self):
        return confirmed_bagel_counts(self.data)

    @property
    def social_complete(self):
        return (
            self.counts["interacted"] == LIMIT
            and self.data["pending"] is None
            and all(
                len(post) == 3
                for post in self.data["posts"].values()
                if "confirmed" in post.values()
            )
        )

    @property
    def complete(self):
        return (
            len(self.data["photos"]) == len(self.data["published"]) == LIMIT
            and self.social_complete
        )

    async def save(self):
        if self.ctx.persist_state is None:
            raise TaskError("state_unconfirmed", "无法持久保存呗果进度")
        snapshot = deepcopy(self.data)
        await self.ctx.persist_state("bagel", self.day, snapshot)
        if self.ctx.account_state is None:
            self.ctx.account_state = {}
        self.ctx.account_state.setdefault("bagel", {})[self.day] = snapshot
        if self.progress:
            self.progress(self)

    def result(self, status, reason=""):
        from cloud_nte.game.common.results import StepResult

        counts = self.counts
        added = {k: count - self.started[k] for k, count in counts.items()}
        message = (
            f"今日照片 {counts['photos']}/5，发帖 {counts['published']}/5，互动 {counts['interacted']}/5"
            f"。本次新增赞 {added['like']}、关注 {added['follow']}、评论 {added['comment']}"
        )
        return StepResult(
            status,
            f"{message}。{reason}" if reason else message,
            self.complete,
            {
                **counts,
                "this_run": added,
                "game_date": self.day,
                "reason": reason,
                "pending": (self.data["pending"] or {}).get("kind"),
            },
        )

    async def begin(self, kind, **details):
        if self.data["pending"]:
            raise TaskError("bagel_pending", "上次操作的结果尚待核对")
        if game_day(time.time(), self.clock).isoformat() != self.day:
            raise TaskError("bagel_day_changed", "游戏日已切换，本次停在已确认的进度")
        self.data["pending"] = {"kind": kind, **details}
        await self.save()

    async def confirm(self, *, photo=None):
        pending = self.data["pending"]
        kind = pending["kind"]
        if kind == "photo":
            self.data["photos"].append(photo)
        elif kind == "publish":
            self.data["published"].append(pending["slot"])
        else:
            self.data["posts"].setdefault(pending["post"], {})[kind] = "confirmed"
        self.data["pending"] = None
        await self.save()

    async def mark_unpublished(self):
        self.data["last_unpublished"] = {**self.data["pending"], "checked_at": time.time()}
        self.data["pending"] = None
        await self.save()
