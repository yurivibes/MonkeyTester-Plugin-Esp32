# MonkeyTester-Plugin-Esp32

The `ESP32-SENSOR` device plugin for
MonkeyTester. It owns
the **`role: sensor`** ESP32 boards plugged into its host, flashes prebuilt
firmware onto them, and relays a test's expectations (how the board should
answer the app: a broken sensor reading, an HTTP error, a hang, going offline,
…) to the board.

Hub/server boards and the fake software server are **not here**: they belong to
the sibling plugin MonkeyTester-Plugin-Server
(`ESP32-SERVER`, on :8093). The two plugins discover the same nodes but split
them by role: each probes a board's firmware `status`, keeps only its own role,
and shares the boards through per-node console locks and a role cache, so two
plugin processes never open the same serial console.

MonkeyTester reaches it only through the shared **Device Plugin API**
(`PLUGIN_API.md` in the MonkeyTester repo). Boards are driven over their serial
console with the **MT control protocol** (`docs/mt-control.md` in
the sensor firmware),
which that firmware's `…-test` builds include.

```
MonkeyTester ──HTTP (plugin API)──► esp32_plugin.py :8091 (Linux or macOS)
                                     ├── esptool ───────────► flash
                                     └── serial (MT control) ► ESP32 sensor boards
                                        (hub/server boards → ESP32-SERVER plugin :8093)
```

A board's **role** (`sensor` or `hub`, from its firmware's status; see
`docs/hub-protocol.md` in the server firmware) decides which plugin owns it.
Here, `device=sensor` (the default) or `device=<mac>`; `device=hub`/`server` is
answered with `wrong_plugin` — run the step against the ESP32-SERVER plugin
instead. When this plugin finds a hub board it drops it and releases its
console lock so ESP32-SERVER can adopt it.

## Install

| Dependency | Why | Required |
|---|---|---|
| Python 3.10 or newer | the plugin | yes |
| pyserial | the boards' serial consoles | yes |
| esptool | `flash`, and resetting native USB-Serial-JTAG boards | yes |
| Membership of the `dialout` group | opening `/dev/ttyUSB*` / `/dev/ttyACM*` | on Linux |

```bash
git clone <repo-url> ~/Workspace/MonkeyTester-Esp32-Sensor
cd ~/Workspace/MonkeyTester-Esp32-Sensor
```

`~/Workspace/MonkeyTester-Esp32-Sensor` is the path the systemd unit in `packaging/` expects.

### With Nix (Linux or macOS)

Needs Nix with flakes enabled (`experimental-features = nix-command flakes` in
`~/.config/nix/nix.conf`). The flake brings Python, the Python packages and esptool, so
there is nothing else to install:

```bash
nix run .#tests            # unit tests against fake boards
nix run                    # the plugin on 127.0.0.1:8091 (loopback only)
nix develop                # a shell with python3 + the packages + esptool
```

### Without Nix

**Debian / Ubuntu:**

```bash
sudo apt-get install -y python3 python3-venv git
python3 -m venv .venv
.venv/bin/pip install pyserial esptool
```

**macOS (Homebrew):**

```bash
brew install python git
python3 -m venv .venv
.venv/bin/pip install pyserial esptool
```

The plugin finds esptool on `PATH`, else runs `<its python> -m esptool`, so the venv's copy
is enough.

### Serial-port access (Linux)

```bash
sudo usermod -aG dialout "$USER"   # then log out and back in
id -nG | grep -w dialout           # prints dialout when it worked
```

### Verify

```bash
# With Nix
nix run .#tests
nix develop -c esptool version

# Without Nix
.venv/bin/python -c "import serial, esptool"
.venv/bin/python -m unittest discover -s tests
```

The tests use a fake board and a fake esptool, so they need no hardware. Then start the
plugin (below) and check `curl -s localhost:8091/health`.

## Run it

Install the dependencies first (see [Install](#install)), then:

```bash
nix run                          # plugin on 127.0.0.1:8091 (loopback only)
.venv/bin/python esp32_plugin.py # the same, without Nix
```

Check it with `curl localhost:8091/health` and `curl localhost:8091/devices`.

`GET /docs` serves this README as a self-contained HTML page
(`curl localhost:8091/docs`, or open it in a browser); with a token set it
needs the `X-Plugin-Token` header like every route but `/health`. `GET /health`
advertises it as `"docs": "/docs"`, and the field is omitted when README.md
can't be read next to `plugin_server.py` (then `/docs` answers 404). The Nix
package ships the whole checkout, README.md included. The viewer shows a
**Documentation** link under the plugin's address on its /plugins page when the
field is there and fetches the page through its own `/plugins/docs/ESP32-SENSOR`
route with the saved token.

On Linux the user needs to be in the `dialout` group. Boards are found by globbing
the usual USB ports (`/dev/serial/by-id/*`, `/dev/ttyUSB*`, `/dev/ttyACM*` on Linux;
`/dev/cu.usbserial-*`, `/dev/cu.SLAB_USBtoUART*`, `/dev/cu.wchusbserial*`,
`/dev/cu.usbmodem*` on macOS) every 5 s; set `ESP32_PORTS` (comma-separated ports
or globs) to pin them. A board is reached either through a
CP2102N UART bridge (`/dev/ttyUSB*`) or over its own USB-Serial-JTAG interface
(`/dev/ttyACM*`); `GET /devices` reports which in `details.port_kind`, together
with the node it is on. The native interface identifies the board before it
answers anything: its USB serial number is the board's MAC.

### Environment variables

Also listed at the top of `esp32_plugin.py`:

| Variable | Default | What |
|---|---|---|
| `PLUGIN_BIND` | `127.0.0.1` | Listen address (loopback only by default) |
| `PLUGIN_PORT` | `8091` | Listen port |
| `PLUGIN_TOKEN` | unset | Required as `X-Plugin-Token` on every request but `GET /health`; mandatory (at least 16 characters) when `PLUGIN_BIND` is not loopback |
| `PLUGIN_UPLOAD_DIR` | `<tmp>/mt-plugin-uploads` | Where `POST /uploads` unpacks zips |
| `PLUGIN_ACCESS_LOG` | unset | Any non-empty value logs every HTTP request to stderr |
| `ESP32_PORTS` | the per-OS globs above | Comma-separated serial ports or globs to use |
| `ESP32_BAUD` | `115200` | Console baud rate (UART bridge only) |
| `ESP32_FLASH_BAUD` | `460800` | esptool baud rate (UART bridge only) |
| `ESPTOOL` | `esptool` on `PATH`, else `<python> -m esptool` | esptool command |
| `ESP32_FIRMWARE_ROOT` | the working directory | Relative `firmware_dir` values resolve against it; `flash` may read under it |
| `ESP32_FIRMWARE_ROOTS` | unset | Extra directories (`:`-separated) `flash` may read firmware from |
| `ESP32_READY_TIMEOUT_S` | `20` | How long to wait for `@mt - ready` after a boot (seconds; a non-numeric value means the default) |
| `ESP32_USJ_REAPPEAR_S` | `10` | How long to wait for a native USB-Serial-JTAG node to come back after esptool's reset (seconds; a non-numeric value means the default) |
| `ESP32_LOCK_DIR` | `/tmp/mt-esp32-locks` | Per-node console lock files, **shared** with the ESP32-SERVER plugin |
| `ESP32_ROLE_CACHE` | `/tmp/mt-esp32-roles.json` | Board-role cache, **shared** with the ESP32-SERVER plugin |

Keep both plugins' `ESP32_LOCK_DIR` and `ESP32_ROLE_CACHE` in sync: they are
the board-ownership protocol between the two processes.

### HTTP API

The routes of the shared Device Plugin API (contract `monkeytester-plugin`,
`contract_version` 1):

| Route | What |
|---|---|
| `GET /health` | Contract, plugin name/version, device count, capabilities (`events`, `uploads`), device error, `docs`; the host OS and name only to authorized callers. Never needs the token |
| `GET /docs` | This README as an HTML page |
| `GET /devices` | The owned boards (`id`, `kind: esp32`, `model`, `state`: `ready`/`busy`/`offline`/`error`, `details`) |
| `GET /actions` | The actions with their parameter schemas ([ACTIONS.md](ACTIONS.md)) |
| `POST /jobs` | Start an action: `{"device", "action", "params", "timeout_ms"}` (at most one hour) → 202 with the job |
| `GET /jobs/<id>?wait=<s>` | The job; `wait` long-polls up to 60 s for it to finish |
| `POST /jobs/<id>/cancel` | Cancel a job (state `cancelled`) |
| `GET /events?device=<id>&since=<seq>` | Server-sent events: `serial` (every console line), `state` (a board ready, offline, removed or moved to a new node) and `job` (job snapshots) |
| `POST /uploads` | A zip of a firmware build (at most 64 MiB) → 201 `{"upload": "upload:<id>", "path"}` for `flash` |

### Network access and the token

The plugin API listens on **127.0.0.1 only** by default (`PLUGIN_BIND`), which is
all the viewer needs when it runs on the same host (it reaches the plugin at
`http://127.0.0.1:8091`). The sibling ESP32-SERVER plugin has the same defaults.

To reach the plugin from another machine, bind it to a LAN address **and** set a
token, or it refuses to start (exit code 2, with the reason on stderr):

```bash
export PLUGIN_TOKEN=$(openssl rand -hex 32)    # at least 16 characters
PLUGIN_BIND=0.0.0.0 PLUGIN_TOKEN=$PLUGIN_TOKEN nix run
curl -s -H "X-Plugin-Token: $PLUGIN_TOKEN" http://<plugin-host>:8091/devices
```

With a token set, every request except `GET /health` needs the
`X-Plugin-Token` header (401 otherwise); on loopback the token is optional and,
when set, enforced the same way. The viewer keeps each plugin's token in
**Settings → Configuration → Service tokens** (its old `PLUGIN_TOKEN` /
`MT_PLUGIN_TOKEN_<NAME>` environment variables are imported there once on its
first start, then ignored). There is no TLS: use a VPN or Tailscale to reach the
plugin across untrusted networks.

`flash` only reads firmware from `ESP32_FIRMWARE_ROOT` (default: the working
directory), any extra directory listed in `ESP32_FIRMWARE_ROOTS`
(`:`-separated), the upload directory and `/nix/store`; other paths, `..` and
symlinks out of those roots are refused. Details and limits: [SECURITY.md](SECURITY.md).

To keep it running: `packaging/systemd/monkeytester-esp32-sensor.service` (Linux,
user unit) or `packaging/launchd/com.blackjackfruit.monkeytester-esp32-sensor.plist`
(macOS LaunchAgent). Run the ESP32-SERVER plugin's unit alongside it; the split
happens by itself through the lock files and role cache.

### Start and stop

While it runs, the plugin keeps its boards' serial ports open. **Stop it before
you flash a board or open a serial monitor yourself** (the sensor firmware's
`nix run .#monitor`, esptool, screen, …), and start it again when you are done, or CI runs cannot
reach the boards.

**Linux (systemd user service):**

```bash
# Install once
cp packaging/systemd/monkeytester-esp32-sensor.service ~/.config/systemd/user/
#   (edit WorkingDirectory if the checkout is not ~/Workspace/MonkeyTester-Esp32-Sensor)
systemctl --user daemon-reload
systemctl --user enable --now monkeytester-esp32-sensor   # start now and at login

# Day to day
systemctl --user stop monkeytester-esp32-sensor      # frees the sensor ports
systemctl --user start monkeytester-esp32-sensor
systemctl --user restart monkeytester-esp32-sensor   # e.g. after pulling a new version
systemctl --user status monkeytester-esp32-sensor
journalctl --user -u monkeytester-esp32-sensor -f    # live log
```

If the user manager's `PATH` has no `nix`, spell it out in `ExecStart` (e.g.
`~/.nix-profile/bin/nix --extra-experimental-features "nix-command flakes" run .`).

**macOS (LaunchAgent):** replace `PYTHON` and `CHECKOUT_DIR` in the plist, then

```bash
cp packaging/launchd/com.blackjackfruit.monkeytester-esp32-sensor.plist ~/Library/LaunchAgents/
launchctl load -w ~/Library/LaunchAgents/com.blackjackfruit.monkeytester-esp32-sensor.plist    # start
launchctl unload -w ~/Library/LaunchAgents/com.blackjackfruit.monkeytester-esp32-sensor.plist  # stop
tail -f /tmp/monkeytester-esp32-sensor.log
```

**In the foreground:** `nix run` (or `.venv/bin/python esp32_plugin.py`); stop it
with Ctrl-C. Only one copy can run at a time: stop the service first.

To see which port each board is on (useful before flashing by hand):

```bash
curl -s localhost:8091/devices   # details.role, details.port, details.mac
```

Without stopping the plugin you can still make the sensor advertise over BLE
through the plugin's own API (`seconds: 0` = until provisioned or a reboot):

```bash
curl -s -XPOST localhost:8091/jobs -H 'Content-Type: application/json' \
  -d '{"device":"sensor","action":"ble-advertise","params":{"seconds":0},"timeout_ms":60000}'
```

### Pointing MonkeyTester at it

Add the plugin on the viewer's **Settings → Plugins** page, in the **Test
Plugins** section's Add row: address `http://<plugin-host>:8091` plus an
optional pairing token (the ESP32-SERVER plugin is `http://<plugin-host>:8093`).
There is no name field: the plugin names itself `ESP32-SENSOR` through the
`plugin.name` its `GET /health` reports, and the viewer saves the address only
once `/health` answers with the plugin contract. An
`MT_PLUGINS` environment variable in the viewer is imported into that list once,
on its first start, and ignored after that:

```bash
MT_PLUGINS=ESP32-SENSOR=http://<plugin-host>:8091,ESP32-SERVER=http://<plugin-host>:8093
```

(`<plugin-host>` is `127.0.0.1` when the viewer runs on the same host, which is
the default setup; anything else needs `PLUGIN_BIND` + `PLUGIN_TOKEN` as above,
e.g. `http://192.168.1.10:8091` — an example address, use your own.)

Plugin names are always uppercase: this plugin reports `ESP32-SENSOR` in `/health`
`plugin.name`, and the viewer rejects lowercase names. A test step's command
is the plugin name, like a built-in verb:
`ESP32-SENSOR: <action> [key=value …] [device=<id>] [timeout=<s>]` (the old
`PLUGIN: <name> <action>` form is a parse error). `expect` takes an inline block
of rule lines closed by `END`.

In a test (sensor steps hit this plugin; hub/server steps hit the
other one):

```
ESP32-SERVER: factory-reset
ESP32-SENSOR: factory-reset
ESP32-SENSOR: ble-advertise seconds=0
# … the app provisions the sensor over BLE (BJF-<mac>); it reports to the server …
ESP32-SERVER: expect
  GET /devices -> sequence 17 18 19
END
AI: VERIFY The dashboard shows 17 °C
ESP32-SENSOR: expect
  report off
END
AI: VERIFY The sensor shows as offline
ESP32-SERVER: clear
```

## What it does

See [ACTIONS.md](ACTIONS.md) for the actions (`flash`, `reset`,
`factory-reset`, `ble-advertise`, `broadcast-ssid`, `expect`, `clear`). In short:

- **Devices** are identified by MAC — learned from the firmware's `status`, or
  read off a native USB-Serial-JTAG port's USB serial number at discovery — and
  can also be addressed by serial port. `device=sensor` is the default and needs
  exactly one sensor board. One job runs per board at a time. A board whose node
  moved (esptool's hard reset on a native port) keeps its MAC and moves with it.
- **flash** takes a prebuilt ESP-IDF build directory: anything with a
  `flasher_args.json` in it or in its `build/` subdirectory, such as the
  `result/` of `nix build .#firmware-c3-debug-test` in the sensor firmware. The
  directory is a path on the plugin's host under one of the allowed firmware
  roots (see [Network access and the token](#network-access-and-the-token));
  when MonkeyTester runs elsewhere it can `POST /uploads` a zip of it and pass
  `upload:<id>` instead (only `.bin` and `.json` files are unpacked).
- **expect** is a relay: the test's inline block goes to the board line by line
  as rules (`report`/`temp`/`scan`/`wifi` directives on a sensor — `scan
  HoneyPot "Cafe Guest"` fixes the network list the app sees while
  provisioning; HTTP response rules
  belong to the ESP32-SERVER plugin). A block states only what changes; earlier
  rules stay until overridden, undone with `-> normal`, or dropped with `clear`.
  The plugin doesn't know the rule language; the firmware does. A new failure
  case is a few lines in a test, with no plugin change.
- **clear** puts the board back to normal behaviour.
- **factory-reset** (a test's first device step) forgets the provisioned
  network and reboots; **ble-advertise** (firmware `prov-start`) starts BLE
  provisioning so the app can find the board as `BJF-<mac>` and provision it.
  Soft-AP provisioning builds use **broadcast-ssid** (`ap-start`) instead.

Job outcomes follow the contract: `passed`; `failed` when the board rejected a
rule or didn't answer over MT control; `timeout`; `error` when the plugin itself
couldn't do it (bad firmware dir, esptool failure, port gone).

## Layout

| File | What |
|---|---|
| `plugin_server.py` | The generic plugin API server: routes, token check, uploads, the `Plugin` base class, `GET /docs`. No ESP32 code. Re-exports everything in `plugin_actions.py` and `plugin_jobs.py`. |
| `plugin_actions.py` | The action/param schema, param coercion and the action outcomes (`ActionFailed`, `ActionError`, …). No ESP32 code. |
| `plugin_jobs.py` | Jobs (one per device, deadlines, cancel, long-poll waits) and the event ring. No ESP32 code. |
| `docs_page.py` | Renders README.md as the `GET /docs` HTML page. A verbatim copy shared by every MonkeyTester plugin: don't edit it here. |
| `security.py` | Bind/token policy and request-input validators (MAC, serial port, job/upload ids, contained paths); identical in both ESP32 plugin repos. See [SECURITY.md](SECURITY.md). |
| `esp32_plugin.py` | `Esp32Plugin`: board discovery and rescan, role ownership, `device=` resolution, the native-port reopen/reset, `main()`. Re-exports the names of the three modules below |
| `sensor_actions.py` | The seven actions (`SensorActions`, mixed into `Esp32Plugin`) |
| `flashing.py` | `flasher_args.json` checks, esptool command lines, running esptool |
| `ownership.py` | What both ESP32 plugins share on disk: the per-node flock, the role cache, the MAC from a native port's USB name |
| `board.py` | One board on one serial port: its transport (`port_kind`: UART bridge or native USB-Serial-JTAG), reader thread, MT control requests, reset |
| `flake.nix` | `nix run` (the plugin), `nix run .#tests`, `nix develop` |
| `packaging/` | The systemd user unit and the macOS LaunchAgent |
| `tests/` | Contract and action tests with a fake board (`fake_board.py`: pre-role and sensor firmware, and a fake USJ port whose node index moves after the fake esptool resets), a fake esptool, `test_ownership.py` for the board/role split against ESP32-SERVER, `test_security.py` for the bind/token policy and validators, `test_docs_endpoint.py`/`test_docs_page.py` for `GET /docs`, `test_regressions.py` for fixed defects |
