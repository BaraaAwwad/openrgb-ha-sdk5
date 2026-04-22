"""Socket-level OpenRGB SDK client.

Forked from upstream ``openrgb-python``. Protocol version bumped to 5 and the
unknown packet-type handler degrades gracefully instead of silently breaking
the read loop.
"""

from __future__ import annotations

import logging
import platform
import socket
import struct
import threading
from typing import Callable, Optional

from . import utils

_LOGGER = logging.getLogger(__name__)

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
        # 2 seconds is generous for a handshake on localhost or LAN while
        # keeping the "I'm talking to an ancient OpenRGB" fallback snappy.
        self.sock.settimeout(2.0)
        try:
            self.sock.connect((self.address, self.port))
        except OSError:
            self.sock = None
            raise

        try:
            self.send_header(
                0, utils.PacketType.REQUEST_PROTOCOL_VERSION, struct.calcsize("I")
            )
            self.send_data(struct.pack("I", self._protocol_version), False)
            self.read()
        except utils.OpenRGBDisconnected as err:
            # Very old servers don't reply to REQUEST_PROTOCOL_VERSION at all.
            # Reopen the socket silently and proceed as a v0 client.
            _LOGGER.warning(
                "OpenRGB server at %s:%d did not respond to the protocol "
                "handshake (%s); falling back to protocol v0.",
                self.address,
                self.port,
                err,
            )
            self._protocol_version = 0
            self.max_protocol_version = 0
            self._release_lock()
            # Re-establish the socket so subsequent calls don't see a closed FD.
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.sock.settimeout(2.0)
            self.sock.connect((self.address, self.port))

        self.sock.settimeout(10.0)

        _LOGGER.info(
            "Connected to OpenRGB at %s:%d using protocol v%d (server caps v%d)",
            self.address,
            self.port,
            self._protocol_version,
            self.max_protocol_version,
        )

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

        # Read the 16-byte header deterministically. ``recv_into`` may return
        # fewer bytes if TCP splits the delivery, so loop until we have a
        # complete header.
        try:
            header = self._recv_exact(utils.HEADER_SIZE)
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
                _LOGGER.debug(
                    "OpenRGB replied with %d controllers", buff[0]
                )
                self.callback(device_id, packet_type, buff[0])

            elif packet_type == utils.PacketType.REQUEST_CONTROLLER_DATA:
                data = self._recv_exact(packet_size)
                self._release_lock()
                _LOGGER.debug(
                    "Got controller data for device #%d: %d bytes (protocol v%d)",
                    device_id,
                    len(data),
                    self._protocol_version,
                )
                try:
                    controller_data = utils.ControllerData.unpack(
                        data, self._protocol_version
                    )
                except utils.PARSING_ERRORS as err:
                    # Per-device soft failure: we log and return a best-effort
                    # empty stub so the rest of the device list survives.
                    _LOGGER.error(
                        "Failed to parse controller data for device #%d (%d "
                        "bytes, protocol v%d): %s. First 64 bytes: %s",
                        device_id,
                        len(data),
                        self._protocol_version,
                        err,
                        data[:64].hex(),
                    )
                    self.callback(device_id, packet_type, None)
                else:
                    self.callback(device_id, packet_type, controller_data)

            elif packet_type == utils.PacketType.DEVICE_LIST_UPDATED:
                # DEVICE_LIST_UPDATED is a zero-body push notification from the
                # server. We just have to poke the client so it re-requests
                # the device list. The old upstream implementation called
                # ``self.read()`` here which blocked waiting for a packet that
                # never comes.
                self._drain(packet_size)
                self._release_lock()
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
                _LOGGER.debug(
                    "Ignoring unknown OpenRGB packet type=%s size=%d",
                    raw_type,
                    packet_size,
                )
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
            self.sock.sendall(data)  # type: ignore[union-attr]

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
            # ``sendall`` guarantees the entire buffer reaches the socket, or
            # raises. This matters for color updates that can be kilobytes long
            # on matrix devices where a short ``send`` would desync the wire
            # protocol and the OpenRGB v5 server would silently disconnect us.
            self.sock.sendall(data)  # type: ignore[union-attr]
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
