"""One profile editor for the owner launcher and the interactive console."""

from .model import AgentError


async def profile_action(store, event, *, control=None):
    from .providers import PROVIDER_PRESETS, probe_provider

    action, profile_id = event.get("type"), event.get("id")
    role = event.get("role", "worker")
    if role not in ("worker", "planner"):
        raise AgentError("请选择执行或规划模型")
    planner = role == "planner"
    if control is not None and control.quit_requested:
        raise AgentError("诊断会话已结束，请从启动页配置模型")
    if action == "agent_profile_models":
        from .catalog import discover_models

        return await discover_models(store.discovery_profile(event.get("profile")))
    if action == "agent_profile_probe":
        profile = store.draft(event["profile"]) if "profile" in event else store.get(profile_id)
        return await probe_provider(profile)

    # No awaits while mutating the store. The launcher only writes when there
    # is no worker. A live session owns both the store and the selected profile.
    current = control.agent_provider if control else store.profiles.get(store.selected)
    previous = store.planner
    if action == "agent_profile_save":
        saved = store.save(
            event.get("profile"), duplicate=event.get("duplicate") is True, planner=planner
        )
        if not planner:
            current = saved
    elif action == "agent_profile_select":
        if not control and profile_id in ("env", "settings"):
            raise AgentError("管理页和环境变量仅能在当前会话中选用")
        if not isinstance(profile_id, str):
            raise AgentError("请选择模型档案")
        if not planner and not profile_id and control and control.agent_request:
            raise AgentError("目标执行中请直接选择另一个模型")
        selected = store.select(profile_id, planner=planner)
        if not planner:
            current = selected
    elif action == "agent_profile_delete":
        if control and control.agent_request:
            raise AgentError("请在目标结束后删除档案")
        store.delete(profile_id)
        if getattr(current, "id", None) == profile_id:
            current = None
    elif action != "agent_profiles_list":
        raise AgentError("未知的模型配置操作")
    if control and action != "agent_profiles_list":
        control.agent_provider = current
        if previous is not store.planner:
            control.agent_session.planner.reset()
        control.notify()
    return dict(
        profiles=store.public(),
        presets=PROVIDER_PRESETS,
        selected=getattr(current, "id", ""),
        planner=store.planner_id,
    )
