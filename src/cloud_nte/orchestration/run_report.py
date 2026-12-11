"""A run's notification uses the balances and receipts known when it ended."""

from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from cloud_nte.orchestration.tasks import TASKS
from cloud_nte.planning.plans import MODULE_LABELS

STATUS_NAMES = {
    "succeeded": "已完成",
    "partial": "部分完成",
    "failed": "失败",
    "waiting_login": "等待登录",
    "interrupted": "已中断",
    "cancelled": "已取消",
    "skipped": "已跳过",
    "unreported": "无结束回执",
    "test": "测试",
}
CARD_NAMES = {"active": "已开通", "inactive": "未开通", "expired": "已到期", "unknown": "未读取"}


def elapsed_label(value):
    try:
        total = max(0, int(float(value) + .5))
    except (TypeError, ValueError, OverflowError):
        return "未知"
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    parts = []
    if hours:
        parts.append(f"{hours} 小时")
    if minutes:
        parts.append(f"{minutes} 分")
    if seconds or not parts:
        parts.append(f"{seconds} 秒")
    return " ".join(parts)


def report_snapshot(account, run=None):
    config = (
        ((run.config_snapshot or {}).get("routine") if run else None)
        or (account.routine_config if account else {})
        or {}
    )
    try:
        zone = ZoneInfo(config.get("timezone") or "Asia/Shanghai")
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        zone = ZoneInfo("Asia/Shanghai")

    def stamp(value):
        if not isinstance(value, (int, float)):
            return None
        try:
            return datetime.fromtimestamp(value, zone).isoformat(timespec="seconds")
        except (OSError, ValueError, OverflowError):
            return None

    result = (run.result or {}) if run else {}
    started, finished = (run.started_at, run.finished_at) if run else (None, None)
    reading = (account.cloud_balance or {}) if account else {}
    observed = reading.get("observed_at")
    checked = reading.get("checked_at")
    # A pending delivery from an older installation may outlive another run's reading.
    if not stamp(observed) or (finished is not None and observed > finished):
        reading, observed = {}, None
    fresh = (
        run
        and observed is not None
        and (started or run.created_at) <= observed
        and not reading.get("refresh_error")
    )
    balance = {
        "freshness": "current" if fresh else "last_known" if observed is not None else "unknown",
        "observed_at": stamp(observed),
        "checked_at": stamp(checked)
        if finished is None or (isinstance(checked, (int, float)) and checked <= finished)
        else None,
        "free_minutes": reading.get("free_minutes"),
        "paid_minutes": reading.get("paid_minutes"),
        "membership_status": reading.get("membership_status", "unknown"),
        "membership_days": reading.get("membership_days"),
        "membership_expires_at": reading.get("membership_expires_at"),
    }
    steps = []
    for step in result.get("steps") or ():
        if not isinstance(step, dict):
            continue
        kind = step.get("step")
        steps.append(
            {
                "module_id": step.get("module_id") or kind,
                "step": kind,
                "name": step.get("name") or MODULE_LABELS.get(kind, kind),
                "status": step.get("status"),
                "message": step.get("message") or "",
                "finished_at": stamp(step.get("finished_at", step.get("recorded_at"))),
                "elapsed_seconds": step.get("elapsed_seconds"),
            }
        )
    seen = {item["module_id"] for item in steps}
    plan = ((run.config_snapshot or {}).get("plan") or {}) if run else {}
    for module in plan.get("modules") or ():
        if not isinstance(module, dict) or not module.get("kind"):
            continue
        key = module.get("id") or module["kind"]
        if module.get("enabled", True) and key not in seen:
            kind = module["kind"]
            steps.append(
                {
                    "module_id": key,
                    "step": kind,
                    "name": MODULE_LABELS.get(kind, kind),
                    "status": "unreported",
                    "message": "",
                    "finished_at": None,
                    "elapsed_seconds": None,
                }
            )
    return {
        "account": account.name if account else "全局通知",
        "task": (run.plan_name or TASKS.get(run.task_id, {}).get("name", run.task_id))
        if run
        else "测试通知",
        "run_id": run.id if run else "",
        "status": run.status if run else "test",
        "summary": result.get("message") or "",
        "timezone": zone.key,
        "started_at": stamp(started),
        "finished_at": stamp(finished),
        "elapsed_seconds": max(0, round(finished - started, 2))
        if None not in (started, finished)
        else None,
        "balance": balance,
        "steps": steps,
    }


def message_fields(account=None, run=None, *, snapshot=None):
    report = snapshot or report_snapshot(account, run)
    account_name = report["account"]
    label = STATUS_NAMES.get(report["status"], report["status"])
    title = "云异环 · " + label + " · " + " ".join(account_name.splitlines())
    lines = [f"账号：{account_name}", f"任务：{report['task']}", f"状态：{label}"]
    if report["summary"]:
        lines.append(f"结果：{report['summary']}")
    for key, caption in (("started_at", "开始时间"), ("finished_at", "结束时间")):
        if report[key]:
            lines.append(f"{caption}：{report[key].replace('T', ' ')}")
    if report["elapsed_seconds"] is not None:
        lines.append(f"耗时：{elapsed_label(report['elapsed_seconds'])}")
    balance = report["balance"]
    source = {"current": "本次采集", "last_known": "上次读数，本次未更新", "unknown": "尚无读数"}
    lines.append(
        "账户余额："
        + source[balance["freshness"]]
        + (" · " + balance["observed_at"].replace("T", " ") if balance["observed_at"] else "")
    )
    for key, caption in (("free_minutes", "免费时长"), ("paid_minutes", "付费时长")):
        minutes = balance[key]
        lines.append(
            f"{caption}："
            + (f"{minutes // 60} 小时 {minutes % 60} 分钟" if minutes is not None else "未读取")
        )
    card = CARD_NAMES.get(balance["membership_status"], "未读取")
    if balance["membership_days"] is not None:
        card += f" · 剩余 {balance['membership_days']} 天"
    if balance["membership_expires_at"]:
        card += f" · 到期时间 {balance['membership_expires_at']}"
    lines.append("畅玩卡：" + card)
    for step in report["steps"]:
        parts = [step["name"] or "模块", STATUS_NAMES.get(step["status"], "未知")]
        if step["finished_at"]:
            parts.append(step["finished_at"].replace("T", " "))
        if step["elapsed_seconds"] is not None:
            parts.append(elapsed_label(step["elapsed_seconds"]))
        if step["message"]:
            parts.append(step["message"])
        lines.append(" · ".join(parts))
    return {**report, **balance, "report": report, "title": title, "content": "\n".join(lines)}
