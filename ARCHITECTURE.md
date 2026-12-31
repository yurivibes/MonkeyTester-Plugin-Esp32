# Architecture

MonkeyTester-Plugin-Esp32 (this repo, `MonkeyTester-Esp32-Sensor`) is a host-side Python
service. It is **not firmware**: it contains no ESP-IDF code. It is the `ESP32-SENSOR` device
plugin for MonkeyTester. It finds the `role: sensor` ESP32 boards plugged into its host,
flashes prebuilt firmware onto them with esptool, and talks to them over their serial console
with the MT control protocol (`@mt <id> <command>`). The protocol and the rule language belong
to the sensor firmware (`docs/mt-control.md` there); this plugin relays them. For setup and
usage, see [README.md](README.md). Actions are in [ACTIONS.md](ACTIONS.md), the threat model
in [SECURITY.md](SECURITY.md).

## Where it fits

```
                 HTTP, Device Plugin API (contract monkeytester-plugin v1)
MonkeyTester ───────────────────────────────────────────────┐
(viewer / test runner)       X-Plugin-Token if set          ▼
                                              ┌───────────────────────────┐
                                              │ esp32_plugin.py  :8091    │  this repo
                                              │ ESP32-SENSOR              │
                                              └──┬───────────────┬────────┘
                       serial, MT control        │               │ esptool (subprocess)
                       (115200 baud, UART bridge)│               │ flash / reset
                                                 ▼               ▼
                                     ESP32 sensor boards   (same boards, port paused)
                                     /dev/ttyUSB*  CP2102N bridge
                                     /dev/ttyACM*  native USB-Serial-JTAG

            ┌─ shared on the host: /tmp/mt-esp32-locks/  (flock per node)
            └─ shared on the host: /tmp/mt-esp32-roles.json (role cache)
                                                 ▲
MonkeyTester ──HTTP :8093──► ESP32-SERVER plugin (MonkeyTester-Plugin-Server, other repo)
                              owns the role: hub boards and the fake server
```

- Callers: MonkeyTester only. It is the one HTTP client; the contract is `PLUGIN_API.md` in
  the MonkeyTester repo (not in this repo; not read here).
- Calls: esptool (subprocess, argv list, no shell) and the boards' serial ports.
- Sibling: the ESP32-SERVER plugin. No network link; the two coordinate only through the lock
  directory and the role cache.
- Board-side details (what the firmware does with `rule`, `prov-start`, `ap-start`) live in the
  sensor firmware repo. Unknown from this repo beyond what the code sends.

## Components

```
 HTTP request
     │
┌────▼──────── plugin_server.py ─────────────────────────────────────────────┐
│ PluginServer (ThreadingHTTPServer) ─ auth ─ routes ─ Uploads (zip → files) │
│   plugin_jobs.py: JobManager (one job per device) ── EventBus (2000 events)│
│   plugin_actions.py: Param/Action validation, ActionError/ActionFailed     │
└────▲─────────────────────────────────────────────────────────▲────────────┘
     │ subclass Plugin                                           │ ActionError/Failed
┌────┴──────────────── esp32_plugin.py ──────────────┐   ┌──────┴─── board.py ────┐
│ Esp32Plugin: rescan loop, role ownership,           │──►│ Board: one serial port │
│ resolve_device, native-port reopen/reset, main()    │   │ reader thread, @mt     │
│  + sensor_actions.py (SensorActions mixin: actions) │   │ request/reply, reset   │
│  uses flashing.py (flasher_args checks, esptool)    │   └────────────────────────┘
│       ownership.py (flock, role cache, usb_mac)     │
└────────────────────┬────────────────────────────────┘
                     │ uses
               security.py  (bind/token policy, validators, contained paths)

```

| File | Responsibility |
|---|---|
| `plugin_server.py` | Generic plugin API server: routes, token check, `Uploads`, the `Plugin` base class, `GET /docs`. No ESP32 code. Re-exports every name of `plugin_actions.py` and `plugin_jobs.py`. |
| `plugin_actions.py` | Action outcomes (`ActionFailed`/`ActionError`/`JobTimeout`/`JobCancelled`/`HttpError`), `Param`/`Action`, param coercion. No ESP32 code. |
| `plugin_jobs.py` | `EventBus`, `JobContext`, `Job`, `JobManager`. No ESP32 code. |
| `esp32_plugin.py` | `Esp32Plugin(SensorActions, Plugin)`: discovery and 5 s rescan, role ownership, `resolve_device`, the native port's reopen/rebind and esptool reset, `main()`. Re-exports the names of the three modules below. |
| `sensor_actions.py` | `SensorActions` mixin: `_build_actions`, the seven `act_*` actions, `_wait_ready_line`, `READY_TIMEOUT_S`. |
| `flashing.py` | `find_flasher_args`, the flasher_args.json allow-lists and checks, `build_flash_argv`, `esptool_reset_argv`, `run_tool`. |
| `ownership.py` | Shared with ESP32-SERVER on disk: per-node flock (`try_lock_port`), role cache (`cache_read`/`cache_write`), `usb_mac`, the `/tmp` defaults. |
| `board.py` | `Board`: owns one serial port. Reader thread, line splitting, ANSI stripping, `@mt` reply routing, `request`/`command`/`probe`, `hard_reset`, `rebind`, `port_kind`, `role`, `to_json`. |
| `security.py` | Bind/token policy (`bind_policy_error`), validators (MAC, serial port, job/upload ids, device ref, argv values), `contained_path`. Identical copy in the sibling repo. |
| `docs_page.py` | Renders README.md as the `GET /docs` page. Verbatim copy shared by all MonkeyTester plugins. |
| `flake.nix` | `nix run` (plugin), `nix run .#tests`, `nix develop`. Systems: x86_64/aarch64 Linux and Darwin. |
| `packaging/` | systemd user unit (`monkeytester-esp32-sensor.service`, `nix run .`, `Restart=on-failure`) and a macOS LaunchAgent plist. |
| `tests/` | `unittest` suites against `fake_board.py` and `fake_esptool.py`. No hardware. |

Hardware facts that the code evidences: a CP2102N UART bridge board (baud `ESP32_BAUD`, default
115200; EN pulsed through RTS for 0.12 s) or the chip's native USB-Serial-JTAG (CDC-ACM; no baud,
no DTR/RTS). No GPIO or pin numbers appear in this repo.

## Data and control flow

### 1. Discovery and ownership (every 5 s, `Esp32Plugin.rescan`)

1. Expand `ESP32_PORTS` (or the per-OS globs) and de-duplicate by `realpath`.
2. Forget boards that went offline (event `state: removed`, lock released).
3. For each new node: skip it if the role cache says it is `hub`; try a non-blocking
   `flock` on `<ESP32_LOCK_DIR>/<node>`; skip it if the other plugin holds the lock.
4. If a known board's MAC appears on a new node (native port re-created under a new index),
   `rebind` the existing `Board` instead of adding a second one.
5. Otherwise open a `Board` (`usb_mac` pre-fills the MAC for native ports), start its reader
   and run `_identify` in a thread: send `status`, write the role to the cache.
6. Role `hub` (or `server`, normalised to `hub`): stop the board, release the lock, drop it.
   A board that never answers MT control counts as a sensor and is kept.

### 2. A job (`POST /jobs`)

1. Server checks the token, validates the body, calls `resolve_device`:
   omitted or `sensor` → the one sensor (404 if none, 400 if several); `hub`/`server` →
   404 `wrong_plugin`; otherwise MAC or serial port.
2. `JobManager` refuses a second job on the same device (409 `device_busy`), then runs the
   action in a worker thread. Reply is 202 with the job; the client polls
   `GET /jobs/<id>?wait=<s>` (max 60 s) or cancels.
3. Actions talk to the board via `Board.request("<cmd>")`: write `@mt p<N> <cmd>`, wait for
   `@mt p<N> ok|err <json>`. Outcomes: `passed`, `failed` (board said `err` or no reply),
   `timeout`, `error` (plugin-side problem), `cancelled`.
4. `expect` sends each non-blank, non-`#` line as `rule <line>` and stops at the first
   rejection; it does not parse the rule. `clear` sends `clear`. `factory-reset` sends
   `factory-reset` and waits for `@mt - ready`. `ble-advertise` sends `prov-start [s]`;
   `broadcast-ssid` sends `ap-start [s]`.

### 3. Flash and reset

1. `flash`: `find_flasher_args` looks for `flasher_args.json` in the dir or its `build/`.
   `build_flash_argv` validates every value (chip, reset modes, flash options, addresses,
   image paths inside the dir, `.bin` only) and builds the esptool argv.
2. `Board.pause()` closes the port; `run_tool` streams esptool output into the job log.
3. `_reopen_after_tool` resumes the port. On a native port it waits up to
   `ESP32_USJ_REAPPEAR_S` for the node to return, possibly under a new index, and rebinds by MAC
   (taking the new node's lock and releasing the old one's).
4. Wait for `@mt - ready`; after 3 s also accept a successful `status` reply.
5. `reset`: UART bridge → RTS pulse; native port → `esptool --after hard_reset flash-id`.

### 4. Events (`GET /events`)

`Board._on_line` publishes every console line as `serial`; the plugin publishes `state`
(`ready`, `offline`, `removed`); the job manager publishes `job`. All go through one
`EventBus` ring (2000 entries), read with `since=<seq>` and an optional `device=` filter.

### Storage and auth

- No database. Board state, jobs and events are in memory. Jobs are kept 15 min
  (`JOB_RETENTION_S`), each keeps 500 log lines, the board keeps 2000 console lines.
- On disk: lock files and the role cache under `/tmp` (shared with ESP32-SERVER), uploaded
  firmware zips in `PLUGIN_UPLOAD_DIR` (TTL 1 h, `UPLOAD_TTL_S`).
- Auth: one shared secret, `PLUGIN_TOKEN`, sent as `X-Plugin-Token`, on every route but
  `GET /health`. A non-loopback `PLUGIN_BIND` without a token of 16+ characters exits with
  code 2 before any board is opened. No TLS.

## Key decisions

- **Plugin is generic, board code is separate.** `plugin_server.py`, `plugin_actions.py`
  and `plugin_jobs.py` know jobs and HTTP; `esp32_plugin.py`, its modules and `board.py`
  know boards. Why: the same server files are shared with the sibling plugin. Tradeoff:
  those files must stay identical across repos (both repos use the same split).
- **`expect` is a relay.** Rule lines go to the firmware unparsed. Why: the firmware owns the
  rule language, so a new failure case needs no plugin change. Tradeoff: errors surface only
  when the board rejects a line (`rule_rejected`, with how many lines were applied).
- **Two plugins split boards by role through flock + a role cache in `/tmp`.** Why: two reader
  threads on one tty corrupt each other's bytes. Tradeoff: fixed shared paths; the two
  repos' defaults must match, and shared `/tmp` is called out in SECURITY.md.
- **Board identity is the MAC, not the port.** Why: the native `ttyACM` index changes after
  esptool's reset. Tradeoff: needs the MAC from the USB serial number in the by-id name, or
  from the firmware's `status`.
- **No DTR/RTS on the UART bridge when opening.** The code sets both low so opening the
  port does not pulse EN/IO0 through the auto-reset circuit (comment in `board.py`).
- **Reset on native ports uses esptool.** The interface has no RTS pin.
- **Loopback by default, token mandatory otherwise.** Why: the API can flash boards and
  drive serial consoles. Tradeoff: remote use needs a token and (per README) a VPN.
- **esptool inputs are allow-listed.** `flasher_args.json` can come from an upload, so its
  values are checked before they reach the command line; `flash` only reads under allowed roots.
- **Subprocess uses argv lists, never a shell.**

## Failure modes and operations

| Situation | What happens |
|---|---|
| Port cannot be opened (busy, no `dialout`) | `device_error` set (`<port>: <err>`), lock dropped, retried next rescan. |
| Serial read fails (unplugged) | Board goes `offline`, event `state: offline`; next rescan removes it (`removed`). |
| Board does not answer `status` | Kept, `details.mt_control` false; actions needing MT control fail with `no_reply`. |
| Firmware did not print `@mt - ready` | `not_ready` after `ESP32_READY_TIMEOUT_S` (20 s). |
| Board rejects a rule | Job `failed`, code `rule_rejected`, result has `line`, `rule`, `applied`. |
| esptool missing / non-zero exit | `tool_missing` / `flash_failed` or `reset_failed` (`error`), last 5 lines in the message. |
| Native node does not return after reset | `port_error` after `ESP32_USJ_REAPPEAR_S` (10 s). |
| Other plugin holds a node's lock | This plugin skips it silently until the lock frees. |
| Rescan raises | Caught; `_error = "rescan failed: …"` shown in `/health`; loop continues. |
| Plugin stops (SIGTERM or Ctrl-C) | `main` releases all locks so ESP32-SERVER can adopt the boards. |

- **Logging:** startup banner and board list on stdout; `PLUGIN_ACCESS_LOG=<any>` logs requests
  to stderr. systemd: `journalctl --user -u monkeytester-esp32-sensor -f`. Per-job logs are in
  the job (`GET /jobs/<id>`). Console lines are in `/events`.
- **State and reset:** nothing persistent to clean. Restart the process to forget jobs and
  events. To clear stale ownership, delete `ESP32_LOCK_DIR` and `ESP32_ROLE_CACHE` files
  (both default under `/tmp`; not verified by running).
- **Stop it before you flash or open a serial monitor by hand;** it holds the ports open.

## Constraints and extension points

- **Add an action:** add an `Action(...)` in `SensorActions._build_actions` and an `act_*`
  method (`sensor_actions.py`), then update [ACTIONS.md](ACTIONS.md) and add a test in
  `tests/test_plugin.py`. The board command must already exist in the firmware.
- **Add a board rule or failure case:** write it in the test script, not here. The firmware
  must understand it.
- **Add a transport or port pattern:** `DEFAULT_GLOBS` and `board.py:port_kind`.
  Keep Linux and macOS both working.
- **Add a config variable:** read it in `esp32_plugin.py` (or the module that uses it), add
  it to `esp32_plugin.py`'s docstring and the README table in the same change.
- **Do not edit** `plugin_server.py` routes or the job states or fields in `plugin_jobs.py`/
  `plugin_actions.py` without changing `PLUGIN_API.md` first (bump `contract_version` for
  breaking changes). Do not edit `docs_page.py` here, and keep `security.py` and the three
  `plugin_*.py` server files in step with the sibling repo.
- **Do not** add hub/server actions, parsing of board rules, mDNS or test logic here.
- **Do not** change the `ESP32_LOCK_DIR` / `ESP32_ROLE_CACHE` defaults on one side only.
- Runtime dependencies: Python 3.10+, pyserial, esptool. `flake.nix` pins nixpkgs `nixos-25.11`.
- Tests: `nix run .#tests` or `python3 -m unittest discover -s tests` (needs pyserial; no
  hardware).
