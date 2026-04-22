"""Vendored openrgb-python fork with OpenRGB SDK Protocol v5 support.

Upstream: https://github.com/jath03/openrgb-python (GPLv3)

This copy has been modified to:
    * Advertise OPENRGB_PROTOCOL_VERSION = 5 (the latest protocol shipped with
      OpenRGB 1.0rc2 / "Plugin API v4").
    * Parse the new v5 fields: zone flags, controller flags, and LED alternate
      names.
    * Expose the new v5 packets: ``REQUEST_RESCAN_DEVICES``,
      ``RGBCONTROLLER_CLEARSEGMENTS`` and ``RGBCONTROLLER_ADDSEGMENT``.
    * Gracefully tolerate unknown enum values (new ``ZoneType``/``DeviceType``/
      ``ModeColors`` values emitted by recent OpenRGB builds) instead of
      raising ``ValueError`` and crashing parsing.
    * Tolerate unknown plugin types without raising ``KeyError``.

All imports inside this package are relative so the code cannot collide with
a globally-installed ``openrgb`` package.
"""

from . import utils
from .orgb import OpenRGBClient

__all__ = ["utils", "OpenRGBClient"]
