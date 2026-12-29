"""A conservative per-run stamina ledger; only confirmed claims advance it."""

import time
from dataclasses import dataclass, field

from cloud_nte.core.stamina import (
    DEFAULT_STAMINA_CAPACITY,
    stamina_debit_matches,
    stamina_recovery_info,
)
from cloud_nte.runtime.browser import TaskError


@dataclass
class StaminaLedger:
    limit: int
    reserve: int
    spent: int = 0
    claims: int = 0
    weekly_claims: int = 0
    receipts: list[dict] = field(default_factory=list)

    prefer_double_claim: bool = True
    desired_portions: int = 2
    planned_portions: int = 0

    current_stamina: int | None = None
    capacity: int | None = None
    observed_at: float | None = None
    initial_available: int | None = None

    def observe(self, value, capacity=None):
        self.current_stamina = value
        self.capacity = capacity or self.capacity or DEFAULT_STAMINA_CAPACITY
        self.observed_at = time.time()
        if self.initial_available is None:
            self.initial_available = self.spent + max(0, value - self.reserve)

    def portions(self, cost):
        """A later regeneration may not expand the entrance budget."""
        ceiling = self.limit
        if self.initial_available is not None:
            ceiling = min(ceiling, self.initial_available)
        remaining = ceiling - self.spent
        if self.current_stamina is not None:
            remaining = min(remaining, self.current_stamina - self.reserve)
        return max(0, remaining // cost) if cost > 0 else 0

    def affordable(self, available: int, cost: int) -> bool:
        return self.portions(cost) > 0 and available - cost >= self.reserve

    def confirm(self, before: int, after: int, cost: int, *, reward_seen: bool):
        return self.confirm_claim(before, cost, reward_seen=reward_seen, after=after)

    def confirm_claim(self, before, cost, *, reward_seen: bool, after: int | None = None):
        if not self.affordable(before, cost):
            raise TaskError("stamina_budget", "本次领奖超出配置的体力预算")
        # Regeneration can coincide with a reward screen. Charge the full displayed
        # cost against our limit, even when the game regenerated a small amount.
        if after is None:
            after = max(0, before - cost)
        if reward_seen is not True or not stamina_debit_matches(before, after, cost):
            raise TaskError("reward_debit_unconfirmed", "领奖或体力扣除尚未确认，停止重复领奖")
        self.observe(before)
        self.spent += cost
        self.claims += 1
        self.observe(after)
        return after

    def summary(self, config):
        info = stamina_recovery_info(self.current_stamina, self.capacity, self.observed_at, config.timezone)
        if not info:
            return "", {}
        recovery = "已回满" if not info["recovery_seconds"] else f"距离回满 {info['label']}"
        message = f"，本性像素 {info['value']} / {info['capacity']}，{recovery}"
        return message, {
            "stamina_after": info["value"], "stamina_capacity": info["capacity"],
            "stamina_observed_at": self.observed_at,
            "stamina_recovery_seconds": info["recovery_seconds"], "stamina_full_at": info["full_at"],
        }

    def record_reward(self, game, before, cost, capacity, *, after=None):
        from cloud_nte.web.account_activity import observe_resource

        value = self.confirm_claim(before, cost, reward_seen=True, after=after)
        self.capacity = capacity or self.capacity
        observe_resource(game, "stamina", value, self.capacity, "stamina_claim_deducted")
        return value


async def settlement_balance(game, info, cost, region, read_stamina):
    """Only called after the reward popup confirms the submission."""
    try:
        return await read_stamina(game, region)
    except TaskError as error:
        if error.code != "stamina_unreadable":
            raise
        game.ctx.log("已获得道具，结算体力未读清，按本次费用估算余额")
        return max(0, info["stamina"] - cost), info.get("capacity")


def run_ledger(game, config) -> StaminaLedger:
    """Daily stamina and weekly steps share the same account run's upper limit."""
    if getattr(getattr(game, "ctx", None), "hunter_claim_submission", None):
        raise TaskError("hunter_claim_pending", "收容结果尚未核对，停止后续体力与周本消费")
    ctx = getattr(game, "ctx", None)
    if getattr(ctx, "pending_reward", None) or (getattr(ctx, "account_state", None) or {}).get("pending_reward"):
        raise TaskError("reward_pending", "上一笔领奖结果尚未核对，停止后续体力与周本消费")
    ledger = getattr(game, "stamina_ledger", None)
    if ledger is None:
        ledger = StaminaLedger(config.stamina_budget, config.stamina_reserve)
        game.stamina_ledger = ledger
    return ledger
