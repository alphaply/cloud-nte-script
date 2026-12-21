"""Daily Bagel actions. Commit the intention before changing the game."""

import time
from copy import deepcopy

from cloud_nte.planning.routine import BagelConfig, RoutineConfig
from cloud_nte.runtime.browser import TaskError
from cloud_nte.web.account_activity import game_day

LIMIT = 5
ACTION_LABELS = {"like": "点赞", "favorite": "收藏", "follow": "关注", "comment": "评论"}


def configured_actions(config=None):
    config = config or BagelConfig()
    return tuple(kind for kind in ACTION_LABELS if getattr(config, kind))


SOCIAL_ACTIONS = configured_actions()


def confirmed_bagel_counts(data):
    # A previously filled heart or star is skipped, but does not prove we
    # submitted it today. Old follow entries never represent favorites.
    posts = data.get("posts", {}).values()
    return {
        "photos": len(data.get("photos", [])),
        "published": len(data.get("published", [])),
        "interacted": sum("confirmed" in post.values() for post in posts),
        **{kind: sum(post.get(kind) == "confirmed" for post in posts) for kind in ACTION_LABELS},
    }


class BagelJournal:
    def __init__(self, ctx, progress=None, actions=SOCIAL_ACTIONS):
        self.ctx = ctx
        self.actions = tuple(dict.fromkeys(actions))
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
    def active_intents(self):
        return {
            number: intent for number, intent in self.data.get("unverified_social", {}).items()
            if intent["kind"] in self.actions
        }

    @property
    def social_complete(self):
        pending = self.data["pending"]
        if pending and (pending["kind"] not in ACTION_LABELS or pending["kind"] in self.actions):
            return False
        counts = self.counts
        return not self.active_intents and all(counts[k] >= LIMIT for k in self.actions)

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
        action_labels = ACTION_LABELS.items()
        action_text = "、".join(f"{label} {counts[key]}/5" for key, label in action_labels if key in self.actions)
        added_text = "、".join(f"{label} {added[key]}" for key, label in action_labels if key in self.actions)
        action_text = action_text or "未启用互动"
        added_text = added_text or "无"
        message = (
            f"今日照片 {counts['photos']}/5，发帖 {counts['published']}/5，已互动 {counts['interacted']} 帖"
            f"，{action_text}。本次新增{added_text}"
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
                "unverified_social": len(self.data.get("unverified_social", {})),
            },
        )

    def needs_social(self, kind):
        if kind not in self.actions:
            return False
        reserved = sum(item["kind"] == kind for item in self.data.get("unverified_social", {}).values())
        return self.counts[kind] + reserved < LIMIT

    @property
    def social_reserved(self):
        """Pending submissions occupy slots but never count as confirmed."""
        return not any(self.needs_social(kind) for kind in self.actions)

    async def defer_social(self):
        pending = self.data["pending"]
        if pending and pending["kind"] in ACTION_LABELS:
            self.data.setdefault("unverified_social", {})[pending["post"]] = pending
            self.data["pending"] = None
            await self.save()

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
            photos = self.data["photos"]
            slot = pending.get("slot", len(photos))
            if slot == len(photos):
                photos.append(photo)
            else:
                photos[slot] = photo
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
