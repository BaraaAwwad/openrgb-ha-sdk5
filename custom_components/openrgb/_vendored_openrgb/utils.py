"""Protocol primitives and packet parsers for OpenRGB SDK v0..v5.

This is a fork of ``openrgb-python``'s ``utils`` module patched to understand
everything added in protocol version 5 and to tolerate unknown enum values
that modern OpenRGB servers sometimes emit (see upstream issues #90/#77).
"""

from __future__ import annotations

import colorsys
import logging
import socket
import struct
from dataclasses import dataclass, field
from enum import IntEnum, IntFlag
from typing import Any, BinaryIO, Iterator, Optional


_LOGGER = logging.getLogger(__name__)

HEADER_SIZE = 16

CONNECTION_ERRORS = (ConnectionResetError, BrokenPipeError, TimeoutError, socket.timeout)
# Anything that can come out of our parser on a malformed/unexpected payload.
# We deliberately include StopIteration and generic ValueError (IntEnum misses
# still raise ValueError in some Python versions even with _missing_) so that
# a broken single device never wipes the whole device list.
PARSING_ERRORS = (
    UnicodeError,
    struct.error,
    StopIteration,
    ValueError,
)


# ``IntFlag`` in Python 3.11+ rejects unknown bits by default, which breaks us
# any time the OpenRGB server adds a new mode/zone/controller flag. Import the
# ``KEEP`` boundary if available so we always parse flags defensively.
try:  # pragma: no cover - version dependent
    from enum import KEEP as _FLAG_KEEP  # type: ignore[attr-defined]
except ImportError:  # Python < 3.11
    _FLAG_KEEP = None  # type: ignore[assignment]


def _flag_kwargs() -> dict:
    if _FLAG_KEEP is not None:
        return {"boundary": _FLAG_KEEP}
    return {}


# ---------------------------------------------------------------------------
# Enums
#
# The OpenRGB server is free to add new enum values at any time, and several
# users have hit ``ValueError: <n> is not a valid <Enum>`` with newer devices.
# Each enum below therefore defines a sentinel ``UNKNOWN`` member and a
# ``_missing_`` hook that returns it for any value the client does not know
# about, so parsing never blows up.
# ---------------------------------------------------------------------------


class _TolerantIntEnum(IntEnum):
    """An IntEnum that maps unknown values onto an ``UNKNOWN`` member."""

    @classmethod
    def _missing_(cls, value):  # type: ignore[override]
        unknown = cls.__members__.get("UNKNOWN")
        if unknown is not None:
            return unknown
        return super()._missing_(value)


class ModeFlags(IntFlag, **_flag_kwargs()):
    HAS_SPEED = 1 << 0
    HAS_DIRECTION_LR = 1 << 1
    HAS_DIRECTION_UD = 1 << 2
    HAS_DIRECTION_HV = 1 << 3
    HAS_BRIGHTNESS = 1 << 4
    HAS_PER_LED_COLOR = 1 << 5
    HAS_MODE_SPECIFIC_COLOR = 1 << 6
    HAS_RANDOM_COLOR = 1 << 7
    MANUAL_SAVE = 1 << 8
    AUTOMATIC_SAVE = 1 << 9


def _safe_flag(cls, value: int):
    """Build an IntFlag from a raw int, keeping unknown bits on old Pythons."""
    try:
        return cls(value)
    except ValueError:
        # Older Pythons: mask off anything we don't know about.
        known = 0
        for member in cls.__members__.values():
            known |= int(member)
        return cls(value & known)


class ModeDirections(_TolerantIntEnum):
    LEFT = 0
    RIGHT = 1
    UP = 2
    DOWN = 3
    HORIZONTAL = 4
    VERTICAL = 5
    UNKNOWN = 0xFFFF


class ModeColors(_TolerantIntEnum):
    NONE = 0
    PER_LED = 1
    MODE_SPECIFIC = 2
    RANDOM = 3
    UNKNOWN = 0xFFFF


class DeviceType(_TolerantIntEnum):
    MOTHERBOARD = 0
    DRAM = 1
    GPU = 2
    COOLER = 3
    LEDSTRIP = 4
    KEYBOARD = 5
    MOUSE = 6
    MOUSEMAT = 7
    HEADSET = 8
    HEADSET_STAND = 9
    GAMEPAD = 10
    LIGHT = 11
    SPEAKER = 12
    VIRTUAL = 13
    STORAGE = 14
    CASE = 15
    MICROPHONE = 16
    ACCESSORY = 17
    KEYPAD = 18
    LAPTOP = 19
    MONITOR = 20
    UNKNOWN = 0xFFFF


# Back-compat alias; older Python upstream spelled ``type`` as the argument.
TYPE_TO_NAME = {t: t.name for t in DeviceType}


class ZoneType(_TolerantIntEnum):
    SINGLE = 0
    LINEAR = 1
    MATRIX = 2
    UNKNOWN = 0xFFFF


class ZoneFlags(IntFlag, **_flag_kwargs()):
    """Zone flags. Introduced in protocol v5."""

    NONE = 0
    RESIZE_EFFECTS_ONLY = 1 << 0


class ControllerFlags(IntFlag, **_flag_kwargs()):
    """Controller flags. Introduced in protocol v5."""

    NONE = 0
    LOCAL = 1 << 0
    REMOTE = 1 << 1
    VIRTUAL = 1 << 2
    RESET_BEFORE_UPDATE = 1 << 8


class PacketType(IntEnum):
    REQUEST_CONTROLLER_COUNT = 0
    REQUEST_CONTROLLER_DATA = 1
    REQUEST_PROTOCOL_VERSION = 40
    SET_CLIENT_NAME = 50
    DEVICE_LIST_UPDATED = 100
    REQUEST_RESCAN_DEVICES = 140
    REQUEST_PROFILE_LIST = 150
    REQUEST_SAVE_PROFILE = 151
    REQUEST_LOAD_PROFILE = 152
    REQUEST_DELETE_PROFILE = 153
    REQUEST_PLUGIN_LIST = 200
    PLUGIN_SPECIFIC = 201
    RGBCONTROLLER_RESIZEZONE = 1000
    RGBCONTROLLER_CLEARSEGMENTS = 1001
    RGBCONTROLLER_ADDSEGMENT = 1002
    RGBCONTROLLER_UPDATELEDS = 1050
    RGBCONTROLLER_UPDATEZONELEDS = 1051
    RGBCONTROLLER_UPDATESINGLELED = 1052
    RGBCONTROLLER_SETCUSTOMMODE = 1100
    RGBCONTROLLER_UPDATEMODE = 1101
    RGBCONTROLLER_SAVEMODE = 1102


class OpenRGBDisconnected(ConnectionError):
    pass


class SDKVersionError(NotImplementedError):
    pass


class ControllerParsingError(ValueError):
    pass


# ---------------------------------------------------------------------------
# Low-level byte helpers
# ---------------------------------------------------------------------------


def parse_var(fmt: str, data: Iterator[int]) -> Any:
    size = struct.calcsize(fmt)
    buf = bytearray()
    for _ in range(size):
        buf.append(int(next(data)))
    try:
        return struct.unpack(fmt, bytes(buf))[0]
    except IndexError:
        return None


def parse_string(data: Iterator[int]) -> str:
    length = parse_var("H", data)
    return parse_var(f"{length}s", data).decode(errors="replace").rstrip("\x00")


def pack_string(string: str) -> bytes:
    encoded = string.encode("ascii", errors="replace")
    num = len(encoded)
    return struct.pack(f"H{num}s", num + 1, encoded) + b"\x00"


def parse_list(kind: object, data: Iterator[int], version: int) -> list:
    length = parse_var("H", data)
    things = []
    for idx in range(length):
        things.append(kind.unpack(data, version, idx))  # type: ignore[attr-defined]
    return things


def pack_list(things: list, version: int) -> bytes:
    return struct.pack("H", len(things)) + b"".join(thing.pack(version) for thing in things)


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass
class RGBColor:
    red: int
    green: int
    blue: int

    def pack(self, version: int = 0) -> bytes:
        return struct.pack("BBBx", self.red, self.green, self.blue)

    @classmethod
    def unpack(cls, data: Iterator[int], version: int, *args) -> "RGBColor":
        r = parse_var("B", data)
        g = parse_var("B", data)
        b = parse_var("B", data)
        parse_var("x", data)
        return cls(r, g, b)

    @classmethod
    def fromHSV(cls, hue: float, saturation: float, value: float) -> "RGBColor":
        return cls(
            *(
                round(i * 255)
                for i in colorsys.hsv_to_rgb(hue / 360, saturation / 100, value / 100)
            )
        )

    @classmethod
    def fromHEX(cls, hex: str) -> "RGBColor":
        s = hex.lstrip("#")
        return cls(*(int(s[i : i + 2], 16) for i in (0, 2, 4)))


@dataclass
class LEDData:
    name: str
    value: int

    def pack(self, version: int) -> bytes:
        return pack_string(self.name) + struct.pack("I", self.value)

    @classmethod
    def unpack(cls, data: Iterator[int], version: int, *args) -> "LEDData":
        name = parse_string(data)
        value = parse_var("I", data)
        return cls(name, value)


@dataclass
class LEDAltName:
    """LED alternate name entry. Introduced in protocol v5."""

    name: str

    def pack(self, version: int) -> bytes:
        return pack_string(self.name)

    @classmethod
    def unpack(cls, data: Iterator[int], version: int, *args) -> "LEDAltName":
        return cls(parse_string(data))


@dataclass
class ModeData:
    id: int
    name: str
    value: int
    flags: ModeFlags
    speed_min: Optional[int]
    speed_max: Optional[int]
    brightness_min: Optional[int]
    brightness_max: Optional[int]
    colors_min: Optional[int]
    colors_max: Optional[int]

    speed: Optional[int]
    brightness: Optional[int]
    direction: Optional[ModeDirections]
    color_mode: ModeColors
    colors: Optional[list[RGBColor]]

    def validate(self, version: int):
        try:
            if ModeFlags.HAS_SPEED in self.flags:
                assert self.speed is not None
                assert (
                    self.speed_min <= self.speed <= self.speed_max  # type: ignore[operator]
                    or self.speed_max <= self.speed <= self.speed_min  # type: ignore[operator]
                )
            if ModeFlags.HAS_MODE_SPECIFIC_COLOR in self.flags:
                assert self.colors_min <= len(self.colors) <= self.colors_max  # type: ignore[operator,arg-type]
            if ModeFlags.HAS_BRIGHTNESS in self.flags and version >= 3:
                assert (
                    self.brightness_min <= self.brightness <= self.brightness_max  # type: ignore[operator]
                    or self.brightness_max <= self.brightness <= self.brightness_min  # type: ignore[operator]
                )
        except AssertionError as err:
            raise ValueError(
                "Mode validation failed. Required values invalid or not present"
            ) from err

        try:
            if ModeFlags.HAS_SPEED not in self.flags:
                assert all(i is None for i in (self.speed_max, self.speed_min, self.speed))
            if ModeFlags.HAS_MODE_SPECIFIC_COLOR not in self.flags:
                assert all(i is None for i in (self.colors_max, self.colors_min, self.colors))
            if ModeFlags.HAS_BRIGHTNESS not in self.flags or version < 3:
                assert all(
                    i is None
                    for i in (self.brightness_max, self.brightness_min, self.brightness)
                )
        except AssertionError as err:
            raise ValueError(
                "Mode validation failed. Values set that are not supported by this mode"
            ) from err

    def pack(self, version: int) -> bytes:
        self.validate(version)
        data = struct.pack("i", self.id)
        data += pack_string(self.name)
        data += struct.pack("i", self.value)
        data += struct.pack("I", int(self.flags))
        data += struct.pack("I", self.speed_min if self.speed_min is not None else 0)
        data += struct.pack("I", self.speed_max if self.speed_max is not None else 0)
        if version >= 3:
            data += struct.pack(
                "I", self.brightness_min if self.brightness_min is not None else 0
            )
            data += struct.pack(
                "I", self.brightness_max if self.brightness_max is not None else 0
            )
        data += struct.pack("I", self.colors_min if self.colors_min is not None else 0)
        data += struct.pack("I", self.colors_max if self.colors_max is not None else 0)
        data += struct.pack("I", self.speed if self.speed is not None else 0)
        if version >= 3:
            data += struct.pack("I", self.brightness if self.brightness is not None else 0)
        data += struct.pack("I", int(self.direction) if self.direction is not None else 0)
        data += struct.pack("I", int(self.color_mode))

        data += pack_list(self.colors if self.colors is not None else [], version)
        data = struct.pack("I", len(data) + struct.calcsize("I")) + data
        return data

    @classmethod
    def unpack(cls, data: Iterator[int], version: int, index: int = 0) -> "ModeData":
        name = parse_string(data)
        value = parse_var("i", data)
        flags = _safe_flag(ModeFlags, parse_var("I", data))
        speed_min = parse_var("I", data)
        speed_max = parse_var("I", data)
        if version >= 3:
            brightness_min = parse_var("I", data)
            brightness_max = parse_var("I", data)
        else:
            brightness_min = None
            brightness_max = None
        colors_min = parse_var("I", data)
        colors_max = parse_var("I", data)

        speed = parse_var("I", data)
        if version >= 3:
            brightness = parse_var("I", data)
        else:
            brightness = None
        direction_raw = parse_var("I", data)
        color_mode = ModeColors(parse_var("I", data))
        num_colors = parse_var("H", data)

        colors: Optional[list[RGBColor]] = []
        direction: Optional[ModeDirections]

        if (
            ModeFlags.HAS_DIRECTION_HV in flags
            or ModeFlags.HAS_DIRECTION_UD in flags
            or ModeFlags.HAS_DIRECTION_LR in flags
        ):
            direction = ModeDirections(direction_raw)
        else:
            direction = None
        if ModeFlags.HAS_SPEED not in flags:
            speed_min, speed_max, speed = None, None, None
        if ModeFlags.HAS_BRIGHTNESS not in flags or version < 3:
            brightness_min, brightness_max, brightness = None, None, None

        for _ in range(num_colors):
            colors.append(RGBColor.unpack(data, version))  # type: ignore[union-attr]
        if num_colors == 0:
            colors, colors_min, colors_max = None, None, None

        return cls(
            index,
            name,
            value,
            flags,
            speed_min,
            speed_max,
            brightness_min,
            brightness_max,
            colors_min,
            colors_max,
            speed,
            brightness,
            direction,
            color_mode,
            colors,
        )


@dataclass
class SegmentData:
    name: str
    segment_type: ZoneType
    start_idx: int
    leds_count: int

    def pack(self, version: int) -> bytes:
        return pack_string(self.name) + struct.pack(
            "iII", int(self.segment_type), self.start_idx, self.leds_count
        )

    @classmethod
    def unpack(cls, data: Iterator[int], version: int, *args) -> "SegmentData":
        name = parse_string(data)
        segment_type = ZoneType(parse_var("i", data))
        start_idx = parse_var("I", data)
        leds_count = parse_var("I", data)
        return cls(name, segment_type, start_idx, leds_count)


@dataclass
class ZoneData:
    name: str
    zone_type: ZoneType
    leds_min: int
    leds_max: int
    num_leds: int
    mat_height: Optional[int]
    mat_width: Optional[int]
    matrix_map: Optional[list[list[Optional[int]]]] = None
    segments: Optional[list[SegmentData]] = None
    flags: ZoneFlags = ZoneFlags.NONE
    leds: list[LEDData] = field(default_factory=list)
    colors: list[RGBColor] = field(default_factory=list)
    start_idx: int = 0

    def pack(self, version: int) -> bytes:
        data = pack_string(self.name) + struct.pack(
            "i3I", int(self.zone_type), self.leds_min, self.leds_max, self.num_leds
        )
        if (
            self.mat_height is not None
            and self.mat_width is not None
            and self.mat_height > 0
            and self.mat_width > 0
        ):
            flat = [i for li in self.matrix_map for i in li]  # type: ignore[union-attr]
            assert len(flat) == (self.mat_width * self.mat_height)
            data += struct.pack(
                f"HII{len(flat)}I",
                len(flat) * 4 + 8,
                self.mat_height,
                self.mat_width,
                *[0xFFFFFFFF if v is None else v for v in flat],
            )
        else:
            data += struct.pack("H", 0)

        if version >= 4:
            data += pack_list(self.segments or [], version)
        if version >= 5:
            data += struct.pack("I", int(self.flags))
        return data

    @classmethod
    def unpack(cls, data: Iterator[int], version: int, *args) -> "ZoneData":
        name = parse_string(data)
        zone_type = ZoneType(parse_var("i", data))
        leds_min = parse_var("I", data)
        leds_max = parse_var("I", data)
        num_leds = parse_var("I", data)
        matrix_len = parse_var("H", data)
        height: Optional[int]
        width: Optional[int]
        matrix: Optional[list[list[Optional[int]]]]
        if matrix_len > 0:
            height = parse_var("I", data)
            width = parse_var("I", data)
            cells = max(0, (matrix_len - 8) // 4)
            flat: list[Optional[int]] = []
            for _ in range(cells):
                v = parse_var("I", data)
                flat.append(None if v == 0xFFFFFFFF else v)
            if height and width and height * width == len(flat):
                matrix = [flat[i * width : (i + 1) * width] for i in range(height)]
            else:
                matrix = None
        else:
            height, width, matrix = None, None, None

        segments: Optional[list[SegmentData]]
        if version >= 4:
            segments = parse_list(SegmentData, data, version)
        else:
            segments = None

        if version >= 5:
            flags = _safe_flag(ZoneFlags, parse_var("I", data))
        else:
            flags = ZoneFlags.NONE

        return cls(
            name,
            zone_type,
            leds_min,
            leds_max,
            num_leds,
            height,
            width,
            matrix,
            segments,
            flags,
        )


@dataclass
class MetaData:
    vendor: Optional[str]
    description: str
    version: str
    serial: str
    location: str

    def pack(self, version: int) -> bytes:
        buff = (
            pack_string(self.description)
            + pack_string(self.version)
            + pack_string(self.serial)
            + pack_string(self.location)
        )
        if version >= 1:
            buff = pack_string(self.vendor or "") + buff
        return buff

    @classmethod
    def unpack(cls, data: Iterator[int], version: int, *args) -> "MetaData":
        if version >= 1:
            vendor: Optional[str] = parse_string(data)
        else:
            vendor = None
        description = parse_string(data)
        fw_version = parse_string(data)
        serial = parse_string(data)
        location = parse_string(data)
        return cls(vendor, description, fw_version, serial, location)


@dataclass
class ControllerData:
    name: str
    metadata: MetaData
    device_type: DeviceType
    leds: list[LEDData]
    zones: list[ZoneData]
    modes: list[ModeData]
    colors: list[RGBColor]
    active_mode: int
    led_alt_names: list[LEDAltName] = field(default_factory=list)
    flags: ControllerFlags = ControllerFlags.NONE

    def pack(self, version: int) -> bytes:
        buff = (
            struct.pack("i", int(self.device_type))
            + pack_string(self.name)
            + self.metadata.pack(version)
            + struct.pack("H", len(self.modes))
            + struct.pack("i", self.active_mode)
            + b"".join(
                mode.pack(version)[struct.calcsize("Ii"):] for mode in self.modes
            )
            + pack_list(self.zones, version)
            + pack_list(self.leds, version)
            + pack_list(self.colors, version)
        )
        if version >= 5:
            buff += pack_list(self.led_alt_names, version)
            buff += struct.pack("I", int(self.flags))
        buff = struct.pack("I", len(buff) + struct.calcsize("I")) + buff
        return buff

    @classmethod
    def _unpack_one(cls, raw_data: bytes, version: int) -> "ControllerData":
        """Try to unpack ``raw_data`` using the exact ``version`` layout.

        Raises on the first byte-level inconsistency so the caller can retry
        with a lower protocol version as a fallback.
        """
        data = iter(raw_data)
        parse_var("I", data)  # data_size, we already know the buffer length
        device_type = DeviceType(parse_var("i", data))
        name = parse_string(data)
        metadata = MetaData.unpack(data, version)
        num_modes = parse_var("H", data)
        active_mode = parse_var("i", data)
        modes = []
        for x in range(num_modes):
            modes.append(ModeData.unpack(data, version, x))
        zones = parse_list(ZoneData, data, version)
        leds = parse_list(LEDData, data, version)
        colors = parse_list(RGBColor, data, version)

        led_alt_names: list[LEDAltName] = []
        flags = ControllerFlags.NONE
        if version >= 5:
            led_alt_names = parse_list(LEDAltName, data, version)
            flags = _safe_flag(ControllerFlags, parse_var("I", data))

        i = 0
        for zone in zones:
            zone.start_idx = i
            zone.leds = leds[i : i + zone.num_leds]
            zone.colors = colors[i : i + zone.num_leds]
            i += zone.num_leds

        return cls(
            name,
            metadata,
            device_type,
            leds,
            zones,
            modes,
            colors,
            active_mode,
            led_alt_names,
            flags,
        )

    @classmethod
    def unpack(cls, raw_data: bytes, version: int, start: int = 0) -> "ControllerData":
        """Unpack controller data, degrading through older versions on failure.

        Some OpenRGB server builds advertise protocol 5 but still send device
        blobs that look more like v4/v3 (or have one malformed nested struct).
        We try the advertised version first, then walk downwards. This is the
        same defensive strategy the OpenRGB GUI itself uses internally.
        """
        last_err: Optional[BaseException] = None
        for try_version in range(version, -1, -1):
            try:
                result = cls._unpack_one(raw_data, try_version)
            except PARSING_ERRORS as err:
                last_err = err
                _LOGGER.debug(
                    "ControllerData unpack failed at version=%s: %s (%d-byte blob)",
                    try_version,
                    err,
                    len(raw_data),
                )
                continue
            if try_version != version:
                _LOGGER.warning(
                    "OpenRGB server claimed protocol %s but we had to parse the "
                    "controller data as v%s. Some v5-only features will be "
                    "unavailable for this device.",
                    version,
                    try_version,
                )
            return result

        _LOGGER.error(
            "Unable to parse OpenRGB controller payload at any protocol "
            "version. First 64 bytes (hex): %s",
            raw_data[:64].hex(),
        )
        raise ControllerParsingError(
            "Unable to parse controller data at any protocol version"
        ) from last_err


@dataclass
class LocalProfile:
    controllers: list[ControllerData]

    def pack(self) -> bytes:
        data = struct.pack("16sI", b"OPENRGB_PROFILE\x00", 1)
        for dev in self.controllers:
            data += dev.pack(0)
        return data

    @classmethod
    def unpack(cls, profile: BinaryIO) -> "LocalProfile":
        header = profile.read(16 + struct.calcsize("I"))
        if struct.unpack("16s", header[:16])[0] != b"OPENRGB_PROFILE\x00":
            raise ValueError("The file is not an OpenRGB profile")
        version = struct.unpack("I", header[16:])[0]
        if version == 1:
            version = 0
        controllers = []
        while True:
            d = profile.read(struct.calcsize("I"))
            if len(d) < struct.calcsize("I"):
                break
            size = struct.unpack("I", d)[0]
            profile.seek(profile.tell() - struct.calcsize("I"))
            controllers.append(ControllerData.unpack(profile.read(size), version))
        return cls(controllers)


@dataclass
class Profile:
    name: str

    def pack(self) -> bytes:
        return bytes(f"{self.name}\0", "utf-8")

    @classmethod
    def unpack(cls, data: Iterator[int], version: int, *args) -> "Profile":
        return cls(parse_string(data))


@dataclass
class Plugin:
    name: str
    description: str
    version: str
    id: int
    sdk_version: int

    def pack(self):
        return b""

    @classmethod
    def unpack(cls, data: Iterator[int], version: int, *args) -> "Plugin":
        name = parse_string(data)
        description = parse_string(data)
        version_str = parse_string(data)
        plugin_id = parse_var("i", data)
        sdk_version = parse_var("I", data)
        return cls(name, description, version_str, plugin_id, sdk_version)


# ---------------------------------------------------------------------------
# Helper base classes used by :mod:`.orgb`.
# ---------------------------------------------------------------------------


class RGBObject:
    """Small mixin shared by the Device/Zone/LED API objects."""

    def __repr__(self):
        return f"{type(self).__name__}(name={getattr(self, 'name', '?')}, id={getattr(self, 'id', '?')})"

    def set_color(self, color: RGBColor, fast: bool = False):
        pass

    def clear(self):
        self.set_color(RGBColor(0, 0, 0))

    def update(self):
        self.comms.requestDeviceData(self.device_id)  # type: ignore[attr-defined]


class RGBContainer(RGBObject):
    """Mixin for objects that own more than one LED."""

    def __init__(self):
        self.colors: list[RGBColor] = []
        self._colors: list[RGBColor] = []
        self.leds: list = []

    def set_colors(self, colors: list[RGBColor], fast: bool = False):
        pass

    def show(self, fast: bool = False, force: bool = False):
        if len(self.colors) > len(self._colors):
            raise ValueError(
                f"`self.colors` is longer than expected length `{len(self._colors)}`"
            )
        if len(self.colors) < len(self._colors):
            raise ValueError(
                f"`self.colors` is shorter than expected length `{len(self._colors)}`"
            )
        changed = [
            (i, color) for i, color in enumerate(self.colors) if color != self._colors[i]
        ]
        if force:
            self.set_colors(self.colors, fast=True)
        elif not changed:
            return
        elif len(changed) == 1:
            self.leds[changed[0][0]].set_color(changed[0][1], fast=True)
        else:
            self.set_colors(self.colors, fast=True)
        self._colors = self.colors[:]
        if not fast:
            self.update()
