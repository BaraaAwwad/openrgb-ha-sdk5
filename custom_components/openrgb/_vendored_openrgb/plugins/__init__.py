"""Plugin registry for the vendored OpenRGB SDK client.

The upstream library raises ``KeyError`` when it sees any plugin name it does
not know about. Home Assistant users often have the Effects plugin plus a
handful of third-party plugins installed, and we do not want the integration
to crash in those cases. ``create_plugin`` therefore returns ``None`` for
unknown plugins so the caller can skip them safely.
"""

from __future__ import annotations

from typing import Optional

from .. import utils
from ..network import NetworkClient
from .common import ORGBPlugin
from .effects import EffectsPlugin


PLUGIN_NAMES: dict[str, type[ORGBPlugin]] = {
    "OpenRGB Effects Plugin": EffectsPlugin,
}


def create_plugin(plugin: utils.Plugin, comms: NetworkClient) -> Optional[ORGBPlugin]:
    cls = PLUGIN_NAMES.get(plugin.name)
    if cls is None:
        return None
    try:
        return cls(plugin, comms)
    except Exception:  # noqa: BLE001 - never let a misbehaving plugin take us down
        return None


__all__ = ["ORGBPlugin", "EffectsPlugin", "PLUGIN_NAMES", "create_plugin"]
