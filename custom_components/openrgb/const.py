"""Constants for the OpenRGB (SDK v5) custom integration."""

from __future__ import annotations

import socket
from datetime import timedelta
from enum import StrEnum

from ._vendored_openrgb.utils import (
    ControllerParsingError,
    DeviceType,
    OpenRGBDisconnected,
    SDKVersionError,
)

DOMAIN = "openrgb"

UID_SEPARATOR = "||"

DEFAULT_PORT = 6742
DEFAULT_CLIENT_NAME = "Home Assistant"

SCAN_INTERVAL = timedelta(seconds=15)

DEFAULT_COLOR = (255, 255, 255)
DEFAULT_BRIGHTNESS = 255
OFF_COLOR = (0, 0, 0)


class OpenRGBMode(StrEnum):
    """Well-known OpenRGB mode names we special-case in the light entity."""

    OFF = "Off"
    STATIC = "Static"
    DIRECT = "Direct"
    CUSTOM = "Custom"


EFFECT_OFF_OPENRGB_MODES = {
    OpenRGBMode.STATIC,
    OpenRGBMode.DIRECT,
    OpenRGBMode.CUSTOM,
}

DEVICE_TYPE_ICONS: dict[DeviceType, str] = {
    DeviceType.MOTHERBOARD: "mdi:developer-board",
    DeviceType.DRAM: "mdi:memory",
    DeviceType.GPU: "mdi:expansion-card",
    DeviceType.COOLER: "mdi:fan",
    DeviceType.LEDSTRIP: "mdi:led-variant-on",
    DeviceType.KEYBOARD: "mdi:keyboard",
    DeviceType.MOUSE: "mdi:mouse",
    DeviceType.MOUSEMAT: "mdi:rug",
    DeviceType.HEADSET: "mdi:headset",
    DeviceType.HEADSET_STAND: "mdi:headset-dock",
    DeviceType.GAMEPAD: "mdi:gamepad-variant",
    DeviceType.SPEAKER: "mdi:speaker",
    DeviceType.STORAGE: "mdi:harddisk",
    DeviceType.CASE: "mdi:desktop-tower",
    DeviceType.MICROPHONE: "mdi:microphone",
    DeviceType.KEYPAD: "mdi:dialpad",
    DeviceType.LAPTOP: "mdi:laptop",
    DeviceType.MONITOR: "mdi:monitor",
    DeviceType.LIGHT: "mdi:lightbulb",
    DeviceType.VIRTUAL: "mdi:monitor-shimmer",
}

CONNECTION_ERRORS = (
    ConnectionRefusedError,
    OpenRGBDisconnected,
    ControllerParsingError,
    TimeoutError,
    socket.gaierror,
    SDKVersionError,
)
