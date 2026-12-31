"""The ESP32-SENSOR actions: flash, reset, factory-reset, broadcast-ssid,
ble-advertise, expect and clear (ACTIONS.md documents them).

`SensorActions` is a mixin for esp32_plugin.Esp32Plugin. It needs from the
plugin: `flash_baud` and `_reopen_after_tool(ctx, board)` (resume the port
after esptool, following a native board to its new node). Each action talks to
`ctx.device`, a board.Board, over the MT control protocol; board rules are
relayed, never parsed.

Extracted from esp32_plugin.py, which re-exports READY_TIMEOUT_S.
"""

from __future__ import annotations

import os
import time

from board import PORT_UART_BRIDGE, Board
from flashing import build_flash_argv, find_flasher_args, run_tool
from plugin_server import Action, ActionError, ActionFailed, JobContext, Param


def _env_float(name, default):
    """Like _env_int: an unset, empty or non-numeric value gives the default
    (it used to crash the import with a ValueError)."""
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return float(default)


READY_TIMEOUT_S = _env_float("ESP32_READY_TIMEOUT_S", 20)


class SensorActions:
    """The actions of the ESP32-SENSOR plugin (mixed into Esp32Plugin)."""

    def _build_actions(self) -> dict:
        acts = [
            Action("flash",
                   "Write a prebuilt ESP-IDF firmware directory (containing flasher_args.json, "
                   "e.g. a Nix `result/` or `result/build`) to the board, then wait for the "
                   "firmware's `@mt - ready` line.",
                   self.act_flash,
                   {"firmware_dir": Param("path", "build directory on the plugin host, "
                                          "or upload:<id>", required=True),
                    "erase": Param("bool", "erase the whole flash first (also clears NVS)",
                                   default=False),
                    "wait_ready": Param("bool", "require the MT ready line after boot",
                                        default=True),
                    "baud": Param("int", "esptool baud rate", default=None)},
                   default_timeout_ms=180_000),
            Action("reset", "Hard-reset the board through EN and wait until it is ready. "
                   "Clears every expectation.",
                   self.act_reset,
                   {"wait_ready": Param("bool", "require the MT ready line", default=True)},
                   default_timeout_ms=30_000),
            Action("factory-reset",
                   "Put the board back to factory settings: forget the provisioned Wi-Fi "
                   "network, drop every rule, reboot, and wait until it is ready. Use it as a "
                   "test's first device step.",
                   self.act_factory_reset, default_timeout_ms=30_000),
            Action("broadcast-ssid",
                   "Start broadcasting the provisioning SSID (BJF-<mac>) so the app can find "
                   "and provision the board, as if its provisioning button had been held.",
                   self.act_broadcast_ssid,
                   {"seconds": Param("int", "how long to broadcast; 0 = until provisioned or "
                                     "reboot; default: the firmware's PROVISION_TIMEOUT_S")},
                   default_timeout_ms=10_000),
            Action("ble-advertise",
                   "Start BLE provisioning: the board advertises as BJF-<mac> so the app can "
                   "find and provision it, as if its provisioning button had been held. Needs "
                   "firmware with `prov-start`; soft-AP builds use broadcast-ssid.",
                   self.act_ble_advertise,
                   {"seconds": Param("int", "how long to advertise; 0 = until provisioned or "
                                     "reboot; default: the firmware's PROVISION_TIMEOUT_S")},
                   default_timeout_ms=10_000),
            Action("expect",
                   "Apply changes to how the device answers the app: each line of `script` is "
                   "sent as a rule, on top of the rules already loaded (state only what "
                   "changes; `<METHOD> <path> -> normal` undoes one rule, `clear` undoes all). "
                   "The rule language is the firmware's (sensor firmware "
                   "docs/mt-control.md, hub-protocol.md section 6): HTTP rules go to "
                   "the ESP32-SERVER plugin (device=hub there), `report`/`temp`/`wifi` "
                   "directives to the sensor. Blank and # lines are skipped. Stops at the "
                   "first line the device rejects.",
                   self.act_expect,
                   {"script": Param("string", "rule lines, one per line (the test's inline "
                                    "block)", required=True)},
                   default_timeout_ms=30_000),
            Action("clear", "Drop every expectation: the board behaves normally again.",
                   self.act_clear, default_timeout_ms=10_000),
        ]
        # Sensor-only: hub/server actions (`forget`) live in the ESP32-SERVER
        # plugin, and every device here is a sensor, so no action filtering.
        return {a.name: a for a in acts}

    # helpers

    @staticmethod
    def _rule_rejected(n: int, rule: str, msg) -> ActionFailed:
        return ActionFailed(
            f"rule {n} rejected by the board: {msg}: {rule} "
            f"(lines 1-{n - 1} of this block were applied)" if n > 1 else
            f"rule {n} rejected by the board: {msg}: {rule}",
            code="rule_rejected",
            result={"line": n, "rule": rule, "error": msg, "applied": n - 1})

    @staticmethod
    def _status_object(cmd: str, payload) -> dict:
        """An `ok` reply the action reads fields from must be a JSON object;
        anything else is a wrong device response, not a plugin crash."""
        if not isinstance(payload, dict):
            raise ActionFailed(f"unexpected reply to {cmd!r}: {payload!r}",
                               result={"reply": payload})
        return payload

    def _wait_ready_line(self, ctx: JobContext, b: Board, since_seq: int,
                         probe_after: float | None = None) -> dict:
        """Wait for `@mt - ready` after `since_seq`. With `probe_after`, a board that
        answers `status` after that many seconds also counts: the ready line can
        be printed before the port is reopened after esptool's reset."""
        start = time.monotonic()
        end = start + min(READY_TIMEOUT_S, max(ctx.remaining(), 0))
        while b.last_ready_seq <= since_seq:
            ctx.check()
            if probe_after is not None and time.monotonic() - start > probe_after:
                probe_after = None  # once
                reply = None
                try:
                    reply = b.request(ctx, "status", timeout=1.5)
                except ActionFailed:
                    pass
                if reply is not None and reply.ok:
                    ctx.log("ready line not seen (printed before the port reopened); "
                            "board answers status")
                    if b.mac and b.id != b.mac:
                        b.id = b.mac
                    return dict(reply.payload)
            if time.monotonic() > end:
                raise ActionFailed("the board didn't print `@mt - ready` after boot "
                                   "(crashed, or firmware built without MT_CONTROL)",
                                   code="not_ready")
            time.sleep(0.05)
        ctx.log("board is ready")
        if b.mac and b.id != b.mac:
            b.id = b.mac
        return dict(b.status or {})

    def act_flash(self, ctx: JobContext, p: dict):
        b: Board = ctx.device
        build_dir, args = find_flasher_args(p["firmware_dir"])
        argv = build_flash_argv(b.port, build_dir, args,
                                p["baud"] or self.flash_baud, p["erase"], b.kind)
        ctx.log(f"flashing {build_dir} -> {b.port}")
        b.pause()
        try:
            rc, out = run_tool(ctx, argv)
        finally:
            seq = b.line_seq
            try:
                self._reopen_after_tool(ctx, b)
            except Exception as e:  # noqa: BLE001
                raise ActionError(f"couldn't reopen {b.port} after flashing: {e}",
                                  code="port_error") from None
        if rc != 0:
            tail = "\n".join(out.splitlines()[-5:])
            raise ActionError(f"esptool exited {rc}: {tail}", code="flash_failed")
        chip = (args.get("extra_esptool_args") or {}).get("chip")
        if chip:
            b.model = chip.upper().replace("ESP32C", "ESP32-C").replace("ESP32S", "ESP32-S")
        result = {"firmware_dir": build_dir, "chip": chip}
        if p["wait_ready"]:
            # esptool resets the board at the end; the port reopened right after.
            result["status"] = self._wait_ready_line(ctx, b, seq, probe_after=3.0)
        return result

    def act_reset(self, ctx: JobContext, p: dict):
        b: Board = ctx.device
        seq = b.line_seq
        if b.kind == PORT_UART_BRIDGE:
            ctx.log("pulsing EN (RTS)")
        else:
            ctx.log(f"no RTS pin on a native port: resetting with esptool on {b.port}")
        b.hard_reset(ctx)
        if p["wait_ready"]:
            return {"status": self._wait_ready_line(ctx, b, seq)}
        return {}

    def act_factory_reset(self, ctx: JobContext, p: dict):
        b: Board = ctx.device
        seq = b.line_seq
        reply = b.command(ctx, "factory-reset")
        if not (isinstance(reply, dict) and reply.get("rebooting")):
            raise ActionFailed(f"unexpected reply to factory-reset: {reply}",
                               result={"reply": reply})
        status = self._wait_ready_line(ctx, b, seq)
        if status.get("rules"):
            raise ActionFailed(f"board still has {status['rules']} rule(s) after reboot",
                               result={"status": status})
        ctx.log(f"factory settings: station ssid {status.get('ssid')!r}, "
                f"provisioning ssid {status.get('ap_ssid')!r}")
        return {"status": status}

    def act_broadcast_ssid(self, ctx: JobContext, p: dict):
        b: Board = ctx.device
        cmd = "ap-start" if p["seconds"] is None else f"ap-start {p['seconds']}"
        status = self._status_object(cmd, b.command(ctx, cmd))
        if not status.get("ap_on"):
            raise ActionFailed("the board reports its provisioning AP is off",
                               result={"status": status})
        ctx.log(f"broadcasting {status.get('ap_ssid')!r}")
        return {"ssid": status.get("ap_ssid"), "status": status}

    def act_ble_advertise(self, ctx: JobContext, p: dict):
        b: Board = ctx.device
        cmd = "prov-start" if p["seconds"] is None else f"prov-start {p['seconds']}"
        reply = b.request(ctx, cmd)
        if not reply.ok:
            msg = reply.payload.get("error") if isinstance(reply.payload, dict) else reply.payload
            if msg == "unknown command":
                raise ActionFailed("firmware too old for prov-start (flash a build with BLE "
                                   "provisioning)", code="unsupported", result=reply.payload)
            raise ActionFailed(f"device rejected {cmd!r}: {msg}", code="device_error",
                               result=reply.payload)
        status = self._status_object(cmd, reply.payload)
        if status.get("transport") == "softap":
            raise ActionFailed("board runs a soft-AP build; use broadcast-ssid",
                               code="wrong_transport", result={"status": status})
        if not status.get("prov_on"):
            raise ActionFailed("the board reports provisioning is off",
                               result={"status": status})
        ctx.log(f"advertising {status.get('ble_name')!r} over {status.get('transport')}")
        return {"name": status.get("ble_name"), "transport": status.get("transport"),
                "status": status}

    def act_expect(self, ctx: JobContext, p: dict):
        """Apply a block of changes. Nothing is cleared first: rules accumulate on
        the board until a later block overrides them, `-> normal` removes one, or
        `clear` drops them all."""
        rules = [ln.strip() for ln in p["script"].splitlines()]
        rules = [ln for ln in rules if ln and not ln.startswith("#")]
        if not rules:
            raise ActionError("script has no rules", code="bad_request")
        count = None
        for n, rule in enumerate(rules, 1):
            reply = ctx.device.request(ctx, "rule " + rule)
            if not reply.ok:
                msg = (reply.payload.get("error") if isinstance(reply.payload, dict)
                       else reply.payload)
                raise self._rule_rejected(n, rule, msg)
            if isinstance(reply.payload, dict):
                count = reply.payload.get("rules", count)
        return {"rules": count, "applied": len(rules)}

    def act_clear(self, ctx: JobContext, p: dict):
        return ctx.device.command(ctx, "clear")
