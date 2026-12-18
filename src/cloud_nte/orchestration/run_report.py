"""A run's notification uses the balances and receipts known when it ended."""

from datetime import datetime
from html import escape
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from cloud_nte.core.stamina import STAMINA_REGEN_SECONDS as STAMINA_REGEN_SECONDS
from cloud_nte.core.stamina import stamina_recovery_info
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
        total = max(0, int(float(value) + 0.5))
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


def _stamina_snapshot(account_state, result, finished, zone):
    latest = None

    def consider(value, capacity, at):
        nonlocal latest
        if not isinstance(at, (float, int)) or (finished is not None and at > finished):
            return
        if latest and at < latest["observed_at"]:
            return
        info = stamina_recovery_info(value, capacity, at, zone)
        if info and info["full_at"]:
            latest = info

    for state in (account_state, result.get("account_state")):
        if not isinstance(state, dict):
            continue
        resources = state.get("resources", state)
        if isinstance(resources, list):
            resources = {r.get("resource"): r for r in resources if isinstance(r, dict)}
        reading = resources.get("stamina") if isinstance(resources, dict) else None
        if isinstance(reading, dict):
            consider(reading.get("value"), reading.get("capacity"), reading.get("observed_at"))
    spent = 0
    for step in result.get("steps") or ():
        if not isinstance(step, dict) or step.get("step") not in {"stamina", "weekly", "recovered_stamina"}:
            continue
        details = step.get("details") or {}
        if not isinstance(details, dict):
            continue
        claims = [item for item in details.get("claims") or ()
                  if isinstance(item, dict) and item.get("reward_verified") is True]
        last = claims[-1] if claims else {}
        cost = details.get("stamina_spent")
        spent += cost if type(cost) is int else sum(
            item["cost"] for item in claims if type(item.get("cost")) is int
        )
        consider(details.get("stamina_after", last.get("after")),
                 details.get("stamina_capacity", last.get("capacity")),
                 details.get("stamina_observed_at") or last.get("observed_at")
                 or step.get("finished_at") or step.get("recorded_at") or finished)
    # Top-level error details may duplicate the same step receipts.
    for source in (result, result.get("details") or {}):
        if not isinstance(source, dict):
            continue
        if type(source.get("stamina_spent")) is int:
            spent = max(spent, source["stamina_spent"])
        consider(source.get("stamina_after"), source.get("stamina_capacity"),
                 source.get("stamina_observed_at") or finished)
    return {**(latest or {}), "spent": spent}


def report_snapshot(account, run=None, *, account_state=None):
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
        "stamina": _stamina_snapshot(account_state or getattr(account, "account_state", None), result, finished, zone),
        "steps": steps,
    }


# Some message viewers strip <style>, while older ones ignore light-dark().
# Keep a complete light palette inline, including the background under the text.
_REPORT_PALETTE = {
    "report": {"color": ("#203149", "#edf2fa"), "background-color": ("#ffffff", "#18212f")},
    "meta": {"color": ("#50617a", "#b7c6dc")},
    "attention": {"color": ("#a63221", "#ffab96")},
    "done": {"color": ("#12664e", "#78e1bc")},
    "step": {"border-top-color": ("#d9e1ec", "#3a485e")},
    "balance": {"background-color": ("#eef3f9", "#253349")},
}


def _report_style(role, layout):
    colors = "".join(
        f"{prop}:{light};{prop}:light-dark({light},{dark});"
        for prop, (light, dark) in _REPORT_PALETTE[role].items()
    )
    return f'class="nte-{role}" style="{layout};{colors}"'


def _dark_report_css():
    rules = []
    for role, colors in _REPORT_PALETTE.items():
        selector = ".nte-report" if role == "report" else f".nte-report .nte-{role}"
        overrides = "".join(f"{prop}:{dark}!important;" for prop, (_, dark) in colors.items())
        rules.append(f"{selector}{{{overrides}}}")
    return "<style>@media (prefers-color-scheme: dark){" + "".join(rules) + "}</style>"


def message_fields(account=None, run=None, *, snapshot=None):
    report = snapshot or report_snapshot(account, run)
    account_name = report["account"]
    label = STATUS_NAMES.get(report["status"], report["status"])
    title = "云异环 · " + label + " · " + " ".join(account_name.splitlines())
    header = [f"账号：{account_name}", f"任务：{report['task']}", f"状态：{label}"]
    if report["summary"]:
        header.append(f"结果：{report['summary']}")
    times = []
    for key, caption in (("started_at", "开始时间"), ("finished_at", "结束时间")):
        if report[key]:
            times.append(f"{caption}：{report[key].replace('T', ' ')}")
    if report["elapsed_seconds"] is not None:
        times.append(f"耗时：{elapsed_label(report['elapsed_seconds'])}")
    lines = []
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
    sections = ["\n".join(header).strip()]
    container = _report_style(
        "report",
        "color-scheme:light dark;max-width:600px;box-sizing:border-box;margin:auto;"
        "padding:20px 16px;border-radius:14px;font:15px/1.7 system-ui,sans-serif;"
        "overflow-wrap:anywhere",
    )
    meta_style = _report_style("meta", "font-size:14px")
    html = [
        f'<div {container}>',
        _dark_report_css(),
        '<h3 style="margin:0;color:inherit;font-size:20px;line-height:1.4">'
        f'{escape(report["task"])} · {escape(label)}</h3>',
        f"<div {meta_style}>{escape(account_name)}</div>",
    ]
    if report["summary"]:
        html.append(f'<div style="margin:12px 0 8px">{escape(report["summary"])}</div>')
    if times:
        sections.append("\n".join(times))
        html.append(f"<div {meta_style}>" + "<br>".join(map(escape, times)) + "</div>")
    urgent = {"failed", "partial", "waiting_login", "interrupted", "cancelled", "unreported"}
    for heading, attention in (("需要关注", True), ("完成与跳过", False)):
        steps = [step for step in report["steps"] if (step["status"] in urgent) == attention]
        if not steps:
            continue
        sections.append(f"【{heading} · {len(steps)}】")
        tone = "attention" if attention else "done"
        heading_style = _report_style(tone, "margin:22px 0 6px;font-size:16px")
        status_style = _report_style(tone, "font-weight:600")
        step_style = _report_style("step", "padding:12px 0;border-top:1px solid")
        html.append(f"<h4 {heading_style}>{heading} · {len(steps)}</h4>")
        for step in steps:
            name = step["name"] or "模块"
            state = STATUS_NAMES.get(step["status"], "未知")
            meta = []
            if step["finished_at"]:
                meta.append(step["finished_at"].split("T")[-1][:8])
            if step["elapsed_seconds"] is not None:
                meta.append("用时 " + elapsed_label(step["elapsed_seconds"]))
            timing = " · ".join(meta)
            message = step["message"]
            sections.append("\n".join(filter(None, (f"{name} · {state}", timing, message))))
            html.append(
                f'<div {step_style}><b>{escape(name)}</b>'
                f'<span {status_style}> · {escape(state)}</span>'
            )
            if timing:
                html.append(f"<div {meta_style}>{escape(timing)}</div>")
            if message:
                html.append(
                    f'<div style="margin-top:4px">{escape(message).replace(chr(10), "<br>")}</div>'
                )
            html.append("</div>")
    stamina = report.get("stamina") or {}
    values = []
    if stamina.get("value") is not None:
        values.append(f"本性像素：{stamina['value']} / {stamina['capacity']}（本轮消耗 {stamina['spent']}）")
        values.append(f"距离回满：{stamina['label']}")
        observed = datetime.fromtimestamp(stamina["observed_at"], ZoneInfo(report["timezone"]))
        values.append(f"体力估算基准：{observed:%m-%d %H:%M}")
    elif stamina.get("spent"):
        values.append(f"本性像素：余额未读取（本轮消耗 {stamina['spent']}）")
    if values:
        sections.append("\n".join(values))
        html.append("<div>" + "<br>".join(map(escape, values)) + "</div>")
    sections.append("\n".join(lines))
    balance_style = _report_style(
        "balance", "margin-top:16px;padding:12px;border-radius:10px;font-size:14px"
    )
    html.append(f"<div {balance_style}>" + "<br>".join(map(escape, lines)) + "</div></div>")
    return {
        **report,
        **balance,
        "report": report,
        "title": title,
        "content": "\n\n".join(sections),
        "html": "".join(html),
    }
