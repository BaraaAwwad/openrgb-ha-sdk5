"""Socket-level OpenRGB SDK client.

Forked from upstream ``openrgb-python``. Protocol version bumped to 5 and the
unknown packet-type handler degrades gracefully instead of silently breaking
the read loop.
"""

from __future__ import annotations

import platform
import socket
import struct
import threading
from typing import Callable, Optional

from . import utils

OPENRGB_PROTOCOL_VERSION = 5

if platform.system() == "Linux":
    NOSIGNAL: int = socket.MSG_NOSIGNAL
else:
    NOSIGNAL = 0


class NetworkClient:
    """A thin, threaded client for the OpenRGB SDK socket protocol."""

    def __init__(
        self,
        update_callback: Callable,
        address: str = "127.0.0.1",
        port: int = 6742,
        name: str = "openrgb-python",
        protocol_version: Optional[int] = None,
    ):
        self.lock = threading.Lock()
        self.callback = update_callback
        self.sock: Optional[socket.socket] = None
        self.max_protocol_version = OPENRGB_PROTOCOL_VERSION
        if protocol_version is not None:
            if protocol_version > self.max_protocol_version:
                raise utils.SDKVersionError(
                    f"Requested protocol version {protocol_version} is greater "
                    f"than maximum supported version {self.max_protocol_version}"
                )
            self._protocol_version = protocol_version
        else:
            self._protocol_version = OPENRGB_PROTOCOL_VERSION
        self.address = address
        self.port = port
        self.name = name
        self.start_connection()

    # ------------------------------------------------------------------ #
    # Connection management                                               #
    # ------------------------------------------------------------------ #

    def start_connection(self):
        if self.sock is not None:
            return
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.settimeout(1.0)
        try:
            self.sock.connect((self.address, self.port))
        except OSError:
            self.sock = None
            raise

        self.send_header(
            0, utils.PacketType.REQUEST_PROTOCOL_VERSION, struct.calcsize("I")
        )
        self.send_data(struct.pack("I", self._protocol_version), False)
        try:
            self.read()
        except socket.timeout:
            self._protocol_version = 0
            try:
                self.lock.release()
            except RuntimeError:
                pass
        self.sock.settimeout(10.0)

        name_bytes = bytes(f"{self.name}\0", "utf-8")
        self.send_header(0, utils.PacketType.SET_CLIENT_NAME, len(name_bytes))
        self.send_data(name_bytes)

    def stop_connection(self):
        try:
            self.lock.release()
        except Exception:  # noqa: BLE001 - best effort release
            pass
        if self.sock is not None:
            try:
                self.sock.close()
            finally:
                self.sock = None

    # ------------------------------------------------------------------ #
    # Read / write primitives                                             #
    # ------------------------------------------------------------------ #

    def _recv_exact(self, size: int) -> bytes:
        assert self.sock is not None
        buf = bytearray()
        while len(buf) < size:
            chunk = self.sock.recv(size - len(buf))
            if not chunk:
                raise utils.OpenRGBDisconnected()
            buf.extend(chunk)
        return bytes(buf)

    def _drain(self, size: int):
        """Silently read and throw away ``size`` bytes from the socket."""
        if size <= 0:
            return
        assert self.sock is not None
        remaining = size
        while remaining > 0:
            chunk = self.sock.recv(min(4096, remaining))
            if not chunk:
                raise utils.OpenRGBDisconnected()
            remaining -= len(chunk)

    def read(self):
        if not self.connected:
            raise utils.OpenRGBDisconnected()

        header = bytearray(utils.HEADER_SIZE)
        try:
            self.sock.recv_into(header)  # type: ignore[union-attr]
        except utils.CONNECTION_ERRORS as err:
            self.stop_connection()
            raise utils.OpenRGBDisconnected() from err

        if header == b"\x00" * utils.HEADER_SIZE:
            self.stop_connection()
            raise utils.OpenRGBDisconnected()

        buff = list(struct.unpack("ccccIII", header))
        if buff[:4] != [b"O", b"R", b"G", b"B"]:
            # Bad magic: treat as disconnection, don't loop forever.
            self.stop_connection()
            raise utils.OpenRGBDisconnected("Invalid packet magic received")

        device_id, raw_type, packet_size = buff[4:]
        try:
            packet_type = utils.PacketType(raw_type)
        except ValueError:
            packet_type = None  # type: ignore[assignment]

        try:
            if packet_type == utils.PacketType.REQUEST_CONTROLLER_COUNT:
                buff = struct.unpack("I", self._recv_exact(packet_size))
                self._release_lock()
                self.callback(device_id, packet_type, buff[0])

            elif packet_type == utils.PacketType.REQUEST_CONTROLLER_DATA:
                data = self._recv_exact(packet_size)
                self._release_lock()
                try:
                    self.callback(
                        device_id,
                        packet_type,
                        utils.ControllerData.unpack(data, self._protocol_version),
                    )
                except utils.PARSING_ERRORS as err:
                    raise utils.ControllerParsingError(
                        f"Unable to parse data from request `{packet_type}` "
                        f"for device #{device_id}"
                    ) from err

            elif packet_type == utils.PacketType.DEVICE_LIST_UPDATED:
                assert device_id == 0 and packet_size == 0
                self.read()
                self.callback(device_id, packet_type, 0)

            elif packet_type == utils.PacketType.REQUEST_PROTOCOL_VERSION:
                server_version = struct.unpack("I", self._recv_exact(packet_size))[0]
                self.max_protocol_version = min(server_version, OPENRGB_PROTOCOL_VERSION)
                self._protocol_version = min(
                    self.max_protocol_version, self._protocol_version
                )
                self._release_lock()

            elif packet_type == utils.PacketType.REQUEST_PROFILE_LIST:
                data = self._recv_exact(packet_size)
                idata = iter(data)
                for _ in range(4):
                    next(idata)
                self._release_lock()
                self.callback(
                    device_id,
                    packet_type,
                    utils.parse_list(utils.Profile, idata, self._protocol_version),
                )

            elif packet_type == utils.PacketType.REQUEST_PLUGIN_LIST:
                data = self._recv_exact(packet_size)
                idata = iter(data)
                for _ in range(4):
                    next(idata)
                self._release_lock()
                self.callback(
                    device_id,
                    packet_type,
                    utils.parse_list(utils.Plugin, idata, self._protocol_version),
                )

            elif packet_type == utils.PacketType.PLUGIN_SPECIFIC:
                data = self._recv_exact(packet_size)
                idata = iter(data)
                self._release_lock()
                self.callback(device_id, packet_type, idata)

            else:
                # Unknown or unsupported packet type: drain the body and move on.
                self._drain(packet_size)
                self._release_lock()

        except utils.CONNECTION_ERRORS as err:
            self.stop_connection()
            raise utils.OpenRGBDisconnected() from err

    # ------------------------------------------------------------------ #
    # Request helpers                                                     #
    # ------------------------------------------------------------------ #

    def requestDeviceData(self, device: int):
        if not self.connected:
            raise utils.OpenRGBDisconnected()
        self.send_header(
            device,
            utils.PacketType.REQUEST_CONTROLLER_DATA,
            struct.calcsize("I"),
        )
        self.send_data(struct.pack("I", self._protocol_version), False)
        self.read()

    def requestDeviceNum(self):
        self.send_header(0, utils.PacketType.REQUEST_CONTROLLER_COUNT, 0)
        self.read()

    def requestProfileList(self):
        self.send_header(0, utils.PacketType.REQUEST_PROFILE_LIST, 0)
        self.read()

    def requestPluginList(self):
        self.send_header(0, utils.PacketType.REQUEST_PLUGIN_LIST, 0)
        self.read()

    def requestRescanDevices(self):
        """Protocol v5: ask the server to rescan its devices."""
        if self._protocol_version < 5:
            raise utils.SDKVersionError(
                "Device rescan is only supported on protocol versions >= 5"
            )
        self.send_header(0, utils.PacketType.REQUEST_RESCAN_DEVICES, 0)

    # ------------------------------------------------------------------ #
    # Raw socket writes                                                   #
    # ------------------------------------------------------------------ #

    def send_header(
        self,
        device_id: int,
        packet_type: utils.PacketType,
        packet_size: int,
        release_lock: bool = True,
    ):
        self.check_version(packet_type)
        if not self.connected:
            raise utils.OpenRGBDisconnected()

        if not self.lock.acquire(timeout=10):
            raise utils.OpenRGBDisconnected(
                "SDK server did not respond to previous request"
            )

        try:
            data = struct.pack(
                "ccccIII",
                b"O",
                b"R",
                b"G",
                b"B",
                device_id,
                int(packet_type),
                packet_size,
            )
            sent = self.sock.send(data, NOSIGNAL)  # type: ignore[union-attr]
            if sent != len(data):
                self.stop_connection()
                raise utils.OpenRGBDisconnected()

            # Only release immediately for "fire-and-forget" packets.
            if (
                release_lock
                and packet_size == 0
                and packet_type
                not in (
                    utils.PacketType.REQUEST_CONTROLLER_COUNT,
                    utils.PacketType.REQUEST_CONTROLLER_DATA,
                    utils.PacketType.REQUEST_PROTOCOL_VERSION,
                    utils.PacketType.REQUEST_PROFILE_LIST,
                    utils.PacketType.REQUEST_PLUGIN_LIST,
                    utils.PacketType.PLUGIN_SPECIFIC,
                )
            ):
                self._release_lock()
        except utils.CONNECTION_ERRORS as err:
            self.stop_connection()
            raise utils.OpenRGBDisconnected() from err

    def send_data(self, data: bytes, release_lock: bool = True):
        if not self.connected:
            raise utils.OpenRGBDisconnected()
        try:
            sent = self.sock.send(data, NOSIGNAL)  # type: ignore[union-attr]
            if sent != len(data):
                self.stop_connection()
                raise utils.OpenRGBDisconnected()
            if release_lock:
                self._release_lock()
        except utils.CONNECTION_ERRORS as err:
            self.stop_connection()
            raise utils.OpenRGBDisconnected() from err

    # ------------------------------------------------------------------ #
    # Misc                                                                #
    # ------------------------------------------------------------------ #

    def check_version(self, packet_type: utils.PacketType):
        if self._protocol_version < 2 and packet_type in (
            utils.PacketType.REQUEST_PROFILE_LIST,
            utils.PacketType.REQUEST_SAVE_PROFILE,
            utils.PacketType.REQUEST_LOAD_PROFILE,
            utils.PacketType.REQUEST_DELETE_PROFILE,
        ):
            raise utils.SDKVersionError(
                "Profile controls not supported on protocol versions < 2. "
                "You probably need to update OpenRGB."
            )
        if (
            self._protocol_version < 3
            and packet_type == utils.PacketType.RGBCONTROLLER_SAVEMODE
        ):
            raise utils.SDKVersionError(
                "Saving modes not supported on protocol versions < 3. "
                "You probably need to update OpenRGB."
            )
        if self._protocol_version < 4 and packet_type in (
            utils.PacketType.REQUEST_PLUGIN_LIST,
            utils.PacketType.PLUGIN_SPECIFIC,
        ):
            raise utils.SDKVersionError(
                "Plugin controls not supported on protocol versions < 4. "
                "You probably need to update OpenRGB."
            )
        if self._protocol_version < 5 and packet_type in (
            utils.PacketType.REQUEST_RESCAN_DEVICES,
            utils.PacketType.RGBCONTROLLER_CLEARSEGMENTS,
            utils.PacketType.RGBCONTROLLER_ADDSEGMENT,
        ):
            raise utils.SDKVersionError(
                "Rescan / segment editing not supported on protocol versions < 5. "
                "You probably need to update OpenRGB."
            )

    def _release_lock(self):
        try:
            self.lock.release()
        except RuntimeError:
            pass

    @property
    def connected(self) -> bool:
        return self.sock is not None
