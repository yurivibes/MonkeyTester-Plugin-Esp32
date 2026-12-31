# MonkeyTester-Plugin-Esp32 — Agent Guide

## Purpose
The `ESP32-SENSOR` device plugin for MonkeyTester: flashes prebuilt firmware
onto the **sensor** ESP32 boards and drives them over the MT control serial
protocol, behind the shared Device Plugin API. Hub/server boards and the fake
software server are the sibling plugin's (MonkeyTester-Plugin-Server, `ESP32-SERVER`,
:8093). See README.md.

## Setup (do this first)
Install the dependencies with the steps in README.md → **Install** before running or testing
anything; that section is the single source for them. In short:
- **Nix available** (`command -v nix`): nothing to install. `nix run .#tests` runs the tests,
  `nix run` starts the plugin on :8091, `nix develop` gives a shell with Python, pyserial
  and esptool.
- **No Nix:** Python 3.10+, then a `.venv` with `pip install pyserial esptool`
  (README.md → Install → Without Nix).
- On Linux, opening real boards needs the `dialout` group; the tests don't (they use
  `tests/fake_board.py` and `tests/fake_esptool.py`).
- Don't start the plugin on this host to try a change while the live
  `monkeytester-esp32-sensor` service runs: it holds the boards' serial ports. The tests need no hardware.
- A new dependency goes into README.md → Install and `flake.nix` in the same PR. If a step in
  README.md → Install doesn't work as written, fix it in the same PR.

## Critical Rules
- **The plugin API is a contract.** `plugin_server.py` (routes, uploads),
  `plugin_jobs.py` (jobs, events) and `plugin_actions.py` (action schema,
  outcomes) implement `PLUGIN_API.md` from the MonkeyTester repo. Don't add or
  change endpoints, job states or fields here without changing that document
  first (and bumping `contract_version` for breaking changes). The three files
  are shared with MonkeyTester-Plugin-Server; keep them in step.
- **The device protocol is owned by the firmware.** Board commands and the rule
  language follow `docs/mt-control.md` in the sensor firmware and
  `docs/hub-protocol.md` in the server firmware (roles, hub API, sections 6-7).
  For boards, `expect` relays rule lines without interpreting them; don't add
  parsing or validation of board rules here.
- **Sensor boards only.** A node whose firmware `status` answers `role: hub` is
  probed, dropped and its console lock released so ESP32-SERVER adopts it; the
  shared role cache keeps the next scan from touching it again. Hub actions
  (`forget`) and the fake server live in the other repo — don't move them back.
  The lock dir and role cache defaults (`/tmp/mt-esp32-locks`,
  `/tmp/mt-esp32-roles.json`) must match ESP32-SERVER's exactly: they are the
  cross-process protocol.
- **Two transports, one protocol.** A board is either on a CP2102N UART bridge
  (`uart-bridge`, `/dev/ttyUSB*`) or on its own USB-Serial-JTAG interface
  (`usb-serial-jtag`, `/dev/ttyACM*`). On the native one the plugin never sets a
  baud rate and never touches DTR/RTS (pyserial raises there), resets with esptool
  rather than through a pin, and re-finds the board by its MAC when the kernel
  hands the interface a new node index. `board.py:port_kind` is the one helper
  that decides; ACTIONS.md documents it.
- **Must run on Linux and macOS.** No Linux-only paths or tools in code paths
  (port globs are per-OS in `DEFAULT_GLOBS`). Python stdlib + pyserial + esptool
  only — no zeroconf here (mDNS belongs to the fake server in the other repo).
- **No test logic.** The plugin doesn't know about apps or vision models; it only
  makes boards do things and reports whether they did.
- Keep ACTIONS.md in step with `_build_actions()` (`sensor_actions.py`), and
  README.md's environment variable and HTTP API tables in step with
  `esp32_plugin.py`'s docstring and `plugin_server.py`'s routes. `esp32_plugin.py`
  re-exports the names of `sensor_actions.py`, `flashing.py` and `ownership.py`;
  tests patch `esp32_plugin.try_lock_port`/`usb_mac`/`Board`, so the code that
  calls those stays in `esp32_plugin.py`.
- **`GET /docs` renders README.md** (via `docs_page.py`, resolved next to
  `plugin_server.py`), so README.md is user-facing documentation served by the
  plugin itself. `/health` advertises `"docs": "/docs"` only while README.md is
  readable. `docs_page.py` is a verbatim copy shared by every MonkeyTester
  plugin: don't edit it here; report renderer bugs instead.
- **Keep the user informed of user-relevant changes.** A change is user-relevant
  when it changes what a person running the plugin by hand does or sees: how to
  install, start, stop or restart it (systemd unit, LaunchAgent, `nix run`),
  ports (8091 here), environment variables, board discovery and serial-port
  handling (e.g. it holding the ports open), the curl/HTTP commands in README.md,
  test step syntax (`ESP32-SENSOR: …`), or required packages/groups
  (`dialout`). For every such change:
  - update README.md (and ACTIONS.md for actions) **in the same PR**; the README
    commands must work as written;
  - add a **"For the user"** section to the PR description saying in plain
    words what changed for them and what, if anything, they must do (e.g.
    restart the service, update the unit file);
  - call it out in the report to the user, not only in the PR.
  If a change is not user-relevant, say "For the user: no change" in the PR.
- Work in a git worktree on a feature branch and open a PR; never commit to
  master.

## Tests
`nix run .#tests` (or `python3 -m unittest discover -s tests` with pyserial
installed). They use `tests/fake_board.py` and `tests/fake_esptool.py`; the fakes
cover both transports — `FakeSerial` carries a port kind (a CDC-ACM one raises on
DTR/RTS, like pyserial does) and `UsjNodes` moves the fake `/dev/ttyACM*` index
after every fake-esptool run, so the native port's reset, rebind and reopening of
the port are tested without hardware. Only real-hardware specifics (esptool
against a chip, an RTS reset on the bridge) need a board attached. The fakes never
open a real port: tests pin `ESP32_PORTS`/`_candidate_ports` to fake nodes.
`test_ownership.py` covers the split: a hub-role node gets probed, dropped, its
lock freed and its role cached (the flock primitives are simulated there — one
process stands in for two). `test_regressions.py` holds one test per fixed
defect. The flake only sees tracked files: `git add` new test files before
`nix run .#tests`.

## Keeping documentation up to date

Documentation is part of every change, not a follow-up.

- Any change to behavior, endpoints, request/response shapes, config keys, environment variables, ports, CLI flags, step syntax, setup or test commands must update the affected docs (README.md, ACTIONS.md, SECURITY.md) in the same PR. A PR that changes such behavior without updating the docs is incomplete.
- Before opening a PR, re-read the docs that cover the code you touched and fix anything that is now stale, including examples and tables.
- Update this AGENTS.md yourself whenever the setup, test commands, workflow or project facts it states change. Do it as part of the change; never ask the user whether to update it.
- In the PR description, list the doc files you updated, or say why no doc change was needed.
- If the change affects anything the MonkeyTester website documentation describes (setup, ports, step syntax, plugins, security), add a "Website docs" line to the PR description naming what must change there; otherwise write "Website docs: no change".

## Hosting and review workflow
This repo isn't tied to one code host: it can live on GitHub, Gitea/Forgejo, GitLab, Bitbucket or a
mirror. Find the host from the remote you were asked to work against (`git remote -v`, usually
`origin`) and use that host's tools; the docs never assume one.

| Remote host | Review is called | CLI |
|---|---|---|
| github.com or GitHub Enterprise | pull request | `gh pr create` |
| Gitea / Forgejo | pull request | `tea pr create` |
| GitLab | merge request | `glab mr create` |
| Bitbucket | pull request | web UI or REST API |

- `master` changes only through a reviewed PR/MR that a maintainer merges. Never push to `master`
  and never merge your own PR/MR.
- Work on a feature branch in its own git worktree, based on the remote's `master`.
- There is no hosted CI. Run `nix run .#tests` (or the `python3 -m unittest` line in Tests) before opening the PR/MR.
- In docs, name sibling repos (e.g. MonkeyTester-Plugin-AI) instead of linking a host URL, link
  files in this repo with relative paths, and stick to CommonMark plus GFM tables and code
  fences (no host-only syntax such as `> [!NOTE]` callouts or `#123` autolinks).
