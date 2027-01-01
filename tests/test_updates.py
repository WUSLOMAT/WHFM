"""Update consent and release checks with an in-process stand-in for GitHub."""

from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import test_workflow as fixtures
from whfm import updates
from whfm.library import Library
from whfm.server import Server


REPOSITORY = "WUSLOMAT/WHFM"
LATEST_URL = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
RELEASE = {"version": "0.31.7", "url": f"https://github.com/{REPOSITORY}/releases/tag/v0.31.7"}


def github_reply(tag="v0.31.7", **fields):
    """Exercise the real parser with a fresh response stream for each simulated request."""
    data = {"tag_name": tag, "draft": False, "prerelease": False,
            "html_url": "https://example.invalid/ignore", **fields}
    return BytesIO(json.dumps(data).encode())


def github_zip(tag="v0.31.7"):
    name = f"WHFM-{tag.removeprefix('v')}.zip"
    return {"name": name, "state": "uploaded", "size": 21_897_995, "digest": "sha256:" + "ab" * 32,
            "browser_download_url": f"https://github.com/{REPOSITORY}/releases/download/{tag}/{name}"}


def setUpModule():
    fixtures.setUpModule()


def tearDownModule():
    fixtures.tearDownModule()


class ReleaseTest(unittest.TestCase):
    def test_program_release_0_x_uses_the_configured_repository_and_numeric_versions(self):
        with mock.patch.object(updates, "__version__", "0.31.6"), mock.patch.object(updates, "build_opener") as opener:
            send = opener.return_value.open
            newer = {"version": "0.31.10", "url": f"https://github.com/{REPOSITORY}/releases/tag/v0.31.10"}
            for tag, expected in (("v0.31.5", None), ("v0.31.6", None), ("v0.31.7", RELEASE), ("v0.31.10", newer)):
                with self.subTest(tag=tag):
                    send.return_value = github_reply(tag)
                    self.assertEqual(updates.latest_release(REPOSITORY), expected)
                    self.assertEqual(send.call_args.args[0].full_url, LATEST_URL)
            for fields in ({"draft": True}, {"prerelease": True}, {"tag_name": "v0.31.7-beta.1"}):
                with self.subTest(fields=fields):
                    send.return_value = github_reply(**fields)
                    with self.assertRaises(ValueError):
                        updates.latest_release(REPOSITORY)

    def test_valid_program_zip_adds_only_its_byte_size(self):
        with mock.patch.object(updates, "__version__", "0.31.6"), mock.patch.object(updates, "build_opener") as opener:
            send = opener.return_value.open
            for tag, size in (("v0.31.7", 1), ("0.31.7", 256 * 1024 ** 2)):
                with self.subTest(tag=tag, size=size):
                    asset = {**github_zip(tag), "size": size}
                    send.return_value = github_reply(tag, assets=[{"name": "notes.txt"}, asset])
                    self.assertEqual(updates.latest_release(REPOSITORY), {
                        "version": "0.31.7", "url": f"https://github.com/{REPOSITORY}/releases/tag/{tag}",
                        "download_size": asset["size"]})
            self.assertEqual(send.call_count, 2)

    def test_missing_ambiguous_or_invalid_program_zip_keeps_the_release_link(self):
        asset = github_zip()
        url = asset["browser_download_url"]
        with mock.patch.object(updates, "__version__", "0.31.6"), mock.patch.object(updates, "build_opener") as opener:
            send = opener.return_value.open

            def check_link(assets):
                send.return_value = github_reply(assets=assets)
                self.assertEqual(updates.latest_release(REPOSITORY), RELEASE)

            for assets in (None, {}, [], [None], [github_zip("v0.31.8")], [asset, asset], [asset, {"name": asset["name"]}]):
                with self.subTest(assets=assets):
                    check_link(assets)
            for key in asset:
                with self.subTest(missing=key):
                    check_link([{k: v for k, v in asset.items() if k != key}])
            for key, values in {
                "name": ("WHFM-v0.31.7.zip", "WHFM-0.31.7.zip.exe"),
                "state": ("starter", None),
                "size": (True, 0, -1, 123.0, "123", 256 * 1024 ** 2 + 1),
                "digest": (None, 42, "a" * 64, "sha512:" + "a" * 64, "sha256:" + "a" * 63,
                           "sha256:" + "g" * 64, asset["digest"] + "\n"),
                "browser_download_url": (url.replace("github.com", "example.invalid"), url.replace("WUSLOMAT", "Test"),
                                         url.replace("v0.31.7", "0.31.7"), url + "?download=1", url + ".exe"),
            }.items():
                for value in values:
                    with self.subTest(key=key, value=value):
                        check_link([{**asset, key: value}])

    def test_only_newer_stable_versions_are_offered(self):
        with mock.patch.object(updates, "__version__", "0.9.9"), mock.patch.object(updates, "build_opener") as opener:
            for tag, newer in (("v0.9.9", False), ("0.9.8", False), ("v0.10.0", True), ("1.0.0", True)):
                reply = {"tag_name": tag, "draft": False, "prerelease": False,
                         "html_url": "https://example.invalid/ignore"}
                opener.return_value.open.return_value = BytesIO(json.dumps(reply).encode())
                expected = {"version": tag.removeprefix("v"), "url": f"https://github.com/Test/WHFM/releases/tag/{tag}"} if newer else None
                self.assertEqual(updates.latest_release("Test/WHFM"), expected)
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.full_url, "https://api.github.com/repos/Test/WHFM/releases/latest")
            self.assertEqual(request.get_method(), "GET")
            self.assertFalse(request.has_header("Authorization"))
            self.assertFalse(request.has_header("Cookie"))
            self.assertIsNone(request.data)

    def test_unavailable_or_invalid_github_answers_are_not_current(self):
        with mock.patch.object(updates, "build_opener") as opener:
            send = opener.return_value.open
            for body in (b"{}", b"<!doctype html>", b"[1, 2]", b" " * (updates.MAX_RESPONSE + 1),
                         b'{"tag_name":"v1.0.0-rc.1","draft":false,"prerelease":false}',
                         b'{"tag_name":"v1.0.0","draft":false,"prerelease":true}'):
                send.return_value = BytesIO(body)
                with self.assertRaises(ValueError):
                    updates.latest_release("Test/WHFM")
            for status in (301, 404, 429):
                send.side_effect = HTTPError("https://api.github.com/", status, "GitHub response", None, BytesIO())
                with self.assertRaises(HTTPError):
                    updates.latest_release("Test/WHFM")


class UpdateConsentTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="whfm-updates-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.library = Library(self.root)
        self.addCleanup(self.library.close)

    def serve(self, port=0):
        server = Server(("127.0.0.1", port), self.library)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server

    def api(self, server, path, body=None):
        request = Request(f"http://127.0.0.1:{server.server_port}/api/{path}")
        if body is not None:
            request.add_header("Content-Type", "application/json")
            request.data = json.dumps({"archive": str(self.library.archive), **body}).encode()
        with urlopen(request, timeout=5) as response:
            return json.load(response)

    def wait_for(self, condition):
        deadline = time.monotonic() + 3
        while not condition():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)

    def permission(self, server, packs=False):
        key, status = ("check_pack_updates", "gallery/status") if packs else ("check_updates", "updates")
        snapshot = self.api(server, status)
        return {key: True, "service": snapshot["service"], key + "_epoch": snapshot["epoch"]}

    def test_an_explicit_no_invalidates_delayed_permissions_for_its_source_only(self):
        server = self.serve()
        program = server.updates.fetch = mock.Mock(return_value=None)
        packs = server.pack_updates.fetch = mock.Mock(return_value=[])
        for is_pack, key, fetch in ((False, "check_updates", program), (True, "check_pack_updates", packs)):
            with self.subTest(key=key):
                old = self.permission(server, is_pack)
                other = self.permission(server, not is_pack)
                self.api(server, "settings", {key: False})
                previous = self.permission(server, is_pack)
                saved = self.api(server, "settings", {key: False})  # even a repeated refusal supersedes an old yes
                current = self.permission(server, is_pack)
                self.assertEqual(current[key + "_epoch"], saved[key + "_epoch"])
                self.assertEqual(other, self.permission(server, not is_pack))
                for stale in (old, previous, {key: True}, {**current, "service": "previous"},
                              {**current, key + "_epoch": True}):
                    with self.assertRaises(HTTPError) as caught:
                        self.api(server, "settings", stale)
                    with caught.exception as response:
                        self.assertEqual(json.load(response)["error"], "update_changed")
                self.assertIs(json.loads(self.library.config_file.read_text(encoding="utf-8"))[key], False)
                fetch.assert_not_called()
                self.api(server, "settings", current)
                self.wait_for(lambda: not server.update_checks[key].running)
                fetch.assert_called_once()

    def test_disable_stops_both_checks_while_waiting_for_the_library_and_releases_on_error(self):
        server = self.serve()
        checks = (server.updates, server.pack_updates)
        for checker in checks:
            checker.fetch = mock.Mock(return_value=None)
        self.api(server, "settings", {**self.permission(server), **self.permission(server, True)})
        self.wait_for(lambda: not any(checker.running for checker in checks))
        failures = []

        def disable():
            try:
                self.api(server, "settings", {"check_updates": False, "check_pack_updates": False,
                                               "never_lookup": False})  # missing creator permission
            except HTTPError as error:
                with error:
                    failures.append(json.load(error)["error"])

        with server.library_lock:
            worker = threading.Thread(target=disable)
            worker.start()
            self.wait_for(lambda: all(checker.disabling for checker in checks))
            for checker in checks:
                checker.next_check = checker.next_wall = 0
                checker.start_if_due()
                checker.start_if_due("manual")
                self.assertIsNone(checker.begin_manual_check())
                self.assertFalse(checker.running)
                checker.fetch.assert_called_once()
        worker.join(5)
        self.assertEqual(failures, ["creator_cancelled"])
        self.wait_for(lambda: not any(checker.disabling for checker in checks))
        for checker in checks:
            self.assertTrue(checker.snapshot()["preference"])
            checker.start_if_due()
            self.wait_for(lambda: not checker.running)
            self.assertEqual(checker.fetch.call_count, 2)

    def test_update_api_exposes_only_the_zip_size_after_consent(self):
        asset = github_zip()
        with mock.patch.object(updates, "__version__", "0.31.6"), mock.patch.object(updates, "RELEASE_REPOSITORY", REPOSITORY), \
                mock.patch.object(updates, "build_opener") as opener:
            send = opener.return_value.open
            send.return_value = github_reply(assets=[asset])
            server = self.serve()
            self.assertIsNone(self.api(server, "updates")["release"])
            send.assert_not_called()
            self.api(server, "settings", self.permission(server))
            server.service_actions()
            self.wait_for(lambda: server.updates.snapshot()["status"] == "available")
            self.assertEqual(self.api(server, "updates")["release"], {**RELEASE, "download_size": asset["size"]})
            self.api(server, "settings", {"check_updates": False})
            self.assertIsNone(self.api(server, "updates")["release"])
            send.assert_called_once()

    def test_saved_opt_in_then_opt_out_during_request_survives_restart(self):
        self.library.save_settings({"language": "de"})
        started = threading.Event()
        continue_request = threading.Event()

        def delayed_release(repository):
            started.set()
            self.assertTrue(continue_request.wait(5))
            return RELEASE

        with mock.patch.object(updates, "RELEASE_REPOSITORY", REPOSITORY), \
                mock.patch.object(updates, "latest_release", side_effect=delayed_release) as fetch:
            server = self.serve()
            self.assertIsNone(self.api(server, "updates")["preference"])
            server.service_actions()
            fetch.assert_not_called()
            self.api(server, "settings", {"check_updates": False})
            server.service_actions()
            fetch.assert_not_called()
            with self.assertRaises(HTTPError):
                self.api(server, "settings", {"check_updates": "true"})
            self.assertFalse(self.api(server, "updates")["preference"])
            self.api(server, "settings", self.permission(server))
            server.service_actions()
            self.assertTrue(started.wait(3))
            server.service_actions()
            fetch.assert_called_once_with(REPOSITORY)
            self.api(server, "settings", {"check_updates": False})
            continue_request.set()
            self.wait_for(lambda: not server.updates.running)
            offline = self.api(server, "updates")
            self.assertGreater(offline.pop("epoch"), 0)
            self.assertEqual(offline.pop("service"), self.library.service)
            self.assertEqual(offline, {"configured": True, "preference": False, "status": "offline", "release": None})
            server.service_actions()
            fetch.assert_called_once()
            with mock.patch.object(updates, "latest_release", return_value=RELEASE) as restarted_fetch:
                saved = json.loads((self.root / "settings.json").read_text(encoding="utf-8"))
                restarted = updates.UpdateCheck(REPOSITORY, saved["check_updates"])
                restarted.start_if_due()
                restarted_fetch.assert_not_called()
                restarted.configure(True)
                restarted.start_if_due()
                self.wait_for(lambda: restarted.snapshot()["status"] == "available")
                restarted.start_if_due()
                restarted_fetch.assert_called_once()
                self.assertEqual(restarted.snapshot()["release"], RELEASE)

    def test_0_x_consent_uses_daily_checks_and_retries_unavailable_releases(self):
        with mock.patch.object(updates, "__version__", "0.31.7"), mock.patch.object(updates, "time") as clock, \
                mock.patch.object(updates, "build_opener") as opener:
            clock.monotonic.return_value = 100
            send = opener.return_value.open
            send.side_effect = [HTTPError(LATEST_URL, 404, "No public release", None, BytesIO()),
                                github_reply(), github_reply("v0.31.8")]
            checker = updates.UpdateCheck(REPOSITORY, None)

            def at(now, calls, status):
                clock.monotonic.return_value = now
                checker.start_if_due()
                self.wait_for(lambda: not checker.running)
                self.assertEqual(send.call_count, calls)
                self.assertEqual(checker.snapshot()["status"], status)

            at(100, 0, "offline")
            checker.configure(False)
            at(100, 0, "offline")
            checker.configure(True)
            at(100, 1, "unavailable")
            self.assertIsNone(checker.snapshot()["release"])
            at(100 + 3599, 1, "unavailable")
            at(100 + 3600, 2, "current")
            self.assertIsNone(checker.snapshot()["release"])
            at(3700 + 86399, 2, "current")
            at(3700 + 86400, 3, "available")
            self.assertEqual(checker.snapshot()["release"], {
                "version": "0.31.8", "url": f"https://github.com/{REPOSITORY}/releases/tag/v0.31.8"})
            checker.configure(False)
            at(3700 + 2 * 86400, 3, "offline")
            self.assertIsNone(checker.snapshot()["release"])

    def test_update_clocks_cover_sleep_a_backwards_clock_and_the_ten_minute_tab_threshold(self):
        fetch = mock.Mock(return_value=None)
        checker = updates.UpdateCheck(REPOSITORY, True, fetch)
        with mock.patch.object(updates, "time") as clock, mock.patch.object(updates, "wall_time") as wall:
            def at(tick, now, trigger, calls):
                clock.monotonic.return_value, wall.return_value = tick, now
                checker.start_if_due(trigger)
                self.wait_for(lambda: not checker.running)
                self.assertEqual(fetch.call_count, calls, (tick, now, trigger))

            at(100, 1000, "timer", 1)
            self.assertEqual(checker.snapshot()["checked_at"], 1000)
            at(101, 1600, "open", 1)
            at(102, 1601, "open", 2)
            at(103, 1602, "open", 2)
            at(104, 1601 + 86400, "timer", 3)  # asleep for almost a day
            at(105, 50, "timer", 3)  # wall clock was corrected
            at(106, 51, "open", 3)
            at(104 + 86400, 52, "timer", 4)
            at(105 + 86400, 52, "timer", 4)
            at(106 + 86400, 53, "manual", 5)
            at(107 + 86400, 54, "manual", 5)
            at(111 + 86400, 55, "manual", 6)
            fetch.side_effect = OSError("offline")
            at(116 + 86400, 60, "manual", 7)
            self.assertEqual(checker.snapshot()["status"], "unavailable")
            self.assertEqual(checker.snapshot()["checked_at"], 55)
            at(126 + 86400, 659, "open", 7)
            at(117 + 86400, 3659, "timer", 7)
            at(118 + 86400, 3660, "timer", 8)

    def test_a_failed_refresh_keeps_the_offer_and_time_until_a_success_or_opt_out(self):
        for release in (RELEASE, [{"id":"pack", "version":2}]):
            checker = updates.UpdateCheck(REPOSITORY, True, mock.Mock(side_effect=[release, OSError(), None]))
            with mock.patch.object(updates, "wall_time", return_value=1000) as wall:
                checker.start_if_due()
                self.wait_for(lambda: not checker.running)
                wall.return_value = 2000
                checker.start_if_due("open")
                self.wait_for(lambda: not checker.running)
                snapshot = checker.snapshot()
                self.assertEqual((snapshot["status"], snapshot["release"], snapshot["checked_at"], snapshot["failed"]),
                                 ("available", release, 1000, True))
                wall.return_value = 2600
                checker.manual_after = 0
                checker.start_if_due("open")
                self.assertEqual(checker.fetch.call_count, 2)
                wall.return_value = 2601
                checker.start_if_due("open")
                self.wait_for(lambda: not checker.running)
                snapshot = checker.snapshot()
                self.assertEqual((snapshot["status"], snapshot["release"], snapshot["checked_at"], snapshot["failed"]),
                                 ("current", None, 2601, False))
                checker.configure(False)
                self.assertNotIn("checked_at", checker.snapshot())

    def test_update_buttons_require_consent_and_cannot_start_concurrent_checks(self):
        server = self.serve()
        program = server.updates.fetch = mock.Mock(return_value=None)
        packs = server.pack_updates.fetch = mock.Mock(return_value=[])

        def request(target, trigger="manual"):
            return self.api(server, "updates/check", {"target": target, "trigger": trigger})

        for target in ("packs", "program"):
            request(target)
            request(target, "open")
        for target, trigger in (("packs", "bad"), ("other", "open")):
            with self.assertRaises(HTTPError) as caught:
                request(target, trigger)
            caught.exception.close()
        program.assert_not_called()
        packs.assert_not_called()
        self.api(server, "settings", self.permission(server))
        self.wait_for(lambda: not server.updates.running)
        program.assert_called_once()
        request("program", "open")
        program.assert_called_once()
        wait, release = threading.Event(), threading.Event()

        def delayed(*args):
            wait.set()
            release.wait(8)
            return RELEASE

        program.side_effect = delayed
        try:
            request("program")
            self.assertTrue(wait.wait(4))
            self.assertTrue(self.api(server, "updates")["running"])
            request("program")
            request("program", "open")
            self.api(server, "settings", self.permission(server, True))
            self.wait_for(lambda: not server.pack_updates.running)
            request("packs")
            self.wait_for(lambda: not server.pack_updates.running)
            for _ in range(3):
                request("packs")
            self.assertEqual((program.call_count, packs.call_count), (2, 2))
            status = self.api(server, "gallery/status")
            self.assertGreater(status["checked_at"], 0)
            self.assertGreater(status["retry_after"], 0)
            self.api(server, "settings", {"check_updates": False})
        finally:
            release.set()
        self.wait_for(lambda: not server.updates.running)
        self.assertNotIn("checked_at", self.api(server, "updates"))
        self.assertIsNone(self.api(server, "updates")["release"])

    def test_a_failed_disable_ends_the_wait_for_a_cancelled_first_check(self):
        checker = updates.UpdateCheck("Test/WHFM", True)
        checker.pause_for_disable()
        checker.configure(True)
        checker.finish_disable()
        self.assertEqual(checker.snapshot()["status"], "unavailable")
        self.assertTrue(checker.snapshot()["preference"])
        self.assertGreater(checker.next_check, time.monotonic())

    def test_unconfigured_release_source_does_not_make_requests(self):
        with mock.patch.object(updates, "latest_release") as fetch:
            check = updates.UpdateCheck(None, True)
            check.start_if_due()
            self.assertFalse(check.snapshot()["configured"])
            fetch.assert_not_called()

    @unittest.skipUnless(os.environ.get("WHFM_BROWSER_TESTS") == "1", "set WHFM_BROWSER_TESTS=1 for the update dialog test")
    def test_a_delayed_browser_choice_cannot_undo_a_second_windows_refusal(self):
        from playwright.sync_api import sync_playwright
        server = self.serve()
        program = server.updates.fetch = mock.Mock(return_value=None)
        packs = server.pack_updates.fetch = mock.Mock(return_value=[])
        url = f"http://127.0.0.1:{server.server_port}"
        with sync_playwright() as playwright:
            edge = Path(os.environ.get("WHFM_TEST_BROWSER", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"))
            browser = playwright.chromium.launch(headless=True, **({"executable_path": str(edge)} if edge.is_file() else {}))
            # A browser and the desktop app do not share a BroadcastChannel.
            first, other = browser.new_page(), browser.new_page()
            for page in (first, other):
                page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(url + "/") else route.abort())
                page.goto(url)
                page.wait_for_function("updateState?.configured && galleryState?.configured")
                page.click("#settings-button")
                page.click("#tab-updates")
                page.wait_for_function("!requestingChecks.size")
            for key, status, fetch in (("check_updates", "updateState", program),
                                       ("check_pack_updates", "galleryState", packs)):
                box = f'input[name="{key}"]'
                held = []
                first.route("**/api/settings", lambda route: held.append(route))
                with first.expect_request("**/api/settings"):
                    first.focus(box)
                    first.keyboard.press("Space")
                first.wait_for_function("() => pendingPreferences.size === 1")
                first.keyboard.press("Space")
                self.assertTrue(first.is_checked(box))
                self.assertEqual(first.evaluate("document.activeElement.name"), key)
                other.check(box)
                other.wait_for_function(f"{status}.checked_at && !{status}.running")
                other.uncheck(box)
                other.wait_for_function(f"{status}.preference === false")
                self.assertEqual(len(held), 1)
                held[0].continue_()
                first.unroute("**/api/settings")
                first.wait_for_function(f"{status}.preference === false && !pendingPreferences.size")
                self.assertFalse(first.is_checked(box))
                self.assertEqual(first.evaluate("document.activeElement.name"), key)
                self.assertEqual(first.inner_text("#settings-form .form-error"), first.evaluate("t('update_unconfirmed')"))
                self.assertIs(self.library.config[key], False)
                fetch.assert_called_once()
                first.check(box)
                first.wait_for_function(f"{status}.preference === true && !pendingPreferences.size")
                self.assertTrue(first.is_hidden("#settings-form .form-error"))
                self.assertIs(self.library.config[key], True)
            browser.close()

    @unittest.skipUnless(os.environ.get("WHFM_BROWSER_TESTS") == "1", "set WHFM_BROWSER_TESTS=1 for the update dialog test")
    def test_open_page_uses_the_service_that_reported_the_update_epoch(self):
        from playwright.sync_api import sync_playwright
        server = self.serve()
        url = f"http://127.0.0.1:{server.server_port}"

        def restart():
            nonlocal server
            port = server.server_port
            server.shutdown()
            server.server_close()
            self.library.close()
            self.library = Library(self.root)
            self.addCleanup(self.library.close)
            server = self.serve(port)
            server.updates.fetch = mock.Mock(return_value=None)
            server.pack_updates.fetch = mock.Mock(return_value=[])

        with sync_playwright() as playwright:
            edge = Path(os.environ.get("WHFM_TEST_BROWSER", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"))
            browser = playwright.chromium.launch(headless=True, **({"executable_path": str(edge)} if edge.is_file() else {}))
            page = browser.new_page()
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(url + "/") else route.abort())
            page.goto(url)
            page.wait_for_function("updateState?.configured && galleryState?.configured")
            # The start-page prompt also uses the refreshed status without reloading the library view.
            restart()
            page.evaluate("readUpdateStatus()")
            self.assertNotEqual(page.evaluate("state.service"), self.library.service)
            page.click("#updates-enable")
            page.wait_for_function("updateState.preference === true && !pendingPreferences.size", timeout=5000)
            self.assertIs(self.library.config["check_updates"], True)
            page.click("#settings-button")
            page.click("#tab-updates")
            page.uncheck("#update-settings input")
            page.wait_for_function("updateState.preference === false && !pendingPreferences.size", timeout=5000)
            page.click("#settings-dialog > .close-dialog")
            for key, status, selector, endpoint in (("check_pack_updates", "galleryState", "#pack-update-settings input", "gallery/status"),
                                                    ("check_updates", "updateState", "#update-settings input", "updates")):
                # Restart at the same address with this single page still open.
                restart()
                page.click("#settings-button")
                page.click("#tab-updates")
                page.wait_for_function(f"service => {status}.service === service", arg=self.library.service, timeout=5000)
                self.assertNotEqual(page.evaluate("state.service"), self.library.service)
                page.check(selector)
                page.wait_for_function(f"{status}.preference === true && !pendingPreferences.size", timeout=5000)
                self.assertTrue(page.is_hidden("#settings-form .form-error"))
                self.assertIs(self.library.config[key], True)
                # The save reply must supply both values before a subsequent status read completes.
                page.route("**/api/" + endpoint, lambda route: route.abort())
                restart()
                page.uncheck(selector)
                page.wait_for_function(f"{status}.preference === false && !pendingPreferences.size", timeout=5000)
                page.check(selector)
                page.wait_for_function(f"{status}.preference === true && !pendingPreferences.size", timeout=5000)
                self.assertIs(self.library.config[key], True)
                self.assertTrue(page.is_hidden("#settings-form .form-error"))
                page.unroute("**/api/" + endpoint)
                page.click("#settings-dialog > .close-dialog")
            browser.close()

    @unittest.skipUnless(os.environ.get("WHFM_BROWSER_TESTS") == "1", "set WHFM_BROWSER_TESTS=1 for the update dialog test")
    def test_browser_checks_program_and_pack_updates_separately_and_shows_local_time(self):
        from playwright.sync_api import sync_playwright
        server = self.serve()
        program = server.updates.fetch = mock.Mock(return_value=None)
        packs = server.pack_updates.fetch = mock.Mock(return_value=[])
        url = f"http://127.0.0.1:{server.server_port}"
        with sync_playwright() as playwright:
            edge = Path(os.environ.get("WHFM_TEST_BROWSER", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"))
            browser = playwright.chromium.launch(headless=True, **({"executable_path": str(edge)} if edge.is_file() else {}))
            page = browser.new_page(viewport={"width": 320, "height": 820}, timezone_id="America/Los_Angeles", locale="en-US")
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(url + "/") else route.abort())
            page.goto(url)
            page.wait_for_function("() => updateState?.configured && galleryState?.configured")
            page.click("#settings-button")
            page.click("#tab-updates")
            page.wait_for_function("!requestingChecks.size")
            self.assertTrue(page.is_hidden("#update-check-now"))
            self.assertTrue(page.is_hidden("#pack-update-check-now"))
            program.assert_not_called()
            packs.assert_not_called()
            page.focus("#update-settings input")
            page.keyboard.press("Space")
            page.wait_for_function("updateState?.checked_at && !updateState.running")
            self.assertEqual(page.evaluate("document.activeElement.name"), "check_updates")
            self.assertIn("Last checked", page.inner_text("#update-status"))
            self.assertTrue(page.is_hidden("#pack-update-check-now"))
            page.focus("#pack-update-settings input")
            page.keyboard.press("Space")
            page.wait_for_function("galleryState?.checked_at && !galleryState.running")
            self.assertEqual(page.evaluate("document.activeElement.name"), "check_pack_updates")
            page.click("#tab-design")
            page.click("#tab-updates")
            page.wait_for_function("!requestingChecks.size")
            self.assertEqual((program.call_count, packs.call_count), (1, 1))
            with server.updates.lock:
                server.updates.attempted_at -= 601
            program.return_value = RELEASE
            page.click("#tab-design")
            # The checkbox is still off in this tab, but another one already enabled it.
            page.evaluate("() => {updateState.preference=false; renderUpdates();}")
            page.click("#tab-updates")
            page.wait_for_function("updateState?.release && !updateState.running")
            self.assertEqual((program.call_count, packs.call_count), (2, 1))
            self.assertIn(RELEASE["version"], page.inner_text("#update-status"))
            self.assertEqual(page.get_attribute("#settings-update-release", "href"), RELEASE["url"])
            page.wait_for_selector('#update-check-now[aria-disabled=false]', timeout=12000)
            ready = threading.Event()
            def slow_catalog(_):
                ready.wait(10)
                return []
            packs.side_effect = slow_catalog
            try:
                page.focus("#pack-update-check-now")
                page.keyboard.press("Enter")
                page.wait_for_function("galleryState.running")
                self.assertEqual(page.evaluate("document.activeElement.id"), "pack-update-check-now")
                self.assertIn("Checking…", page.inner_text("#pack-update-status"))
                self.assertTrue(page.is_disabled("#pack-update-check-now"))
                self.assertTrue(page.is_enabled("#update-check-now"))
            finally:
                ready.set()
            program.side_effect = OSError("no connection")
            previous = page.evaluate("updateState.checked_at")
            page.click("#update-check-now")
            page.wait_for_function("updateState.failed && !updateState.running")
            self.assertEqual(page.evaluate("updateState.checked_at"), previous)
            self.assertEqual(page.get_attribute("#settings-update-release", "href"), RELEASE["url"])
            self.assertIn(RELEASE["version"], page.inner_text("#update-status"))
            self.assertTrue(page.is_disabled("#update-check-now"))
            self.assertIn("GitHub could not be checked", page.inner_text("#update-status"))
            self.assertIn("Last successful check", page.inner_text("#update-status"))
            page.wait_for_selector('#update-check-now[aria-disabled=false]', timeout=12000)
            page.wait_for_selector('#pack-update-check-now[aria-disabled=false]', timeout=12000)
            self.assertEqual((program.call_count, packs.call_count), (3, 2))
            for language in fixtures.whfm_texts.languages():
                values = page.evaluate("""code => {
                    lang = code;
                    translatePage();
                    const yesterday = new Date();
                    yesterday.setDate(yesterday.getDate()-1);
                    yesterday.setHours(12,5,0,0);
                    updateState.checked_at = yesterday.getTime()/1000;
                    galleryState.checked_at = Date.now()/1000;
                    renderUpdates();
                    showPackSettings();
                    const time = yesterday.toLocaleString(lang, {dateStyle:'medium',timeStyle:'short'});
                    const now = new Date(galleryState.checked_at*1000).toLocaleString(lang, {timeStyle:'short'});
                    return [$('#update-status').textContent.endsWith(t("update_last_success", {time})),
                      $('#pack-update-status').textContent.endsWith(t("update_checked_at", {time:now})),
                      $('#panel-updates').scrollWidth <= $('#panel-updates').clientWidth + 1,
                      $('#update-check-now').innerText === t('update_check_now')];
                }""", language["code"])
                self.assertEqual(values, [True]*4, language["code"])
            page.uncheck("#update-settings input")
            page.wait_for_function("updateState.preference === false")
            self.assertTrue(page.is_hidden("#update-check-now"))
            self.assertEqual(page.inner_text("#update-status"), "")
            self.assertTrue(page.is_visible("#pack-update-check-now"))
            # A second window changed libraries while this one was editing the settings.
            page.click("#tab-mcc")
            page.fill('[name="mcc_root"]', str(self.root / "unsaved"))
            self.assertEqual(page.evaluate("desktopCloseState()"), "draft")
            original = page.evaluate("state.archive")
            self.api(server, "settings", {"archive_root": str(self.root / "another library")})
            page.click("#tab-updates")
            page.wait_for_function("!requestingChecks.size")
            self.assertTrue(page.is_visible("#settings-dialog"))
            self.assertEqual(page.inner_text("#settings-form .form-error"), page.evaluate("t('error_library_changed')"))
            self.assertEqual(page.evaluate("state.archive"), original)
            self.assertEqual(page.input_value('[name="mcc_root"]'), str(self.root / "unsaved"))
            self.assertEqual(page.evaluate("desktopCloseState()"), "draft")
            browser.close()

    @unittest.skipUnless(os.environ.get("WHFM_BROWSER_TESTS") == "1", "set WHFM_BROWSER_TESTS=1 for the update dialog test")
    def test_browser_choice_persists_and_release_link_appears_only_after_opt_in(self):
        from playwright.sync_api import sync_playwright

        with mock.patch.object(updates, "RELEASE_REPOSITORY", REPOSITORY), mock.patch.object(updates, "__version__", "0.31.6"), \
                mock.patch.object(updates, "build_opener") as opener:
            fetch = opener.return_value.open
            fetch.return_value = github_reply(assets=[github_zip()])
            server = self.serve()
            url = f"http://127.0.0.1:{server.server_port}"
            with sync_playwright() as playwright:
                edge = Path(os.environ.get("WHFM_TEST_BROWSER", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"))
                browser = playwright.chromium.launch(headless=True, **({"executable_path": str(edge)} if edge.is_file() else {}))
                page = browser.new_page()
                page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(url + "/") else route.abort())
                page.goto(url)
                page.locator("#update-choice").wait_for()
                fetch.assert_not_called()
                page.set_viewport_size({"width": 320, "height": 800})
                for language in ("en", "de", "es", "fr", "it", "nb", "pl", "pt-BR", "ru"):
                    with self.subTest(language=language):
                        page.evaluate("code => { lang = code; translatePage(); renderUpdates(); }", language)
                        panel = page.locator("#update-choice").bounding_box()
                        enable = page.locator("#updates-enable").bounding_box()
                        self.assertLessEqual(enable["x"] + enable["width"], panel["x"] + panel["width"])
                        self.assertLessEqual(enable["x"] + enable["width"], 320)
                page.set_viewport_size({"width": 1200, "height": 800})
                page.locator("#updates-offline").click()
                page.locator("#update-choice").wait_for(state="hidden")
                page.reload()
                page.wait_for_function("updateState?.preference === false")
                self.assertFalse(page.locator("#update-choice").is_visible())
                self.assertFalse(page.locator("#update-notice").is_visible())
                fetch.assert_not_called()
                page.locator("#settings-button").click()
                page.locator("#tab-updates").click()
                page.locator("#update-settings input").check()
                page.locator("#update-notice").wait_for()
                self.assertEqual(page.locator("#update-release").get_attribute("href"), RELEASE["url"])
                self.assertEqual(page.locator("#settings-update-release").get_attribute("href"), RELEASE["url"])
                self.assertLess(page.locator("#update-release").bounding_box()["y"], 600)
                self.assertTrue(page.is_visible("#settings-update-release"))
                self.assertIn(RELEASE["version"], page.locator("#update-message").inner_text())
                install = page.locator("#update-install")
                self.assertTrue(install.is_hidden())
                self.assertIsNone(install.get_attribute("href"))
                page.evaluate("() => { window.whfmDesktop=true; renderUpdates(); }")
                self.assertTrue(install.is_hidden())  # desktop attached to somebody else's service
                page.evaluate("() => { window.whfmCanUpdate=true; renderUpdates(); }")
                self.assertTrue(install.is_visible())
                self.assertEqual(install.get_attribute("href"), "/desktop/update")
                self.assertEqual(page.get_attribute("#settings-update-install", "href"), "/desktop/update")
                self.assertTrue(page.is_visible("#settings-update-install"))
                self.assertTrue(page.locator("#update-size").text_content())
                page.evaluate("() => { delete updateState.release.download_size; renderUpdates(); }")
                self.assertTrue(install.is_hidden())
                self.assertIsNone(install.get_attribute("href"))
                self.assertEqual(page.locator("#update-release").get_attribute("href"), RELEASE["url"])
                page.evaluate("n => { updateState.release.download_size=n; renderUpdates(); }", github_zip()["size"])
                fetch.assert_called_once()
                self.assertEqual(fetch.call_args.args[0].full_url, LATEST_URL)
                page.locator("#update-settings input").uncheck()
                page.locator("#update-notice").wait_for(state="hidden")
                page.wait_for_function("updateState?.preference === false && wantedUpdateChoice === undefined")
                self.assertIsNone(page.locator("#update-release").get_attribute("href"))
                self.assertIsNone(page.get_attribute("#settings-update-release", "href"))
                self.assertTrue(page.is_hidden("#settings-update-links"))
                self.assertTrue(install.is_hidden())
                self.assertIsNone(install.get_attribute("href"))
                fetch.assert_called_once()
                browser.close()
