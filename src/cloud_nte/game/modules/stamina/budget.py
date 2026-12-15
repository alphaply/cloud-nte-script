"""A conservative per-run stamina ledger; only confirmed claims advance it."""

from dataclasses import dataclass, field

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

    def affordable(self, available: int, cost: int) -> bool:
        return cost > 0 and self.spent + cost <= self.limit and available - cost >= self.reserve

    def confirm(self, before: int, after: int, cost: int, *, reward_seen: bool):
        if not self.affordable(before, cost):
            raise TaskError("stamina_budget", "本次领奖超出配置的体力预算")
        # Regeneration can coincide with a reward screen. Charge the full displayed
        # cost against our limit, even when the game regenerated a small amount.
        if not reward_seen or not max(0, cost - 8) <= before - after <= cost:
            raise TaskError("reward_debit_unconfirmed", "领奖或体力扣除尚未确认，停止重复领奖")
        self.spent += cost
        self.claims += 1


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
