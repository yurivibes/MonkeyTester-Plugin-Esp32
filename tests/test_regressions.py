"""Regression tests for defects found in the 2026-12 audit. Each test failed
before its fix. No hardware: boards are tests/fake_board.py.

Run: python3 -m unittest discover -s tests   (needs pyserial importable)
"""

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import warnings
import zipfile
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

os.environ.setdefault("ESP32_READY_TIMEOUT_S", "3")
import esp32_plugin  # noqa: E402
import plugin_jobs  # noqa: E402
import plugin_server as ps  # noqa: E402
from esp32_plugin import Esp32Plugin  # noqa: E402
from plugin_server import ActionError, ActionFailed, HttpError  # noqa: E402
from test_plugin import Harness, UsjHarness  # noqa: E402


def zip_bytes(entries) -> bytes:
    buf = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # duplicate names are the point here
        with zipfile.ZipFile(buf, "w") as zf:
            for name, data in entries:
                zf.writestr(name, data)
    return buf.getvalue()


class _StubPlugin:
    def __init__(self, action):
        self._actions = {action.name: action}

    def actions(self):
        return self._actions

    def resolve_device(self, ref):
        return None, None

    def resolve_path(self, value):
        return value


class DeviceErrorTests(unittest.TestCase):
    """rescan() reset `_error` at its end whenever any port existed, so a port
    that couldn't be opened (busy, no dialout) never showed in /health or
    /devices, contrary to ARCHITECTURE.md's failure-mode table."""

    def test_port_open_failure_is_reported(self):
        h = Harness()
        self.addCleanup(h.close)
        bad = "/dev/fake9"  # no firmware behind it: the fake opener raises
        Esp32Plugin._candidate_ports = lambda s: ["/dev/fake0", bad]
        h.plugin.rescan()
        self.assertIsNotNone(h.plugin.device_error())
        self.assertIn(bad, h.plugin.device_error())
        code, body = h.call("GET", "/health")
        self.assertFalse(body["ok"])
        self.assertIn(bad, body["error"])
        # the port went away: the error clears on the next scan
        Esp32Plugin._candidate_ports = lambda s: ["/dev/fake0"]
        h.plugin.rescan()
        self.assertIsNone(h.plugin.device_error())


class RebindLockTests(unittest.TestCase):
    """After esptool's hard reset moved a native board to a new node, the plugin
    released the old node's lock but never took the new one's, so ESP32-SERVER
    could open the same console (two readers on one tty)."""

    def test_new_node_is_locked_after_reset(self):
        lock_dir = tempfile.mkdtemp()
        h = UsjHarness(lock_dir=lock_dir)
        self.addCleanup(h.close)
        b = h.plugin.boards()[0]
        job = h.run("reset")
        self.assertEqual(job["state"], "passed", job)
        self.assertEqual(b.port, "/dev/ttyACM10")
        self.assertNotIn(None, h.plugin._port_locks.values())
        # another taker (a second open file description) must be refused
        self.assertIsNone(esp32_plugin.try_lock_port(lock_dir, "/dev/ttyACM10"))
        # and the old node is free again
        fd = esp32_plugin.try_lock_port(lock_dir, "/dev/ttyACM9")
        self.assertNotIn(fd, (None, False))
        os.close(fd)


class JobRetentionTests(unittest.TestCase):
    """Jobs were pruned JOB_RETENTION_S after they were *created*, so a long job
    (timeout_ms up to an hour) vanished right after it finished; PLUGIN_API.md
    keeps finished jobs at least 10 minutes."""

    def test_long_job_is_kept_after_it_finishes(self):
        action = ps.Action("noop", "", lambda ctx, p: {}, needs_device=False)
        jm = ps.JobManager(_StubPlugin(action), ps.EventBus())
        job = ps.Job(id="j-0123456789ab", device=None, device_obj=None, action="noop",
                     params={}, timeout_ms=3_600_000)
        job.created_monotonic = time.monotonic() - ps.JOB_RETENTION_S - 60
        jm._jobs[job.id] = job
        jm._set_state(job, "running")
        jm._set_state(job, "passed", result={})
        with jm._cond:
            jm._prune()
        self.assertIs(jm.get(job.id), job)


class JobStartRaceTests(unittest.TestCase):
    """start() made the job visible (in _jobs/_busy) before job.ctx was set: a
    cancel in that window hit `None.cancel_event` -> HTTP 500."""

    def test_cancel_while_starting_does_not_crash(self):
        gate = threading.Event()
        action = ps.Action("wait", "", lambda ctx, p: gate.wait(5) and {},
                           needs_device=False)
        jm = ps.JobManager(_StubPlugin(action), ps.EventBus())
        seen = []
        orig = plugin_jobs.JobContext

        class Probe(orig):
            def __init__(self, job, manager):
                # Runs inside start(): try to cancel the job right now.
                try:
                    manager.cancel(job.id)
                    seen.append("ok")
                except HttpError as e:
                    seen.append(e.status)
                except Exception as e:  # noqa: BLE001 - the bug
                    seen.append(type(e).__name__)
                super().__init__(job, manager)

        # JobManager lives in plugin_jobs (re-exported by plugin_server).
        with mock.patch.object(plugin_jobs, "JobContext", Probe):
            job = jm.start({"action": "wait", "timeout_ms": 5000})
        gate.set()
        self.assertTrue(seen)
        self.assertIn(seen[0], ("ok", 404), seen)
        self.assertIsNotNone(job.ctx)


class UploadCollisionTests(unittest.TestCase):
    """A zip whose entries collide (a duplicate name, or a file that is also a
    directory) raised OSError out of store_zip -> HTTP 500 instead of 400."""

    def setUp(self):
        self.up = ps.Uploads(os.path.join(tempfile.mkdtemp(), "up"))

    def test_duplicate_entry_is_400(self):
        with self.assertRaises(HttpError) as cm:
            self.up.store_zip(zip_bytes([("a.bin", b"1"), ("a.bin", b"2")]))
        self.assertEqual(cm.exception.status, 400)

    def test_file_and_dir_with_one_name_is_400(self):
        with self.assertRaises(HttpError) as cm:
            self.up.store_zip(zip_bytes([("a.bin", b"1"), ("a.bin/b.bin", b"2")]))
        self.assertEqual(cm.exception.status, 400)
        self.assertEqual(os.listdir(self.up.root), [])  # the partial upload is gone

    def test_over_http_too(self):
        h = Harness()
        self.addCleanup(h.close)
        code, r = h.call("POST", "/uploads", raw=zip_bytes([("a.bin", b"1"), ("a.bin", b"2")]),
                         headers={"Content-Type": "application/zip"})
        self.assertEqual((code, r["code"]), (400, "bad_request"))


class UploadDirTests(unittest.TestCase):
    """Plugin.__init__ always created the default <tmp>/mt-plugin-uploads, so a
    default dir owned by another user (or a symlink) stopped the plugin from
    starting even with PLUGIN_UPLOAD_DIR set: the documented remedy failed."""

    def test_plugin_upload_dir_avoids_the_default(self):
        tmp = tempfile.mkdtemp()
        os.symlink(tmp, os.path.join(tmp, "mt-plugin-uploads"))  # unusable default
        own = os.path.join(tmp, "own")
        with mock.patch.object(tempfile, "tempdir", tmp), \
                mock.patch.dict(os.environ, {"PLUGIN_UPLOAD_DIR": own}):
            p = Esp32Plugin(ports=[], rescan=False, lock_dir="", role_cache="")
        self.assertEqual(p.uploads.root, own)


class FlashAddressTests(unittest.TestCase):
    """FLASH_ADDR_RE accepted a decimal address with a leading zero ("0100"),
    which int(x, 0) refuses: an uploaded flasher_args.json crashed the job
    (`internal`) instead of failing it as bad_firmware."""

    def test_leading_zero_decimal_is_bad_firmware(self):
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "a.bin"), "wb") as f:
            f.write(b"\0")
        args = {"flash_files": {"0100": "a.bin"}}
        with self.assertRaises(ActionError) as cm:
            esp32_plugin.build_flash_argv("/dev/ttyUSB0", d, args, 460800, False)
        self.assertEqual(cm.exception.code, "bad_firmware")
        # plain decimal and hex still work
        for addr in ("0", "65536", "0x10000"):
            argv = esp32_plugin.build_flash_argv("/dev/ttyUSB0", d,
                                                 {"flash_files": {addr: "a.bin"}}, 460800, False)
            self.assertIn(addr, argv)


class _Ctx:
    def __init__(self, device):
        self.device = device
        self.lines = []

    def log(self, line):
        self.lines.append(line)


class _Reply:
    def __init__(self, ok, payload):
        self.ok, self.payload = ok, payload


class _Dev:
    """A board whose firmware answers `ok` with a non-object payload."""

    def __init__(self, payload):
        self.payload = payload

    def command(self, ctx, cmd, timeout=3.0):
        return self.payload

    def request(self, ctx, cmd, timeout=3.0):
        return _Reply(True, self.payload)


class NonObjectReplyTests(unittest.TestCase):
    """broadcast-ssid / ble-advertise called .get() on the reply payload: an `ok`
    reply that isn't a JSON object (`@mt p1 ok 1`) crashed the job as an
    internal plugin error instead of failing it as an unexpected response."""

    def setUp(self):
        self.p = Esp32Plugin(ports=[], rescan=False, lock_dir="", role_cache="")

    def test_broadcast_ssid(self):
        for payload in (1, [1], "x"):
            with self.assertRaises(ActionFailed) as cm:
                self.p.act_broadcast_ssid(_Ctx(_Dev(payload)), {"seconds": None})
            self.assertEqual(cm.exception.code, "unexpected_response")

    def test_ble_advertise(self):
        for payload in (1, [1], "x"):
            with self.assertRaises(ActionFailed) as cm:
                self.p.act_ble_advertise(_Ctx(_Dev(payload)), {"seconds": None})
            self.assertEqual(cm.exception.code, "unexpected_response")


class EnvNumberTests(unittest.TestCase):
    """A non-numeric ESP32_READY_TIMEOUT_S / ESP32_USJ_REAPPEAR_S crashed the
    import (float() at module level), unlike the int variables, which fall
    back to their defaults."""

    def test_bad_float_env_falls_back_to_default(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PLUGIN_", "ESP32_"))}
        env.update(ESP32_READY_TIMEOUT_S="soon", ESP32_USJ_REAPPEAR_S="")
        code = ("import sys; sys.path.insert(0, %r); import esp32_plugin as p; "
                "print(p.READY_TIMEOUT_S, p.USJ_REAPPEAR_S)" % ROOT)
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                             env=env, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.split(), ["20.0", "10.0"])


class BoardReplyTests(unittest.TestCase):
    """`@mt <id> ok|err` replies are kept only for a request still waiting: a
    reply that arrives after its request timed out (a slow board) used to stay
    in Board._replies for the life of the process."""

    class Port:
        def __init__(self):
            self.board = None
            self.answer = True

        def write(self, data):
            rid = data.decode().split()[1]
            if self.answer:
                threading.Timer(0.02, self.board._on_line,
                                args=(f'@mt {rid} ok {{"n": 1}}',)).start()

        def flush(self):
            pass

        def close(self):
            pass

    def setUp(self):
        from board import Board
        self.port = self.Port()
        self.b = Board("/dev/fake0", 115200, ps.EventBus(), open_serial=lambda: self.port)
        self.port.board = self.b
        self.b._open()  # no reader thread: the fake port calls _on_line itself

    def test_late_and_unknown_replies_are_dropped(self):
        self.port.answer = False
        with self.assertRaises(ActionFailed):
            self.b.request(None, "status", timeout=0.05)
        self.b._on_line('@mt p1 ok {"late": true}')  # the board answers too late
        self.b._on_line('@mt x9 err {"error": "?"}')  # an id this plugin never sent
        self.assertEqual(self.b._replies, {})
        self.assertTrue(self.b.mt)  # still proof that the firmware speaks MT control

    def test_a_reply_in_time_still_arrives(self):
        reply = self.b.request(None, "status", timeout=2)
        self.assertEqual((reply.ok, reply.payload), (True, {"n": 1}))
        self.assertEqual(self.b._replies, {})


class KeepAliveTests(unittest.TestCase):
    """A body the route doesn't read (MonkeyTester's plugin_client posts `{}`
    to cancel, or any GET with a body) stayed on the keep-alive connection and
    was parsed as the start of the next request."""

    def setUp(self):
        self.h = Harness()
        self.addCleanup(self.h.close)

    def test_unread_body_does_not_poison_the_next_request(self):
        import http.client
        jid = self.h.run("clear")["id"]
        conn = http.client.HTTPConnection("127.0.0.1", self.h.server.port, timeout=10)
        self.addCleanup(conn.close)
        hdrs = {"Content-Type": "application/json"}
        conn.request("POST", f"/jobs/{jid}/cancel", body=b"{}", headers=hdrs)
        r = conn.getresponse()
        self.assertEqual(r.status, 200)
        self.assertEqual(json.loads(r.read())["job"]["id"], jid)
        conn.request("GET", "/devices", body=b'{"x": 1}', headers=hdrs)  # body on a GET
        r = conn.getresponse()
        self.assertEqual(r.status, 200)
        r.read()
        conn.request("GET", "/health")
        r = conn.getresponse()
        self.assertEqual(r.status, 200)
        self.assertEqual(json.loads(r.read())["contract"], "monkeytester-plugin")


if __name__ == "__main__":
    unittest.main()
