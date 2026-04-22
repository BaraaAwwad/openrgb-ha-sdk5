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

## Publish this repo to GitHub (no “device code” / broken browser flow)

If `gh auth login` or GitHub’s device page does not work in your environment, use a **Personal Access Token** and plain `git`. Your project is already a git repo with an initial commit on branch `main`.

1. On GitHub (normal website): **New repository** → name it e.g. `openrgb-ha-sdk5` → **Public** → **do not** add README / .gitignore / license (keep it empty).
2. Create a token: **GitHub → Settings → Developer settings → Personal access tokens**.  
   - **Fine-grained:** your account, repository access = only this repo, **Contents: Read and write**.  
   - Or **Classic:** enable **`repo`** scope.
3. In a terminal:

```bash
cd /Users/bara/src/openRGB-integration
git remote add origin https://github.com/YOUR_USER/openrgb-ha-sdk5.git
git push -u origin main
```

When Git asks for a password, paste the **token** (not your GitHub account password).

4. Optional: tag a release for HACS:

```bash
git tag -a v1.0.0 -m "v1.0.0"
git push origin v1.0.0
```

5. In `custom_components/openrgb/manifest.json`, set `documentation` and `issue_tracker` to your real repo URL, commit, and push again.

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

## Troubleshooting — “it says connected but no devices / nothing applies”

The most common cause is that the OpenRGB server advertises SDK v5 but sends
you a controller payload this client can’t fully parse for *one specific
device* — and with the stock integration a single bad device kills the whole
list silently. **v1.1.0** fixes that. To confirm what’s going on on your setup,
enable debug logs:

1. In `configuration.yaml`, add:

   ```yaml
   logger:
     default: info
     logs:
       custom_components.openrgb: debug
       custom_components.openrgb._vendored_openrgb: debug
   ```

2. Restart Home Assistant and reload the OpenRGB integration.
3. In **Settings → System → Logs → Load full logs**, search for `openrgb`.

You should see lines like:

- `Connected to OpenRGB at <host>:6742 using protocol v5 (server caps v5)` — the handshake succeeded.
- `OpenRGB replied with N controllers` — how many devices the server sees.
- `Got controller data for device #X: Y bytes (protocol v5)` — one line per device.
- `OpenRGB coordinator refreshed K device(s) (protocol v5)` — how many survived parsing.

If you see `Failed to parse controller data for device #X …` or
`OpenRGB reported N controllers but only K parsed cleanly.`, copy the error
line *and the accompanying `First 64 bytes: …` hex dump* and open an issue —
that’s the exact blob the server is sending us, and we can add a targeted fix
in the parser.

If OpenRGB on the PC says “Client connected” but commands don’t actually
change any LEDs, double-check that:

- the active **mode** in OpenRGB supports per-LED color (e.g. *Direct* or
  *Static*), because some modes (*Off*, *Spectrum Cycle*…) ignore colors from
  the SDK by design;
- nothing else is fighting for the device — closing the OpenRGB GUI usually
  resolves duplicate-client squabbles;
- you do not have OpenRGB Effects or another plugin driving the device in a
  tight loop, which will overwrite anything the SDK client sends.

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
