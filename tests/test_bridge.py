#!/usr/bin/env python3
"""Bridge tests: real HTTP against the real handler, stub tool for the CLI.

Run: python3 -m unittest discover -s tests -v
"""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
BRIDGE_PATH = HERE.parent / "bridge" / "spottytube_bridge.py"
STUB = HERE / "stub_tool.py"

spec = importlib.util.spec_from_file_location("spottytube_bridge", BRIDGE_PATH)
assert spec and spec.loader
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)


class ServerCase(unittest.TestCase):
    token = ""

    def setUp(self):
        self.args_file = HERE / f"args-{self._testMethodName}.txt"
        os.environ["STUB_ARGS_FILE"] = str(self.args_file)
        os.environ.pop("STUB_FAIL", None)
        os.environ.pop("STUB_SLEEP", None)
        self.server = bridge.make_server("127.0.0.1", 0, STUB, self.token)
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.args_file.unlink(missing_ok=True)

    def request(self, path, method="GET", body=None, headers=None, origin=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method)
        if body is not None:
            request.add_header("Content-Type", "application/json")
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        if origin:
            request.add_header("Origin", origin)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read() or b"{}"), dict(response.headers)
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"{}"), dict(error.headers)

    def wait_job(self, job_id, deadline=10.0):
        end = time.time() + deadline
        while time.time() < end:
            status, body, _ = self.request(f"/jobs/{job_id}")
            self.assertEqual(status, 200)
            if body["status"] in ("done", "error"):
                return body
            time.sleep(0.03)
        self.fail("job did not finish")


class TestSettingsPayload(ServerCase):
    """/settings is what the panel renders from: schema plus section hints."""

    def setUp(self):
        super().setUp()
        self._visible_card = bridge.visible_card
        bridge.visible_card = lambda: None

    def tearDown(self):
        bridge.visible_card = self._visible_card
        super().tearDown()

    def test_sections_carry_the_collapse_hints(self):
        status, body, _ = self.request("/settings")
        self.assertEqual(status, 200)
        by_key = {entry["key"]: entry for entry in body["sections"]}
        self.assertEqual(by_key["advanced"]["label"], "Advanced")
        self.assertTrue(by_key["advanced"]["collapsible"])
        self.assertTrue(by_key["advanced"]["collapsed"])
        self.assertFalse(by_key["audio"]["collapsible"])

    def test_every_schema_section_is_announced(self):
        _, body, _ = self.request("/settings")
        announced = {entry["key"] for entry in body["sections"]}
        self.assertTrue({field["section"] for field in body["schema"]} <= announced)
        self.assertEqual([entry["key"] for entry in body["sections"]],
                         [key for key, _ in bridge.app_settings.SECTIONS])

    def test_a_save_that_changes_no_device_value_leaves_the_card_alone(self):
        # The panel posts every field, device keys included and unchanged: that
        # is not a reason to rewrite SK/config.txt, and not a reason to nag.
        _, body, _ = self.request("/settings")
        status, reply, _ = self.request("/settings", method="POST", body=body["settings"])
        self.assertEqual(status, 200)
        self.assertTrue(reply["ok"], msg=reply)
        self.assertNotIn("card_config", reply)

    def test_a_changed_device_value_raises_the_note_once(self):
        _, body, _ = self.request("/settings")
        # The pinned settings file is shared for the whole run, so pick a
        # channel that differs from whatever is stored right now: the test must
        # not depend on the file's prior contents or on test order. Either 3 or
        # 4 also keeps the cross-check happy (both differ from mid_ch_b=2).
        stored = body["settings"]["mid_ch_a"]
        values = dict(body["settings"], mid_ch_a=3 if stored != 3 else 4)
        _, first, _ = self.request("/settings", method="POST", body=values)
        self.assertIn("card_config", first)
        self.assertIn("no card", first["card_config"]["warning"])
        _, second, _ = self.request("/settings", method="POST", body=values)
        self.assertNotIn("card_config", second)

    def _a_different_value(self, key, settings):
        """A value for one device key that differs from the stored value.

        The pinned settings file is shared for the whole run, so read the
        stored value and move away from it: the test must not depend on what an
        earlier test left behind. A MIDI channel also stays clear of the other
        deck's stored channel, since _cross_check rejects the pair being equal;
        a checkbox simply flips.
        """
        field = bridge.app_settings.FIELDS[key]
        current = settings[key]
        if field["control"] == "checkbox":
            return not bool(current)
        other = settings["mid_ch_b" if key == "mid_ch_a" else "mid_ch_a"]
        taken = {int(current), int(other)}
        free = [n for n in range(field["min"], field["max"] + 1) if n not in taken]
        self.assertTrue(free, msg=f"no unused channel left for {key}")
        return free[0]

    def test_every_device_key_is_covered(self):
        """Every CARD_KEYS entry must raise the card note on its own.

        The guard reads the whole CARD_KEYS tuple, so narrowing the key set (to
        its first few, say) would leave the later device keys unable to rewrite
        SK/config.txt at all while these tests stayed green. Move exactly one
        device key per iteration and require the note, then re-post the
        identical payload and require silence. The file is read fresh each pass
        and restored afterwards, so the test neither depends on nor disturbs
        the order it runs in.
        """
        original = bridge.app_settings.load()
        try:
            for key in bridge.app_settings.CARD_KEYS:
                with self.subTest(device_key=key):
                    _, body, _ = self.request("/settings")
                    values = dict(body["settings"])
                    values[key] = self._a_different_value(key, body["settings"])
                    _, first, _ = self.request("/settings", method="POST", body=values)
                    self.assertIn("card_config", first,
                                  msg=f"{key}: a changed value raised no note; {first}")
                    self.assertIn("no card", first["card_config"]["warning"])
                    _, second, _ = self.request("/settings", method="POST", body=values)
                    self.assertNotIn("card_config", second,
                                     msg=f"{key}: re-posting the same value was not quiet; {second}")
        finally:
            bridge.app_settings.save(original)

    def test_an_unchanged_save_leaves_the_card_file_alone(self):
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "SK").mkdir()
            bridge.visible_card = lambda: root
            _, body, _ = self.request("/settings")
            self.request("/settings", method="POST", body=body["settings"])
            self.assertFalse((Path(root) / "SK" / "config.txt").exists(),
                             msg="an unchanged save rewrote the card")

    def test_a_changed_device_value_with_a_card_writes_it(self):
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "SK").mkdir()
            bridge.visible_card = lambda: root
            _, body, _ = self.request("/settings")
            # Same order-independence as above: differ from what is stored now.
            stored = body["settings"]["mid_ch_a"]
            values = dict(body["settings"], mid_ch_a=3 if stored != 3 else 4)
            _, reply, _ = self.request("/settings", method="POST", body=values)
        written = reply["card_config"]["written"]
        self.assertTrue(written, msg=reply)
        self.assertEqual(Path(written).parts[-2:], ("SK", "config.txt"), msg=written)


class TestParsing(unittest.TestCase):
    def test_accepts_ss_mmss_hhmmss(self):
        self.assertEqual(bridge.parse_time("45"), 45.0)
        self.assertEqual(bridge.parse_time("1:30"), 90.0)
        self.assertEqual(bridge.parse_time("1:02:03"), 3723.0)

    def test_rejects_garbage(self):
        for bad in ("", "1.5", "1:2:3:4", "1:75", "-5", "abc"):
            with self.assertRaises(ValueError, msg=bad):
                bridge.parse_time(bad)

    def test_extract_json_skips_preamble(self):
        stdout = 'card: /x (ready)\nnote: hello\n{\n  "tape": "B"\n}\n'
        self.assertEqual(bridge.extract_json(stdout), {"tape": "B"})
        self.assertIsNone(bridge.extract_json("nothing here"))


class TestCardScan(unittest.TestCase):
    """The scan walks real system vfat mounts; one bad probe must not kill it."""

    @unittest.skipIf(os.name == "nt", "chmod 000 does not lock a folder on Windows")
    def test_unreadable_mount_is_skipped(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            blocked = Path(tmp) / "recovery"
            (blocked / "SK").mkdir(parents=True)
            os.chmod(blocked, 0o000)
            mounts = Path(tmp) / "mounts"
            mounts.write_text(f"/dev/nvme0n1p2 {blocked} vfat rw 0 0\n")
            try:
                self.assertIsNone(bridge.visible_card(mounts))
            finally:
                os.chmod(blocked, 0o700)

    def test_card_with_sk_folder_is_found(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            card = Path(tmp) / "media" / "SPOTYKACH"
            (card / "SK").mkdir(parents=True)
            mounts = Path(tmp) / "mounts"
            mounts.write_text(f"/dev/sda1 {card} vfat rw 0 0\n")
            self.assertEqual(bridge.visible_card(mounts), str(card))


class TestHealth(ServerCase):
    def test_health_reports_tool(self):
        status, body, _ = self.request("/health")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertTrue(body["tool_present"])
        self.assertEqual(body["version"], bridge.VERSION)

    def test_second_bridge_cannot_take_the_port(self):
        # Windows' SO_REUSEADDR would let it bind and split the requests.
        with self.assertRaises(OSError):
            bridge.make_server("127.0.0.1", self.port, STUB).server_close()

    def test_main_reports_a_taken_port(self):
        err = io.StringIO()
        bound = AssertionError("a second bridge bound the port")
        with contextlib.redirect_stderr(err), mock.patch.object(
                bridge.BridgeServer, "serve_forever", side_effect=bound):
            code = bridge.main(["--host", "127.0.0.1", "--port", str(self.port)])
        self.assertEqual(code, 1)
        self.assertIn("another bridge already running", err.getvalue())

    def test_card_endpoint(self):
        status, body, _ = self.request("/card")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertIn("state: ready", body["text"])

    def test_card_failure_is_reported_not_raised(self):
        os.environ["STUB_CARD_OK"] = "0"
        try:
            status, body, _ = self.request("/card")
        finally:
            os.environ.pop("STUB_CARD_OK", None)
        self.assertEqual(status, 200)
        self.assertFalse(body["ok"])
        self.assertIn("no SD card", body["text"])


class TestSample(ServerCase):
    # No deck and no mode in the payload: the GUI dropped deck selection
    # entirely, and an omitted mode means "use the settings default", which
    # the tool resolves per call (append unless the user changed it).
    payload = {"url": "https://www.youtube.com/watch?v=abcdefghijk",
               "start": "1:00", "end": "1:12"}

    def test_job_runs_tool_and_returns_result(self):
        status, body, _ = self.request("/sample", "POST", self.payload)
        self.assertEqual(status, 202, body)
        self.assertTrue(body["ok"])

        job = self.wait_job(body["job_id"])
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["result"]["tape"], "B")
        self.assertEqual(job["result"]["slot"], 1)
        self.assertEqual(job["result"]["mode"], "append")
        self.assertEqual(job["exit_code"], 0)

    def test_tool_receives_exact_arguments(self):
        status, body, _ = self.request("/sample", "POST", self.payload)
        self.assertEqual(status, 202)
        self.wait_job(body["job_id"])
        argv = self.args_file.read_text().split("\n")
        self.assertEqual(argv, ["--url", self.payload["url"], "--start", "1:00",
                                "--end", "1:12", "--json"])

    # -- save mode ----------------------------------------------------------

    def test_default_mode_is_append_and_passes_no_flag(self):
        status, body, _ = self.request("/sample", "POST", self.payload)
        self.assertEqual(status, 202, body)
        self.wait_job(body["job_id"])
        self.assertEqual(body["meta"]["mode"], "append")
        self.assertNotIn("--mode", self.args_file.read_text().split("\n"))

    def test_append_mode_reaches_the_tool(self):
        status, body, _ = self.request("/sample", "POST",
                                       dict(self.payload, mode="append"))
        self.assertEqual(status, 202, body)
        job = self.wait_job(body["job_id"])
        self.assertEqual(job["result"]["mode"], "append")
        argv = self.args_file.read_text().split("\n")
        self.assertEqual(argv[argv.index("--mode") + 1], "append")
        self.assertEqual(body["meta"]["mode"], "append")

    def test_bad_mode_is_rejected(self):
        status, body, _ = self.request("/sample", "POST",
                                       dict(self.payload, mode="sideways"))
        self.assertEqual(status, 400)
        self.assertIn("mode", body["error"])

    # -- the page's own media URL -------------------------------------------

    def test_a_media_url_reaches_the_tool_after_the_page(self):
        # The widget sends the page it is on and, when the player was fed a
        # playlist, that playlist too. The tool decides which one it needs.
        media = "https://media.example.net/film/master.m3u8?tok=1"
        status, body, _ = self.request("/sample", "POST",
                                       dict(self.payload, media=media))
        self.assertEqual(status, 202, body)
        self.wait_job(body["job_id"])
        argv = self.args_file.read_text().split("\n")
        self.assertEqual(argv[argv.index("--url") + 1], self.payload["url"])
        self.assertEqual(argv[argv.index("--media") + 1], media)

    def test_a_media_url_that_is_not_a_url_is_rejected(self):
        status, body, _ = self.request("/sample", "POST",
                                       dict(self.payload, media="file:///etc/passwd"))
        self.assertEqual(status, 400)
        self.assertIn("media", body["error"])
        self.assertFalse(self.args_file.exists(), "tool must not run")

    def test_too_long_is_rejected_before_any_download(self):
        payload = dict(self.payload, start="0:00", end="1:30")
        status, body, _ = self.request("/sample", "POST", payload)
        self.assertEqual(status, 400)
        self.assertIn("42s max", body["error"])
        self.assertFalse(self.args_file.exists(), "tool must not run for a bad range")

    def test_end_before_start_is_rejected(self):
        payload = dict(self.payload, start="2:00", end="1:00")
        status, body, _ = self.request("/sample", "POST", payload)
        self.assertEqual(status, 400)
        self.assertIn("must be after start", body["error"])

    def test_non_http_url_is_rejected(self):
        for url in ("file:///etc/passwd", "/etc/passwd", "--help"):
            with self.subTest(url=url):
                status, body, _ = self.request("/sample", "POST", dict(self.payload, url=url))
                self.assertEqual(status, 400)

    def test_failure_surfaces_stderr(self):
        os.environ["STUB_FAIL"] = "1"
        status, body, _ = self.request("/sample", "POST", self.payload)
        self.assertEqual(status, 202)
        job = self.wait_job(body["job_id"])
        self.assertEqual(job["status"], "error")
        self.assertFalse(job["ok"])
        self.assertIn("403", job["stderr"])

    def test_unknown_job_is_404(self):
        status, _, _ = self.request("/jobs/deadbeef")
        self.assertEqual(status, 404)

    def test_bad_json_is_400(self):
        request = urllib.request.Request(self.base + "/sample", data=b"not json", method="POST")
        request.add_header("Content-Type", "application/json")
        try:
            urllib.request.urlopen(request, timeout=5)
            self.fail("expected 400")
        except urllib.error.HTTPError as error:
            self.assertEqual(error.code, 400)

    # -- playback speed ---------------------------------------------------

    def test_speed_reaches_the_tool(self):
        status, body, _ = self.request("/sample", "POST", dict(self.payload, speed=1.5))
        self.assertEqual(status, 202, body)
        self.wait_job(body["job_id"])
        argv = self.args_file.read_text().split("\n")
        self.assertIn("--speed", argv)
        self.assertEqual(argv[argv.index("--speed") + 1], "1.5")
        self.assertEqual(body["meta"]["speed"], 1.5)

    def test_absent_speed_means_normal_and_no_flag(self):
        status, body, _ = self.request("/sample", "POST", self.payload)
        self.assertEqual(status, 202)
        self.wait_job(body["job_id"])
        self.assertNotIn("--speed", self.args_file.read_text().split("\n"))
        self.assertEqual(body["meta"]["speed"], 1)

    def test_a_whole_number_speed_is_written_without_a_trailing_zero(self):
        status, body, _ = self.request("/sample", "POST", dict(self.payload, speed=2))
        self.assertEqual(status, 202)
        self.wait_job(body["job_id"])
        argv = self.args_file.read_text().split("\n")
        self.assertEqual(argv[argv.index("--speed") + 1], "2")

    def test_speed_outside_the_player_range_is_rejected(self):
        for bad in (0, -1, 0.1, 2.5, "abc", "fast", True):
            with self.subTest(bad=bad):
                status, body, _ = self.request(
                    "/sample", "POST", dict(self.payload, speed=bad))
                self.assertEqual(status, 400, body)
                self.assertIn("speed", body["error"])
        self.assertFalse(self.args_file.exists(), "tool must not run for a bad speed")

    def test_a_speed_that_would_overrun_the_deck_is_rejected(self):
        payload = dict(self.payload, start="0:00", end="0:30", speed=0.5)
        status, body, _ = self.request("/sample", "POST", payload)
        self.assertEqual(status, 400)
        self.assertIn("42", body["error"])
        self.assertFalse(self.args_file.exists())

    def test_a_fast_range_over_42_source_seconds_is_accepted(self):
        # 42s heard at 1.5x moves the source 63s; the deck stores 42s.
        payload = dict(self.payload, start="1:00", end="2:03", speed=1.5)
        status, body, _ = self.request("/sample", "POST", payload)
        self.assertEqual(status, 202, body)

    def test_the_same_range_at_normal_speed_is_rejected(self):
        payload = dict(self.payload, start="1:00", end="2:03")
        status, body, _ = self.request("/sample", "POST", payload)
        self.assertEqual(status, 400)
        self.assertIn("42s max", body["error"])
        self.assertFalse(self.args_file.exists())


class TestCors(ServerCase):
    def test_extension_origin_is_echoed(self):
        status, _, headers = self.request(
            "/health", origin="chrome-extension://abcdefghijklmnop")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Access-Control-Allow-Origin"),
                         "chrome-extension://abcdefghijklmnop")

    def test_preflight_advertises_private_network(self):
        status, _, headers = self.request(
            "/sample", "OPTIONS", origin="chrome-extension://abcdefghijklmnop",
            headers={"Access-Control-Request-Method": "POST"})
        self.assertEqual(status, 204)
        self.assertEqual(headers.get("Access-Control-Allow-Private-Network"), "true")
        self.assertIn("POST", headers.get("Access-Control-Allow-Methods", ""))

    def test_web_page_origin_is_refused(self):
        status, body, _ = self.request("/sample", "POST", TestSample.payload,
                                       origin="https://evil.example")
        self.assertEqual(status, 403)
        self.assertFalse(body["ok"])


class TestToken(ServerCase):
    token = "s3cret"

    def test_missing_token_is_401(self):
        status, body, _ = self.request("/health")
        self.assertEqual(status, 401)

    def test_wrong_token_is_401(self):
        status, _, _ = self.request("/health", headers={"X-Spottytube-Token": "nope"})
        self.assertEqual(status, 401)

    def test_right_token_passes(self):
        status, body, _ = self.request("/health", headers={"X-Spottytube-Token": "s3cret"})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])


class TestRestart(ServerCase):
    """POST /restart: answer first, then exit non-zero so systemd brings it back.

    The installed unit runs Restart=on-failure, RestartSec=2, so a non-zero
    exit IS the restart mechanism — no systemctl child process to outlive the
    cgroup kill. Under systemd a service process carries INVOCATION_ID; its
    absence means a manual run, where exiting would just kill the bridge.
    """

    def setUp(self):
        super().setUp()
        os.environ.pop("INVOCATION_ID", None)
        os.environ.pop("SPOTTYTUBE_SUPERVISED", None)

    def tearDown(self):
        os.environ.pop("INVOCATION_ID", None)
        os.environ.pop("SPOTTYTUBE_SUPERVISED", None)
        super().tearDown()

    def test_under_systemd_is_true_only_with_an_invocation_id(self):
        self.assertTrue(bridge.under_systemd({"INVOCATION_ID": "abc"}))
        self.assertFalse(bridge.under_systemd({}))

    def test_supervised_by_systemd_or_the_windows_supervisor(self):
        self.assertTrue(bridge.supervised({"INVOCATION_ID": "abc"}))
        self.assertTrue(bridge.supervised({"SPOTTYTUBE_SUPERVISED": "1"}))
        self.assertFalse(bridge.supervised({}))

    def test_under_the_supervisor_it_answers_ok_and_says_where_to_look(self):
        os.environ["SPOTTYTUBE_SUPERVISED"] = "1"
        original = bridge.schedule_restart
        bridge.schedule_restart = lambda *a, **kw: None
        try:
            status, body, _ = self.request("/restart", "POST")
        finally:
            bridge.schedule_restart = original
        self.assertEqual(status, 200)
        self.assertTrue(body["restarting"])
        self.assertEqual(body["check"], bridge.restart_check_hint())

    def test_the_restart_exit_code_is_nonzero_so_on_failure_picks_it_up(self):
        self.assertNotEqual(bridge.EXIT_RESTART, 0)

    def test_schedule_restart_calls_exit_with_the_restart_code(self):
        calls = []
        bridge.schedule_restart(exit_fn=calls.append, delay=0.01)
        time.sleep(0.3)
        self.assertEqual(calls, [bridge.EXIT_RESTART])

    def test_refused_when_not_running_under_systemd(self):
        status, body, _ = self.request("/restart", "POST")
        self.assertEqual(status, 409)
        self.assertFalse(body["ok"])
        self.assertIn("Ctrl+C" if os.name == "nt" else "systemd", body["error"])
        status, body, _ = self.request("/health")
        self.assertEqual(status, 200, "the server must survive a refused restart")

    def test_under_systemd_it_answers_ok_then_schedules_the_exit(self):
        os.environ["INVOCATION_ID"] = "test-invocation"
        scheduled = []
        original = bridge.schedule_restart
        bridge.schedule_restart = lambda *a, **kw: scheduled.append((a, kw))
        try:
            status, body, _ = self.request("/restart", "POST")
        finally:
            bridge.schedule_restart = original
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertTrue(body["restarting"])
        self.assertEqual(len(scheduled), 1)

    def test_health_reports_the_version_so_the_widget_can_show_it(self):
        status, body, _ = self.request("/health")
        self.assertEqual(status, 200)
        self.assertEqual(body["version"], bridge.VERSION)


class TestStop(ServerCase):
    """POST /stop: answer, then exit 0, which neither systemd nor the supervisor restarts."""

    def stop(self):
        scheduled = []
        original = bridge.schedule_exit
        bridge.schedule_exit = lambda *a, **kw: scheduled.append(a)
        try:
            status, body, _ = self.request("/stop", "POST")
        finally:
            bridge.schedule_exit = original
        return status, body, scheduled

    def test_it_answers_then_schedules_a_clean_exit(self):
        status, body, scheduled = self.stop()
        self.assertEqual(status, 200)
        self.assertTrue(body["stopping"])
        self.assertEqual(scheduled, [(0,)])

    def test_a_sample_in_progress_is_not_cut_short(self):
        with mock.patch.object(self.server.store, "pending", return_value=1):
            status, body, scheduled = self.stop()
        self.assertEqual(status, 409)
        self.assertIn("sample", body["error"])
        self.assertEqual(scheduled, [])

    def test_schedule_exit_passes_its_code(self):
        calls = []
        bridge.schedule_exit(0, exit_fn=calls.append, delay=0.01)
        time.sleep(0.3)
        self.assertEqual(calls, [0])


class TestCards(ServerCase):
    """The card list and the two choices, against folders standing in for drives."""

    def setUp(self):
        super().setUp()
        import tempfile
        self.tmp = Path(tempfile.mkdtemp(prefix="spottytube-bridge-cards-"))
        self.addCleanup(__import__("shutil").rmtree, self.tmp, True)
        self.e = self.tmp / "E"
        (self.e / "SK").mkdir(parents=True)
        self.blank = self.tmp / "F"
        self.blank.mkdir()
        roots = mock.patch.object(bridge, "card_roots",
                                  return_value=[self.e, self.blank])
        roots.start()
        self.addCleanup(roots.stop)
        settings = mock.patch.dict(os.environ, {
            "SPOTTYTUBE_SETTINGS": str(self.tmp / "settings.json")})
        settings.start()
        self.addCleanup(settings.stop)

    def test_the_list_names_the_card_in_use(self):
        status, body, _ = self.request("/cards")
        self.assertEqual(status, 200)
        self.assertEqual(body["using"], str(self.e))
        self.assertEqual([row["root"] for row in body["cards"]],
                         [str(self.e), str(self.blank)])

    def test_setup_creates_sk_and_uses_the_card(self):
        status, body, _ = self.request("/cards/setup", "POST", {"root": str(self.blank)})
        self.assertEqual(status, 200, body)
        self.assertTrue((self.blank / "SK").is_dir())
        self.assertEqual(body["using"], str(self.blank),
                         "the card just set up is the one used, not the other")
        self.assertEqual(bridge.visible_card(), str(self.blank))

    def test_use_switches_between_set_up_cards(self):
        (self.blank / "SK").mkdir()
        _, body, _ = self.request("/cards")
        self.assertIsNone(body["using"], "two cards and no choice: none is used")
        status, body, _ = self.request("/cards/use", "POST", {"root": str(self.e)})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["using"], str(self.e))

    def test_use_refuses_a_card_without_sk(self):
        status, body, _ = self.request("/cards/use", "POST", {"root": str(self.blank)})
        self.assertEqual(status, 409)
        self.assertFalse((self.blank / "SK").exists())

    def test_only_a_listed_card_is_touched(self):
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        status, body, _ = self.request("/cards/setup", "POST", {"root": str(elsewhere)})
        self.assertEqual(status, 404)
        self.assertIn("still in the reader", body["error"])
        self.assertFalse((elsewhere / "SK").exists())

    def test_a_locked_card_is_not_set_up(self):
        with mock.patch.object(bridge.volumes, "space", return_value=(0, False)):
            status, body, _ = self.request("/cards/setup", "POST", {"root": str(self.blank)})
        self.assertEqual(status, 409)
        self.assertIn("lock switch", body["error"])
        self.assertFalse((self.blank / "SK").exists())



class TestFolderPicker(TestCards):
    """Choose a folder: the bridge opens the dialog, the pick comes from it."""

    def dialog(self, stdout="", code=0, stderr=""):
        def run(argv, **kwargs):
            self.argv = argv
            return subprocess.CompletedProcess(argv, code, stdout, stderr)
        return bridge.FolderPicker(run=run)

    def wait_closed(self):
        deadline = time.monotonic() + 5
        while self.server.picker.browsing and time.monotonic() < deadline:
            time.sleep(0.02)

    def test_browse_opens_the_dialog_and_the_pick_stands_in_for_the_card(self):
        (self.e / "SK").rmdir()          # nothing set up in a reader
        target = self.tmp / "samples"
        target.mkdir()
        self.server.picker = self.dialog(stdout=str(target) + "\n")
        status, body, _ = self.request("/cards/browse", "POST", {})
        self.assertEqual(status, 200, body)
        self.wait_closed()
        self.assertEqual(Path(self.argv[1]), bridge.FOLDER_DIALOG)
        _, body, _ = self.request("/cards")
        self.assertFalse(body["browsing"])
        self.assertIsNone(body["browse_error"])
        self.assertEqual(body["folder"]["root"], str(target))
        self.assertTrue(body["folder"]["in_use"])
        self.assertTrue((target / "SK").is_dir())
        self.assertEqual(bridge.visible_card(), str(target))

    def test_a_request_cannot_name_the_folder(self):
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        self.server.picker = self.dialog(stdout="")      # cancelled
        self.request("/cards/browse", "POST", {"root": str(elsewhere)})
        self.wait_closed()
        self.assertFalse((elsewhere / "SK").exists())
        _, body, _ = self.request("/cards")
        self.assertIsNone(body["folder"])

    def test_no_dialog_on_this_system_is_reported(self):
        self.server.picker = self.dialog(code=2, stderr="no screen for a folder dialog\n")
        self.request("/cards/browse", "POST", {})
        self.wait_closed()
        _, body, _ = self.request("/cards")
        self.assertEqual(body["browse_error"], "no screen for a folder dialog")

    def test_a_page_cannot_open_the_dialog(self):
        self.server.picker = self.dialog(stdout=str(self.tmp))
        status, _, _ = self.request("/cards/browse", "POST", {},
                                    origin="https://example.com")
        self.assertEqual(status, 403)
        self.assertFalse(self.server.picker.browsing)

    def test_forget_goes_back_to_no_folder(self):
        target = self.tmp / "samples"
        target.mkdir()
        bridge.cards.use_folder(target)
        status, body, _ = self.request("/cards/forget", "POST", {})
        self.assertEqual(status, 200, body)
        self.assertIsNone(body["folder"])


class TestMaxThreadsSettings(ServerCase):
    """``max_threads`` sizes the live job pool, at startup and on save.

    The settings file is pinned to a shared temp path for the whole run, so the
    resize test saves and restores it; the startup test runs first (alphabetical
    order) and sees the schema default.
    """

    def test_bridge_starts_with_default_pool(self):
        self.assertEqual(self.server.store.max_threads,
                         bridge.app_settings.FIELDS["max_threads"]["default"])

    def test_bridge_starts_from_the_saved_pool_size(self):
        """A bridge started on a saved max_threads sizes its pool from it."""
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            bridge.app_settings.save(
                dict(bridge.app_settings.defaults(), max_threads=2), path)
            with mock.patch.dict(os.environ, {"SPOTTYTUBE_SETTINGS": str(path)}):
                server = bridge.make_server("127.0.0.1", 0, STUB)
            try:
                self.assertEqual(server.store.max_threads, 2)
            finally:
                server.server_close()

    def test_saving_max_threads_resizes_live_pool(self):
        original = bridge.app_settings.load()
        try:
            self.request("/settings", method="POST", body={"max_threads": 1})
            self.assertEqual(self.server.store.max_threads, 1)
            self.request("/settings", method="POST", body={"max_threads": 5})
            self.assertEqual(self.server.store.max_threads, 5)
            # A rejected value must not resize: 0 is below the minimum.
            status, body, _ = self.request("/settings", method="POST",
                                           body={"max_threads": 0})
            self.assertEqual(status, 400, body)
            self.assertEqual(self.server.store.max_threads, 5)
        finally:
            bridge.app_settings.save(original)


class TestJobStoreConcurrency(unittest.TestCase):
    """The job store runs a pool of workers, capped by max_threads.

    Unit level: no HTTP, a fake ``run`` that sleeps just long enough for the
    workers to overlap and records the peak number of jobs in flight. Peak is
    the property that matters — a pool that serialises looks identical to a
    pool of four in the job statuses alone.
    """

    def _store(self, max_threads, sleep=0.05):
        self.active = 0
        self.peak = 0
        self._guard = threading.Lock()

        def fake_run(argv, timeout=None):
            with self._guard:
                self.active += 1
                self.peak = max(self.peak, self.active)
            time.sleep(sleep)
            with self._guard:
                self.active -= 1
            return subprocess.CompletedProcess(argv, 0, '{"ok": true}\n', "")

        return bridge.JobStore(tool=STUB, max_threads=max_threads, run=fake_run)

    def wait_idle(self, store, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if store.pending() == 0:
                return
            time.sleep(0.01)
        self.fail(f"jobs did not finish within {timeout}s "
                  f"(pending={store.pending()})")

    def submit(self, store, count):
        return [store.submit(["sample"], {"n": n}) for n in range(count)]

    def assert_all_done(self, store, ids):
        for job_id in ids:
            job = store.get(job_id)
            self.assertEqual(job["status"], "done", msg=job)

    def test_jobs_run_parallel_up_to_max_threads(self):
        store = self._store(max_threads=4)
        ids = self.submit(store, 6)
        self.wait_idle(store)
        self.assertEqual(store.max_threads, 4)
        self.assertEqual(self.peak, 4)
        self.assertEqual(len(set(ids)), 6, msg=ids)
        self.assert_all_done(store, ids)

    def test_excess_jobs_queue(self):
        store = self._store(max_threads=3)
        ids = self.submit(store, 5)
        self.wait_idle(store)
        self.assertEqual(store.max_threads, 3)
        self.assertEqual(self.peak, 3)
        self.assert_all_done(store, ids)

    def test_resize_grows_the_pool(self):
        store = self._store(max_threads=1)
        store.resize(4)
        ids = self.submit(store, 4)
        self.wait_idle(store)
        self.assertEqual(store.max_threads, 4)
        self.assertEqual(self.peak, 4)
        self.assert_all_done(store, ids)

    def test_resize_shrinks_the_pool(self):
        store = self._store(max_threads=4)
        store.resize(1)
        ids = self.submit(store, 3)
        self.wait_idle(store)
        self.assertEqual(store.max_threads, 1)
        self.assertEqual(self.peak, 1)
        self.assert_all_done(store, ids)


if __name__ == "__main__":
    unittest.main(verbosity=2)
