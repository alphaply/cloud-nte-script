"""Confirmed unavailable targets are skipped once per run, across daily and weekly steps."""

from cloud_nte.game.common.visual import normalized_text
from cloud_nte.runtime.browser import TaskError


def target_key(target):
    return (
        target.category,
        normalized_text(target.target_name) if target.target_name else f"stage:{target.stage}",
    )


def unavailable_targets(game):
    if not hasattr(game, "unavailable_targets"):
        game.unavailable_targets = {}
    return game.unavailable_targets


def can_skip(error):
    return (
        error.status != "waiting_login"
        and error.code in {"domain_locked", "domain_unavailable", "weekly_match_timeout"}
        and error.details.get("safe_to_skip") is True
        and not error.details.get("confirmed_claim")
    )


async def remember_unavailable(game, target, error):
    if not can_skip(error):
        raise error
    # A known lock is not permission to click through an unknown scene. Recovery
    # must succeed before trying any other target or continuing the daily steps.
    try:
        await game.ensure_map()
    except TaskError as recovery_error:
        if recovery_error.status == "waiting_login" or recovery_error.code in {
            "no_video",
            "video_layout_unstable",
            "video_stalled",
            "network_offline",
            "provider_network_error",
            "account_mismatch",
        }:
            raise
        raise TaskError(
            "domain_exit_unconfirmed",
            "目标不可用，但未确认返回大世界，停止本账号",
            details={"original_code": error.code, "target_name": target.target_name},
        ) from recovery_error
    item = {
        "category": target.category,
        "target_name": target.target_name or f"列表第 {target.stage} 项",
        "stage": target.stage,
        "code": error.code,
        "reason": error.message,
        "observed_text": error.details.get("observed_text"),
    }
    unavailable_targets(game)[target_key(target)] = item
    game.ctx.log(f"跳过 {item['target_name']}：{error.message}；本次运行不再尝试此目标")
    game.ctx.emit({"type": "target_skipped", "details": item})
    return item


def record_fallback(game, source, destination, fallbacks):
    item = {"from": source, "to": destination, "reason": "剩余目标均已确认不可用"}
    fallbacks.append(item)
    labels = {
        "cultivation": "培养计划",
        "weekday": "星期安排",
        "default": "默认副本",
        "weekly": "周本配置",
    }
    game.ctx.log(f"{labels[source]}剩余目标不可用，按配置回退到{labels[destination]}")
    game.ctx.emit({"type": "plan_fallback", "details": item})
