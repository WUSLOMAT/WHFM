"""Launcher pipe protocol and safe shutdown in private test libraries."""

from contextlib import closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
import json
import os
from pathlib import Path
import queue
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import test_workflow as fixtures
from whfm import __version__
from whfm.creators import urlopen as REAL_LOOKUP_OPEN
from whfm.library import Library
from whfm.server import DesktopServer

setUpModule = fixtures.setUpModule
tearDownModule = fixtures.tearDownModule


class DesktopServiceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="whfm-desktop-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.state = self.root / "Stände тест"
        self.mcc = self.root / "MCC"
        self.reclaimer = self.root / "Reclaimer"
        self.archive = self.root / "Archive"
        for directory in (self.state, self.mcc, self.reclaimer):
            directory.mkdir()
        self.config = {"archive_root": str(self.archive), "mcc_root": str(self.mcc), "reclaimer_root": str(self.reclaimer),
                       "check_updates": False, "check_pack_updates": False, "never_lookup": True}
        self.settings = self.state / "settings.json"
        self.settings.write_text(json.dumps(self.config), encoding="utf-8")

    def launch(self, port=0, *extra, state=None, desktop=True, prepare=None):
        config = state or self.state
        stored = json.loads((config / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual((stored["mcc_root"], stored["reclaimer_root"]), (str(self.mcc), str(self.reclaimer)))
        command = ["-m", "whfm"] if prepare is None else ["-c", prepare + "\napp.main()"]
        if desktop:
            command.append("--desktop")
        child = subprocess.Popen([sys.executable, "-B", *command, "--no-browser", "--port", str(port),
                                  "--state-dir", str(config), *extra], cwd=Path(__file__).resolve().parents[1],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 encoding="utf-8", errors="replace", env={**os.environ, "LOCALAPPDATA": str(self.root),
                                 "USERPROFILE": str(self.root), "APPDATA": str(self.root), "PYTHONUTF8": "1"},
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) |
                                               getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
        self.addCleanup(self.finish, child)
        return child

    def finish(self, child):
        if not child.stdin.closed:
            child.stdin.close()
        child.wait(timeout=15)
        child.stdout.close()
        child.stderr.close()

    def read_line(self, child):
        lines = queue.Queue()
        threading.Thread(target=lambda: lines.put(child.stdout.readline()), daemon=True).start()
        return lines.get(timeout=15)

    def ready(self):
        child = self.launch()
        line = self.read_line(child)
        self.assertTrue(line, "desktop process exited without a reply")
        reply = json.loads(line)
        self.assertEqual(set(reply), {"status", "url"})
        self.assertEqual(reply["status"], "ready")
        self.assertRegex(reply["url"], r"^http://127\.0\.0\.1:[1-9][0-9]{0,4}$")
        with urlopen(reply["url"] + "/api/state", timeout=5) as response:
            state = json.load(response)
        self.assertEqual(state["archive"], str(self.archive))
        for key in ("mcc_root", "reclaimer_root"):
            self.assertEqual(state["settings"][key], self.config[key])
        return child, reply["url"]

    def stopped(self, child):
        self.assertEqual(child.wait(timeout=8), 0)
        self.assertEqual(child.stdout.read(), "")
        self.assertEqual(child.stderr.read(), "")

    def test_ready_close_and_existing_never_stop_the_first_service(self):
        child, url = self.ready()
        port = int(url.rsplit(":", 1)[1])
        second = self.launch(port)
        self.assertEqual(second.wait(timeout=8), 0)
        self.assertEqual(second.stderr.read(), "")
        line, = second.stdout.read().splitlines()
        self.assertEqual(json.loads(line), {"status": "existing", "url": url})
        child.stdin.write("ignore\n")
        child.stdin.flush()
        with urlopen(url + "/api/health", timeout=5) as response:
            self.assertEqual(json.load(response)["state_dir"], str(self.state))
        child.stdin.write("close\n")
        child.stdin.flush()
        self.stopped(child)  # stdin is still open, so the command itself must have worked
        restarted = self.launch(port)
        self.assertEqual(json.loads(self.read_line(restarted)), {"status": "ready", "url": url})
        restarted.stdin.close()
        self.stopped(restarted)

    def test_eof_does_not_wait_for_idle_browser_sockets_or_incomplete_writes(self):
        child, url = self.ready()
        port = int(url.rsplit(":", 1)[1])
        with closing(socket.create_connection(("127.0.0.1", port), timeout=3)), \
                closing(socket.create_connection(("127.0.0.1", port), timeout=3)) as partial:
            body = json.dumps({"archive": str(self.archive), "language": "fr"}).encode()
            partial.sendall((f"POST /api/settings HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Type: application/json\r\n"
                             f"Content-Length: {len(body) + 10}\r\n\r\n").encode() + body)
            with urlopen(url + "/api/health", timeout=5):
                pass
            child.stdin.close()
            self.stopped(child)
        self.assertEqual(json.loads(self.settings.read_text(encoding="utf-8")), self.config)

    def test_foreign_port_other_state_and_invalid_flags_do_not_open_another_library(self):
        child, url = self.ready()
        port = int(url.rsplit(":", 1)[1])
        state = self.root / "Other"
        state.mkdir()
        other = self.root / "Untouched"
        (state / "settings.json").write_text(json.dumps({**self.config, "archive_root": str(other)}), encoding="utf-8")
        for number, extra in ((port, []), (65536, []), (0, ["--migrate-images"]), (0, ["--cleanup-legacy-images"])):
            failed = self.launch(number, *extra, state=state)
            out, err = failed.communicate(timeout=10)
            self.assertNotEqual(failed.returncode, 0)
            self.assertEqual(out, "")
            self.assertTrue(err)
            self.assertNotIn("Traceback", err)
            self.assertFalse(other.exists())
            if number == port:
                self.assertIn("different settings folder", err)
        with self.assertRaises(HTTPError) as caught:
            urlopen(Request(url + "/api/close", json.dumps({"archive": str(self.archive)}).encode(),
                            {"Content-Type": "application/json"}), timeout=5)
        with caught.exception as response:
            self.assertEqual(response.status, 404)
        self.assertIsNone(child.poll())

    @unittest.skipUnless(os.name == "nt", "Windows settings paths")
    def test_windows_rejects_ambiguous_settings_arguments(self):
        import argparse
        from whfm.__main__ import settings_path
        for value in ("", " ", "~box", r".\~box", "././~state", r"\prefs", "/prefs", "C:", "C:box", "--browser"):
            with self.subTest(value=value), self.assertRaises(argparse.ArgumentTypeError):
                settings_path(value)
        for value in (r".\local\~prefs", r"C:\prefs", r"\\server\share\prefs", str(self.state)):
            self.assertEqual(settings_path(value), Path(value))

    def test_desktop_close_waits_for_an_accepted_write_and_background_jobs(self):
        library = Library(self.state)
        self.addCleanup(library.close)
        self.assertEqual(library.config["mcc_root"], str(self.mcc))
        self.assertEqual(library.config["reclaimer_root"], str(self.reclaimer))
        server = DesktopServer(("127.0.0.1", 0), library)
        address = f"http://127.0.0.1:{server.server_port}"
        serving = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        serving.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        writing = threading.Event()
        release_request, release_job = threading.Event(), threading.Event()
        copied, rebuilt, closed = threading.Event(), threading.Event(), threading.Event()
        answers = []
        save = library.save_settings

        def delayed(*args, **kwargs):
            writing.set()
            if not release_request.wait(10):
                raise RuntimeError("test release timed out")
            def complete(_):
                if release_job.wait(10):
                    (self.root / "job.txt").write_text("done")
                    copied.set()
            library.start_transfer("archive", 1, 0, complete)
            library.rebuild.start(str(self.archive), [1], lambda item: release_job.wait(10) and "made",
                                  lambda: rebuilt.set() or [])
            return save(*args, **kwargs)

        def post():
            body = json.dumps({"archive": str(self.archive), "language": "fr"}).encode()
            with urlopen(Request(address + "/api/settings", body, {"Content-Type": "application/json"}), timeout=12) as response:
                answers.append(json.load(response))

        def stop():
            server.server_close()
            closed.set()

        with mock.patch.object(library, "save_settings", delayed):
            request = threading.Thread(target=post)
            request.start()
            try:
                self.assertTrue(writing.wait(5))
                server.shutdown()
                closing_thread = threading.Thread(target=stop)
                closing_thread.start()
                self.assertFalse(closed.wait(0.1))
                release_request.set()
                request.join(6)
                self.assertFalse(request.is_alive())
                self.assertEqual(answers[0]["settings"]["language"], "fr")
                self.assertFalse(closed.wait(0.1))
                release_job.set()
                self.assertTrue(closed.wait(5))
                self.assertTrue(copied.is_set())
                self.assertFalse(rebuilt.is_set())  # no new rebuild while closing
                self.assertEqual((self.root / "job.txt").read_text(), "done")
                self.assertEqual(json.loads(self.settings.read_text(encoding="utf-8"))["language"], "fr")
            finally:
                release_request.set()
                release_job.set()
                request.join(5)
                serving.join(5)

    def test_cancel_during_scan_never_reports_ready_or_serves_a_waiting_request(self):
        for command in ("close", "eof"):
            with self.subTest(command=command):
                child = self.launch(prepare="""
from whfm import __main__ as app
attach = app.DesktopServer.attach
def delay(server, library):
    attach(server, library)
    def scan():
        print(server.server_port, flush=True)
        assert server.stopping.wait(10)
    library.scan = scan
app.DesktopServer.attach = delay
""")
                port = int(self.read_line(child))
                with closing(socket.create_connection(("127.0.0.1", port), timeout=3)) as waiting:
                    body = json.dumps({"archive": str(self.archive), "language": "fr"}).encode()
                    waiting.sendall((f"POST /api/settings HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Type: application/json\r\n"
                                     f"Content-Length: {len(body)}\r\n\r\n").encode() + body)
                    if command == "close":
                        child.stdin.write("\ufeffclose\n")
                        child.stdin.flush()
                    else:
                        child.stdin.close()
                    self.stopped(child)
                self.assertEqual(json.loads(self.settings.read_text(encoding="utf-8")), self.config)

    def test_desktop_close_interrupts_the_first_film_hash_at_a_safe_boundary(self):
        movies = self.mcc / "Temporary/UserContent/Halo3/Movie"
        movies.mkdir(parents=True)
        path = movies / "cancel.mov"
        data = fixtures.sample_film("Cancel", data=b"x" * 2048)
        path.write_bytes(data)
        child = self.launch(prepare="""
from whfm import __main__ as app, library
original = library.digest_file
def delayed(path, check=None):
    if path.name == "cancel.mov":
        print("hashing", flush=True)
        assert check.__self__.startup_stop.wait(5)
        check()
        raise AssertionError("startup was not cancelled")
    return original(path, check)
library.digest_file = delayed
""")
        self.assertEqual(self.read_line(child).strip(), "hashing")
        child.stdin.close()
        self.stopped(child)
        self.assertEqual(path.read_bytes(), data)

    def test_completed_copy_error_survives_a_success_until_the_page_acknowledges_it(self):
        for acknowledged in (False, True):
            with self.subTest(acknowledged=acknowledged):
                child = self.launch(prepare="""
from whfm import __main__ as app
attach = app.DesktopServer.attach
def copy(server, library):
    attach(server, library)
    def fail(job):
        job.begin("first.mov")
        raise app.LibraryError("share_space")
    library.start_transfer("archive", 1, 0, fail)
    library.transfer.thread.join(5)
    library.start_transfer("archive", 1, 0, lambda job: job.done("second"))
    library.transfer.thread.join(5)
    print(next(iter(library.transfer.completed)), flush=True)
app.DesktopServer.attach = copy
""")
                first = self.read_line(child).strip()
                url = json.loads(self.read_line(child))["url"]
                if acknowledged:
                    body = json.dumps({"archive":str(self.archive), "id":first}).encode()
                    with urlopen(Request(url + "/api/transfer/ack", body, {"Content-Type":"application/json"}), timeout=5) as response:
                        self.assertEqual(response.status, 200)
                child.stdin.close()
                self.assertEqual(child.wait(timeout=10), 0 if acknowledged else 1)
                self.assertEqual("first.mov" in child.stderr.read(), not acknowledged)

    def test_ctrl_c_during_initial_scan_is_a_normal_exit(self):
        child = self.launch(desktop=False, prepare="""
from whfm import __main__ as app
def interrupt(self):
    raise KeyboardInterrupt
app.Library.scan = interrupt
""")
        self.stopped(child)

    def test_privacy_cancel_during_catalog_preparation_cannot_be_cleared_by_start(self):
        from concurrent.futures import ThreadPoolExecutor
        from whfm.server import Server
        self.settings.write_text(json.dumps({**self.config, "never_lookup": False}), encoding="utf-8")
        library = Library(self.state)
        self.addCleanup(library.close)
        scan = library.creator_scan
        scan.query = mock.Mock(return_value=("not_found", None))
        entered, resume, stopped = threading.Event(), threading.Event(), threading.Event()
        original_cancel = scan.cancel

        def delayed_count():
            library.creator_ids = {"101"}
            entered.set()
            resume.wait(5)

        def cancel(**options):
            original_cancel(**options)
            stopped.set()

        def post(path, **values):
            request = Request(f"http://127.0.0.1:{server.server_port}/api/{path}",
                              json.dumps({"archive": str(self.archive), **values}).encode(),
                              {"Content-Type": "application/json"})
            try:
                with urlopen(request, timeout=8) as response:
                    return json.load(response)
            except HTTPError as error:
                with error:
                    return json.load(error)

        with Server(("127.0.0.1", 0), library) as server:
            worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .025})
            worker.start()
            try:
                with ThreadPoolExecutor(2) as pool, mock.patch.object(library, "count_creators", delayed_count), \
                        mock.patch.object(scan, "cancel", cancel):
                    for route in ("creators/scan", "creators/cancel"):
                        for bad in (None, "", " ", " padded", "x" * 65, 123):
                            self.assertEqual(post(route, operation_id=bad, operation_epoch=0,
                                                  service=library.service)["error"], "invalid_request")
                    for bad in (True, -1, "0", None):
                        self.assertEqual(post("creators/scan", operation_id="valid", operation_epoch=bad,
                                              service=library.service)["error"], "invalid_request")
                    for route, fields in (("creators/cancel", {"operation_id":"first"}), ("settings", {"never_lookup": True})):
                        entered.clear()
                        stopped.clear()
                        resume.clear()
                        start = pool.submit(post, "creators/scan", all=True, service=library.service,
                                            operation_id="first" if route == "creators/cancel" else "second",
                                            operation_epoch=scan.snapshot()["operation_epoch"])
                        try:
                            self.assertTrue(entered.wait(5))
                            other = pool.submit(post, route, **fields)
                            self.assertTrue(stopped.wait(5))
                        finally:
                            resume.set()
                        self.assertEqual(start.result()["error"], "creator_cancelled")
                        self.assertNotIn("error", other.result())
                        self.assertIsNone(scan.thread)
                        scan.query.assert_not_called()
                    self.assertEqual(post("creators/scan", operation_id="disabled", operation_epoch=0,
                                          service=library.service)["error"], "lookup_off")
                    for stale in ({"service": library.service, "operation_epoch": 0},
                                  {"service": "previous", "operation_epoch": scan.snapshot()["operation_epoch"]}, {}):
                        self.assertEqual(post("settings", never_lookup=False, **stale)["error"], "creator_cancelled")
                        self.assertTrue(library.config["never_lookup"])
                        self.assertTrue(json.loads(self.settings.read_text(encoding="utf-8"))["never_lookup"])
                    allowed = post("settings", never_lookup=False, service=library.service,
                                   operation_epoch=scan.snapshot()["operation_epoch"])
                    self.assertNotIn("error", allowed)
                    epoch = allowed["creator_scan"]["operation_epoch"]
                    self.assertGreater(epoch, 0)
                    self.assertEqual(post("creators/scan", all=True, operation_id="another-window",
                                          operation_epoch=0, service=library.service)["error"], "creator_cancelled")
                    # The cancel POST overtakes the delayed start before the HTTP handler
                    # can register it. The next intentional lookup must still work.
                    self.assertNotIn("error", post("creators/cancel", operation_id="late"))
                    for _ in range(2):
                        self.assertEqual(post("creators/scan", all=True, operation_id="late",
                                              operation_epoch=epoch, service=library.service)["error"], "creator_cancelled")
                    self.assertEqual(post("creators/scan", all=True, operation_id="new",
                                          operation_epoch=epoch, service="previous")["error"], "creator_cancelled")
                    scan.query.assert_not_called()
                    with mock.patch.object(library, "state", side_effect=OSError("read failed")):
                        self.assertEqual(post("creators/scan", all=True, operation_id="bad",
                                              operation_epoch=epoch, service=library.service)["error"], "file_access")
                    self.assertIsNone(scan.thread)
                    entered.clear()
                    resume.clear()
                    start = pool.submit(post, "creators/scan", all=True, operation_id="new", service=library.service,
                                        operation_epoch=epoch)
                    try:
                        self.assertTrue(entered.wait(5))
                        stopped.clear()
                        other = pool.submit(post, "creators/cancel", operation_id="late")
                        self.assertTrue(stopped.wait(5))
                    finally:
                        resume.set()
                    result = start.result()
                    self.assertNotIn("error", other.result())
                    self.assertEqual(result["creator_scan"]["operation_id"], "new")
                    scan.thread.join(5)
                    scan.query.assert_called_once_with("101")
            finally:
                server.shutdown()
                worker.join(5)

    def test_retiring_old_operation_ids_does_not_revive_a_cancelled_lookup(self):
        from whfm.creators import CreatorScan
        scan = CreatorScan()
        database = self.archive / "catalog.sqlite3"
        for index in range(1024):
            scan.cancel(operation_id=str(index))
        self.assertEqual(scan.start(database, [], operation_id="0", operation_epoch=0), "cancelled")
        self.assertEqual(scan.start(database, [], operation_id="next",
                                    operation_epoch=scan.snapshot()["operation_epoch"]), "started")

    def test_waiting_privacy_decisions_block_new_and_already_queued_scans(self):
        from whfm.creators import CreatorScan
        scan = CreatorScan()
        database = self.archive / "catalog.sqlite3"
        before = scan.prepare()
        scan.cancel(hold_privacy=True)
        scan.cancel(hold_privacy=True)
        during = scan.prepare()
        scan.finish_privacy_change()
        self.assertEqual(scan.start(database, []), "cancelled")
        scan.finish_privacy_change()
        for generation in (before, during):
            self.assertEqual(scan.start(database, [], generation=generation), "cancelled")
        self.assertEqual(scan.start(database, [], generation=scan.prepare()), "started")

    def test_close_report_includes_every_unconfirmed_batch_target(self):
        library = Library(self.state)
        self.addCleanup(library.close)
        with DesktopServer(("127.0.0.1", 0), library) as server:
            def batch(job):
                job.outcome("1", "collision", "MCC", "rejected", "target_exists")
                for index in ("2", "3"):
                    job.outcome(index, "movie", "MCC", "unconfirmed", "batch_check",
                                {"path": str(self.mcc / (index + ".mov"))})
                job.outcome("4", "second rejected", "MCC", "rejected", "file_access")
                job.outcome("5", "existing map", "MCC", "present")
            library.start_transfer("install_batch", 5, 0, batch)
            library.transfer.thread.join(5)
        self.assertIn("target_exists", server.close_error)
        self.assertIn("second rejected", server.close_error)
        self.assertIn("Already present: 1", server.close_error)
        for index in ("2", "3"):
            self.assertIn(str(self.mcc / (index + ".mov")), server.close_error)

    def test_close_report_keeps_every_recovery_path_after_an_archive_failure(self):
        library = Library(self.state)
        self.addCleanup(library.close)
        saved = self.archive / "working" / "0.whfm-part"
        with DesktopServer(("127.0.0.1", 0), library) as server:
            def fail(job):
                job.begin("example.mov")
                job.report_files(kept=[str(saved)], backups=["backup.mov"])
                raise library.error("file_access", path="destination.mov", unchecked=[str(saved), "other.part"],
                                    repair_backups=["old.mov"], catalog_error=True)
            library.start_transfer("archive", 1, 0, fail)
            library.transfer.thread.join(5)
        for path in (str(saved), "other.part", "old.mov", "backup.mov", "destination.mov"):
            self.assertEqual(server.close_error.count(path), 1)
        self.assertIn("record", server.close_error)

    def test_creator_cancel_after_preparation_before_send_and_during_response(self):
        from whfm import creators
        entered, release = threading.Event(), threading.Event()
        received, respond = threading.Event(), threading.Event()
        requests = []

        class StandIn(BaseHTTPRequestHandler):
            def do_GET(handler):
                requests.append(handler.path)
                received.set()
                respond.wait(5)
                handler.send_response(400)
                handler.end_headers()
                handler.wfile.write(b'{"code":"xbox.not_found"}')

            def log_message(handler, *args):
                pass

        library = Library(self.state)
        self.addCleanup(library.close)
        database = self.archive / "catalog.sqlite3"
        with HTTPServer(("127.0.0.1", 0), StandIn) as server:
            worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .025})
            worker.start()
            scan = creators.CreatorScan()
            dispatch = scan.dispatch

            def wait_to_send(send, data):
                entered.set()
                release.wait(5)
                return dispatch(send, data)

            try:
                # Only this loopback stand-in may receive a request. No proxies.
                with mock.patch.object(creators, "PLAYERDB_URL", f"http://127.0.0.1:{server.server_port}/"), \
                        mock.patch("urllib.request.getproxies", return_value={}), \
                        mock.patch.object(creators, "urlopen", REAL_LOOKUP_OPEN):
                    with mock.patch.object(scan, "dispatch", wait_to_send):
                        scan.start(database, ["101"])
                        self.assertTrue(entered.wait(5))
                        scan.cancel()
                        release.set()
                        scan.thread.join(5)
                        self.assertEqual(scan.snapshot()["reason"], "cancelled")
                        self.assertEqual(requests, [])
                    scan.start(database, ["102", "103"])
                    self.assertTrue(received.wait(5))
                    scan.cancel()
                    self.assertTrue(scan.thread.is_alive())
                    respond.set()
                    scan.thread.join(5)
                    self.assertEqual(scan.snapshot()["reason"], "cancelled")
                    self.assertEqual(requests, ["/258"])
            finally:
                release.set()
                respond.set()
                if scan.thread:
                    scan.thread.join(5)
                server.shutdown()
                worker.join(5)

    def test_cancel_during_creator_request_preparation_stops_before_dispatch(self):
        from whfm.creators import CreatorScan
        entered, resume = threading.Event(), threading.Event()
        def delayed_url(xuid):
            entered.set()
            resume.wait(5)
            return "http://127.0.0.1:9/test"
        for closing in (True, False):
            scan = CreatorScan()
            entered.clear()
            resume.clear()
            with mock.patch("whfm.creators.playerdb_url", delayed_url), mock.patch("whfm.creators.urlopen") as send:
                scan.start(self.archive / "catalog.sqlite3", ["101", "102"])
                try:
                    self.assertTrue(entered.wait(5))
                    scan.cancel(closing=closing)
                finally:
                    resume.set()
                    scan.thread.join(5)
                self.assertEqual(scan.snapshot()["reason"], "cancelled")
                send.assert_not_called()

    def test_copy_failure_during_close_reports_filename_and_reason_on_stderr(self):
        for command in ("close", "eof"):
            with self.subTest(command=command):
                child = self.launch(prepare="""
from whfm import __main__ as app
attach = app.DesktopServer.attach
def copy(server, library):
    attach(server, library)
    def write(job):
        job.begin("Übertragung Я.film")
        assert server.stopping.wait(10)
        raise app.LibraryError("share_space")
    library.start_transfer("archive", 1, 0, write)
app.DesktopServer.attach = copy
""")
                self.assertEqual(json.loads(self.read_line(child))["status"], "ready")
                if command == "close":
                    child.stdin.write("close\n")
                    child.stdin.flush()
                else:
                    child.stdin.close()
                self.assertNotEqual(child.wait(timeout=8), 0)
                self.assertEqual(child.stdout.read(), "")
                error = child.stderr.read()
                self.assertIn("Übertragung Я.film", error)
                self.assertIn("share_space", error)
                self.assertNotIn("Traceback", error)

    def test_browser_and_desktop_reject_redirects_and_old_versions_before_open(self):
        class Probe(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(handler):
                if handler.path == "/api/health" and handler.server.redirect:
                    handler.send_response(302)
                    handler.send_header("Location", "/other")
                    handler.end_headers()
                else:
                    handler.server.requests.append(handler.path)
                    handler.send_response(200)
                    handler.end_headers()
                    handler.wfile.write(json.dumps({"app": "WHFM", "version": handler.server.version,
                                                    "state_dir": str(self.state)}).encode())

        with HTTPServer(("127.0.0.1", 0), Probe) as probe:
            probe.requests = []
            thread = threading.Thread(target=probe.serve_forever, kwargs={"poll_interval": 0.02})
            thread.start()
            try:
                for desktop in (True, False):
                    for redirect in (True, False):
                        probe.redirect = redirect
                        probe.version = __version__ if redirect else "0.30.6"
                        child = self.launch(probe.server_port, desktop=desktop)
                        out, err = child.communicate(timeout=10)
                        self.assertNotEqual(child.returncode, 0)
                        self.assertFalse(self.archive.exists())
                        self.assertEqual(out, "")
                        self.assertNotIn("Traceback", err)
                        if not redirect:
                            self.assertIn("0.30.6", err)
                            self.assertIn(__version__, err)
                self.assertEqual(probe.requests, ["/api/health"] * 2)
            finally:
                probe.shutdown()
                thread.join(5)

    def test_cli_interrupt_while_opening_browser_stops_without_a_traceback(self):
        child = self.launch(desktop=False, prepare="""
import sys
from whfm import __main__ as app
sys.argv.remove("--no-browser")
def interrupt(url):
    raise KeyboardInterrupt
app.webbrowser.open = interrupt
""")
        self.assertEqual(child.wait(timeout=10), 0)
        self.assertEqual(child.stderr.read(), "")
        self.assertIn("http://127.0.0.1:", child.stdout.read())

    def test_cli_prints_bound_port_and_reuses_the_service(self):
        child = self.launch(desktop=False, prepare="""
from whfm import __main__ as app
def once(server):
    server.daemon_threads = False  # wait for the health response before exiting this test process
    server.timeout = 10
    server.handle_request()
app.Server.serve_forever = once
""")
        line = self.read_line(child)
        self.assertRegex(line, r"^WHFM .*: http://127\.0\.0\.1:[1-9][0-9]{0,4}\s*$")
        url = line.strip().rsplit(" ", 1)[1]
        other = self.launch(int(url.rsplit(":", 1)[1]), desktop=False)
        out, err = other.communicate(timeout=10)
        self.assertEqual((other.returncode, err), (0, ""))
        self.assertIn("already running: " + url, out)
        self.assertEqual(child.wait(timeout=10), 0)
        self.assertEqual(child.stderr.read(), "")

    def test_slow_upload_and_download_survive_five_seconds_without_progress(self):
        library = Library(self.state)
        self.addCleanup(library.close)
        server = DesktopServer(("127.0.0.1", 0), library)
        self.addCleanup(server.server_close)
        serving = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        serving.start()
        self.addCleanup(server.shutdown)
        data = bytes(range(251)) * 32768
        package = mock.Mock(file=BytesIO(data), filename="films.zip", preview={"data_size": len(data)})
        server.downloads["sample"] = (str(self.archive), package, time.monotonic() + 60)
        body = json.dumps({"archive": str(self.archive), "language": "fr"}).encode()
        with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=15)) as download, \
                closing(HTTPConnection("127.0.0.1", server.server_port, timeout=15)) as upload:
            download.request("GET", "/api/export/download/sample")
            response = download.getresponse()
            self.assertEqual(response.status, 200)
            upload.putrequest("POST", "/api/settings")
            upload.putheader("Content-Type", "application/json")
            upload.putheader("Content-Length", str(len(body)))
            upload.endheaders(body[:10])
            time.sleep(5.2)
            upload.send(body[10:])
            self.assertEqual(upload.getresponse().status, 200)
            self.assertEqual(response.read(), data)
        self.assertEqual(json.loads(self.settings.read_text(encoding="utf-8"))["language"], "fr")

    def test_close_cancels_pending_images_and_lookups_but_finishes_started_work(self):
        library = Library(self.state)
        self.addCleanup(library.close)
        server = DesktopServer(("127.0.0.1", 0), library)
        self.addCleanup(server.server_close)
        started, asked, release = threading.Event(), threading.Event(), threading.Event()
        images, queries = [], []

        def make(item):
            images.append(item)
            started.set()
            release.wait(10)
            return "made"

        def query(item):
            queries.append(item)
            asked.set()
            release.wait(10)
            return "not_found", None

        library.rebuild.workers = 1
        library.creator_scan.allowed = lambda: True
        library.creator_scan.query = query
        database = self.archive / "catalog.sqlite3"
        try:
            library.rebuild.start(str(self.archive), [1, 2], make, lambda: [])
            library.creator_scan.start(database, ["101", "102"])
            self.assertTrue(started.wait(5) and asked.wait(5))
            server.begin_shutdown()
        finally:
            release.set()
        server.server_close()
        self.assertEqual(images, [1])
        self.assertEqual(queries, ["101"])
        self.assertEqual(library.rebuild.snapshot()["rebuilt"], 1)
        self.assertEqual(library.rebuild.snapshot()["reason"], "cancelled")
        self.assertEqual(library.creator_scan.snapshot()["reason"], "cancelled")
        self.assertEqual(library.creator_scan.start(database, ["103"]), "busy")
        self.assertEqual(library.rebuild.start(str(self.archive), [3], make, lambda: []), "busy")

    def test_desktop_start_error_uses_stderr_and_releases_port(self):
        self.archive.write_text("occupied")
        failed = self.launch()
        self.assertNotEqual(failed.wait(timeout=10), 0)
        self.assertEqual(failed.stdout.read(), "")
        err = failed.stderr.read()
        self.assertIn(str(self.archive), err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(self.archive.read_text(), "occupied")
