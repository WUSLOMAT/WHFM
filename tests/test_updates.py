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

    def serve(self):
        server = Server(("127.0.0.1", 0), self.library)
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

    def test_update_api_exposes_only_the_zip_size_after_consent(self):
        asset = github_zip()
        with mock.patch.object(updates, "__version__", "0.31.6"), mock.patch.object(updates, "RELEASE_REPOSITORY", REPOSITORY), \
                mock.patch.object(updates, "build_opener") as opener:
            send = opener.return_value.open
            send.return_value = github_reply(assets=[asset])
            server = self.serve()
            self.assertIsNone(self.api(server, "updates")["release"])
            send.assert_not_called()
            self.api(server, "settings", {"check_updates": True})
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
            self.api(server, "settings", {"check_updates": True})
            server.service_actions()
            self.assertTrue(started.wait(3))
            server.service_actions()
            fetch.assert_called_once_with(REPOSITORY)
            self.api(server, "settings", {"check_updates": False})
            continue_request.set()
            self.wait_for(lambda: not server.updates.running)
            self.assertEqual(self.api(server, "updates"), {"configured": True, "preference": False, "status": "offline", "release": None})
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

    def test_a_failed_disable_ends_the_wait_for_a_cancelled_first_check(self):
        checker = updates.UpdateCheck("Test/WHFM", True)
        checker.pause_for_disable()
        checker.configure(True)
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
                self.assertIn(RELEASE["version"], page.locator("#update-message").inner_text())
                install = page.locator("#update-install")
                self.assertTrue(install.is_hidden())
                self.assertIsNone(install.get_attribute("href"))
                page.evaluate("() => { window.whfmDesktop=true; renderUpdates(); }")
                self.assertTrue(install.is_hidden())  # desktop attached to somebody else's service
                page.evaluate("() => { window.whfmCanUpdate=true; renderUpdates(); }")
                self.assertTrue(install.is_visible())
                self.assertEqual(install.get_attribute("href"), "/desktop/update")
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
                self.assertTrue(install.is_hidden())
                self.assertIsNone(install.get_attribute("href"))
                fetch.assert_called_once()
                browser.close()
