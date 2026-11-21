"""Only measured interfaces can translate visual choices into game input."""

from cloud_nte.runtime.browser import TaskError

ADAPTERS = {}


def create_adapter(spec, party):
    adapter = ADAPTERS.get(spec.interface)
    if adapter is None:
        raise TaskError(
            "combat_mechanic_unsupported",
            "角色技能声明了尚未核实的特殊界面，未发送技能输入",
            details={"interface": spec.interface, "kind": spec.kind},
        )
    return adapter(spec, party)
