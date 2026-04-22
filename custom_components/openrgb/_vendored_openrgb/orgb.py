"""High-level OpenRGB client objects (Device/Zone/LED/Segment/Client).

Forked from upstream ``openrgb-python``. The only behavioural changes are:

* Imports are relative so the vendored copy never collides with a system
  install of ``openrgb``.
* ``OpenRGBClient`` exposes new protocol v5 calls (``rescan_devices``,
  ``clear_segments``, ``add_segment``).
* Unknown plugins are ignored instead of raising ``KeyError``.
"""

from __future__ import annotations

import logging
import platform
import struct
import warnings
from os import environ
from typing import Any, Optional, Union

from . import utils
from .network import NetworkClient
from .plugins import ORGBPlugin, create_plugin

_LOGGER = logging.getLogger(__name__)


class LED(utils.RGBObject):
    """Represents a single LED on a device."""

    def __init__(
        self,
        data: utils.LEDData,
        color: utils.RGBColor,
        led_id: int,
        device_id: int,
        network_client: NetworkClient,
    ):
        self.id = led_id
        self.device_id = device_id
        self.comms = network_client
        self._update(data, color)

    def _update(self, data: utils.LEDData, color: utils.RGBColor):
        self.name = data.name
        self.colors = [color]
        self._colors = self.colors[:]

    def set_color(self, color: utils.RGBColor, fast: bool = False):
        self.comms.send_header(
            self.device_id,
            utils.PacketType.RGBCONTROLLER_UPDATESINGLELED,
            struct.calcsize("i3bx"),
        )
        buff = struct.pack("i", self.id) + color.pack()
        self.comms.send_data(buff)
        if not fast:
            self.update()


class Segment(utils.RGBContainer):
    """Represents a segment within a zone (protocol v4+)."""

    def __init__(self, data: utils.SegmentData, seg_id: int, parent: "Zone"):
        self.leds: list = [None for _ in range(data.leds_count)]
        self.id = seg_id
        self.parent_zone = parent
        self._update(data)

    def _update(self, data: utils.SegmentData):
        self.name = data.name
        self.type = data.segment_type
        self.start_idx = data.start_idx
        self.leds_count = data.leds_count
        self.leds = self.parent_zone.leds[
            data.start_idx : data.start_idx + data.leds_count
        ]

    def set_color(self, color: utils.RGBColor, fast: bool = False):
        self.set_colors([color] * self.leds_count, fast)

    def set_colors(self, colors: list[utils.RGBColor], fast: bool = False):
        new_colors = (
            self.parent_zone.colors[: self.start_idx]
            + colors
            + self.parent_zone.colors[self.start_idx + self.leds_count :]
        )
        self.parent_zone.set_colors(new_colors, fast)


class Zone(utils.RGBContainer):
    """Represents a zone within a device."""

    def __init__(
        self,
        data: utils.ZoneData,
        zone_id: int,
        device_id: int,
        network_client: NetworkClient,
    ):
        self.leds = [None for _ in data.leds]
        try:
            self.segments: Optional[list[Optional[Segment]]] = [
                None for _ in data.segments or []
            ]
        except TypeError:
            self.segments = None
        self.device_id = device_id
        self.comms = network_client
        self.id = zone_id
        self._update(data)

    def _update(self, data: utils.ZoneData):
        self.name = data.name
        self.type = data.zone_type
        self.flags = data.flags
        if len(self.leds) != len(data.leds):
            self.leds = [None for _ in data.leds]
        for x in range(len(data.leds)):
            if self.leds[x] is None:
                self.leds[x] = LED(
                    data.leds[x],
                    data.colors[x],
                    data.start_idx + x,
                    self.device_id,
                    self.comms,
                )
            else:
                self.leds[x]._update(data.leds[x], data.colors[x])
        if self.segments is not None and data.segments is not None:
            if len(self.segments) != len(data.segments):
                self.segments = [None for _ in data.segments]
            for idx, seg_data in enumerate(data.segments):
                if self.segments[idx] is None:
                    self.segments[idx] = Segment(seg_data, idx, self)
                else:
                    self.segments[idx]._update(seg_data)
        self.mat_width = data.mat_width
        self.mat_height = data.mat_height
        self.matrix_map = data.matrix_map
        self.colors = data.colors
        self._colors = self.colors[:]

    def set_color(self, color: utils.RGBColor, fast: bool = False):
        self.comms.send_header(
            self.device_id,
            utils.PacketType.RGBCONTROLLER_UPDATEZONELEDS,
            struct.calcsize(f"iIH{3 * len(self.leds)}b{len(self.leds)}x"),
        )
        buff = struct.pack("iH", self.id, len(self.leds)) + color.pack() * len(self.leds)
        buff = struct.pack("I", len(buff) + struct.calcsize("I")) + buff
        self.comms.send_data(buff)
        if not fast:
            self.update()

    def set_colors(self, colors: list[utils.RGBColor], fast: bool = False):
        if len(colors) != len(self.leds):
            raise IndexError(
                "Number of colors doesn't match number of LEDs in the zone"
            )
        self.comms.send_header(
            self.device_id,
            utils.PacketType.RGBCONTROLLER_UPDATEZONELEDS,
            struct.calcsize(f"iIH{3 * len(self.leds)}b{len(self.leds)}x"),
        )
        buff = struct.pack("iH", self.id, len(self.leds)) + b"".join(
            color.pack() for color in colors
        )
        buff = struct.pack("I", len(buff) + struct.calcsize("I")) + buff
        self.comms.send_data(buff)
        if not fast:
            self.update()

    def resize(self, size: int):
        self.comms.send_header(
            self.device_id,
            utils.PacketType.RGBCONTROLLER_RESIZEZONE,
            struct.calcsize("ii"),
        )
        self.comms.send_data(struct.pack("ii", self.id, size))
        self.update()

    def clear_segments(self):
        """Protocol v5: remove all user-added segments from this zone."""
        self.comms.send_header(
            self.device_id,
            utils.PacketType.RGBCONTROLLER_CLEARSEGMENTS,
            struct.calcsize("i"),
        )
        self.comms.send_data(struct.pack("i", self.id))
        self.update()

    def add_segment(self, segment: utils.SegmentData):
        """Protocol v5: append a new segment to this zone."""
        seg_bytes = segment.pack(self.comms._protocol_version)
        payload = struct.pack("I", self.id) + seg_bytes
        payload = struct.pack("I", len(payload) + struct.calcsize("I")) + payload
        self.comms.send_header(
            self.device_id,
            utils.PacketType.RGBCONTROLLER_ADDSEGMENT,
            len(payload),
        )
        self.comms.send_data(payload)
        self.update()


class Device(utils.RGBContainer):
    """Represents a single RGB device (motherboard, keyboard, strip, ...)."""

    def __init__(
        self,
        data: utils.ControllerData,
        device_id: int,
        network_client: NetworkClient,
    ):
        self.leds: list[LED] = [None for _ in data.leds]  # type: ignore[assignment]
        self.zones: list[Zone] = [None for _ in data.zones]  # type: ignore[assignment]
        self.id = device_id
        self.device_id = device_id
        self.comms = network_client
        self._update(data)

    def _update(self, data: utils.ControllerData):
        self.name = data.name
        self.metadata = data.metadata
        self.type = data.device_type
        self.flags = data.flags
        self.led_alt_names = data.led_alt_names
        if len(self.leds) != len(data.leds):
            self.leds = [None for _ in data.leds]  # type: ignore[list-item]
        for x in range(len(data.leds)):
            if self.leds[x] is None:
                self.leds[x] = LED(
                    data.leds[x], data.colors[x], x, self.device_id, self.comms
                )
            else:
                self.leds[x]._update(data.leds[x], data.colors[x])
        if len(self.zones) != len(data.zones):
            self.zones = [None for _ in data.zones]  # type: ignore[list-item]
        for x in range(len(data.zones)):
            if self.zones[x] is None:
                self.zones[x] = Zone(data.zones[x], x, self.device_id, self.comms)
            else:
                self.zones[x]._update(data.zones[x])
        self.modes = data.modes
        self.colors = data.colors
        self._colors = self.colors[:]
        self.active_mode = data.active_mode
        self.data = data

    # ------------------------------------------------------------------ #
    # Mode / color helpers                                                #
    # ------------------------------------------------------------------ #

    def _set_device_color(self, color: utils.RGBColor, fast: bool = False):
        self.comms.send_header(
            self.id,
            utils.PacketType.RGBCONTROLLER_UPDATELEDS,
            struct.calcsize(f"IH{3 * len(self.leds)}b{len(self.leds)}x"),
        )
        buff = struct.pack("H", len(self.leds)) + color.pack() * len(self.leds)
        buff = struct.pack("I", len(buff) + struct.calcsize("I")) + buff
        self.comms.send_data(buff)
        if not fast:
            self.update()

    def _set_device_colors(self, colors: list[utils.RGBColor], fast: bool = False):
        if len(colors) != len(self.leds):
            raise IndexError("Number of colors doesn't match number of LEDs")
        self.comms.send_header(
            self.id,
            utils.PacketType.RGBCONTROLLER_UPDATELEDS,
            struct.calcsize(f"IH{3 * len(self.leds)}b{len(self.leds)}x"),
        )
        buff = struct.pack("H", len(self.leds)) + b"".join(
            color.pack() for color in colors
        )
        buff = struct.pack("I", len(buff) + struct.calcsize("I")) + buff
        self.comms.send_data(buff)
        if not fast:
            self.update()

    def _set_mode_color(self, color: utils.RGBColor):
        active_mode = self.modes[self.active_mode]
        assert active_mode.color_mode == utils.ModeColors.MODE_SPECIFIC
        assert active_mode.colors is not None
        active_mode.colors = [color] * active_mode.colors_max  # type: ignore[operator]
        self.set_mode(active_mode)

    def _set_mode_colors(self, colors: list[utils.RGBColor]):
        active_mode = self.modes[self.active_mode]
        assert active_mode.color_mode == utils.ModeColors.MODE_SPECIFIC
        assert active_mode.colors is not None
        assert active_mode.colors_min <= len(colors) <= active_mode.colors_max  # type: ignore[operator]
        active_mode.colors = colors
        self.set_mode(active_mode)

    def set_color(self, color: utils.RGBColor, fast: bool = False):
        active_mode = self.modes[self.active_mode]
        if active_mode.color_mode == utils.ModeColors.MODE_SPECIFIC:
            self._set_mode_color(color)
        elif active_mode.color_mode == utils.ModeColors.PER_LED:
            self._set_device_color(color, fast)

    def set_colors(self, colors: list[utils.RGBColor], fast: bool = False):
        active_mode = self.modes[self.active_mode]
        if active_mode.color_mode == utils.ModeColors.MODE_SPECIFIC:
            self._set_mode_colors(colors)
        elif active_mode.color_mode == utils.ModeColors.PER_LED:
            self._set_device_colors(colors, fast)

    def set_mode(
        self,
        mode: Union[str, int, utils.ModeData],
        save: bool = False,
        force: bool = False,
    ):
        if isinstance(mode, str):
            try:
                mode = next(m for m in self.modes if m.name.lower() == mode.lower())
            except StopIteration as err:
                raise ValueError(
                    f"Mode `{mode}` not found for device `{self.name}`"
                ) from err
        elif isinstance(mode, int):
            mode = self.modes[mode]
        elif isinstance(mode, utils.ModeData):
            pass
        else:
            raise TypeError(f"Unsupported mode argument type: {type(mode)!r}")

        try:
            data = mode.pack(self.comms._protocol_version)
        except ValueError as err:
            if force:
                warnings.warn(str(err), stacklevel=2)
                data = mode.pack(self.comms._protocol_version)
            else:
                raise
        self.comms.send_header(
            self.id,
            utils.PacketType.RGBCONTROLLER_UPDATEMODE,
            len(data),
        )
        self.comms.send_data(data)
        if save:
            self.comms.send_header(
                self.id,
                utils.PacketType.RGBCONTROLLER_SAVEMODE,
                len(data),
            )
            self.comms.send_data(data)
        self.update()

    def set_custom_mode(self):
        self.comms.send_header(self.id, utils.PacketType.RGBCONTROLLER_SETCUSTOMMODE, 0)
        self.update()
        self.set_mode(self.active_mode)

    def save_mode(self):
        data = self.modes[self.active_mode].pack(self.comms._protocol_version)
        self.comms.send_header(
            self.id, utils.PacketType.RGBCONTROLLER_SAVEMODE, len(data)
        )
        self.comms.send_data(data)

    def off(self):
        self.set_custom_mode()
        self.clear()


class OpenRGBClient(utils.RGBObject):
    """Top-level client.

    Instantiating it connects to the OpenRGB SDK server and fetches the
    complete device list.
    """

    def __init__(
        self,
        address: str = "127.0.0.1",
        port: int = 6742,
        name: str = "openrgb-python",
        protocol_version: Optional[int] = None,
    ):
        self.device_num = 0
        self.devices: list[Device] = []
        self.profiles: list[utils.Profile] = []
        self.plugins: list[ORGBPlugin] = []
        self.comms = NetworkClient(
            self._callback, address, port, name, protocol_version
        )
        self.address = address
        self.port = port
        self.name = name
        self.update()

    def __repr__(self):
        return (
            f"OpenRGBClient(address={self.address}, port={self.port}, "
            f"name={self.name})"
        )

    # ------------------------------------------------------------------ #
    # Network callback                                                    #
    # ------------------------------------------------------------------ #

    def _callback(self, device: int, packet_type: int, data: Any):
        if packet_type == utils.PacketType.REQUEST_CONTROLLER_COUNT:
            if data != self.device_num or data != len(self.devices):
                self.device_num = data
                self.devices = [None for _ in range(self.device_num)]  # type: ignore[list-item]
                for x in range(self.device_num):
                    try:
                        self.comms.requestDeviceData(x)
                    except Exception as err:  # noqa: BLE001
                        # We never want one device to break the loop.
                        _LOGGER.error(
                            "Failed to fetch OpenRGB device #%d: %s", x, err
                        )
        elif packet_type == utils.PacketType.REQUEST_CONTROLLER_DATA:
            if data is None:
                _LOGGER.warning(
                    "OpenRGB device #%d could not be parsed; skipping.", device
                )
                return
            try:
                if device >= len(self.devices):
                    self.comms.requestDeviceNum()
                    return
                if self.devices[device] is None:
                    self.devices[device] = Device(data, device, self.comms)
                else:
                    self.devices[device]._update(data)  # type: ignore[union-attr]
            except Exception as err:  # noqa: BLE001
                _LOGGER.error(
                    "Failed to materialise OpenRGB device #%d (%s): %s",
                    device,
                    getattr(data, "name", "?"),
                    err,
                    exc_info=True,
                )
        elif packet_type == utils.PacketType.DEVICE_LIST_UPDATED:
            self.device_num = 0
            self.comms.requestDeviceNum()
        elif packet_type == utils.PacketType.REQUEST_PROFILE_LIST:
            self.profiles = data
        elif packet_type == utils.PacketType.REQUEST_PLUGIN_LIST:
            known_ids = {p.id for p in self.plugins}
            for plugin in data:
                if plugin.id in known_ids:
                    continue
                instance = create_plugin(plugin, self.comms)
                if instance is not None:
                    self.plugins.append(instance)
        elif packet_type == utils.PacketType.PLUGIN_SPECIFIC:
            try:
                plugin = next(p for p in self.plugins if p.id == device)
            except StopIteration:
                return
            plugin._recv(data)

    # ------------------------------------------------------------------ #
    # Colour / device helpers                                             #
    # ------------------------------------------------------------------ #

    def set_color(self, color: utils.RGBColor, fast: bool = False):
        for device in self.devices:
            device.set_color(color, fast=fast)

    def get_devices_by_type(self, device_type: utils.DeviceType) -> list[Device]:
        return [device for device in self.devices if device.type == device_type]

    def get_devices_by_name(self, name: str, exact: bool = True) -> list[Device]:
        if exact:
            return [device for device in self.devices if device.name == name]
        return [
            device for device in self.devices if name.lower() in device.name.lower()
        ]

    # ------------------------------------------------------------------ #
    # Profiles                                                            #
    # ------------------------------------------------------------------ #

    def load_profile(
        self,
        name: Union[str, int, utils.Profile],
        local: bool = False,
        directory: str = "",
    ):
        if local:
            assert isinstance(name, str)
            if directory == "":
                directory = self._default_profile_dir()
            with open(f"{directory}/{name}.orp", "rb") as handle:
                controllers = utils.LocalProfile.unpack(handle).controllers
                pairs = []
                for device in self.devices:
                    for new_controller in list(controllers):
                        if (
                            new_controller.name == device.name
                            and new_controller.device_type == device.type
                            and new_controller.metadata.description
                            == device.metadata.description
                        ):
                            controllers.remove(new_controller)
                            pairs.append((new_controller, device))
                for new_controller, device in pairs:
                    if new_controller.colors != device.colors:
                        device.set_colors(new_controller.colors)
                    if new_controller.active_mode != device.active_mode:
                        device.set_mode(new_controller.active_mode)
        else:
            if isinstance(name, str):
                try:
                    name = next(
                        p
                        for p in self.profiles
                        if p.name.lower() == name.lower()
                    )
                except StopIteration as err:
                    raise ValueError(
                        f"`{name}` is not an existing profile"
                    ) from err
            elif isinstance(name, int):
                name = self.profiles[name]
            elif not isinstance(name, utils.Profile):
                raise TypeError(f"Unsupported profile argument type: {type(name)!r}")
            raw = name.pack()
            self.comms.send_header(
                0, utils.PacketType.REQUEST_LOAD_PROFILE, len(raw)
            )
            self.comms.send_data(raw)

    def save_profile(
        self,
        name: Union[str, int, utils.Profile],
        local: bool = False,
        directory: str = "",
    ):
        if local:
            self.update()
            if directory == "":
                directory = self._default_profile_dir()
            with open(f"{directory.rstrip('/')}/{name}.orp", "wb") as handle:
                handle.write(
                    utils.LocalProfile([dev.data for dev in self.devices]).pack()
                )
            return

        if isinstance(name, str):
            try:
                name = next(
                    p for p in self.profiles if p.name.lower() == name.lower()
                )
            except StopIteration:
                name = utils.Profile(name)
        elif isinstance(name, int):
            name = self.profiles[name]
        elif not isinstance(name, utils.Profile):
            raise TypeError(f"Unsupported profile argument type: {type(name)!r}")
        raw = name.pack()
        self.comms.send_header(0, utils.PacketType.REQUEST_SAVE_PROFILE, len(raw))
        self.comms.send_data(raw)
        self.update_profiles()

    def delete_profile(self, name: Union[str, int, utils.Profile]):
        if isinstance(name, str):
            try:
                name = next(
                    p for p in self.profiles if p.name.lower() == name.lower()
                )
            except StopIteration as err:
                raise ValueError(f"`{name}` is not an existing profile") from err
        elif isinstance(name, int):
            name = self.profiles[name]
        elif not isinstance(name, utils.Profile):
            raise TypeError(f"Unsupported profile argument type: {type(name)!r}")
        raw = name.pack()
        self.comms.send_header(0, utils.PacketType.REQUEST_DELETE_PROFILE, len(raw))
        self.comms.send_data(raw)
        self.update_profiles()

    @staticmethod
    def _default_profile_dir() -> str:
        if platform.system() == "Linux":
            return environ.get("HOME", ".").rstrip("/") + "/.config/OpenRGB"
        if platform.system() == "Windows":
            return environ.get("APPDATA", ".").rstrip("\\") + "\\OpenRGB"
        return "."

    # ------------------------------------------------------------------ #
    # State refresh                                                       #
    # ------------------------------------------------------------------ #

    def update(self):
        self.comms.requestDeviceNum()
        for x in range(self.device_num):
            try:
                self.comms.requestDeviceData(x)
            except Exception as err:  # noqa: BLE001 - keep polling the rest
                _LOGGER.error(
                    "Error refreshing OpenRGB device #%d: %s", x, err
                )
        # Drop any devices that never materialised so downstream consumers
        # don't trip over ``None`` entries.
        before = len(self.devices)
        self.devices = [d for d in self.devices if d is not None]
        self.device_num = len(self.devices)
        if len(self.devices) != before:
            _LOGGER.warning(
                "OpenRGB reported %d controllers but only %d parsed cleanly.",
                before,
                len(self.devices),
            )
        if self.comms._protocol_version >= 2:
            try:
                self.update_profiles()
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Profile list update failed: %s", err)
        if self.comms._protocol_version >= 4:
            try:
                self.update_plugins()
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Plugin list update failed: %s", err)

    def update_profiles(self):
        self.comms.requestProfileList()

    def update_plugins(self):
        self.comms.requestPluginList()
        for plugin in self.plugins:
            try:
                plugin.update()
            except Exception:  # noqa: BLE001 - plugins should never crash the client
                pass

    def show(self, fast: bool = False, force: bool = False):
        for dev in self.devices:
            dev.show(True, force)
        if not fast:
            self.update()

    def rescan_devices(self):
        """Protocol v5: ask the SDK server to rescan its hardware."""
        self.comms.requestRescanDevices()

    def connect(self):
        self.comms.start_connection()

    def disconnect(self):
        self.comms.stop_connection()

    # ------------------------------------------------------------------ #
    # Properties                                                          #
    # ------------------------------------------------------------------ #

    @property
    def protocol_version(self):
        return self.comms._protocol_version

    @protocol_version.setter
    def protocol_version(self, version: int):
        if version <= self.comms.max_protocol_version:
            self.comms._protocol_version = version
        else:
            raise ValueError(
                f"version {version} is greater than maximum supported version "
                f"{self.comms.max_protocol_version}"
            )

    @property
    def ee_devices(self):
        """Devices that expose a Direct mode (suitable for effect engines)."""
        return [
            dev
            for dev in self.devices
            for mode in dev.modes
            if mode.name.lower() == "direct"
        ]
