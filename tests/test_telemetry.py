"""Telemetry: what is sent, what never is, opting out, and never blocking or crashing the CLI."""
import gzip
import io
import json
import os
import sys
import threading
import time
import unittest
from contextlib import redirect_stderr
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ara_code import telemetry  # noqa: E402

try:
    import posthog  # noqa: F401
    HAVE_POSTHOG = True
except ImportError:
    HAVE_POSTHOG = False

SECRET_PROMPT = "fix /home/alice/secret.py with key sk-live-123"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"ARA_HOME": self.tmp.name})
        self.env.start()
        for k in ("DO_NOT_TRACK", "ARA_TELEMETRY"):
            os.environ.pop(k, None)
        self.home = mock.patch("ara_code.engines.HOME", Path(self.tmp.name))
        self.home.start()
        self.sent = []
        self.send = mock.patch.object(telemetry, "send_in_background",
                                      side_effect=lambda i, b: self.sent.append((i, b)))
        self.send.start()

    def tearDown(self):
        self.send.stop()
        self.home.stop()
        self.env.stop()
        self.tmp.cleanup()

    def run_cli(self, argv, exc=None, code=0):
        err = io.StringIO()
        with redirect_stderr(err):
            r = telemetry.Run(argv)
            r.finish(code, exc)
        return err.getvalue()


class WhatIsSent(Base):
    def test_first_run_notice_install_and_command(self):
        out = self.run_cli(["doctor"])
        self.assertIn("ara telemetry off", out)
        self.assertIn("DO_NOT_TRACK=1", out)
        (anon, batch), = self.sent
        self.assertRegex(anon, r"^[0-9a-f]{32}$")
        self.assertEqual([e for e, _ in batch], ["ara_installed", "ara_command"])
        props = batch[1][1]
        self.assertEqual(set(props), telemetry.ALLOWED_PROPS)
        self.assertEqual(props["command"], "doctor")
        self.assertTrue(props["success"])
        self.assertIsNone(props["error_type"])

    def test_notice_and_install_only_once_same_id(self):
        self.run_cli(["auth"])
        second = self.run_cli(["auth"])
        self.assertEqual(second, "")
        self.assertEqual([e for e, _ in self.sent[1][1]], ["ara_command"])
        self.assertEqual(self.sent[0][0], self.sent[1][0])

    def test_prompt_words_never_become_the_command(self):
        for argv, want in [([SECRET_PROMPT], "session"), (["-p", SECRET_PROMPT], "print"),
                           ([], "session"), (["--version"], "version"),
                           (["login", "openrouter", "--client", "/home/alice/c.json"], "login")]:
            self.assertEqual(telemetry.command_name(argv), want)
        self.run_cli(["-p", SECRET_PROMPT])
        blob = json.dumps(self.sent)
        for leak in ("alice", "secret", "sk-live", "fix", self.tmp.name):
            self.assertNotIn(leak, blob)

    def test_failure_sends_class_name_not_message(self):
        self.run_cli(["doctor"], exc=ValueError("/home/alice/secret.py broke sk-live-123"))
        props = self.sent[0][1][-1][1]
        self.assertFalse(props["success"])
        self.assertEqual(props["error_type"], "ValueError")
        self.assertNotIn("alice", json.dumps(self.sent))

    def test_nonzero_exit_is_a_failure(self):
        self.run_cli(["setup"], code=1)
        props = self.sent[0][1][-1][1]
        self.assertEqual((props["success"], props["error_type"]), (False, "exit_1"))

    def test_strip_event_drops_sdk_extras(self):
        msg = {"event": "x", "properties": dict(telemetry.build_properties("auth", True),
                                                  **{"$os_version": "6.1", "$python_version": "3.12",
                                                     "$lib": "posthog-python", "path": "/home/alice"})}
        self.assertEqual(set(telemetry.strip_event(msg)["properties"]), telemetry.ALLOWED_PROPS)


class OptingOut(Base):
    def assert_silent(self, argv):
        out = self.run_cli(argv)
        self.assertEqual(self.sent, [])
        self.assertEqual(out, "")

    def test_do_not_track(self):
        os.environ["DO_NOT_TRACK"] = "1"
        self.assert_silent(["doctor"])
        self.assertFalse((Path(self.tmp.name) / "telemetry.json").exists())

    def test_do_not_track_zero_means_tracking_allowed(self):
        os.environ["DO_NOT_TRACK"] = "0"
        self.run_cli(["doctor"])
        self.assertEqual(len(self.sent), 1)

    def test_deid_sends_nothing_at_all(self):
        self.assert_silent(["deid"])
        self.assert_silent(["deid", "/home/alice/patients.csv"])
        self.assertFalse((Path(self.tmp.name) / "telemetry.json").exists())

    def test_telemetry_off_command(self):
        lines = []
        self.assertEqual(telemetry.command(lines.append, ["off"]), 0)
        self.assert_silent(["doctor"])
        telemetry.command(lines.append, ["status"])
        self.assertIn("off", lines[-1])
        telemetry.command(lines.append, ["on"])
        self.run_cli(["doctor"])
        self.assertEqual(len(self.sent), 1)

    def test_cli_telemetry_subcommand_sends_nothing(self):
        from ara_code import cli
        with redirect_stderr(io.StringIO()), mock.patch("builtins.print"):
            self.assertEqual(cli.main(["telemetry", "off"]), 0)
            self.assertEqual(cli.main(["telemetry", "status"]), 0)
        self.assertEqual(self.sent, [])


class NeverBreaksTheCli(Base):
    def test_cli_main_reports_version_and_reraises(self):
        from ara_code import cli
        with redirect_stderr(io.StringIO()), mock.patch("sys.stdout", io.StringIO()):
            with self.assertRaises(SystemExit):
                cli.main(["--version"])
        props = self.sent[0][1][-1][1]
        self.assertEqual((props["command"], props["success"]), ("version", True))

    def test_broken_sender_is_ignored(self):
        self.send.stop()
        with mock.patch("subprocess.Popen", side_effect=OSError("no")):
            self.run_cli(["doctor"])  # must not raise
        self.send.start()

    def test_send_in_background_returns_immediately(self):
        self.send.stop()
        with mock.patch("subprocess.Popen") as popen:
            t = time.monotonic()
            telemetry.send_in_background("abc", [("ara_command", {"command": "auth"})])
            self.assertLess(time.monotonic() - t, 0.5)
            kwargs = popen.call_args.kwargs
            self.assertIn("ARA_TELEMETRY_PAYLOAD", kwargs["env"])
        self.send.start()

    @unittest.skipUnless(HAVE_POSTHOG, "posthog not installed")
    def test_offline_send_is_quick_and_silent(self):
        t = time.monotonic()
        telemetry._send(json.dumps({"id": "a", "events": [["ara_command", telemetry.build_properties("auth", True)]]}),
                        host="http://127.0.0.1:9")  # nothing listens here
        self.assertLess(time.monotonic() - t, 5)

    def test_key_is_public_project_key(self):
        self.assertTrue(telemetry.POSTHOG_KEY.startswith("phc_"))
        src = Path(telemetry.__file__).read_text()
        self.assertNotIn("phx_", src)


class Capture(BaseHTTPRequestHandler):
    bodies = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.headers.get("Content-Encoding") == "gzip" or raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        Capture.bodies.append(json.loads(raw))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"status": 1}')


@unittest.skipUnless(HAVE_POSTHOG, "posthog not installed")
class OnTheWire(unittest.TestCase):
    """The real PostHog SDK against a fake server: exactly the allowed properties leave the machine."""

    def test_wire_event_has_only_allowed_fields(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Capture)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            Capture.bodies.clear()
            props = telemetry.build_properties("doctor", False, "ProviderError")
            telemetry._send(json.dumps({"id": "0" * 32, "events": [["ara_command", props]]}),
                            host=f"http://127.0.0.1:{srv.server_port}")
        finally:
            srv.shutdown()
        events = [e for b in Capture.bodies for e in (b.get("batch") or [b])]
        self.assertEqual(len(events), 1)
        ev = events[0]
        self.assertEqual(ev["event"], "ara_command")
        self.assertEqual(ev["distinct_id"], "0" * 32)
        self.assertEqual(set(ev["properties"]), telemetry.ALLOWED_PROPS)
        self.assertEqual(ev["properties"]["error_type"], "ProviderError")
        self.assertFalse(ev["options"]["process_person_profile"])


if __name__ == "__main__":
    unittest.main()
