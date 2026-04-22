"""DataUpdateCoordinator for the OpenRGB (SDK v5) custom integration."""

from __future__ import annotations

import asyncio
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)

from ._vendored_openrgb import OpenRGBClient
from ._vendored_openrgb.orgb import Device
from .const import (
    CONNECTION_ERRORS,
    DEFAULT_CLIENT_NAME,
    DOMAIN,
    SCAN_INTERVAL,
    UID_SEPARATOR,
)

_LOGGER = logging.getLogger(__name__)

type OpenRGBConfigEntry = ConfigEntry[OpenRGBCoordinator]


class OpenRGBCoordinator(DataUpdateCoordinator[dict[str, Device]]):
    """Fetches and caches OpenRGB device state."""

    client: OpenRGBClient

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: OpenRGBConfigEntry,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=SCAN_INTERVAL,
            config_entry=config_entry,
            request_refresh_debouncer=Debouncer(
                hass, _LOGGER, cooldown=0.5, immediate=False
            ),
        )
        self.host: str = config_entry.data[CONF_HOST]
        self.port: int = config_entry.data[CONF_PORT]
        self.entry_id: str = config_entry.entry_id
        self.server_address = f"{self.host}:{self.port}"
        self.client_lock = asyncio.Lock()

        config_entry.async_on_unload(self.async_client_disconnect)

    async def _async_setup(self) -> None:
        """Establish the initial connection to the SDK server."""
        try:
            self.client = await self.hass.async_add_executor_job(
                OpenRGBClient,
                self.host,
                self.port,
                DEFAULT_CLIENT_NAME,
            )
        except CONNECTION_ERRORS as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={
                    "server_address": self.server_address,
                    "error": str(err),
                },
            ) from err

    async def _async_update_data(self) -> dict[str, Device]:
        async with self.client_lock:
            try:
                await self.hass.async_add_executor_job(self._client_update)
            except CONNECTION_ERRORS as err:
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="communication_error",
                    translation_placeholders={
                        "server_address": self.server_address,
                        "error": str(err),
                    },
                ) from err

        result: dict[str, Device] = {}
        for device in self.client.devices:
            if device is None:
                continue
            try:
                key = self._get_device_key(device)
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning(
                    "Skipping OpenRGB device %r: could not compute key: %s",
                    getattr(device, "name", "?"),
                    err,
                )
                continue
            result[key] = device
        _LOGGER.debug(
            "OpenRGB coordinator refreshed %d device(s) (protocol v%s)",
            len(result),
            self.client.protocol_version,
        )
        return result

    def _client_update(self) -> None:
        try:
            self.client.update()
        except CONNECTION_ERRORS:
            self.client.disconnect()
            self.client.connect()
            self.client.update()

    def _get_device_key(self, device: Device) -> str:
        """Build a stable device key that survives index reshuffles."""
        parts = (
            self.entry_id,
            device.type.name,
            device.metadata.vendor or "none",
            device.metadata.description or "none",
            device.metadata.serial or "none",
            device.metadata.location or "none",
        )
        return UID_SEPARATOR.join(parts)

    async def async_client_disconnect(self, *args) -> None:
        if not hasattr(self, "client"):
            return
        async with self.client_lock:
            await self.hass.async_add_executor_job(self.client.disconnect)

    def get_client_protocol_version(self) -> str:
        return f"{self.client.protocol_version} (Protocol)"

    def get_device_name(self, device_key: str) -> str:
        """Disambiguate devices with the same name using a numeric suffix."""
        device = self.data[device_key]
        device_name = device.name

        devices_with_same_name = [
            (key, dev) for key, dev in self.data.items() if dev.name == device_name
        ]
        if len(devices_with_same_name) == 1:
            return device_name

        devices_with_same_name.sort(key=lambda item: item[1].id)
        for idx, (key, _) in enumerate(devices_with_same_name, start=1):
            if key == device_key:
                return f"{device_name} {idx}"

        return device_name  # pragma: no cover
