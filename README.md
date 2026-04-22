# OpenRGB (SDK v5) — Home Assistant custom integration

A Home Assistant integration for [OpenRGB](https://openrgb.org/) that speaks
the latest **SDK Protocol v5** introduced in OpenRGB 1.0rc2 (September 2025).

It is a drop-in replacement for the integration that ships with Home Assistant
Core, and fixes the crashes you get with OpenRGB 1.0 + modern hardware:

- `ValueError: 256 is not a valid ZoneType`
- `ValueError: 64 is not a valid ModeColors`
- `KeyError: "OpenRGB Effects Plugin"` when 3rd-party plugins are installed
- Silent hangs / `SDKVersionError` against newer OpenRGB servers

## What this integration does

- Exposes every OpenRGB-controlled device as a **Light** entity (with color,
  brightness, and every device-reported effect as a HA effect).
- Exposes a **Select** entity for loading OpenRGB profiles.
- Creates a parent *OpenRGB SDK Server* device in the device registry and
  attaches every discovered device to it.
- Full SDK Protocol v5 support: zone flags, controller flags, LED alternate
  names, segment clear/add, device rescan.
- Resilient parsing: unknown zone / device / mode-color enum values from newer
  OpenRGB builds are mapped to an `UNKNOWN` sentinel instead of crashing.

## Prerequisites

1. **OpenRGB** installed (Windows / Linux / macOS). 0.9 or later works,
   1.0rc2+ unlocks the v5 features.
2. OpenRGB's **SDK Server** must be running (`Settings → SDK Server → Start at
   application startup`).
3. No firewall between Home Assistant and the machine running OpenRGB. The
   default port is **6742**.

## Installation

### Option A — HACS (recommended)

1. In HACS, open **Integrations → ⋯ → Custom repositories**.
2. Add this repository's URL, category **Integration**.
3. Install **OpenRGB (SDK v5)**, then **restart Home Assistant**.
4. Go to **Settings → Devices & services → Add integration**, search for
   *OpenRGB*, and fill in the host/port.

### Option B — manual

1. Copy the `custom_components/openrgb/` folder into your Home Assistant
   `config/custom_components/` directory.
2. Restart Home Assistant.
3. Add the integration from **Settings → Devices & services**.

The custom component reuses the `openrgb` domain so it **transparently
replaces** the core integration — your existing entities and automations keep
working.

## Configuration

Added entirely through the UI. Fields:

| Field | Default        | Description                                     |
| ----- | -------------- | ----------------------------------------------- |
| Name  | —              | Display name for this SDK server                |
| Host  | —              | IP/hostname of the machine running OpenRGB      |
| Port  | 6742           | Port the SDK server listens on                  |

## About the patched `openrgb-python` library

To avoid the wait for an upstream PyPI release, a patched fork of
[jath03/openrgb-python](https://github.com/jath03/openrgb-python) is vendored
inside this integration at `custom_components/openrgb/_vendored_openrgb/`.
The component imports from that local module exclusively, so it works even if
a different version of `openrgb-python` is already installed in Home
Assistant's Python environment.

The patched library:

- bumps `OPENRGB_PROTOCOL_VERSION` from 4 to 5;
- parses all v5 additions (`zone_flags`, `controller_flags`, `led_alt_names`);
- exposes `CLEARSEGMENTS`, `ADDSEGMENT`, and `REQUEST_RESCAN_DEVICES` packets;
- maps unknown enum values to an `UNKNOWN` sentinel instead of raising
  `ValueError`;
- ignores unknown SDK plugins instead of raising `KeyError`.

## Credits

- [OpenRGB](https://openrgb.org/) — the amazing RGB control app this is built on.
- [@jath03](https://github.com/jath03) — upstream `openrgb-python` client
  (GPLv3), whose code forms the base of the vendored fork.
- Home Assistant Core `openrgb` integration (by @felipecrs), whose entity and
  coordinator design this integration mirrors.

## License

GPLv3 — inherited from `openrgb-python`. See `LICENSE`.
