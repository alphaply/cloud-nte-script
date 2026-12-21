"""Daily Bagel actions. Commit the intention before changing the game."""

import time
from copy import deepcopy

from cloud_nte.planning.routine import RoutineConfig
from cloud_nte.runtime.browser import TaskError
from cloud_nte.web.account_activity import game_day

LIMIT = 5
SOCIAL_ACTIONS = ("like", "favorite")
LEGACY_SOCIAL_ACTIONS = ("like", "favorite", "follow", "comment")


def _confirmed(value):
    return value in {"confirmed", "already"}


def _favorite_confirmed(post):
    # Older journals called the second interaction "follow".  Treat an
    # already verified legacy action as a completed favorite so upgrading the
    # module never repeats an interaction on the same post.
    return _confirmed(post.get("favorite")) or _confirmed(post.get("follow"))


def confirmed_bagel_counts(data):
    posts = data.get("posts", {}).values()
    return {
        "photos": len(data.get("photos", [])),
        "published": len(data.get("published", [])),
        "interacted": sum(any(_confirmed(post.get(action)) for action in SOCIAL_ACTIONS)
                           or _confirmed(post.get("follow")) for post in posts),
        "like": sum(_confirmed(post.get("like")) for post in posts),
        "favorite": sum(_favorite_confirmed(post) for post in posts),
        # Keep legacy counters in reports for journals created before the
        # favorite action was introduced.
        "follow": sum(_confirmed(post.get("follow")) for post in posts),
        "comment": sum(_confirmed(post.get("comment")) for post in posts),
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
    def social_complete(self):
        counts = self.counts
        return (not self.data.get("unverified_social") and self.data["pending"] is None
                and all(counts[k] >= LIMIT for k in self.actions))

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
        action_labels = [("like", "点赞"), ("favorite", "收藏")]
        action_labels += [("follow", "关注"), ("comment", "评论")]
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
            # Compatibility for callers recovering an old pending follow or
            # comment.  New runs never schedule these actions.
            if kind not in LEGACY_SOCIAL_ACTIONS:
                return False
            key = "like" if kind == "like" else kind
            return self.counts.get(key, 0) < LIMIT
        reserved = sum(item["kind"] == kind for item in self.data.get("unverified_social", {}).values())
        return self.counts[kind] + reserved < LIMIT

    @property
    def social_reserved(self):
        """Pending submissions occupy slots but never count as confirmed."""
        return not any(self.needs_social(kind) for kind in self.actions)

    async def defer_social(self):
        pending = self.data["pending"]
        if pending and pending["kind"] in LEGACY_SOCIAL_ACTIONS:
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
