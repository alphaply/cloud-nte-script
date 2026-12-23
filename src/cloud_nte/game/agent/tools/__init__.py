"""Build one registry per inspection session; each layer owns its registration."""

from . import batch_tools, collab_tools, input_tools, list_tools, skill_tools, vision_tools
from .registry import ToolRegistry


def build_registry():
    registry = ToolRegistry()
    for layer in (input_tools, vision_tools, batch_tools, list_tools, skill_tools, collab_tools):
        layer.register(registry)
    return registry
