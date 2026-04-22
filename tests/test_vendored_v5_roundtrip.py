"""Smoke tests for the vendored OpenRGB SDK v5 parser.

These tests only exercise the vendored library: they do not touch Home
Assistant, so they can run with nothing installed but Python itself.
"""

from __future__ import annotations

import importlib.util
import pathlib
import struct
import sys
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
PKG_DIR = ROOT / "custom_components" / "openrgb" / "_vendored_openrgb"


def _load_vendored():
    spec = importlib.util.spec_from_file_location(
        "_vendored_openrgb",
        PKG_DIR / "__init__.py",
        submodule_search_locations=[str(PKG_DIR)],
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["_vendored_openrgb"] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


vendored = _load_vendored()
utils = vendored.utils


def _pack_string(s: str) -> bytes:
    raw = s.encode("ascii")
    return struct.pack(f"H{len(raw)}s", len(raw) + 1, raw) + b"\x00"


def _build_controller_payload(version: int) -> bytes:
    """Build a minimal but valid controller data payload for the given version."""
    # The server prefixes the real payload with its length (unsigned int),
    # and the parser consumes that length field itself. We therefore build
    # the inner payload first and then prepend the length.
    device_type = struct.pack("i", int(utils.DeviceType.KEYBOARD))
    name = _pack_string("Test Keyboard")

    # MetaData (vendor field only present from v1 onwards)
    metadata = b""
    if version >= 1:
        metadata += _pack_string("TestVendor")
    metadata += _pack_string("Fancy Keyboard")  # description
    metadata += _pack_string("1.2.3")          # version
    metadata += _pack_string("SN-ABCD")        # serial
    metadata += _pack_string("USB\\vid_...")  # location

    # Modes (1 mode, Direct, per-LED color, no speed/brightness)
    num_modes = struct.pack("H", 1)
    active_mode = struct.pack("i", 0)
    mode_bytes = (
        _pack_string("Direct")
        + struct.pack("i", 0)                 # value
        + struct.pack("I", int(utils.ModeFlags.HAS_PER_LED_COLOR))
        + struct.pack("II", 0, 0)             # speed min/max
    )
    if version >= 3:
        mode_bytes += struct.pack("II", 0, 0)  # brightness min/max
    mode_bytes += struct.pack("II", 0, 0)     # colors min/max
    mode_bytes += struct.pack("I", 0)         # speed
    if version >= 3:
        mode_bytes += struct.pack("I", 0)     # brightness
    mode_bytes += struct.pack("I", 0)         # direction
    mode_bytes += struct.pack("I", int(utils.ModeColors.PER_LED))  # color_mode
    mode_bytes += struct.pack("H", 0)         # num_colors

    # Zones (1 linear zone with 2 LEDs)
    zone_segments = b""
    if version >= 4:
        # Empty segments list
        zone_segments += struct.pack("H", 0)
    zone_flags = b""
    if version >= 5:
        zone_flags = struct.pack("I", int(utils.ZoneFlags.RESIZE_EFFECTS_ONLY))
    zone_bytes = (
        _pack_string("Main")
        + struct.pack("i", int(utils.ZoneType.LINEAR))
        + struct.pack("3I", 2, 2, 2)   # leds_min, leds_max, num_leds
        + struct.pack("H", 0)          # matrix_len
        + zone_segments
        + zone_flags
    )
    zones_block = struct.pack("H", 1) + zone_bytes

    # LEDs
    led_bytes = b"".join(
        _pack_string(name) + struct.pack("I", idx)
        for idx, name in enumerate(["LED 0", "LED 1"])
    )
    leds_block = struct.pack("H", 2) + led_bytes

    # Colors
    colors_block = struct.pack("H", 2) + struct.pack("BBBx", 255, 0, 0) + struct.pack(
        "BBBx", 0, 255, 0
    )

    # v5: LED alt names + controller flags
    v5_block = b""
    if version >= 5:
        v5_block += struct.pack("H", 2) + _pack_string("F1") + _pack_string("F2")
        v5_block += struct.pack("I", int(utils.ControllerFlags.LOCAL))

    payload = (
        device_type
        + name
        + metadata
        + num_modes
        + active_mode
        + mode_bytes
        + zones_block
        + leds_block
        + colors_block
        + v5_block
    )

    # Prepend size header expected by ControllerData.unpack
    return struct.pack("I", len(payload) + 4) + payload


class RoundtripTests(unittest.TestCase):
    def test_parse_protocol_v5_payload(self):
        data = _build_controller_payload(5)
        controller = utils.ControllerData.unpack(data, 5)
        self.assertEqual(controller.name, "Test Keyboard")
        self.assertEqual(controller.device_type, utils.DeviceType.KEYBOARD)
        self.assertEqual(controller.metadata.vendor, "TestVendor")
        self.assertEqual(len(controller.modes), 1)
        self.assertEqual(controller.modes[0].name, "Direct")
        self.assertEqual(controller.modes[0].color_mode, utils.ModeColors.PER_LED)
        self.assertEqual(len(controller.zones), 1)
        self.assertEqual(controller.zones[0].name, "Main")
        self.assertEqual(controller.zones[0].zone_type, utils.ZoneType.LINEAR)
        self.assertEqual(
            controller.zones[0].flags, utils.ZoneFlags.RESIZE_EFFECTS_ONLY
        )
        self.assertEqual(len(controller.leds), 2)
        self.assertEqual(controller.leds[0].name, "LED 0")
        self.assertEqual(len(controller.colors), 2)
        self.assertEqual((controller.colors[0].red, controller.colors[0].green), (255, 0))
        self.assertEqual([n.name for n in controller.led_alt_names], ["F1", "F2"])
        self.assertEqual(controller.flags, utils.ControllerFlags.LOCAL)

    def test_parse_protocol_v4_payload_still_works(self):
        data = _build_controller_payload(4)
        controller = utils.ControllerData.unpack(data, 4)
        self.assertEqual(controller.name, "Test Keyboard")
        self.assertEqual(controller.zones[0].zone_type, utils.ZoneType.LINEAR)
        self.assertEqual(controller.zones[0].flags, utils.ZoneFlags.NONE)
        self.assertEqual(controller.led_alt_names, [])
        self.assertEqual(controller.flags, utils.ControllerFlags.NONE)

    def test_tolerant_enum_parsing(self):
        # Server returns a ZoneType value the library has never heard of.
        self.assertEqual(utils.ZoneType(256), utils.ZoneType.UNKNOWN)
        self.assertEqual(utils.DeviceType(4242), utils.DeviceType.UNKNOWN)
        self.assertEqual(utils.ModeColors(64), utils.ModeColors.UNKNOWN)
        # Known values must still resolve normally.
        self.assertEqual(utils.ZoneType(1), utils.ZoneType.LINEAR)

    def test_unknown_plugin_is_ignored(self):
        from _vendored_openrgb.plugins import create_plugin

        fake_plugin = utils.Plugin(
            name="Brand New Plugin",
            description="not in PLUGIN_NAMES",
            version="1.0",
            id=0,
            sdk_version=1,
        )
        # No NetworkClient required because create_plugin returns None early.
        self.assertIsNone(create_plugin(fake_plugin, None))  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main(verbosity=2)
