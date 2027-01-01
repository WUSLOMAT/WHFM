"""Optional browser regressions: WHFM_BROWSER_TESTS=1, requirements-dev.txt, and Edge or Playwright Chromium.

Every test uses synthetic files, private settings, a loopback server and a new browser context.
No real MCC data, recycle bin, Xbox cache or online creator lookup is used.
"""
import base64
import itertools
import json
from contextlib import closing
import os
from pathlib import Path
from io import BytesIO
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock
from zipfile import ZipFile

from PIL import Image

import test_workflow as fixtures
from whfm.library import Library
from whfm.server import Server


def setUpModule():
    fixtures.setUpModule()


def tearDownModule():
    fixtures.tearDownModule()


@unittest.skipUnless(os.environ.get("WHFM_BROWSER_TESTS") == "1", "set WHFM_BROWSER_TESTS=1 to run browser regressions")
class BrowserTest(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright
        temporary = tempfile.TemporaryDirectory(prefix="whfm-browser-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.mcc = self.root / "MCC"
        self.archives = [self.root / "Library-A", self.root / "Library-B"]
        for profile, name, map_id in (("profile-a", "Alpha", 300), ("profile-b", "Beta", 470)):
            folder = self.mcc / "LocalFiles" / profile / "Halo3/Map"
            folder.mkdir(parents=True)
            (folder / f"{name}.mvar").write_bytes(fixtures.sample(name, map_id=map_id))
        movie = self.mcc / "Temporary/UserContent/Halo3/Movie/film.mov"
        movie.parent.mkdir(parents=True)
        movie.write_bytes(fixtures.sample_film())
        self.library = Library(self.root / "state")
        self.addCleanup(self.library.close)
        self.library.save_settings({"mcc_root": str(self.mcc), "archive_root": str(self.archives[0]),
                                    "profile": "profile-a", "detail": 5, "never_lookup": True, "check_updates": False})
        for archive in self.archives:
            self.library.save_settings({"archive_root": str(archive)})
            self.library.archive_sources(list(self.library.sources))
            self.library.transfer.thread.join(5)
            self.assertFalse(self.library.transfer.snapshot()["error"])
            for entry in self.library.state()["entries"]:
                self.library.edit_entry(entry["id"], {"creator": entry["metadata"]["name"]})
        self.library.save_settings({"archive_root": str(self.archives[0])})
        server = Server(("127.0.0.1", 0), self.library)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"
        playwright = sync_playwright().start()
        self.addCleanup(playwright.stop)
        edge = Path(os.environ.get("WHFM_TEST_BROWSER", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"))
        browser = playwright.chromium.launch(headless=True, **({"executable_path": str(edge)} if edge.is_file() else {}))
        self.addCleanup(browser.close)
        self.page = browser.new_page(viewport={"width": 1440, "height": 1000})
        self.addCleanup(self.page.unroute_all, behavior="ignoreErrors")
        self.page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.url) else route.abort())
        # Once in a full run of 0.33.0 no card came, and more than 200 starts afterwards did not tell why.
        said = []
        self.page.on("requestfailed", lambda request: said.append(f"{request.url} {request.failure}"))
        self.page.on("pageerror", lambda error: said.append(str(error)))
        self.page.goto(self.url)
        try:
            self.page.wait_for_selector(".card-open")
        except Exception as error:
            self.fail(f"no card ({error.__class__.__name__}): {said} " + self.page.evaluate("document.readyState + ' ' + document.body.innerText.slice(0, 600)"))

    def switch_library(self):
        page = self.page
        page.locator("#detail-dialog .close-dialog").first.click()
        page.click("#settings-button")
        page.click("[data-tab=mcc]")
        page.fill("input[name=archive_root]", str(self.archives[1]))
        page.click("#settings-actions .button.primary")
        page.wait_for_function("path => state.settings.archive_root === path", arg=str(self.archives[1]))

    def queue_film_images(self):
        self.page.click('[data-view="library"][data-kind="film"]')
        self.page.locator(".card-open").first.click()
        self.page.locator("#image-input").set_input_files([
            {"name": f"library-a-{index}.png", "mimeType": "image/png", "buffer": fixtures.PNG} for index in range(2)
        ])
        self.page.wait_for_function("uploads.current !== null && uploads.queue.length === 1")

    def shot_count(self, archive):
        with closing(sqlite3.connect(archive / "catalog.sqlite3")) as db:
            return db.execute("SELECT COUNT(*) FROM screenshots").fetchone()[0]

    def wait_for_requests(self, requests, count):
        deadline = time.monotonic() + 5
        while len(requests) < count and time.monotonic() < deadline:
            self.page.wait_for_timeout(20)
        self.assertEqual(len(requests), count)

    def test_desktop_close_waits_for_queued_images_and_the_last_privacy_choice(self):
        page = self.page
        held = []
        page.route("**/api/screenshot/upload?*", lambda route: held.append(route), times=1)
        self.queue_film_images()
        self.wait_for_requests(held, 1)
        self.assertEqual(page.evaluate("desktopCloseState()"), "pending")
        held.pop().continue_()
        page.wait_for_function("desktopCloseState() === 'ready'")
        self.assertEqual(self.shot_count(self.archives[0]), 2)
        page.route("**/api/settings", lambda route: held.append(route), times=1)
        page.evaluate("() => { setDisplay({never_lookup:false}); setDisplay({never_lookup:true}); }")
        self.wait_for_requests(held, 1)
        self.assertEqual(page.evaluate("desktopCloseState()"), "pending")
        held.pop().continue_()
        page.wait_for_function("desktopCloseState() === 'ready'")
        self.assertTrue(self.library.config["never_lookup"])

    def test_desktop_close_warns_after_failed_save_and_preserves_a_disconnected_version_draft(self):
        page = self.page
        page.route("**/api/settings", lambda route: route.abort(), times=1)
        page.evaluate("() => setDisplay({never_lookup:false})")
        page.evaluate("privacySave")
        page.wait_for_function("desktopCloseState() === 'failure'")
        self.assertTrue(page.evaluate("desktopSaveWarning()"))
        self.seed_versions(("One", 1, "", None), ("Two", 2, "", None))
        page.click(".manage-versions")
        page.fill("#version-name", "Unfinished")
        self.assertEqual(page.evaluate("desktopCloseState()"), "draft")
        page.evaluate("desktopDisconnected()")
        self.assertTrue(page.locator("#version-name").is_visible())
        self.assertEqual(page.input_value("#version-name"), "Unfinished")
        self.assertTrue(page.locator("#version-name").evaluate("field => field.readOnly"))
        self.assertEqual(page.evaluate("desktopCloseState()"), "draft")

    def test_desktop_close_reports_new_group_label_and_rename_drafts(self):
        page = self.page
        page.evaluate("""() => {
            selection = new Set(state.entries.filter(e => e.metadata.kind === "map").map(e => "entry:" + e.id));
            render();
            return openGroupDialog();
        }""")
        page.fill("#group-name", "Unfinished group")
        self.assertEqual(page.evaluate("desktopCloseState()"), "draft")
        page.evaluate("""() => {
            $("#group-dialog").close();
            openLabelDialog(items("library").filter(item => item.entry?.metadata.kind === "map"));
        }""")
        page.fill("#label-form [name=name]", "New label")
        self.assertEqual(page.evaluate("desktopCloseState()"), "draft")
        page.evaluate("() => { $('#label-dialog').close(); ask('Rename', {input:'Before'}); }")
        self.assertEqual(page.evaluate("desktopCloseState()"), "ready")
        page.fill("#ask-input", "After")
        self.assertEqual(page.evaluate("desktopCloseState()"), "draft")
        self.assertIn("After", page.evaluate("desktopDraftText()"))

    def test_desktop_privacy_bypasses_a_slow_style_save_and_failure_is_not_overwritten(self):
        page, held = self.page, []
        page.route("**/api/settings", lambda route: held.append(route), times=1)
        page.evaluate("() => setDisplay({show_time:true})")
        self.wait_for_requests(held, 1)
        page.evaluate("() => setDisplay({never_lookup:false})")
        page.evaluate("privacySave")
        self.assertFalse(self.library.config["never_lookup"])
        held.pop().continue_()
        page.evaluate("displaySave")
        page.route("**/api/settings", lambda route: route.abort(), times=1)
        page.evaluate("() => setDisplay({never_lookup:true})")
        page.evaluate("privacySave")
        page.evaluate("() => { closeFailures.set('pictures', 'test image'); }")
        message = page.evaluate("desktopSaveWarning()")
        self.assertIn(page.evaluate("t('never_lookup')"), message)
        self.assertIn("test image", message)
        page.route("**/api/settings", lambda route: route.abort(), times=1)
        page.evaluate("() => setDisplay({never_lookup:true})")
        page.evaluate("privacySave")
        self.assertEqual(page.evaluate("desktopCloseState()"), "failure")
        page.evaluate("() => setDisplay({never_lookup:true})")
        page.evaluate("privacySave")
        self.assertTrue(self.library.config["never_lookup"])
        self.assertEqual(page.evaluate("desktopCloseState()"), "ready")

    def test_desktop_preparing_creator_scan_can_be_cancelled_before_the_reply(self):
        page = self.page
        scans, cancels = [], []
        page.route("**/api/creators/scan", lambda route: scans.append(route))
        page.route("**/api/creators/cancel", lambda route: cancels.append(route))
        page.evaluate("() => { state.settings.never_lookup = false; startCreatorScan(false); }")
        self.wait_for_requests(scans, 1)
        self.assertTrue(page.is_visible("#creator-cancel"))
        self.assertTrue(page.is_disabled("#creator-scan"))
        self.assertTrue(page.is_disabled("#creator-rescan"))
        page.evaluate("() => { startCreatorScan(true); }")
        page.click("#creator-cancel")
        self.wait_for_requests(cancels, 1)
        self.assertEqual(len(scans), 1)
        operation = scans[0].request.post_data_json["operation_id"]
        self.assertTrue(operation)
        self.assertEqual(cancels[0].request.post_data_json["operation_id"], operation)
        self.assertEqual(page.evaluate("desktopCloseState()"), "pending")
        scans[0].fulfill(status=400, json={"error":"creator_cancelled"})
        page.wait_for_function("!creatorStarting")
        self.assertTrue(page.is_disabled("#creator-rescan"))
        cancels[0].continue_()
        page.wait_for_function("!creatorCancelling")
        self.assertTrue(page.is_hidden("#creator-cancel"))
        self.assertTrue(self.library.config["never_lookup"])

    def test_desktop_confirmed_privacy_readback_clears_the_failed_answer(self):
        page = self.page
        page.evaluate("() => setDisplay({never_lookup:false})")
        page.evaluate("privacySave")
        def lose_reply(route):
            self.assertTrue(route.fetch().ok)
            route.abort()
        page.route("**/api/settings", lose_reply, times=1)
        page.evaluate("() => setDisplay({never_lookup:true})")
        page.evaluate("privacySave")
        self.assertTrue(self.library.config["never_lookup"])
        self.assertTrue(page.evaluate("state.settings.never_lookup"))
        self.assertEqual(page.evaluate("desktopCloseState()"), "ready")
        page.evaluate("() => setDisplay({never_lookup:false})")
        page.evaluate("privacySave")
        self.assertEqual(page.evaluate("state.creator_scan.operation_epoch"),
                         self.library.creator_scan.snapshot()["operation_epoch"])

    def test_desktop_missing_creator_reply_retains_cancel_and_waits_for_delivery(self):
        page = self.page
        page.evaluate("() => { state.settings.never_lookup = false; }")
        seen, cancels = [], []
        def lose_reply(route):
            seen.append(route.request.post_data_json["operation_id"])
            route.abort()
        page.route("**/api/creators/scan", lose_reply)
        page.route("**/api/creators/status", lambda route: route.fulfill(json={
            **self.library.creator_scan.snapshot(), "running":True, "operation_id":seen[0]}))
        page.route("**/api/creators/cancel", lambda route: cancels.append(route))
        page.evaluate("() => startCreatorScan(false)")
        self.assertTrue(page.is_visible("#creator-cancel"))
        self.assertEqual(page.evaluate("creatorOperation()"), seen[0])
        page.click("#creator-cancel")
        self.wait_for_requests(cancels, 1)
        self.assertEqual(page.evaluate("desktopCloseState()"), "pending")
        self.assertEqual(cancels[0].request.post_data_json["operation_id"], seen[0])
        cancels[0].abort()
        page.wait_for_function("desktopCloseState() === 'failure'")
        self.assertIn(page.evaluate("t('creator_cancel')"), page.evaluate("desktopSaveWarning()"))
        # A poll can run before the second click. Keep reporting the simulated operation
        # until the retry is in flight, since the aborted start never reached the test server.
        page.click("#creator-cancel")
        self.wait_for_requests(cancels, 2)
        self.assertEqual(cancels[1].request.post_data_json["operation_id"], seen[0])
        page.unroute("**/api/creators/status")
        cancels[1].continue_()
        page.wait_for_function("desktopCloseState() === 'ready'")

    def test_desktop_retry_cancel_after_lookup_start_status_and_cancel_all_fail(self):
        page = self.page
        page.evaluate("() => { state.settings.never_lookup = false; }")
        requests = []
        def lose(route):
            requests.append(route.request.post_data_json["operation_id"])
            route.abort()
        page.route("**/api/creators/scan", lose)
        page.route("**/api/creators/status", lambda route: route.abort())
        page.route("**/api/creators/cancel", lose, times=1)
        page.evaluate("() => startCreatorScan(false)")
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0], requests[1])
        self.assertTrue(page.is_visible("#creator-cancel"))
        self.assertTrue(page.is_disabled("#creator-rescan"))
        self.assertEqual(page.evaluate("creatorOperation()"), requests[0])
        self.assertEqual(page.evaluate("desktopCloseState()"), "failure")
        page.evaluate("desktopSaveWarning()")
        self.assertEqual(page.evaluate("desktopCloseState()"), "draft")
        with page.expect_request("**/api/creators/cancel") as retry:
            page.click("#creator-cancel")
        self.assertEqual(retry.value.post_data_json["operation_id"], requests[0])
        page.wait_for_function("desktopCloseState() === 'ready'")

    def test_late_status_cannot_redirect_cancellation_to_an_older_lookup(self):
        page = self.page
        requests, cancel = [], []
        page.route("**/api/creators/status", lambda route: requests.append(route))
        page.route("**/api/creators/cancel", lambda route: cancel.append(route))
        page.evaluate("""() => {
            state.creator_scan = {...state.creator_scan, running:true, operation_id:"old"};
            watchCreatorScan();
        }""")
        self.wait_for_requests(requests, 1)
        page.evaluate("""() => {
            take({...state, number:state.number+1, creator_scan:{...state.creator_scan, running:false}});
            take({...state, number:state.number+1, creator_scan:{...state.creator_scan, running:true, operation_id:"new"}});
            showCreatorStatus();
        }""")
        requests[0].fulfill(json={**self.library.creator_scan.snapshot(), "running":True, "operation_id":"old"})
        page.wait_for_timeout(150)
        page.click("#creator-cancel")
        self.wait_for_requests(cancel, 1)
        self.assertEqual(cancel[0].request.post_data_json["operation_id"], "new")
        cancel[0].continue_()

    def test_stale_lookup_permission_cannot_undo_a_later_privacy_block(self):
        page = self.page
        delayed = []
        page.route("**/api/settings", lambda route: delayed.append(route), times=1)
        page.evaluate("() => setDisplay({never_lookup:false})")
        self.wait_for_requests(delayed, 1)
        previous = delayed[0].request.post_data_json
        self.assertEqual(previous["service"], self.library.service)
        context = page.context.browser.new_context()
        other = context.new_page()
        try:
            other.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.url) else route.abort())
            other.goto(self.url)
            other.wait_for_selector(".card-open")
            for value in (False, True):
                other.evaluate("v => setDisplay({never_lookup:v})", value)
                other.evaluate("privacySave")
                self.assertEqual(self.library.config["never_lookup"], value)
            self.assertGreater(self.library.creator_scan.snapshot()["operation_epoch"], previous["operation_epoch"])
            delayed[0].continue_()
            page.evaluate("privacySave")
            self.assertTrue(self.library.config["never_lookup"])
            self.assertTrue(page.evaluate("state.settings.never_lookup"))
            page.evaluate("() => setDisplay({never_lookup:false})")
            page.evaluate("privacySave")
            self.assertFalse(self.library.config["never_lookup"])
        finally:
            context.close()

    def test_lost_cancel_response_after_confirmed_block_does_not_revive_a_lookup(self):
        page, waiting = self.page, []
        page.evaluate("() => setDisplay({never_lookup:false})")
        page.evaluate("privacySave")
        page.route("**/api/creators/cancel", lambda route: waiting.append(route), times=1)
        page.evaluate("""() => {
            state.creator_scan = {...state.creator_scan, running:true, operation_id:"first"};
            setDisplay({never_lookup:true});
        }""")
        self.wait_for_requests(waiting, 1)
        page.evaluate("privacySave")
        self.assertTrue(self.library.config["never_lookup"])
        waiting[0].abort()
        page.wait_for_function("!creatorCancelling")
        self.assertFalse(page.evaluate("closeFailures.has('creator-cancel') || !!creatorUnconfirmed"))
        page.wait_for_function("desktopCloseState() === 'ready'")

    def test_stale_privacy_responses_restore_the_newest_confirmed_value(self):
        page = self.page
        for requested in (False, True):
            held = []
            def delay(route):
                held.append((route, route.fetch()))
            page.route("**/api/settings", delay, times=1)
            page.evaluate("choice => setDisplay({never_lookup:choice})", requested)
            self.wait_for_requests(held, 1)
            route, reply = held[0]
            self.assertTrue(reply.ok)
            self.library.save_settings({"never_lookup": not requested})
            page.evaluate("async () => { take(await api('state')); render(); }")
            self.assertTrue(page.evaluate("$('#settings-form').elements.never_lookup.indeterminate"))
            route.fulfill(response=reply)
            page.evaluate("privacySave")
            self.assertEqual(page.evaluate("state.settings.never_lookup"), not requested)
            self.assertEqual(page.evaluate("$('#settings-form').elements.never_lookup.checked"), not requested)
            self.assertFalse(page.evaluate("$('#settings-form').elements.never_lookup.indeterminate"))

    def test_lost_old_cancel_reply_does_not_replace_a_newer_operation(self):
        page, held = self.page, []
        page.route("**/api/creators/cancel", lambda route: held.append(route))
        # The second lookup is simulated. A real poll between the two clicks must see it too.
        page.route("**/api/creators/status", lambda route: route.fulfill(json={
            **self.library.creator_scan.snapshot(), "running": True, "operation_id": "new", "total": 6}))
        page.evaluate("""() => {
            state.creator_scan = {...state.creator_scan, running:true, operation_id:"old"};
            window.oldCancel = cancelCreatorScan();
        }""")
        self.wait_for_requests(held, 1)
        page.evaluate("""() => {
            take({...state, number:state.number+1, creator_scan:{...state.creator_scan, running:true, operation_id:"new"}});
            render();
        }""")
        held[0].abort()
        page.evaluate("window.oldCancel")
        page.wait_for_function("state.creator_scan.operation_id === 'new' && state.creator_scan.total === 6")
        self.assertEqual(page.evaluate("creatorOperation()"), "new")
        self.assertFalse(page.evaluate("closeFailures.has('creator-cancel')"))
        page.click("#creator-cancel")
        self.wait_for_requests(held, 2)
        self.assertEqual(held[1].request.post_data_json["operation_id"], "new")
        held[1].continue_()

    def test_running_lookup_wins_over_a_delayed_start_reply_during_cancellation(self):
        page, starts, cancels = self.page, [], []
        page.route("**/api/creators/scan", lambda route: starts.append(route))
        page.route("**/api/creators/cancel", lambda route: cancels.append(route))
        page.route("**/api/creators/status", lambda route: route.fulfill(json={
            **self.library.creator_scan.snapshot(), "running": True, "operation_id": "new", "total": 6}))
        page.evaluate("""() => {
            state.settings.never_lookup = false;
            window.firstStart = startCreatorScan(false);
        }""")
        self.wait_for_requests(starts, 1)
        first = starts[0].request.post_data_json["operation_id"]
        earlier = page.evaluate("id => ({...state, number:state.number+1, creator_scan:{...state.creator_scan, running:true, operation_id:id}})", first)
        page.click("#creator-cancel")
        self.wait_for_requests(cancels, 1)
        self.assertEqual(cancels[0].request.post_data_json["operation_id"], first)
        self.assertTrue(cancels[0].fetch().ok)
        cancels[0].abort()
        page.wait_for_function("!creatorCancelling")
        page.evaluate("""() => {
            take({...state, number:state.number+2,
                  creator_scan:{...state.creator_scan, running:true, operation_id:"new", total:6}});
            render();
        }""")
        self.assertEqual(page.evaluate("creatorStarting"), first)
        self.assertEqual(page.evaluate("creatorOperation()"), "new")
        self.assertNotIn(page.evaluate("t('creator_preparing')"), page.inner_text("#creator-status"))
        page.click("#creator-cancel")
        self.wait_for_requests(cancels, 2)
        self.assertEqual(cancels[1].request.post_data_json["operation_id"], "new")
        starts[0].fulfill(json=earlier)
        page.evaluate("window.firstStart")
        self.assertEqual(page.evaluate("creatorOperation()"), "new")
        self.assertTrue(page.is_disabled("#creator-cancel"))
        cancels[1].continue_()
        page.wait_for_function("!creatorCancelling")
        self.assertFalse(page.evaluate("closeFailures.has('creator-cancel')"))

    def test_late_cancel_acknowledgement_settles_only_its_own_delayed_start(self):
        page, starts, cancels = self.page, [], []
        page.route("**/api/creators/scan", lambda route: starts.append(route))
        page.route("**/api/creators/cancel", lambda route: cancels.append(route))
        page.route("**/api/creators/status", lambda route: route.fulfill(json={
            **self.library.creator_scan.snapshot(), "running": True, "operation_id": "second", "total": 6}))
        page.evaluate("""() => {
            state.settings.never_lookup = false;
            window.firstStart = startCreatorScan(false);
        }""")
        self.wait_for_requests(starts, 1)
        first = starts[0].request.post_data_json["operation_id"]
        page.click("#creator-cancel")
        self.wait_for_requests(cancels, 1)
        reply = cancels[0].fetch()
        self.assertTrue(reply.ok)
        page.evaluate("""() => {
            take({...state, number:state.number+3,
                  creator_scan:{...state.creator_scan, running:true, operation_id:"second", total:6}});
            render();
        }""")
        page.click("#creator-cancel")
        self.wait_for_requests(cancels, 2)
        self.assertEqual(cancels[0].request.post_data_json["operation_id"], first)
        self.assertEqual(cancels[1].request.post_data_json["operation_id"], "second")
        cancels[0].fulfill(response=reply)
        page.wait_for_function("!creatorStarting")
        self.assertTrue(page.is_disabled("#creator-cancel"))
        self.assertEqual(page.evaluate("creatorCancelRequest"), "second")
        done = page.evaluate("""() => ({...state, number:state.number+1,
            creator_scan:{...state.creator_scan, running:false, reason:"cancelled"}})""")
        cancels[1].fulfill(json=done)
        page.wait_for_function("!creatorCancelling")
        self.assertTrue(page.is_hidden("#creator-cancel"))
        page.evaluate("() => { window.thirdStart = startCreatorScan(false); }")
        self.wait_for_requests(starts, 2)
        third = starts[1].request.post_data_json["operation_id"]
        starts[0].abort()
        page.evaluate("window.firstStart")
        self.assertEqual(page.evaluate("creatorOperation()"), third)
        starts[1].fulfill(status=400, json={"error":"creator_cancelled"})
        page.evaluate("window.thirdStart")
        self.assertTrue(page.is_hidden("#creator-cancel"))

    def test_film_detail_without_source_distinguishes_changed_and_missing_originals(self):
        page, lib = self.page, self.library
        entry = next(e for e in lib.state()["entries"] if e["metadata"]["kind"] == "film")
        path = Path(entry["originals"][0]["path"])
        source = self.mcc / "Temporary/UserContent/Halo3/Movie/film.mov"
        source.unlink()
        page.evaluate("async () => { take(await api('scan', {})); render(); }")
        page.evaluate("id => openDetail('entry:' + id)", entry["id"])
        self.assertTrue(page.is_visible("#install-button"))
        for data, reason in ((b"changed", "original_unverified"), (None, "error_archive_missing")):
            if data:
                path.write_bytes(data)
            else:
                path.unlink()
            lib.scan()
            page.evaluate("() => reloadPackState()")
            self.assertEqual(page.locator("#install-button, #install-other").count(), 0)
            self.assertIn(page.evaluate("key => t(key)", reason), page.inner_text("#detail-dialog"))
            self.assertIn(page.evaluate("key => t(key)", reason), page.text_content(".details-source"))

    def test_import_error_does_not_repeat_the_primary_path(self):
        page = self.page
        message = page.evaluate("""errorText("import_expired", {
            path:"first.mvar", unchecked:["first.mvar", "second.mvar", "second.mvar"]
        })""")
        self.assertEqual(message.count("first.mvar"), 1)
        self.assertEqual(message.count("second.mvar"), 1)
        remaining = page.evaluate("errorText('batch_check', {part_only:true,path:'only.whfm-part',count:12,limit:12})")
        self.assertIn("This file was not installed.", remaining)
        self.assertIn("only.whfm-part", remaining)
        self.assertIn("12/12", remaining)

    def test_desktop_unconfirmed_privacy_choice_survives_warning_until_readback(self):
        page = self.page
        page.evaluate("() => setDisplay({never_lookup:false})")
        page.evaluate("privacySave")
        page.route("**/api/settings", lambda route: route.abort(), times=1)
        page.route("**/api/state", lambda route: route.abort(), times=1)
        page.evaluate("() => setDisplay({never_lookup:true})")
        page.evaluate("privacySave")
        self.assertFalse(self.library.config["never_lookup"])
        self.assertTrue(page.evaluate("desktopSaveWarning()"))
        self.assertEqual(page.evaluate("desktopCloseState()"), "draft")
        control = page.locator("#settings-form [name=never_lookup]")
        self.assertTrue(control.evaluate("field => field.indeterminate"))
        self.assertTrue(page.is_disabled("#creator-rescan"))
        self.assertIn(page.evaluate("t('update_unconfirmed')"), page.text_content("#creator-settings-status"))
        page.evaluate("async () => { take(await api('state')); render(); }")
        self.assertFalse(control.evaluate("field => field.indeterminate || field.checked"))
        self.assertEqual(page.evaluate("desktopCloseState()"), "ready")

    def test_desktop_image_retries_clear_only_the_matching_failed_upload(self):
        page = self.page
        page.locator(".card-open").first.click()
        def send(name, data=fixtures.PNG):
            page.locator("#image-input").set_input_files({"name": name, "mimeType": "image/png", "buffer": data})
            page.wait_for_function("uploads.current === null && !uploads.queue.length")
        page.route("**/api/screenshot/upload?*", lambda route: route.abort(), times=2)
        send("first.png")
        send("second.png")
        failures = lambda: page.evaluate("[...closeFailures.values()].join(' ')")
        self.assertIn("first.png", failures())
        self.assertIn("second.png", failures())
        send("first.png")
        self.assertNotIn("first.png", failures())
        self.assertIn("second.png", failures())
        send("second.png")
        self.assertEqual(page.evaluate("desktopCloseState()"), "ready")
        self.assertEqual(self.shot_count(self.archives[0]), 2)

    def test_desktop_download_waits_for_handoff_even_after_the_link_expires(self):
        page = self.page
        page.evaluate("window.whfmDesktop = true")
        page.click("#share-button")
        page.click("#export-button")
        page.click("#export-create")
        page.wait_for_selector("#export-data:not([hidden])")
        page.evaluate("""() => {
            const timeout = window.setTimeout;
            window.setTimeout = (f, ms, ...args) => timeout(f, ms === 60000 ? 0 : ms, ...args);
            HTMLAnchorElement.prototype.click = function() { window.requested = this.href; };
        }""")
        page.click("#export-data")
        page.wait_for_function("!!window.requested && !document.querySelector('#share-dialog').open")
        page.evaluate("new Promise(r => setTimeout(r, 10))")
        self.assertEqual(page.evaluate("desktopCloseState()"), "draft")
        page.evaluate("startingDownloads.delete(window.requested)")
        self.assertEqual(page.evaluate("desktopCloseState()"), "ready")

    def test_browser_export_does_not_accumulate_native_download_links(self):
        page = self.page
        page.click("#share-button")
        page.click("#export-button")
        page.click("#export-create")
        page.wait_for_selector("#export-data:not([hidden])")
        with page.expect_download() as download:
            page.click("#export-data")
        self.assertIsNone(download.value.failure())
        self.assertEqual(page.evaluate("startingDownloads.size"), 0)

    def test_desktop_same_name_picture_failures_keep_their_count(self):
        page = self.page
        page.locator(".card-open").first.click()
        page.route("**/api/screenshot/upload?*", lambda route: route.abort(), times=2)
        files = [{"name": "Same.png", "mimeType": "image/png", "buffer": fixtures.PNG + tail} for tail in (b"A", b"B")]
        page.locator("#image-input").set_input_files(files)
        page.wait_for_function("desktopCloseState() === 'failure'")
        warning = page.evaluate("desktopSaveWarning()")
        self.assertEqual(warning.count("Same.png"), 2)
        self.assertIn("[1/2]", warning)
        self.assertIn("[2/2]", warning)

    def test_desktop_rescued_drafts_include_original_library_and_name(self):
        page = self.page
        for i, name in enumerate(("Alpha", "Beta")):
            page.evaluate("name => openDetail('entry:' + state.entries.find(e => e.metadata.name === name).id)", name)
            page.fill("#edit-form [name=notes]", f"unsaved {i}")
            if not i:
                self.switch_library()
        page.evaluate("desktopDisconnected()")
        text = page.evaluate("desktopDraftText()")
        self.assertLess(text.index(str(self.archives[0])), text.index("Alpha"))
        self.assertLess(text.index("Alpha"), text.index("unsaved 0"))
        self.assertLess(text.index("unsaved 0"), text.index(str(self.archives[1])))
        self.assertLess(text.index(str(self.archives[1])), text.index("Beta"))
        self.assertLess(text.index("Beta"), text.index("unsaved 1"))

    def test_desktop_drafts_distinguish_same_titles_and_keep_old_version_names(self):
        page = self.page
        page.evaluate("""() => {
            for (const id of ["abcdef001", "abcdef002"])
              detailDrafts.set(JSON.stringify([state.archive,id,"today"]), {title:"Alpha", values:{notes:id}});
            const entry = state.entries.find(e => e.metadata.name === "Beta");
            keepVersions(JSON.stringify([state.archive,"group"]), {
              left:{changes:{[entry.id]:{designation:["","Private version"]}}}
            });
            state = {...state, archive:"Other", entries:[]};
        }""")
        text = page.evaluate("desktopDraftText()")
        self.assertIn("Alpha [abcdef001]", text)
        self.assertIn("Alpha [abcdef002]", text)
        self.assertEqual(text.count(str(self.archives[0])), 1)
        self.assertIn("Beta", text)
        self.assertIn("Private version", text)
        self.assertNotIn("Other", text)

    def test_recovery_queued_uploads_stay_with_the_original_film(self):
        page, lib = self.page, self.library
        opened = next(e for e in lib.state()["entries"] if e["metadata"]["kind"] == "film")
        held, requests = [], []

        def intercept(route):
            requests.append(route.request.url)
            if len(requests) == 1:
                held.append(route)
            else:
                route.continue_()

        page.route("**/api/screenshot/upload?*", intercept)
        self.queue_film_images()
        self.wait_for_requests(held, 1)
        lib.delete_entries([opened["id"]])
        source = next(s for s in lib.scan()["sources"] if s["filename"] == "film.mov")
        lib.archive_sources([source["id"]])
        lib.transfer.thread.join(10)
        page.evaluate("async () => { state = await api('state'); render(); renderDetail(); }")
        self.assertEqual(page.inner_text("#upload-status"), "")
        held[0].continue_()
        page.wait_for_function("uploads.current === null && uploads.queue.length === 0")
        self.assertEqual(len(requests), 2)
        self.assertEqual(self.shot_count(self.archives[0]), 0)

    def test_recovery_export_hides_ratings_and_photos_skipped_in_the_preview(self):
        page, lib = self.page, self.library
        lib.save_settings({"show_ratings": True})
        entry = next(e for e in lib.state()["entries"] if e["metadata"]["name"] == "Alpha")
        lib.rate_entry(entry["id"], 6)
        lib.add_screenshot(entry["id"], "alpha.png", fixtures.PNG)
        page.reload()
        page.wait_for_selector(".card-open")
        page.click("#share-button")
        page.click("#export-button")
        page.check("#export-options [name=ratings]")
        summaries = page.locator("#export-options label:has([name=ratings]) small, #export-options label:has([name=pictures]) small")
        self.assertEqual(summaries.all_text_contents(), ["Alpha", "Alpha"])
        Path(entry["originals"][0]["path"]).unlink()
        page.click("#export-create")
        page.wait_for_selector("#export-preview .blocked")
        self.assertEqual(summaries.all_text_contents(), ["", ""])

    def test_an_export_offers_both_picture_sizes_and_tells_how_large_it_gets(self):
        import test_large_pictures as large
        page, lib = self.page, self.library
        alpha, beta = (next(e["id"] for e in lib.state()["entries"] if e["metadata"]["name"] == name) for name in ("Alpha", "Beta"))
        for seed in (1, 2):
            lib.add_screenshot(alpha, f"{seed}.png", large.scene((1920, 1080), seed))
        lib.add_screenshot(beta, "tiny.png", large.scene((300, 200), 3))
        page.reload()
        page.wait_for_selector(".card-open")
        page.click("#share-button")
        page.click("#export-button")
        size, option = page.locator("#export-size"), page.locator("#export-picture-size select")
        self.assertEqual(option.input_value(), "full")
        self.assertEqual(option.locator("option").all_text_contents(), ["Full size", "Small"])
        shots = [(lib.screenshot_path(s["id"], "gr").stat().st_size, lib.screenshot_path(s["id"], "480").stat().st_size)
                 for e in lib.state()["entries"] if e["id"] in (alpha, beta) for s in sorted(e["screenshots"], key=lambda s: s["filename"])]
        originals = sum(e["metadata"]["size"] for e in lib.state()["entries"] if e["id"] in (alpha, beta))
        self.assertEqual(len(shots), 3)
        full = originals + sum(gr + small for gr, small in shots if gr != small) + sum(small for gr, small in shots if gr == small)
        less = originals + sum(small for _, small in shots)
        shown = lambda value: page.evaluate("size => t('export_estimate', {size:packageSize(size)})", value)
        self.assertEqual(size.inner_text(), shown(full))
        page.click("#export-create")
        page.wait_for_selector("#export-data:visible")
        self.assertIn("Importing requires WHFM 0.33.0 or later.", page.inner_text("#export-preview"))
        self.assertTrue(page.is_hidden("#export-size"))  # the button names the real size
        self.assertEqual(page.locator("#export-preview .blocked").count(), 0)
        real = page.evaluate("async () => (await (await fetch($('.export-images img').src)).arrayBuffer()).byteLength")
        self.assertIn(real, [small for _, small in shots])
        # The list shows the small files, a click the large one that goes along.
        page.locator(".export-images button", has_text="Alpha").first.click()
        page.wait_for_function("$('#share-picture img').complete && $('#share-picture img').naturalWidth === 1920")
        page.keyboard.press("Escape")
        # Another size makes the preview worthless, so it goes.
        option.select_option("small")
        self.assertEqual(page.inner_text("#export-preview"), "")
        self.assertTrue(page.is_hidden("#export-data"))
        self.assertEqual(size.inner_text(), shown(less))
        page.click("#export-create")
        page.wait_for_selector("#export-data:visible")
        self.assertNotIn("0.33.0", page.inner_text("#export-preview"))
        page.locator(".export-images button", has_text="Alpha").first.click()
        page.wait_for_function("$('#share-picture img').complete && $('#share-picture img').naturalWidth === 480")
        page.keyboard.press("Escape")
        page.uncheck("#export-options [name=pictures]")
        self.assertTrue(page.is_hidden("#export-picture-size"))
        self.assertEqual(size.inner_text(), shown(originals))
        page.check("#export-options [name=pictures]")
        self.assertEqual(option.input_value(), "small")
        # Nothing chosen has a picture: there is no size to choose, and the one set before no longer counts.
        page.uncheck("[data-export-kind=map]")
        self.assertTrue(page.is_hidden("#export-picture-size"))
        self.assertTrue(page.evaluate("exportLarge()"))
        page.check("[data-export-kind=map]")
        self.assertTrue(page.is_visible("#export-picture-size"))
        self.assertFalse(page.evaluate("exportLarge()"))
        # A new window starts with the full size again.
        page.click("#export-form .dialog-actions .close-dialog")
        page.click("#share-button")
        page.click("#export-button")
        self.assertEqual((option.input_value(), size.inner_text()), ("full", shown(full)))

    def test_the_estimate_counts_a_shared_folder_picture_once_and_only_when_included(self):
        import test_large_pictures as large
        page, lib = self.page, self.library
        maps = [e for e in lib.state()["entries"] if e["metadata"]["kind"] == "map"]
        folder = lib.create_folder("map", "Forts")["folder_id"]
        lib.move_to_folder([e["id"] for e in maps], folder)
        cover = lib.convert_folder_cover(large.scene((960, 540)))
        lib.edit_folder(folder, "Forts", cover=cover)
        empty = lib.create_folder("map", "Empty")["folder_id"]
        lib.edit_folder(empty, "Empty", cover=cover)
        page.reload()
        page.wait_for_selector(".card-open, .folder-open")  # an earlier click on this button is lost
        page.click("#share-button")
        page.click("#export-button")
        originals = sum(e["metadata"]["size"] for e in maps)

        def estimated(value):
            expected = page.evaluate("size => t('export_estimate', {size:packageSize(size)})", value)
            self.assertEqual(page.inner_text("#export-size"), expected)

        small = round(len(cover) / 2)
        estimated(originals + len(cover) + small)
        page.select_option("#export-picture-size select", "small")
        estimated(originals + small)
        for key in ("folders", "pictures"):
            page.uncheck(f"#export-options [name={key}]")
            estimated(originals)
            page.check(f"#export-options [name={key}]")
            estimated(originals + small)
        page.uncheck("[data-export-kind=map]")
        estimated(0)

    def test_an_export_names_a_picture_whose_large_file_is_gone(self):
        import test_large_pictures as large
        page, lib = self.page, self.library
        alpha = next(e["id"] for e in lib.state()["entries"] if e["metadata"]["name"] == "Alpha")
        for seed in (1, 2):
            lib.add_screenshot(alpha, f"{seed}.png", large.scene((1920, 1080), seed))
        for shot in next(e for e in lib.state()["entries"] if e["id"] == alpha)["screenshots"]:
            lib.screenshot_path(shot["id"], "gr").unlink()
        page.reload()
        page.wait_for_selector(".card-open")
        page.click("#share-button")
        page.click("#export-button")
        page.click("#export-create")
        page.wait_for_selector("#export-data:visible")
        notice = page.locator("#export-preview .notice")
        self.assertIn("Only the small picture is included", notice.inner_text())
        self.assertEqual(notice.locator("li").all_text_contents(), ["Alpha"])

    def share_counts(self, panel="import"):
        return self.page.locator(f"#{panel}-preview .share-counts dt").evaluate_all(
            "rows => Object.fromEntries(rows.map(row => [row.textContent, Number(row.nextElementSibling.textContent)]))")

    def test_received_screenshots_follow_their_position_and_keep_local_names(self):
        from whfm import importing, sharing
        page, lib = self.page, self.library
        alpha = next(e["id"] for e in lib.state()["entries"] if e["metadata"]["name"] == "Alpha")
        for width in (72, 900):
            lib.add_screenshot(alpha, f"source-{width}.png", fixtures.picture((width, 50)))
        package = sharing.prepare(lib, selection=[alpha])
        self.addCleanup(package.close)
        package.file.seek(0)
        lib.save_settings({"archive_root": str(self.archives[1]), "language": "de"})
        plan = importing.Import(lib, str(lib.archive), package.file.read())
        self.addCleanup(plan.close)
        plan.apply()
        key = next(e["id"] for e in lib.state()["entries"] if e["metadata"]["name"] == "Alpha")
        lib.add_screenshot(key, "preview.webp", fixtures.picture((48, 36)))
        lib.add_screenshot(key, "My own.png", fixtures.picture((640, 480)))
        page.reload()
        self.card("Alpha").locator(".card-open").click()
        buttons = page.locator("#detail-dialog .shot-open")
        names = lambda: buttons.evaluate_all("buttons => buttons.map(b => [b.title, b.getAttribute('aria-label'), b.querySelector('img').alt])")
        self.assertEqual(names(), [[name] * 3 for name in ("Bild 1", "Bild 2", "preview.webp", "My own.png")])
        page.locator("#detail-dialog .shot-left").nth(1).click(force=True)
        page.wait_for_function("document.querySelectorAll('#detail-dialog .shot-open')[2]?.title === 'Bild 3'")
        buttons.nth(2).click()
        page.wait_for_selector("#lightbox[open]")
        self.assertEqual(page.inner_text("#lightbox-caption"), "Bild 3")
        self.assertEqual(page.get_attribute("#lightbox-image", "alt"), "Bild 3")
        self.assertEqual([s["filename"] for e in lib.state()["entries"] if e["id"] == key for s in e["screenshots"]],
                         ["preview.webp"] * 3 + ["My own.png"])

    def test_share_counts_fit_at_320_pixels_in_every_language_and_theme(self):
        page = self.page
        page.set_viewport_size({"width": 320, "height": 780})
        page.click("#share-button")
        for language in fixtures.whfm_texts.languages():
            for theme in ("light", "dark"):
                page.evaluate("settings => { setDisplay(settings); return displaySave; }",
                              {"language": language["code"], "theme": theme})
                for panel in ("import", "export"):
                    result = page.evaluate("""panel => {
                        showShareTab(panel);
                        const preview = $('#' + panel + '-preview');
                        preview.innerHTML = panel === "import"
                          ? importSummary({new:6, known:0, pictures:35, enlarged:2, folders:3, labels:12345, versions:1, ratings:0})
                          : countBox(countRows(t("export_summary"), {maps:9, gametypes:0, films:1, pictures:33}));
                        const box = $('.share-counts', preview);
                        const labels = $$('dt', box), numbers = $$('dd strong', box);
                        return {values:numbers.map(n => Number(n.textContent)), theme:document.documentElement.dataset.theme, lang,
                            labels:labels.every(n => n.textContent && !/[{}:]/.test(n.textContent)),
                            aligned:numbers.every((n, i) => n.getBoundingClientRect().right === numbers[0].getBoundingClientRect().right
                                && n.getBoundingClientRect().left > labels[i].getBoundingClientRect().right),
                            fits:box.scrollWidth <= box.clientWidth && box.getBoundingClientRect().right <= innerWidth};
                    }""", panel)
                    self.assertEqual(result, {"values": [6, 0, 33, 2, 3, 12345, 1] if panel == "import" else [9, 1, 33],
                                              "theme": theme, "lang": language["code"], "labels": True, "aligned": True, "fits": True})

    def test_an_import_tells_how_many_pictures_get_their_full_size(self):
        import test_large_pictures as large
        from whfm import importing, sharing
        page, lib = self.page, self.library
        alpha = next(e["id"] for e in lib.state()["entries"] if e["metadata"]["name"] == "Alpha")
        for seed in (1, 2):
            lib.add_screenshot(alpha, f"{seed}.png", large.scene((1920, 1080), seed))
        packages = []
        for size in (False, True):
            package = sharing.prepare(lib, selection=[alpha], options={**sharing.OPTIONS, "large": size})
            package.file.seek(0)
            packages.append(package.file.read())
            package.close()
        lib.save_settings({"archive_root": str(self.archives[1])})
        plan = importing.Import(lib, str(lib.archive), packages[0])
        plan.apply()
        plan.close()
        # A wide single column requests the 960 variant on the card, too.
        page.set_viewport_size({"width": 720, "height": 900})
        page.reload()
        page.wait_for_selector(".card-open")

        def check_views(width):
            def pixels(image):
                # With srcset naturalWidth is corrected for density. Read the selected file at 1x.
                return image.evaluate("""async img => {
                    await img.decode();
                    const selected = new Image();
                    selected.src = img.currentSrc;
                    await selected.decode();
                    return selected.naturalWidth;
                }""")

            card = self.card("Alpha")
            card.scroll_into_view_if_needed()
            on_card = pixels(card.locator(".card-visual img").first)
            card.locator(".card-open").click()
            in_detail = pixels(page.locator("#detail-dialog .detail-hero img"))
            page.locator(".shot-open").first.click()
            page.wait_for_selector("#lightbox[open] #lightbox-image[src]")
            in_viewer = pixels(page.locator("#lightbox-image"))
            self.assertEqual((on_card, in_detail, in_viewer), (width,) * 3)
            page.keyboard.press("Escape")
            page.keyboard.press("Escape")

        check_views(480)
        page.click("#share-button")
        page.click("#import-button")
        page.set_input_files("#import-file", {"name": "large.zip", "mimeType": "application/zip", "buffer": packages[1]})
        page.wait_for_selector("#import-apply:visible")
        self.assertEqual(self.share_counts(), {"New": 0, "Already in library": 1, "In full size": 2})
        page.click("#import-apply")
        page.wait_for_function("state.entries.some(e => e.screenshots.length === 2 && e.screenshots.every(s => s.variants.gr.width === 1920))")
        page.click("#import-close")
        check_views(1920)

    def test_a_name_from_the_game_files_as_description_shows_the_text_of_mcc(self):
        folder = self.mcc / "LocalFiles/profile-a/Halo3/GameType"
        folder.mkdir()
        names = {"Placeholder": "$H1_GVAR_SLAYER_DESC", "Other": "$h2A_game_variant_Team_Slayer_description", "Hyphen": "$H3_MPMap_3-8_Desc",
                 "Unknown": "$H1_GVAR_NOBODY_KNOWS", "Written": "Win $100_000 in $H1_GVAR_SLAYER_DESC", "Money": "$100"}
        shown_text = {"Placeholder": "Score points by killing opposing players.", "Other": "Take on a small team of enemies. Get kills together to score and win!",
                      "Hyphen": "Although the Brute occupiers have been driven from this ancient structure", "Unknown": "", "Written": names["Written"], "Money": "$100"}
        for name, description in names.items():
            (folder / f"{name}.bin").write_bytes(fixtures.sample_gametype(name, description=description))
        page, lib = self.page, self.library
        lib.archive_sources([s["id"] for s in lib.scan()["sources"] if s["metadata"]["kind"] == "gametype"])
        page.reload()
        page.click('[data-view="library"][data-kind="gametype"]')
        page.wait_for_selector(".card-open")
        cards = {card.locator("h3").inner_text(): card.inner_text() for card in page.locator(".card").all()}
        self.assertEqual({name: text in cards[name] for name, text in shown_text.items()}, dict.fromkeys(names, True))
        self.assertEqual([name for name in names if "$" in cards[name]], ["Written", "Money"])
        ids = {e["metadata"]["name"]: e["id"] for e in lib.state()["entries"]}
        for level, unknown in ((3, ""), (5, page.evaluate("t('no_description')"))):
            page.evaluate("level => setDetail(level)", level)
            for name, text in (("Placeholder", shown_text["Placeholder"]), ("Unknown", unknown)):
                page.evaluate("id => openDetail(`entry:${id}`)", ids[name])
                details = page.inner_text("#detail-dialog")
                self.assertNotIn("GVAR", details)
                self.assertIn(text, details)
                page.keyboard.press("Escape")
        # Found by that text, in the language of the page; Norwegian has none in MCC either and shows the English one.
        for language, words in (("de", "Schalten Sie gegnerische Spieler aus"), ("nb", "Score points by killing"), ("en", "Score points by killing")):
            lib.save_settings({"language": language})
            page.reload()
            page.wait_for_function("language => state && lang === language", arg=language)
            page.click('[data-view="library"][data-kind="gametype"]')
            page.fill("#search", words)
            page.wait_for_function("document.querySelectorAll('.card-open').length === 1")
            self.assertIn(words, page.inner_text(".card"))
        page.fill("#search", "")
        # The export preview reads the same; the file itself is not changed.
        page.click("#share-button")
        page.click("#export-button")
        page.check("[data-export-kind=gametype]")
        page.click("#export-create")
        page.wait_for_selector("#export-data:visible")
        listed = page.text_content("#export-preview")
        self.assertIn("Win $100_000", listed)
        self.assertIn(shown_text["Placeholder"], listed)
        self.assertEqual(listed.count("GVAR"), 1)  # within the written one
        with lib.db() as db:
            stored = [json.loads(row[0])["description"] for row in db.execute("SELECT metadata FROM entries")]
        self.assertLessEqual(set(names.values()), set(stored))

    def test_queued_uploads_never_write_to_the_switched_library(self):
        held, requests = [], []
        def intercept(route):
            requests.append(route.request.url)
            if len(requests) == 1:
                held.append(route)
            else:
                route.continue_()
        self.page.route("**/api/screenshot/upload?*", intercept)
        self.queue_film_images()
        self.switch_library()
        held[0].continue_()
        self.page.wait_for_function("uploads.current === null && uploads.queue.length === 0")
        self.assertEqual([self.shot_count(archive) for archive in self.archives], [0, 0])
        self.assertIn("library", self.page.locator("#toast").inner_text().lower())

    def test_late_upload_response_does_not_restore_the_previous_library(self):
        held, requests, second = [], [], []
        def intercept(route):
            requests.append(route.request.url)
            if len(requests) == 1:
                held.append((route, route.fetch()))
            else:
                second.append(route)
        self.page.route("**/api/screenshot/upload?*", intercept)
        self.queue_film_images()
        self.switch_library()
        route, response = held[0]
        route.fulfill(response=response)
        self.wait_for_requests(second, 1)
        self.assertEqual(self.page.evaluate("state.settings.archive_root"), str(self.archives[1]))
        second[0].continue_()
        self.page.wait_for_function("uploads.current === null && uploads.queue.length === 0")
        self.assertEqual(self.page.evaluate("state.settings.archive_root"), str(self.archives[1]))
        self.assertEqual([self.shot_count(archive) for archive in self.archives], [1, 0])

    def test_last_display_click_wins_while_an_earlier_save_is_pending(self):
        page, held = self.page, []
        page.route("**/api/settings", lambda route: held.append(route))
        page.click("#settings-button")
        page.click("[data-tab=cards]")
        page.click("[data-cards-tab=general]")
        page.click('[data-setting=detail_image_height] [data-value="200"]')
        page.click('[data-setting=detail_image_height] [data-value="300"]')
        self.assertEqual(page.evaluate("state.settings.detail_image_height"), 300)
        self.assertEqual(page.locator('[data-setting=detail_image_height] [aria-pressed=true]').get_attribute("data-value"), "300")
        # Exactly one save is sent at a time, so a later write cannot overtake the earlier one.
        self.assertEqual(len(held), 1)
        held[0].continue_()
        self.wait_for_requests(held, 2)
        held[1].continue_()
        page.wait_for_function("Object.keys(pendingDisplay).length === 0")
        self.assertEqual(page.evaluate("state.settings.detail_image_height"), 300)
        self.assertEqual(json.loads(self.library.config_file.read_text())["detail_image_height"], 300)
        page.reload()
        page.wait_for_selector(".card-open")
        self.assertEqual(page.evaluate("state.settings.detail_image_height"), 300)

    def test_clear_filters_resets_and_remembers_all_without_breaking_restore(self):
        page = self.page
        page.evaluate("localStorage.setItem('whfm-game', 'Halo3')")
        page.reload()
        page.wait_for_selector(".card-open")
        self.assertTrue(page.is_hidden(".game-bar"))
        self.assertTrue(page.is_hidden("#clear-filters"))
        page.click('[data-view="library"][data-kind="map"]')
        page.select_option("#sort", "created")
        page.click("#sort-direction")
        self.assertTrue(page.is_hidden("#clear-filters"))
        page.select_option("#map-filter", label="Construct")
        self.assertTrue(page.is_visible(".filters #clear-filters svg"))
        page.select_option("#creator-filter", label="Beta")
        self.assertEqual(page.locator(".card-open").count(), 0)
        page.click("#empty-action")
        self.assertTrue(page.is_hidden("#clear-filters"))
        self.assertTrue(page.evaluate("document.activeElement.id === 'search'"))
        self.assertEqual(page.locator(".card-open").count(), 2)
        self.assertEqual(page.locator("#sort").input_value(), "created")
        page.click('[data-view="library"][data-kind="film"]')
        page.click('[data-view="library"][data-kind="map"]')
        self.assertEqual(page.locator("#map-filter").input_value(), "all")
        self.assertEqual(page.locator("#creator-filter").input_value(), "all")
        self.assertEqual(page.locator("#sort").input_value(), "created")
        self.assertEqual(page.locator("#sort-direction").get_attribute("aria-label"), "Order: oldest first")
        page.select_option("#creator-filter", label="Beta")
        page.click('[data-view="library"][data-kind="film"]')
        page.click('[data-view="library"][data-kind="map"]')
        self.assertEqual(page.locator("#creator-filter").input_value(), "Beta")
        self.assertEqual(page.locator(".card-open").count(), 1)

    def test_clear_filters_keeps_folder_selection_and_sort_in_file_areas(self):
        page, lib = self.page, self.library
        self.seed_reclaimer()
        alpha = next(e["id"] for e in lib.state()["entries"] if e["metadata"]["name"] == "Alpha")
        lib.move_to_folder([alpha], lib.create_folder("map", "Forts")["folder_id"])
        page.reload()
        page.wait_for_selector(".card-open")
        for area in ("library", "discover", "reclaimer"):
            page.click(f'[data-view="{area}"][data-kind="map"]')
            if area == "library":
                page.click(".folder-open")
            page.click("#select-all")
            selected = page.evaluate("[...selection]")
            self.assertTrue(selected)
            page.select_option("#sort", "created")
            page.select_option("#status-filter", "installed" if area == "library" else "archived")
            page.fill("#search", "absent")
            button = page.locator("#clear-filters")
            self.assertEqual(button.get_attribute("aria-label"), "Clear filters")
            self.assertEqual(button.get_attribute("title"), "Clear filters")
            button.press("Enter")
            self.assertTrue(button.is_hidden())
            self.assertTrue(page.evaluate("document.activeElement.id === 'search'"))
            self.assertEqual(page.input_value("#search"), "")
            self.assertEqual(page.input_value("#status-filter"), "all")
            self.assertEqual(page.input_value("#sort"), "created")
            self.assertEqual(page.evaluate("[...selection]"), selected)
            if area == "library":
                self.assertEqual(page.inner_text("#page-title"), "Forts")
            page.reload()
            page.wait_for_selector(".card-open")
            page.click(f'[data-view="{area}"][data-kind="map"]')
            self.assertTrue(button.is_hidden())
            self.assertEqual(page.input_value("#sort"), "created", area)

    def test_library_mcc_filter_includes_other_profiles_and_temporary(self):
        page = self.page
        page.click('[data-view="library"][data-kind="map"]')
        page.select_option("#status-filter", "missing")
        self.assertEqual(page.locator(".card-open").count(), 0)
        page.select_option("#status-filter", "installed")
        self.assertEqual(page.locator(".card-open").count(), 2)
        original = self.mcc / "LocalFiles/profile-b/Halo3/Map/Beta.mvar"
        temporary = self.mcc / "Temporary/UserContent/Halo3/Map/Beta.mvar"
        temporary.parent.mkdir(parents=True)
        original.rename(temporary)
        page.click("#refresh-button")
        page.wait_for_function("!document.body.classList.contains('busy')")
        self.assertEqual(page.locator(".card-open").count(), 2)
        page.select_option("#status-filter", "missing")
        self.assertEqual(page.locator(".card-open").count(), 0)

    def test_target_translation_preserves_unsaved_settings(self):
        page = self.page
        page.click("#settings-button")
        page.click("[data-tab=mcc]")
        pending_path = str(self.root / "unsaved-MCC")
        page.fill("input[name=mcc_root]", pending_path)
        page.select_option("select[name=profile]", "temporary")
        page.click("[data-tab=images]")
        page.check("input[name=keep_originals]")
        page.click("[data-tab=design]")
        page.select_option("#settings-form select[name=language]", "de")
        page.wait_for_function("Object.keys(pendingDisplay).length === 0")
        self.assertEqual(page.locator('select[name=profile] option[value=temporary]').text_content(), "Temporär")
        self.assertEqual(page.locator("select[name=profile]").input_value(), "temporary")
        self.assertEqual(page.locator("input[name=mcc_root]").input_value(), pending_path)
        self.assertTrue(page.locator("input[name=keep_originals]").is_checked())
        self.assertEqual(self.library.config["mcc_root"], str(self.mcc))
        self.assertFalse(self.library.config["keep_originals"])

    def seed_maps(self, count, duplicate=False):
        for profile, name, map_id in (("profile-a", "Alpha", 300), ("profile-b", "Beta", 470)):
            (self.mcc / "LocalFiles" / profile / "Halo3/Map" / f"{name}.mvar").write_bytes(fixtures.sample(name, map_id=map_id))
        temporary = self.mcc / "Temporary/UserContent/Halo3/Map"
        temporary.mkdir(parents=True, exist_ok=True)
        for index in range(count - 2):
            (temporary / f"extra-{index}.mvar").write_bytes(fixtures.sample(f"Extra {index}"))
        if duplicate:
            (temporary / "alpha-copy.mvar").write_bytes(fixtures.sample("Alpha", map_id=300))
        self.library.scan()
        self.library.archive_sources([source["id"] for source in self.library.sources.values() if source["metadata"]["kind"] == "map"])
        self.page.reload()
        self.page.wait_for_selector(".card-open")

    def test_patch_over_limit_question_stays_with_its_own_details(self):
        page, lib = self.page, self.library
        folder = self.mcc / "LocalFiles/profile-a/Halo3/Map"
        for index in range(49):
            (folder / f"map-{index}.mvar").write_bytes(fixtures.sample(f"Already {index}"))
        lib.save_settings({"allow_over_limit": True})
        page.reload()
        page.wait_for_selector(".card-open")
        for next_map in ("Alpha", "Beta", None):
            self.card("Beta").locator(".card-open").click()
            page.select_option("#install-target", "profile-a")
            begun, go = self.held("install")
            page.click("#install-button")
            begun()
            page.keyboard.press("Escape")
            if next_map:
                self.card(next_map).locator(".card-open").click()
            go.set()
            page.wait_for_function("!document.body.classList.contains('busy') || document.querySelector('#ask-dialog').open")
            self.assertFalse(page.is_visible("#ask-dialog"), next_map)
            if next_map:
                page.keyboard.press("Escape")
        self.card("Beta").locator(".card-open").click()
        page.select_option("#install-target", "profile-a")
        page.click("#install-button")
        page.wait_for_selector("#ask-dialog[open]", timeout=5000)
        self.assertEqual(page.inner_text("#ask-title"), "Beta · Halo 3")
        page.click("#ask-cancel")
        page.wait_for_function("!document.body.classList.contains('busy')")
        self.assertEqual(len(list(folder.glob("*.mvar"))), 50)

    def test_strict_film_error_names_the_destination_and_blocked_repair_names_the_path(self):
        page = self.page
        for destination, place in (("reclaimer", "Project Reclaimer"), ("mcc", "MCC")):
            page.evaluate("""destination => transferFinished({action:'restore', destination, error:'file_access', error_values:{}})""", destination)
            self.assertIn(place, page.locator("#toast").text_content())
            self.assertIn(place, page.evaluate("d => errorText('target_exists', {destination:d})", place))
        path = str(self.root / "Test" / "destinations.jsonl")
        self.assertIn(path, page.evaluate("path => errorText('repair_unreadable', {path})", path))

    def test_a_copy_back_refused_at_once_names_its_destination(self):
        page = self.page
        page.route("**/api/install", lambda route: route.fulfill(status=400, json={"error": refusal, "values": {"destination": place}}))
        for kind, target, place, refusal, named in (("film", "reclaimer", "Project Reclaimer", "archive_missing", 1), ("film", "", "MCC", "archive_missing", 1),
                                                    ("film", "reclaimer", "Project Reclaimer", "target_exists", 0), ("map", "", "MCC", "archive_missing", 0)):
            page.evaluate("document.querySelector('#toast').hidden = true")
            page.evaluate("""([kind, target]) => { const entry = state.entries.find(entry => entry.metadata.kind === kind);
                installEntry(entry, entry.metadata, target); }""", [kind, target])
            page.wait_for_selector("#toast.error:not([hidden])")
            text = page.inner_text("#toast")
            self.assertEqual(text.startswith(f"{place} · "), bool(named), text)
            self.assertEqual(place in text, kind == "film", text)

    def test_hotfix_fast_film_restores_keep_their_own_destinations(self):
        page, lib = self.page, self.library
        movie = self.mcc / "Temporary/UserContent/Halo3/Movie/film.mov"
        other = self.root / "Reclaimer/Films/saved.film"
        other.parent.mkdir(parents=True)
        shutil.copyfile(movie, other)
        lib.save_settings({"reclaimer_root": str(other.parent.parent)})
        movie.unlink()
        other.unlink()
        lib.scan()
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="film"]')
        page.locator("#grid .card-open").first.click()
        page.evaluate("""() => {
            window.notices = [];
            const original = toast;
            toast = (message, ...args) => { notices.push(message); original(message, ...args); };
        }""")
        polls = []
        page.route("**/api/transfer/status*", lambda route: polls.append(route))
        page.click("#install-button")
        self.wait_for_requests(polls, 1)
        lib.transfer.thread.join(10)
        first = lib.transfer.snapshot()
        self.assertIn("MCC", page.evaluate("notices[0]"))
        page.click('[data-target="reclaimer"]#install-other')
        page.wait_for_function("id => state.transfer.id !== id && notices.length >= 2", arg=first["id"])
        lib.transfer.thread.join(10)
        self.assertIn("Project Reclaimer", page.evaluate("notices[1]"))
        self.assertIn("Project Reclaimer", page.locator("#transfer-status").text_content())
        page.unroute("**/api/transfer/status*")
        polls[0].continue_()
        page.wait_for_function("notices.length >= 4")
        self.assertIn("MCC", page.evaluate("notices[2]"))
        self.assertIn("Project Reclaimer", page.evaluate("notices[3]"))
        self.assertEqual(movie.read_bytes(), other.read_bytes())

    def test_patch_fast_batches_keep_both_results_in_order(self):
        page, lib = self.page, self.library
        folder = self.mcc / "LocalFiles/profile-a/Halo3/Map"
        for index in range(49):
            (folder / f"map-{index}.mvar").write_bytes(fixtures.sample(f"Already {index}"))
        # Hold the first status response until the second job has replaced the service's current job.
        polls = []
        page.route("**/api/transfer/status*", lambda route: polls.append(route))
        page.click('[data-view="library"][data-kind="map"]')
        page.click("#select-all")
        page.select_option("#batch-target", "profile-a")
        page.click("#install-selected")
        self.wait_for_requests(polls, 1)
        lib.transfer.thread.join(10)
        first = lib.transfer.snapshot()
        self.assertIn("target_full", [result["reason"] for result in first["results"]])
        page.click("#select-all")
        page.select_option("#batch-target", "temporary")
        page.click("#install-selected")
        page.wait_for_function("id => state.transfer.id !== id", arg=first["id"])
        lib.transfer.thread.join(10)
        second = lib.transfer.snapshot()
        self.assertEqual([result["status"] for result in second["results"]], ["installed", "installed"])
        page.unroute("**/api/transfer/status*")
        polls[0].continue_()
        page.wait_for_selector("#batch-result[open]", timeout=5000)
        self.assertIn("1 rejected", page.locator("#batch-rejected").inner_text())
        self.assertIn("1 already present", page.locator("#batch-summary").inner_text())
        page.locator("#batch-result .close-dialog").click()
        page.wait_for_function("document.querySelector('#batch-result').open && document.querySelector('#batch-summary').textContent === '2 of 2 installed'", timeout=5000)
        self.assertTrue(page.locator("#batch-rejected").is_hidden())
        page.locator("#batch-result .close-dialog").click()

    def test_installing_a_map_with_a_second_file_name_reports_the_archive_path(self):
        page = self.page
        entry = next(e for e in self.library.state()["entries"] if e["metadata"]["name"] == "Beta")
        original = Path(entry["originals"][0]["path"])
        self.card("Beta").locator(".card-open").click()
        (self.root / "other-name").hardlink_to(original)
        page.click("#install-button")
        page.wait_for_function("path => $('#toast').textContent.includes(path)", arg=str(original), timeout=5000)
        self.assertIn("second file name", page.inner_text("#toast"))

    def test_archive_warning_and_removed_file_count_in_every_language(self):
        page = self.page
        path = str(self.root / "folder <a>" / ("b" * 100 + ".mvar"))
        for language in ("en", "de", "es", "fr", "it", "nb", "pl", "pt-BR", "ru"):
            page.evaluate("language => setDisplay({language})", language)
            page.wait_for_function("lang => state.settings.language === lang && !Object.keys(pendingDisplay).length", arg=language)
            warning, removed = page.evaluate("""path => {
                const warning = errorText("archive_changed", {path});
                const removed = [3, 5, 21].map(n => t("list_removed_files", {files:counted("file_count", n)}));
                return [warning, removed];
            }""", path)
            self.assertEqual(warning, page.evaluate("t('error_archive_changed')") + "\n" + path)
            for count, sentence in zip((3, 5, 21), removed):
                self.assertIn(str(count), sentence)
                self.assertTrue(sentence.endswith("."))
            if language == "de":
                self.assertIn("wurde verändert oder hat einen zweiten Dateinamen", warning)
                self.assertIn("zweiten Dateinamen", page.evaluate("t('original_unverified')"))
                self.assertEqual(removed[0], "Das waren insgesamt 3 Dateien.")
            if language == "ru":
                self.assertIn("21 файл.", removed[-1])

    def test_patch_batch_warns_about_a_kept_or_unconfirmed_copy_in_all_languages(self):
        page = self.page
        path = str(self.root / "folder <a>" / ("b" * 100 + ".mvar"))
        page.set_viewport_size({"width": 390, "height": 780})
        for language in ("en", "de", "es", "fr", "it", "nb", "pl", "pt-BR", "ru"):
            page.evaluate("language => setDisplay({language})", language)
            page.wait_for_function("lang => state.settings.language === lang && !Object.keys(pendingDisplay).length", arg=language)
            for reason in ("batch_rollback", "batch_check"):
                result = {"status": "unconfirmed", "reason": reason, "values": {"path": path}, "name": "Map"}
                page.evaluate("result => showBatchResult({results: [result]})", result)
                box = page.locator("#batch-rejected")
                self.assertTrue(box.is_visible())
                self.assertIn(path, box.locator("li").text_content())
                self.assertEqual(box.locator("a").count(), 0)
                self.assertTrue(page.locator("#batch-content").evaluate("el => el.scrollWidth <= el.clientWidth + 1"))
                summary = page.locator("#batch-summary").text_content()
                expected = page.evaluate("t('batch_unconfirmed', {count: 1})")
                self.assertEqual(summary, expected)
                self.assertIn("1", summary)
                page.locator("#batch-result .close-dialog").click()

    def test_selection_buttons_show_counts_and_batch_install_reports_outcomes(self):
        page = self.page
        page.click("#select-all")
        self.assertEqual(page.locator("#delete-selected").inner_text(), "Delete 3 from library")
        self.assertEqual(page.locator("#install-selected").count(), 1)
        self.assertEqual(page.locator("#install-selected").inner_text(), "Install 3 to")
        for language in ("de", "en"):
            page.evaluate("language => setDisplay({language})", language)
            page.wait_for_function("Object.keys(pendingDisplay).length === 0")
            for style in ("green", "blue", "mono"):
                for theme in ("light", "dark"):
                    page.evaluate("values => setLook(values)", {"style": style, "theme": theme})
                    page.wait_for_function("Object.keys(pendingDisplay).length === 0")
                    for width in (390, 700, 1440):
                        page.set_viewport_size({"width": width, "height": 1000})
                        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (language, style, theme, width))
        page.select_option("#batch-target", "profile-a")
        page.click("#install-selected")
        page.wait_for_selector("#batch-result[open]")
        self.assertEqual(page.locator("#batch-summary").inner_text(), "1 of 3 installed · 2 already present")
        self.assertTrue(page.locator("#batch-rejected").is_hidden())
        page.locator("#batch-result .close-dialog").click()
        page.click('[data-view="discover"][data-kind="map"]')
        page.locator(".card-check").first.check()
        self.assertFalse(page.locator("#archive-selected").is_visible())  # already archived
        self.assertEqual(page.locator("#mcc-delete-selected").inner_text(), "Delete 1 from MCC")
        page.locator(".card-check").nth(1).check()
        self.assertEqual(page.locator("#mcc-delete-selected").inner_text(), "Delete 2 from MCC")

    def seed_dated_maps(self):
        """Four archived maps: their names, dates in the file and archive dates each give another order; one has no date."""
        folder = self.mcc / "LocalFiles/profile-a/Halo3/Map"
        for path in folder.parent.parent.parent.rglob("*.mvar"):
            path.unlink()
        for entry in self.library.scan() and self.library.state()["entries"]:
            if entry["metadata"]["kind"] == "map":
                self.library.delete_entries([entry["id"]])
        for name, stamp, map_id in (("Delta", 1_700_000_000, 300), ("Alpha", 0, 470), ("Charlie", 1_600_000_000, 590), ("Bravo", 1_650_000_000, 0)):
            (folder / f"{name}.mvar").write_bytes(fixtures.sample(name, stamp=stamp, map_id=map_id))
        self.library.scan()
        self.library.archive_sources([source["id"] for source in self.library.sources.values() if source["metadata"]["kind"] == "map"])
        with self.library.db() as db:
            for month, name in enumerate(("Bravo", "Delta", "Alpha", "Charlie"), 1):
                db.execute("UPDATE entries SET archived_at = ? WHERE json_extract(metadata, '$.name') = ?", (f"2026-{month:02d}-01T12:00:00+00:00", name))

    def pick_version(self, entry_id):
        """Choose a version in the list of the dialog."""
        self.page.locator(f'.version-row[data-entry="{entry_id}"] label').click()

    def seed_versions(self, *versions, name="Outpost"):
        """A group of map variants from (name, day or None, designation, name of the origin or None); returns their IDs by name."""
        folder = self.mcc / "LocalFiles/profile-a/Halo3/Map"
        for title, day, _, _ in versions:
            (folder / f"{title}.mvar").write_bytes(fixtures.sample(title, stamp=0 if day is None else 1_700_000_000 + 86400 * day))
        names = {title for title, *_ in versions}
        chosen = [source["id"] for source in self.library.scan()["sources"] if source["metadata"]["name"] in names]
        self.library.archive_sources(chosen)
        ids = {entry["metadata"]["name"]: entry["id"] for entry in self.library.state()["entries"] if entry["metadata"]["name"] in names}
        self.group = self.library.change_versions("assign", entry_ids=list(ids.values()), name=name)["version_groups"][0]["id"]
        changes = {ids[title]: {"designation": ["", designation], "parent_id": [None, origin and ids[origin]]} for title, _, designation, origin in versions}
        self.library.change_versions("update", group_id=self.group, changes=changes)
        self.open_versions()
        return ids

    def open_versions(self):
        page = self.page
        page.reload()
        page.wait_for_selector(".card-open, .version-toggle")
        page.click('[data-view="library"][data-kind="map"]')
        if page.get_attribute(".version-toggle", "aria-expanded") == "false":
            page.click(".version-toggle")

    def timeline(self):
        """The timeline as {what stands on a version: (line, column)}, the solid and the dashed connections."""
        return self.page.evaluate("""() => {
            const points = [...document.querySelectorAll('.version-point')], xs = [...new Set(points.map(point => parseFloat(point.style.left)))].sort((a, b) => a - b);
            const at = points.map(point => [point.textContent, [Math.floor(parseFloat(point.style.top) / 28), xs.indexOf(parseFloat(point.style.left))]]);
            return [Object.fromEntries(at), document.querySelectorAll('.version-canvas .based').length, document.querySelectorAll('.version-canvas .sorted').length];
        }""")

    SKETCH = (("One", 1, "1", None), ("Two", 2, "2", None), ("Three", 3, "3", None), ("Four", 4, "4", None), ("Four b", 5, "4b", "Three"),
              ("Five b", 6, "5b", "Four b"), ("Five c", 7, "5c", "Five b"), ("Six c", 8, "6c", "Five b"), ("Six d", 9, "6d", "Six c"))

    def test_the_timeline_draws_forks_and_selects_cards(self):
        page = self.page
        page.set_viewport_size({"width": 1440, "height": 900})
        ids = self.seed_versions(*self.SKETCH)
        self.assertEqual(self.timeline(), [{"1": [0, 0], "2": [0, 1], "3": [0, 2], "4": [0, 3], "4b": [1, 3], "5b": [1, 4], "5c": [1, 5], "6c": [2, 5], "6d": [2, 6]}, 5, 3])
        self.assertEqual(page.locator(".version-member h3").all_inner_texts(), [name for name, *_ in self.SKETCH])
        self.assertLessEqual(page.locator(".version-tile").bounding_box()["height"], 120)  # as without the timeline
        point = lambda name: page.locator(f'.version-point[data-entry="{ids[name]}"]')
        point("Five b").click()
        point("Two").click()
        chosen = lambda: set(page.evaluate("[...selection]"))
        self.assertEqual(chosen(), {f"entry:{ids[name]}" for name in ("Five b", "Two")})
        self.assertTrue(self.card("Two").locator(".card-check").is_checked())
        self.assertEqual(page.evaluate("document.activeElement.dataset.entry"), ids["Two"])
        page.keyboard.press("Space")
        self.assertEqual(chosen(), {f"entry:{ids['Five b']}"})
        for key, name in (("ArrowRight", "Three"), ("ArrowDown", "Four b"), ("ArrowRight", "Five b"), ("ArrowDown", "Six c"), ("ArrowDown", "Six c"), ("ArrowUp", "Five c"),
                          ("Home", "One"), ("ArrowLeft", "One"), ("End", "Six d")):
            page.keyboard.press(key)
            self.assertEqual(page.evaluate("document.activeElement.dataset.entry"), ids[name], key)
        self.assertEqual(page.locator('button.version-point[tabindex="0"]').count(), 1)
        page.keyboard.press("Enter")
        page.wait_for_selector("#detail-dialog[open]")
        self.assertIn("Six d", page.locator("#detail-dialog .detail-hero h2").inner_text())
        page.locator("#detail-dialog .close-dialog").first.click()
        # What a filter hides stays as a pale version that does nothing, with its place and its connections.
        page.fill("#search", "Six")
        self.assertEqual(self.timeline()[0]["6d"], [2, 6])
        self.assertEqual((page.locator("button.version-point").all_inner_texts(), page.locator("span.version-point").count()), (["6c", "6d"], 7))
        self.assertIn("Currently hidden", page.locator("span.version-point", has_text="5b").get_attribute("title"))
        page.fill("#search", "")
        page.click(".version-toggle")
        self.assertEqual(page.locator(".version-line").count(), 0)

    def test_an_origin_stands_before_what_is_based_on_it_and_no_date_makes_no_order(self):
        page = self.page
        ids = self.seed_versions(("Resaved", 9, "", None), ("Early", 2, "", "Resaved"), ("Middle", 5, "", None), ("Undated", None, "", None), ("Copy", None, "", "Middle"))
        cards = lambda: page.locator(".version-member h3").all_inner_texts()
        self.assertEqual(cards(), ["Undated", "Resaved", "Early", "Middle", "Copy"])
        # Undated stands first and unconnected; solid from Resaved to Early and from Middle to Copy, dashed only from Early to Middle.
        self.assertEqual(self.timeline(), [{str(number): [0, number - 1] for number in range(1, 6)}, 2, 1])
        self.assertIn("No date", page.locator(".version-point").first.get_attribute("title"))
        library = self.library
        library.change_versions("update", group_id=self.group, changes={}, order=[None, [ids[name] for name in ("Middle", "Copy", "Undated", "Resaved", "Early")]])
        (self.mcc / "LocalFiles/profile-a/Halo3/Map/Late.mvar").write_bytes(fixtures.sample("Late", stamp=1_600_000_000))
        library.archive_sources([source["id"] for source in library.scan()["sources"] if source["metadata"]["name"] == "Late"])
        late = next(entry["id"] for entry in library.state()["entries"] if entry["metadata"]["name"] == "Late")
        library.change_versions("assign", entry_ids=[late], group_id=self.group)
        self.open_versions()
        self.assertEqual(cards(), ["Middle", "Copy", "Undated", "Resaved", "Early", "Late"])  # what joins later is the newest
        self.assertEqual(self.timeline()[1:], [2, 3])  # by hand every place counts, also without a date
        # Two more join with older dates, together: by date among themselves, and none moves one that was there.
        for name, stamp in (("Oldest", 1_400_000_000), ("Older", 1_500_000_000)):
            (self.mcc / f"LocalFiles/profile-a/Halo3/Map/{name}.mvar").write_bytes(fixtures.sample(name, stamp=stamp))
        library.archive_sources([source["id"] for source in library.scan()["sources"] if source["metadata"]["name"] in ("Older", "Oldest")])
        self.open_versions()
        for name in ("Older", "Oldest"):
            self.card(name).locator(".card-check").check()
        page.click("#group-selected")
        page.select_option("#group-target", self.group)
        page.click("#group-form .primary")
        page.wait_for_selector("#group-dialog", state="hidden")
        self.assertEqual(cards(), ["Middle", "Copy", "Undated", "Resaved", "Early", "Late", "Oldest", "Older"])

    def test_a_long_timeline_opens_where_its_cards_begin(self):
        page = self.page
        ids = self.seed_versions(*[(f"Hangar {number:02d}", number, "", None) for number in range(1, 25)])
        seen = lambda number: page.locator(f'.version-point[data-entry="{ids[f"Hangar {number:02d}"]}"]').evaluate("""point => {
            const own = point.getBoundingClientRect(), track = point.closest('.version-track').getBoundingClientRect();
            return own.left >= track.left - 1 && own.right <= track.right + 1; }""")
        for order, first, last in (("oldest", 1, 24), ("newest", 24, 1)):
            self.library.save_settings({"version_cards": order})
            for width in (1440, 390):
                page.set_viewport_size({"width": width, "height": 900})
                self.open_versions()
                self.assertEqual((seen(first), seen(last)), (True, False), (order, width))
                self.assertEqual(page.locator(".version-member h3").first.inner_text(), f"Hangar {first:02d}")
                page.fill("#search", "Hangar 1")  # ten hits in the middle: the one whose card is the first
                self.assertTrue(seen(10 if order == "oldest" else 19), (order, width))
                page.fill("#search", "")
        self.library.save_settings({"version_cards": "oldest"})
        page.set_viewport_size({"width": 1440, "height": 900})
        self.open_versions()
        page.evaluate("key => { selection.add(key); lineScroll.clear(); render(); }", f"entry:{ids['Hangar 20']}")
        self.assertTrue(seen(20))  # a chosen one comes first

    def test_a_tap_leaves_no_frame_behind(self):
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", None))
        context = self.page.context.browser.new_context(has_touch=True, viewport={"width": 1100, "height": 900})
        self.addCleanup(context.close)
        page = context.new_page()
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.url) else route.abort())
        page.goto(self.url)
        page.wait_for_selector(".card-open, .version-toggle")
        page.click('[data-view="library"][data-kind="map"]')
        page.locator(".version-toggle").tap()
        for chosen in (1, 0):
            page.locator(f'.version-point[data-entry="{ids["Two"]}"]').tap()
            page.wait_for_function("count => selection.size === count", arg=chosen)
            page.wait_for_timeout(200)
            self.assertEqual(page.locator(".card.pointed").count(), 0, chosen)

    def test_a_long_timeline_scrolls_on_its_own(self):
        page = self.page
        self.library.save_settings({"version_cards": "newest"})  # so it opens at the right end
        ids = self.seed_versions(*[(f"Hangar {number:02d}", number, "", None) for number in range(1, 25)])
        text = lambda: page.locator(".version-range").inner_text()
        track = page.locator(".version-track")
        for width in (1440, 390):
            page.set_viewport_size({"width": width, "height": 900})
            page.evaluate("lineScroll.clear(); render()")
            self.assertRegex(text(), r"^\d+\u201324 of 24$")
            self.assertTrue(page.is_disabled(".version-move.newer"))
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width)
            page.click(".version-move.older")
            page.wait_for_function("!document.querySelector('.version-move.newer').disabled")
            page.wait_for_function("before => document.querySelector('.version-range').textContent !== before", arg="24 of 24")
            # Selecting draws the page anew: the timeline stays where it is.
            page.wait_for_timeout(500)
            before = track.evaluate("track => track.scrollLeft")
            inside = track.evaluate("track => [...track.querySelectorAll('.version-point')].find(point => point.offsetLeft > track.scrollLeft + 40).dataset.entry")
            page.locator(f'.version-point[data-entry="{inside}"]').click()
            self.assertAlmostEqual(track.evaluate("track => track.scrollLeft"), before, delta=2)
            self.assertEqual(page.evaluate("selection.size"), 1)
            page.keyboard.press("Home")
            page.wait_for_function("document.querySelector('.version-move.older').disabled")
            self.assertRegex(text(), "^1\u2013")
            page.evaluate("selection.clear(); render()")
        # The newest one may branch off far to the left: opening shows it, and selecting another one moves nothing.
        origin = {"parent_id": [None, ids["Hangar 02"]]}
        self.library.change_versions("update", group_id=self.group, changes={ids["Hangar 24"]: origin, ids["Hangar 03"]: origin})
        for width in (390, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            self.open_versions()
            self.assertTrue(page.is_enabled(".version-move.newer"))
            self.assertTrue(page.locator(f'.version-point[data-entry="{ids["Hangar 24"]}"]').evaluate("""point => {
                const own = point.getBoundingClientRect(), track = point.closest('.version-track').getBoundingClientRect();
                return own.left >= track.left && own.right <= track.right;
            }"""), width)
            before = track.evaluate("track => track.scrollLeft")
            page.locator(f'.version-point[data-entry="{ids["Hangar 03"]}"]').click()
            self.assertAlmostEqual(track.evaluate("track => track.scrollLeft"), before, delta=2)

    def test_old_windows_delete_and_overwrite_nothing_that_changed(self):
        page, library = self.page, self.library
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", None), ("Three", 3, "", None))
        toast = lambda text: page.wait_for_function("text => document.querySelector('#toast').textContent.includes(text)", arg=text)
        # A group: dissolving and removing count what the dialog opened with.
        page.click(".manage-versions")
        library.change_versions("update", group_id=self.group, changes={ids["One"]: {"designation": ["", "v1"]}})
        self.pick_version(ids["One"])
        for button in ("#dissolve-versions", "#remove-version"):
            page.click(button)
            page.click("#ask-ok")
            page.wait_for_selector("#version-form .form-error:not([hidden])")
            self.assertEqual(len(library.state()["version_groups"][0]["members"]), 3)
        self.pick_version(ids["Two"])
        page.click("#remove-version")  # this one is as it was shown
        page.click("#ask-ok")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertEqual(len(library.state()["version_groups"][0]["members"]), 2)
        # A folder: deleting and saving.
        folder = library.create_folder("map", "Forts", "old")["folder_id"]
        self.open_versions()
        page.locator(".folder-open").click()
        page.click("#delete-folder")
        library.edit_folder(folder, "Forts", "written meanwhile")
        page.click("#ask-ok")
        toast("Nothing was deleted")
        self.assertIn("written meanwhile", page.inner_text("#folder-description"))  # shown as it is now
        page.click("#edit-folder")
        page.fill("#folder-form [name=name]", "Castles")
        library.edit_folder(folder, "Forts", "once more")
        page.click("#folder-form .primary")
        page.wait_for_selector("#folder-form .form-error:not([hidden])")
        self.assertIn("Nothing was saved", page.inner_text("#folder-form .form-error"))
        page.click("#folder-dialog .close-dialog")
        page.wait_for_function("document.querySelector('#folder-description').textContent === 'once more'")
        self.assertEqual([(item["name"], item["description"]) for item in library.state()["folders"]], [("Forts", "once more")])
        self.open_versions()
        page.locator(".folder-open").click()
        page.click("#edit-folder")
        page.fill("#folder-form [name=name]", "Castles")
        page.click("#folder-form .primary")
        page.wait_for_selector("#folder-dialog", state="hidden")
        page.click("#delete-folder")
        page.click("#ask-ok")
        page.wait_for_function("!state.folders.length")
        # A label: deleting and renaming.
        label = library.label_entries([ids["One"]], [], [], "Friday")["labels"][0]["id"]
        for deleting in (True, False):
            self.open_versions()
            page.select_option("#label-filter", label)
            page.click("#label-edit")
            name = f"Meanwhile {deleting}"
            library.edit_label(label, name)
            if deleting:
                page.click("#label-edit-delete")
                page.click("#ask-ok")
            else:
                page.fill("#label-edit-form [name=name]", "Sunday")
                page.click("#label-edit-form .primary")
            page.wait_for_selector("#label-edit-form .form-error:not([hidden])")
            self.assertIn("Nothing was deleted" if deleting else "Nothing was saved", page.inner_text("#label-edit-form .form-error"))
            self.assertEqual(library.state()["labels"][0]["name"], name)
            page.wait_for_function("name => state.labels[0].name === name", arg=name)  # shown as it is now
            page.locator("#label-edit-dialog .close-dialog").first.click()

    def held(self, name):
        """From now on this call of the library waits for the returned event; the page stays usable meanwhile. Also returns
        what to call until it has begun: a request goes through this thread (page.route), so waiting must not stop it."""
        real, waiting, go = getattr(self.library, name), threading.Event(), threading.Event()

        def later(*args, **values):
            waiting.set()
            go.wait(10)
            return real(*args, **values)
        patcher = mock.patch.object(self.library, name, later)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(go.set)

        def begun():
            end = time.monotonic() + 20
            while not waiting.is_set() and time.monotonic() < end:
                self.page.wait_for_timeout(10)
            self.assertTrue(waiting.is_set(), name)
        return begun, go

    def test_nothing_can_be_typed_into_a_window_while_it_saves(self):
        page, library = self.page, self.library
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", None))
        folder = library.create_folder("map", "Forts")["folder_id"]
        self.open_versions()

        def save(form, field, call, first="kept"):
            begun, go = self.held(call)
            page.fill(f"{form} {field}", first)
            page.keyboard.press("Enter")
            begun()
            page.keyboard.type(" and lost")
            page.locator(f"{form} {field}").evaluate("field => field.focus()")
            page.keyboard.type(" and lost")
            self.assertEqual(page.input_value(f"{form} {field}"), first)
            go.set()
            page.wait_for_function("!document.body.classList.contains('busy')")
        page.locator(".folder-open").click()
        page.click("#edit-folder")
        save("#folder-form", "[name=description]", "edit_folder")
        self.assertEqual((page.is_visible("#folder-dialog"), library.state()["folders"][0]["description"]), (False, "kept"))
        self.open_versions()
        page.click(".manage-versions")
        save("#version-form", "#version-designation", "change_versions")
        self.assertFalse(page.is_visible("#version-dialog"))
        self.assertEqual(sorted(member["designation"] for member in library.state()["version_groups"][0]["members"]), ["", "kept"])
        page.evaluate("id => openLabelDialog(items().filter(item => item.entry.id === id))", ids["One"])
        save("#label-form", "[name=name]", "label_entries")
        self.assertEqual((page.is_visible("#label-dialog"), [label["name"] for label in library.state()["labels"]]), (False, ["kept"]))
        page.click("#settings-button")
        page.click("#tab-mcc")
        root = library.config["mcc_root"]
        save("#settings-form", "[name=mcc_root]", "save_settings", root + "\\")
        self.assertFalse(page.is_visible("#settings-dialog"))
        # Refused: the window stays, and so does the place where one was typing.
        library.create_folder("map", "Castles")
        self.open_versions()
        page.locator(".folder-open", has_text="Forts").click()
        page.click("#edit-folder")
        save("#folder-form", "[name=name]", "edit_folder", "Castles")
        page.wait_for_selector("#folder-form .form-error:not([hidden])")
        self.assertEqual(page.evaluate("document.activeElement.name"), "name")
        page.keyboard.press("End")
        page.keyboard.type(" 2")
        page.keyboard.press("Enter")
        page.wait_for_selector("#folder-dialog", state="hidden")
        self.assertEqual({item["name"] for item in library.state()["folders"]}, {"Castles", "Castles 2"})
        self.assertIn(folder, [item["id"] for item in library.state()["folders"]])

    def test_an_origin_is_turned_around_in_an_order_by_hand(self):
        page, library = self.page, self.library
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", "One"), ("Three", 3, "", None))
        names = {entry_id: name for name, entry_id in ids.items()}
        stored = lambda: [(names[member["entry_id"]], names.get(member["parent_id"])) for member in sorted(library.state()["version_groups"][0]["members"], key=lambda member: member["position"])]
        library.change_versions("update", group_id=self.group, changes={}, order=[None, [ids[name] for name in ("One", "Two", "Three")]])

        def turn(*origins):
            """Choose these origins one after the other, save, and compare what is stored with what the window showed."""
            self.open_versions()
            page.click(".manage-versions")
            for name, origin in origins:
                self.pick_version(ids[name])
                page.select_option("#version-parent", ids[origin] if origin else "")
            listed = [names[entry_id] for entry_id in page.locator(".version-row").evaluate_all("rows => rows.map(row => row.dataset.entry)")]
            page.click("#version-form .primary")
            page.wait_for_function("!document.body.classList.contains('busy')")
            self.assertEqual((page.is_visible("#version-dialog"), page.inner_text("#version-form .form-error") if page.is_visible("#version-form .form-error") else ""), (False, ""))
            self.assertEqual([name for name, _ in stored()], listed[::-1])
        turn(("One", "Two"), ("Two", None))  # a loop in between
        self.assertEqual(stored(), [("Two", None), ("One", "Two"), ("Three", None)])
        turn(("One", None), ("Two", "One"))  # and back without one
        self.assertEqual(stored(), [("One", None), ("Two", "One"), ("Three", None)])
        turn(("Three", "Two"))
        turn(("One", "Three"), ("Two", None), ("Three", "Two"))
        self.assertEqual(stored(), [("Two", None), ("Three", "Two"), ("One", "Three")])
        turn(("Two", "One"), ("Three", None), ("Two", None), ("Three", "Two"))  # there and back again: nothing is changed

    def test_a_window_stays_open_while_it_saves(self):
        page, library = self.page, self.library
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", None))
        library.create_folder("map", "Forts")
        library.label_entries([ids["One"]], name="Night", as_list=True)
        library.label_entries([ids["Two"]], name="Day", as_list=True)

        def save(name, call, button=".primary"):
            """Save, and meanwhile try everything that closes a window."""
            dialog, (begun, go) = f"#{name}-dialog", self.held(call)
            page.click(f"#{name}-form {button}")
            begun()
            for _ in range(3):  # a browser lets a page refuse it only once in a row
                page.keyboard.press("Escape")
            page.locator(f"{dialog} > .close-dialog").click(force=True)
            page.mouse.click(4, 4)  # beside the window
            page.keyboard.press("Escape")
            self.assertEqual(page.evaluate("[...document.querySelectorAll('dialog[open]')].map(open => open.id)"), [f"{name}-dialog"])
            go.set()
            page.wait_for_function("!document.body.classList.contains('busy')")

        def refused(name):
            page.wait_for_selector(f"#{name}-form .form-error:not([hidden])")
            page.keyboard.press("Escape")  # now it closes again
            page.wait_for_selector(f"#{name}-dialog", state="hidden", timeout=3000)
        self.open_versions()
        page.locator(".folder-open").click()
        page.click("#edit-folder")
        library.create_folder("map", "Castles")
        page.fill("#folder-form [name=name]", "Castles")
        save("folder", "edit_folder")
        refused("folder")
        page.evaluate("id => openLabelDialog(items().filter(item => item.entry.id === id))", ids["One"])
        page.fill("#label-form [name=name]", "x" * 80)
        with mock.patch.object(library, "label_entries", side_effect=fixtures.LibraryError("label_name")):
            save("label", "label_entries")
        refused("label")
        page.click("#settings-button")
        page.click("#tab-mcc")
        page.fill("#settings-form [name=archive_root]", str(Path(library.config["mcc_root"]) / "inside"))
        save("settings", "save_settings", "#settings-actions .primary")
        self.assertIn("inside", page.input_value("#settings-form [name=archive_root]"))
        refused("settings")
        self.open_versions()
        page.click(".manage-versions")
        page.fill("#version-designation", "v7")
        save("version", "change_versions")  # accepted: it closes, and no question about a draft is left
        self.assertEqual(page.locator("dialog[open]").count(), 0)
        self.assertIn("v7", [member["designation"] for member in library.state()["version_groups"][0]["members"]])
        page.evaluate("ids => { selection = new Set(ids.map(id => `entry:${id}`)); render(); openGroupDialog(); }", list(ids.values()))
        page.fill("#group-name", "Twins")
        page.check("#group-confirm")
        save("group", "change_versions")
        self.assertEqual((page.locator("dialog[open]").count(), [group["name"] for group in library.state()["version_groups"]]), (0, ["Twins"]))

    def test_a_list_window_stays_as_it_is_while_it_works(self):
        self.seed_lists()
        page, library = self.page, self.library
        lists = {label["name"]: label["id"] for label in library.state()["labels"] if label["as_list"]}
        page.select_option("#label-filter", lists["List B"])
        page.click("#list-switch")
        page.select_option("#list-form [name=list_from]", lists["List A"])
        page.wait_for_selector("#list-go:not([hidden])")
        library.edit_label(lists["List A"], "Renamed A")  # so the first click brings only a new preview
        begun, go = self.held("apply_list")
        page.click("#list-go")
        begun()
        for _ in range(3):
            page.keyboard.press("Escape")
        page.locator("#list-dialog > .close-dialog").click(force=True)
        self.assertTrue(page.is_visible("#list-dialog"))
        self.assertTrue(page.locator("#list-form [name=list_from]").evaluate("field => Boolean(field.closest('[inert]'))"))
        go.set()
        page.wait_for_function("!document.body.classList.contains('busy')")
        options = page.locator("#list-form [name=list_from] option").evaluate_all("options => Object.fromEntries(options.map(option => [option.value, option.textContent]))")
        self.assertEqual({key: options[key] for key in options if key}, {lists["List A"]: "Renamed A", lists["best maps"]: "best maps", lists["fourth"]: "fourth"})

    def test_a_picture_goes_only_into_the_details_in_front(self):
        page, library = self.page, self.library
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", "One"))
        give = """([kind, target]) => {
            const canvas = document.createElement('canvas'), transfer = new DataTransfer();
            canvas.width = canvas.height = 8;
            const bytes = Uint8Array.from(atob(canvas.toDataURL('image/png').split(',')[1]), letter => letter.charCodeAt(0));
            transfer.items.add(new File([bytes], 'shot.png', {type: 'image/png'}));
            const box = document.querySelector('#detail-dialog').getBoundingClientRect();
            const values = {bubbles: true, cancelable: true, clientX: box.left + 50, clientY: box.top + 50};
            const event = kind === 'paste' ? new ClipboardEvent(kind, {...values, clipboardData: transfer}) : new DragEvent(kind, {...values, dataTransfer: transfer});
            document.querySelector(target).dispatchEvent(event);
            return uploads.queue.length + Boolean(uploads.current);
        }"""
        shots = lambda: {entry["id"]: len(entry["screenshots"]) for entry in library.state()["entries"] if entry["id"] in ids.values()}
        page.locator(f'.version-member[data-key="entry:{ids["One"]}"] .card-open, [data-key="entry:{ids["One"]}"].card-open').first.click()
        page.click("#edit-version")
        self.pick_version(ids["Two"])
        page.focus("#version-designation")
        self.assertEqual([page.evaluate(give, ["paste", "#version-designation"]), page.evaluate(give, ["drop", "#version-dialog"]), page.evaluate(give, ["drop", "#detail-dialog"])], [0, 0, 0])
        page.keyboard.press("Escape")
        page.wait_for_selector("#version-dialog", state="hidden")
        for over, opened in (("#ask-dialog", "() => { ask('Sure?'); }"), ("#label-dialog", "() => openLabelDialog([currentItem()])"),
                             ("#lightbox", "() => openLightbox([{id: 'none', filename: 'none.png'}], 0)")):
            page.evaluate(opened)
            self.assertEqual([page.evaluate(give, [kind, target]) for kind, target in (("paste", over), ("drop", over), ("drop", "#detail-dialog"))], [0, 0, 0], over)
            page.evaluate("over => document.querySelector(over).close()", over)
        self.assertEqual(set(shots().values()), {0})
        for count, kind in enumerate(("paste", "drop"), 1):  # in front again
            self.assertEqual(page.evaluate(give, [kind, "#detail-dialog"]), 1)
            page.wait_for_function("!uploads.current && !uploads.queue.length")
            self.assertEqual(shots(), {ids["One"]: count, ids["Two"]: 0})

    def drop_file(self, x, y):
        """A real file dropped at this point, as from the Explorer: the browser itself decides what lies there."""
        picture = self.root / "dropped.png"
        picture.write_bytes(fixtures.PNG)
        session = self.page.context.new_cdp_session(self.page)
        for kind in ("dragEnter", "dragOver", "drop"):
            session.send("Input.dispatchDragEvent", {"type": kind, "x": x, "y": y, "data": {"items": [], "files": [str(picture)], "dragOperationsMask": 1}})
        session.detach()
        self.page.wait_for_function("!uploads.current && !uploads.queue.length")

    def test_a_file_is_taken_only_inside_the_visible_details(self):
        page, library = self.page, self.library
        page.click('[data-view="library"][data-kind="map"]')
        shots = lambda: sum(len(entry["screenshots"]) for entry in library.state()["entries"])
        self.drop_file(700, 500)  # no details open: nothing happens, and the page stays
        page.locator(".card-open").first.click()
        page.wait_for_selector("#detail-dialog[open]")
        box = page.locator("#detail-dialog").bounding_box()
        for x, y in ((box["x"] - 20, 500), (box["x"] / 2, 300), (box["x"] + 40, box["y"] / 2)):
            self.drop_file(x, y)
            self.assertEqual((shots(), page.locator("#detail-dialog.dragover").count(), page.url.rstrip("/")), (0, 0, self.url), (x, y))
        self.drop_file(box["x"] + 60, box["y"] + 200)
        self.assertEqual(shots(), 1)
        page.evaluate("() => { ask('Sure?'); }")
        self.drop_file(box["x"] + 60, box["y"] + 200)  # another window lies over it
        self.assertEqual((shots(), page.url.rstrip("/")), (1, self.url))

    def test_the_question_before_deleting_from_mcc_belongs_to_the_details_it_was_asked_in(self):
        page, library = self.page, self.library
        folder = self.mcc / "LocalFiles/profile-a/Halo3/Map"
        for name in ("Gamma", "Delta"):
            (folder / f"{name}.mvar").write_bytes(fixtures.sample(name))
        library.scan()
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="discover"][data-kind="map"]')
        leave = {"closed": lambda: page.keyboard.press("Escape"),
                 "changed": lambda: (page.keyboard.press("Escape"), self.card("Delta").locator(".card-open").click()),
                 "opened again": lambda: (page.keyboard.press("Escape"), self.card("Gamma").locator(".card-open").click())}
        for how, leaving in leave.items():
            self.card("Gamma").locator(".card-open").click()
            begun, go = self.held("unarchived")
            page.click("#mcc-delete")
            begun()
            leaving()
            go.set()
            page.wait_for_function("!document.body.classList.contains('busy')")
            page.wait_for_timeout(100)
            self.assertFalse(page.is_visible("#ask-dialog"), how)
            if page.is_visible("#detail-dialog"):
                page.keyboard.press("Escape")
        # Stayed: the question names the variant, also with several places.
        self.card("Gamma").locator(".card-open").click()
        page.click("#mcc-delete")
        page.wait_for_selector("#ask-dialog[open]")
        self.assertEqual(page.inner_text("#ask-title"), "Gamma · Halo 3")
        page.click("#ask-ok")
        page.wait_for_selector("#ask-dialog", state="hidden")
        page.wait_for_function("!state.sources.some(source => source.metadata.name === 'Gamma')")
        self.assertTrue((folder / "Delta.mvar").is_file())
        temporary = self.mcc / "Temporary/UserContent/Halo3/Map"
        temporary.mkdir(parents=True, exist_ok=True)
        shutil.copy(folder / "Delta.mvar", temporary / "asq0000000000000001.mvar")
        library.scan()
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="discover"][data-kind="map"]')
        self.card("Delta").locator(".card-open").click()
        page.click("#mcc-delete")
        page.wait_for_selector("#delete-dialog[open]")
        self.assertEqual(page.inner_text("#delete-dialog h2"), "Delta · Halo 3")

    def later(self, path):
        """The service does what is asked here, but its answer waits until the returned function is called."""
        waiting = []

        def hold(route):
            waiting.append((route, route.fetch()))
        self.page.route(path, hold)

        def answer():
            self.page.unroute(path)
            for route, response in waiting:
                route.fulfill(response=response)
        return waiting, answer

    def test_an_answer_that_comes_late_brings_nothing_old_back(self):
        page, library = self.page, self.library
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", "One"))
        entry = lambda: next(entry for entry in library.state()["entries"] if entry["id"] == ids["One"])
        page.evaluate("id => openDetail(`entry:${id}`)", ids["One"])
        save = lambda text: (page.fill("#edit-form [name=notes]", text), page.click("#edit-form .button.primary"),
                             page.wait_for_function("!document.body.classList.contains('busy')"))
        add = lambda: page.locator("#image-input").set_input_files([{"name": "shot.png", "mimeType": "image/png", "buffer": fixtures.PNG}])
        # The picture's answer after a note and a version name were saved.
        waiting, answer = self.later("**/api/screenshot/upload?*")
        add()
        self.wait_for_requests(waiting, 1)
        save("first note")
        page.click("#edit-version")
        page.fill("#version-designation", "v7")
        page.click("#version-form .primary")
        page.wait_for_selector("#version-dialog", state="hidden")
        answer()
        page.wait_for_function("!uploads.current")
        self.assertEqual((page.input_value("#edit-form [name=notes]"), page.locator("#detail-content .shot").count()), ("first note", 1))
        save("second note")
        self.assertEqual((entry()["notes"], page.is_visible("#edit-form .form-error")), ("second note", False))
        page.click("#edit-version")
        self.assertEqual(page.input_value("#version-designation"), "v7")
        page.fill("#version-designation", "v8")
        page.click("#version-form .primary")
        page.wait_for_selector("#version-dialog", state="hidden")
        # And the other way round: the note's answer after a second picture.
        waiting, answer = self.later("**/api/entry")
        page.fill("#edit-form [name=notes]", "third note")
        page.click("#edit-form .button.primary")
        self.wait_for_requests(waiting, 1)
        add()
        page.wait_for_function("!uploads.current && document.querySelectorAll('#detail-content .shot').length === 2")
        answer()
        page.wait_for_function("!document.body.classList.contains('busy')")
        self.assertEqual((page.locator("#detail-content .shot").count(), entry()["notes"]), (2, "third note"))
        save("fourth note")
        self.assertEqual(entry()["notes"], "fourth note")
        waiting, answer = self.later("**/api/versions")
        page.click("#edit-version")
        page.fill("#version-designation", "v9")
        page.click("#version-form .primary")
        self.wait_for_requests(waiting, 1)
        page.evaluate("name => { const add = new DataTransfer(); add.items.add(new File([Uint8Array.from(atob(name), letter => letter.charCodeAt(0))], 'shot.png', {type: 'image/png'})); queueImages(openEntry(), [...add.files]); }",
                      base64.b64encode(fixtures.PNG).decode())
        page.wait_for_function("!uploads.current && document.querySelectorAll('#detail-content .shot').length === 3")
        answer()
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertEqual((page.locator("#detail-content .shot").count(), page.inner_text("#edit-version")), (3, "Outpost · v9"))

    def test_states_are_numbered_in_the_order_they_were_read(self):
        first, second = self.library.state(), self.library.scan()
        self.assertEqual(first["service"], second["service"])
        self.assertLess(first["number"], second["number"])
        self.library.save_settings({"archive_root": str(self.archives[1])})  # goes on counting in another library
        third = self.library.state()
        self.assertEqual((third["service"], third["number"] > second["number"]), (first["service"], True))
        refused = "older => { const shown = state; take({...shown, ...older}); return state === shown; }"
        self.page.evaluate("() => { state = {...state, number: 50}; }")
        old = first["service"]
        for values, expected in (({"number": 49}, True), ({"number": 50}, False), ({"number": 51}, False), ({"number": 1, "service": "started again"}, False),
                                 ({"number": 99, "service": old}, True), ({"number": 2}, False), ({"number": 1}, True)):
            self.assertEqual(self.page.evaluate(refused, values), expected, values)

    def test_a_window_opened_again_at_once_keeps_what_it_opened_with(self):
        page, library = self.page, self.library
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", None))
        folder = library.create_folder("map", "Forts")["folder_id"]
        self.open_versions()
        # The browser tells of the closing only later, when the next one is open already.
        page.evaluate("id => openDetail(`entry:${id}`)", ids["Two"])
        page.evaluate("id => { document.querySelector('#detail-dialog').close(); openDetail(`entry:${id}`); }", ids["One"])
        page.wait_for_timeout(100)
        self.assertEqual(page.evaluate("detailKey"), f"entry:{ids['One']}")
        for text in ("one", "two"):
            page.fill("#edit-form [name=notes]", text)
            page.click("#edit-form .button.primary")
            page.wait_for_function("!document.body.classList.contains('busy')")
            self.assertEqual(next(entry for entry in library.state()["entries"] if entry["id"] == ids["One"])["notes"], text)
        page.keyboard.press("Escape")
        page.wait_for_function("detailKey === null")  # closed for good
        page.evaluate("""id => { const forts = state.folders.find(item => item.id === id), dialog = document.querySelector('#folder-dialog');
            openFolderDialog(forts); dialog.close(); openFolderDialog(forts); }""", folder)
        page.wait_for_timeout(100)
        page.fill("#folder-form [name=name]", "Castles")
        page.click("#folder-form .primary")
        page.wait_for_selector("#folder-dialog", state="hidden")
        self.assertEqual([(item["id"], item["name"]) for item in library.state()["folders"]], [(folder, "Castles")])
        page.evaluate("id => { const dialog = document.querySelector('#share-dialog'), chosen = new Set([id]); openSharing('export', chosen); dialog.close(); openSharing('export', chosen); }", ids["One"])
        page.click("#export-create")
        page.wait_for_selector("#export-data:not([hidden])")

    def test_escape_reaches_only_the_window_in_front(self):
        page, library = self.page, self.library
        self.seed_versions(("One", 1, "", None), ("Two", 2, "", None))
        opened = lambda: page.evaluate("[...document.querySelectorAll('dialog[open]')].map(dialog => dialog.id).sort()")
        result = "() => showBatchResult({results: [{status: 'installed', name: 'One'}]})"
        page.click(".manage-versions")
        page.fill("#version-designation", "typed")
        page.evaluate(result)
        page.keyboard.press("Escape")
        self.assertEqual(opened(), ["version-dialog"])
        begun, go = self.held("change_versions")
        page.click("#version-form .primary")
        begun()
        page.evaluate(result)  # over a window that saves
        page.keyboard.press("Escape")
        self.assertEqual(opened(), ["version-dialog"])
        page.keyboard.press("Escape")
        self.assertEqual(opened(), ["version-dialog"])
        go.set()
        page.wait_for_selector("#version-dialog", state="hidden")
        page.click("#settings-button")
        page.click("#tab-mcc")
        page.fill("#settings-form [name=mcc_root]", "typed")
        page.evaluate(result)
        page.keyboard.press("Escape")
        self.assertEqual((opened(), page.input_value("#settings-form [name=mcc_root]")), (["settings-dialog"], "typed"))
        page.keyboard.press("Escape")
        self.assertEqual(opened(), [])

    def test_escape_folds_an_open_choice_before_it_closes_the_window(self):
        page = self.page
        self.seed_versions(("One", 1, "", None), ("Two", 2, "", None))
        for opening, choice, dialog in ((".manage-versions", "#version-parent", "#version-dialog"), ("#settings-button", "#settings-form [name=profile]", "#settings-dialog")):
            page.click(opening)
            if dialog == "#settings-dialog":
                page.click("#tab-mcc")
            page.locator(choice).focus()
            page.keyboard.press("Alt+ArrowDown")
            page.wait_for_function("choice => document.querySelector(choice).matches(':open')", arg=choice, timeout=3000)
            page.keyboard.press("Escape")
            page.wait_for_function("choice => !document.querySelector(choice).matches(':open')", arg=choice, timeout=3000)
            self.assertTrue(page.is_visible(dialog))
            page.keyboard.press("Escape")
            page.wait_for_selector(dialog, state="hidden", timeout=3000)

    def test_the_way_an_origin_is_turned_around_does_not_matter(self):
        page, library = self.page, self.library
        ids = self.seed_versions(("A", 1, "", None), ("B", 3, "", "A"), ("C", 2, "", None), ("D", 4, "", None))
        names, start = {entry_id: name for name, entry_id in ids.items()}, [ids[name] for name in "ACBD"]
        library.change_versions("update", group_id=self.group, changes={}, order=[None, start])
        listed = lambda: "".join(names[entry_id] for entry_id in page.locator(".version-row").evaluate_all("rows => rows.map(row => row.dataset.entry)"))[::-1]

        def choose(name, origin):
            self.pick_version(ids[name])
            page.select_option("#version-parent", ids[origin] if origin else "")
        for steps in ((("A", "B"), ("B", None)), (("B", None), ("A", "B"))):
            self.open_versions()
            page.click(".manage-versions")
            self.assertEqual(listed(), "ACBD")
            for step in steps:
                choose(*step)
            self.assertEqual(listed(), "CBAD", steps)  # A goes behind its new origin, C and D stay as they were to each other
            page.click("#version-form .primary")
            page.wait_for_selector("#version-dialog", state="hidden")
            group = library.state()["version_groups"][0]
            self.assertEqual("".join(names[member["entry_id"]] for member in sorted(group["members"], key=lambda member: member["position"])), "CBAD")
            library.change_versions("update", group_id=self.group, changes={ids["A"]: {"parent_id": [ids["B"], None]}, ids["B"]: {"parent_id": [None, ids["A"]]}},
                                    order=[[ids[name] for name in "CBAD"], start])
        self.open_versions()
        page.click(".manage-versions")
        for step in (("A", "B"), ("B", None), ("A", None), ("B", "A")):  # and all the way back
            choose(*step)
        self.assertEqual(listed(), "ACBD")
        page.keyboard.press("Escape")
        page.wait_for_selector("#version-dialog", state="hidden", timeout=3000)  # nothing is left to discard

    def test_the_note_about_a_loop_goes_when_the_loop_is_gone(self):
        page = self.page
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", "One"), ("Three", 3, "", "Two"))
        page.click(".manage-versions")
        self.pick_version(ids["One"])
        page.select_option("#version-parent", ids["Three"])
        page.click("#version-form .primary")
        page.wait_for_selector("#version-form .form-error:not([hidden])")
        self.pick_version(ids["One"])
        page.select_option("#version-parent", ids["Two"])  # still one
        self.assertTrue(page.is_visible("#version-form .form-error"))
        self.pick_version(ids["Two"])
        page.select_option("#version-parent", "")
        self.assertFalse(page.is_visible("#version-form .form-error"))
        page.click("#version-form .primary")
        page.wait_for_selector("#version-dialog", state="hidden")

    def test_a_lost_answer_leaves_a_version_window_that_can_go_on(self):
        page, library = self.page, self.library
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", None))
        name = lambda: next(member["designation"] for member in library.state()["version_groups"][0]["members"] if member["entry_id"] == ids["One"])
        posted = []

        def lose(stored, reachable):
            """The next save is done or not, and its answer is lost; without reachable the state cannot be asked for, either."""
            def versions(route):
                posted.append(route.request.post_data_json)
                if stored:
                    route.fetch()
                route.abort()
            page.route("**/api/versions", versions)
            if not reachable:
                page.route("**/api/state", lambda route: route.abort())

        def back():
            page.unroute("**/api/versions")
            page.unroute("**/api/state")

        def save(text):
            page.fill("#version-designation", text)
            page.click("#version-form .primary")
            page.wait_for_function("!document.body.classList.contains('busy')")

        def opened():
            self.open_versions()
            page.click(".manage-versions")
            self.pick_version(ids["One"])
        # Stored, and the state can be asked for: saved is saved.
        opened()
        lose(True, True)
        save("v1")
        self.assertEqual((page.is_visible("#version-dialog"), name(), len(posted)), (False, "v1", 1))
        self.assertIn("v1", page.inner_text(".version-tile"))
        back()
        # Not stored: it says so, sends nothing again by itself, and the next click saves.
        opened()
        lose(False, True)
        save("v2")
        self.assertEqual((page.is_visible("#version-form .form-error"), page.input_value("#version-designation"), name(), len(posted)), (True, "v2", "v1", 2))
        back()
        save("v2")
        self.assertEqual((page.is_visible("#version-dialog"), name()), (False, "v2"))
        # Stored, but nothing could be asked for. What is typed after that is saved with the next click.
        opened()
        lose(True, False)
        save("v3")
        self.assertEqual((page.is_visible("#version-form .form-error"), name()), (True, "v3"))
        back()
        save("v4")
        self.assertEqual((page.is_visible("#version-dialog"), name()), (False, "v4"))
        # Another window changed it meanwhile: that is still refused.
        opened()
        lose(False, False)
        save("v5")
        back()
        library.change_versions("update", group_id=self.group, changes={ids["One"]: {"designation": ["v4", "other"]}})
        save("v5")
        self.assertEqual((page.is_visible("#version-form .form-error"), name()), (True, "other"))
        page.click("#version-dialog > .close-dialog")
        page.click("#ask-ok")
        # Removing, dissolving and a new group.
        opened()
        lose(True, True)
        page.click("#remove-version")
        page.click("#ask-ok")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertEqual([member["entry_id"] for member in library.state()["version_groups"][0]["members"]], [ids["Two"]])
        back()
        self.open_versions()
        page.click(".manage-versions")
        lose(True, True)
        page.click("#dissolve-versions")
        page.click("#ask-ok")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertEqual(library.state()["version_groups"], [])
        page.evaluate("ids => { selection = new Set(ids.map(id => `entry:${id}`)); render(); openGroupDialog(); }", list(ids.values()))
        page.fill("#group-name", "Twins")
        page.click("#group-form .primary")
        page.wait_for_selector("#group-dialog", state="hidden")
        self.assertEqual([group["name"] for group in library.state()["version_groups"]], ["Twins"])

    def lose(self, path, stored=True, reachable=True):
        """Until the returned function is called, what is asked here is done or not and its answer is lost; without reachable
        the state cannot be asked for, either."""
        def lost(route):
            if stored:
                route.fetch()
            route.abort()
        self.page.route(path, lost)
        if not reachable:
            self.page.route("**/api/state", lambda route: route.abort())

        def back():
            self.page.unroute(path)
            self.page.unroute("**/api/state")
        return back

    def idle(self):
        self.page.wait_for_function("!document.body.classList.contains('busy')")

    def told(self, part):
        """Waits for a message. One that does not come says what the page showed instead: once in a full run of 0.32.0 a test
        waited in vain, and more than 70 repeats did not tell why."""
        try:
            self.page.wait_for_function("part => document.querySelector('#toast').textContent.includes(part)", arg=part)
        except Exception as error:
            if "Timeout" not in str(error):
                raise
            self.fail(f"no {part!r}: " + self.page.evaluate("""() => JSON.stringify({told: document.querySelector('#toast').textContent, hidden: document.querySelector('#toast').hidden,
                busy: document.body.className, chosen: [...selection], scan_failed: state.scan_failed, focus: document.activeElement?.id})"""))

    def test_a_question_never_takes_the_place_of_an_open_one(self):
        page, library = self.page, self.library
        entry = next(entry for entry in library.state()["entries"] if entry["metadata"]["kind"] == "map")
        source = self.mcc / "LocalFiles/profile-a/Halo3/Map/alpha.mvar"
        self.assertTrue(source.is_file())
        # From the keyboard, while the check before deleting from MCC still runs.
        page.evaluate("id => openDetail(`entry:${id}`)", entry["id"])
        for key, window in (("#delete-entry", "#ask-dialog"), ("#edit-labels", "#label-dialog")):
            begun, go = self.held("unarchived")
            page.click("#mcc-delete")
            begun()
            page.focus(key)
            page.keyboard.press("Enter")
            page.wait_for_selector(window + "[open]")
            shown = page.inner_text(window)
            go.set()
            self.idle()
            page.wait_for_timeout(100)
            self.assertEqual((page.inner_text(window), page.locator("dialog[open]").count()), (shown, 2))
            page.keyboard.press("Escape")
        page.focus("#delete-entry")
        page.keyboard.press("Enter")
        begun, go = self.held("unarchived")
        self.assertFalse(page.evaluate("ask('Another one?')"))  # not asked, so not confirmed
        self.assertIn("Delete from the library?", page.inner_text("#ask-text"))
        page.click("#ask-ok")
        page.wait_for_function("id => !state.entries.some(entry => entry.id === id)", arg=entry["id"])
        self.assertTrue(source.is_file())  # the question meant the library
        # One closed and the next opened at once: the browser tells of the closing only later.
        page.evaluate("""() => { window.answers = []; ask('First').then(answer => answers.push(['first', answer]));
            document.querySelector('#ask-dialog').close(); ask('Second').then(answer => answers.push(['second', answer])); }""")
        page.wait_for_timeout(100)
        self.assertEqual(page.evaluate("answers"), [["first", False]])
        page.click("#ask-ok")
        page.wait_for_function("answers.length === 2")
        self.assertEqual(page.evaluate("answers"), [["first", False], ["second", True]])

    def test_a_late_question_about_the_limit_is_dropped_over_something_else(self):
        page, library = self.page, self.library
        library.save_settings({"allow_over_limit": True})
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        full = {"folder": "temporary", "kind": "map", "count": 50, "limit": 50, "empty": 0, "needed": 1}
        entry = next(entry for entry in library.state()["entries"] if entry["metadata"]["kind"] == "map")
        waiting, posted = [], []
        page.route("**/api/install", lambda route: waiting.append(route))
        page.route("**/api/install/batch/check", lambda route: waiting.append(route))
        page.route("**/api/install/batch", lambda route: (posted.append(1), route.abort()))
        page.evaluate("id => openDetail(`entry:${id}`)", entry["id"])
        page.select_option("#install-target", "temporary")
        page.click("#install-button")
        self.wait_for_requests(waiting, 1)
        page.focus("#edit-labels")
        page.keyboard.press("Enter")
        self.assertEqual(page.locator("dialog[open]").count(), 1)  # blocked like for the mouse
        page.keyboard.press("Escape")
        page.wait_for_selector("#detail-dialog", state="hidden")
        waiting.pop().fulfill(status=400, json={"error": "target_full", "values": full})
        self.idle()
        self.assertFalse(page.is_visible("#ask-dialog"))
        for leave in (lambda: page.locator(".card-open").first.click(), lambda: page.click('[data-view="library"][data-kind="film"]'), None):
            page.click('[data-view="library"][data-kind="map"]')
            page.click("#select-all")
            page.click("#install-selected")
            self.wait_for_requests(waiting, 1)
            if leave:
                leave()
            waiting.pop().fulfill(json={"full": [full], "count": 1})
            if leave:
                self.idle()
            else:
                page.wait_for_selector("#ask-dialog[open]")  # stayed: asked as before
            self.assertEqual((page.is_visible("#ask-dialog"), posted), (not leave, []))
            page.keyboard.press("Escape")

    def test_the_round_corners_of_the_details_take_no_picture(self):
        page, library = self.page, self.library
        page.click('[data-view="library"][data-kind="map"]')
        page.locator(".card-open").first.click()
        page.wait_for_selector("#detail-dialog[open]")
        shots = lambda: sum(len(entry["screenshots"]) for entry in library.state()["entries"])
        box = page.locator("#detail-dialog").bounding_box()
        left, top, right, bottom = box["x"], box["y"], box["x"] + box["width"], box["y"] + box["height"]
        for x, y in ((left + 2, top + 2), (right - 2, top + 2), (left + 2, bottom - 2), (right - 2, bottom - 2), (left + 5, top + 5), (right, top + 200), (left + 200, bottom)):
            self.drop_file(x, y)
            self.assertEqual(shots(), 0, (x, y))
        for count, (x, y) in enumerate(((left + 8, top + 8), (left + 1, top + 100), (left + 100, bottom - 1)), 1):
            self.drop_file(x, y)
            self.assertEqual(shots(), count, (x, y))
        page.evaluate("for (let turn = 0; turn < 10; turn++) { document.querySelector('#detail-dialog').close(); openDetail(state.entries[0] && `entry:${state.entries[0].id}`); }")
        self.assertEqual(page.evaluate("windows.length"), 1)

    def test_show_file_asks_the_service_for_a_file_that_can_be_read(self):
        page, library = self.page, self.library
        asked = []
        page.route("**/api/reveal", lambda route: (asked.append({key: value for key, value in route.request.post_data_json.items() if key != "archive"}), route.fulfill(json={"shown": ""})))
        entry = next(entry for entry in library.state()["entries"] if entry["metadata"]["kind"] == "map")
        page.click('[data-view="library"][data-kind="map"]')
        page.evaluate("id => openDetail(`entry:${id}`)", entry["id"])
        with page.expect_response("**/api/reveal"):
            page.click("#show-file")
        self.assertEqual(asked, [{"entry_id": entry["id"]}])
        page.keyboard.press("Escape")
        page.click('[data-view="discover"][data-kind="map"]')
        page.locator(".card-open").first.click()
        with page.expect_response("**/api/reveal"):
            page.click("#show-file")
        self.assertEqual([list(body) for body in asked[1:]], [["path"]])
        self.assertTrue(Path(asked[1]["path"]).samefile(self.mcc / "LocalFiles/profile-a/Halo3/Map/alpha.mvar"))
        page.keyboard.press("Escape")
        page.click("#packs-button")
        page.evaluate("id => openDetail(`entry:${id}`)", entry["id"])
        with page.expect_response("**/api/reveal"):
            page.click("#show-file")
        self.assertEqual(asked[2], {"entry_id": entry["id"]})
        page.keyboard.press("Escape")
        # Only a missing original and no file in the games: there is nothing to show.
        page.click('[data-view="library"][data-kind="map"]')
        gone = "([id, sources]) => { const entry = state.entries.find(entry => entry.id === id); entry.originals.forEach(one => { one.there = one.present = false; }); if (!sources) state.sources = []; openDetail(`entry:${id}`); }"
        for sources in (True, False):
            page.evaluate(gone, [entry["id"], sources])
            self.assertEqual(page.locator("#show-file").count(), int(sources))
            page.keyboard.press("Escape")

    def test_a_repeated_change_of_a_group_after_lost_answers_is_done_already(self):
        page, library = self.page, self.library
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", None), ("Three", 3, "", None))
        groups = lambda: [(group["name"], len(group["members"])) for group in library.state()["version_groups"]]
        posted = []
        page.on("request", lambda request: posted.append(request.post_data_json["operation"]) if request.url.endswith("/api/versions") else None)

        def twice(click, form):
            """The answer and the state are lost, then the connection is back and the same is clicked again."""
            back = self.lose("**/api/versions", reachable=False)
            click()
            page.wait_for_selector(f"#{form}-form .form-error:not([hidden])")
            self.idle()
            back()
            click()
            page.wait_for_selector(f"#{form}-dialog", state="hidden")
            self.assertFalse(page.is_visible("#ask-dialog"))

        def button(name):
            page.click(name)
            page.wait_for_function("document.querySelector('#ask-dialog').open || !document.querySelector('#version-dialog').open")
            if page.is_visible("#ask-dialog"):  # what is done already is not asked again
                page.click("#ask-ok")
        page.click(".manage-versions")
        twice(lambda: button("#remove-version"), "version")
        self.assertEqual(groups(), [("Outpost", 2)])
        self.open_versions()
        page.click(".manage-versions")
        twice(lambda: button("#dissolve-versions"), "version")
        self.assertEqual(groups(), [])
        page.evaluate("ids => { selection = new Set(ids.map(id => `entry:${id}`)); render(); openGroupDialog(); }", list(ids.values()))
        page.fill("#group-name", "  Twins ")
        twice(lambda: page.click("#group-form .primary"), "group")
        self.assertEqual((groups(), posted), ([("Twins", 3)], ["remove", "dissolve", "assign"]))  # each sent once

    def test_a_lost_answer_is_judged_by_what_was_sent(self):
        page, library = self.page, self.library
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", None))
        stored = lambda: {member["entry_id"]: member["designation"] for member in library.state()["version_groups"][0]["members"]}

        def opened():
            page.click(".manage-versions")
            self.pick_version(ids["One"])
        # Spaces around the name of the group are not stored.
        opened()
        back = self.lose("**/api/versions")
        page.fill("#version-name", " Castle  ")
        page.click("#version-form .primary")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertEqual(library.state()["version_groups"][0]["name"], "Castle")
        # Another window changed another version meanwhile.
        opened()
        library.change_versions("update", group_id=self.group, changes={ids["Two"]: {"designation": ["", "theirs"]}})
        page.fill("#version-designation", "mine")
        page.click("#version-form .primary")
        page.wait_for_selector("#version-dialog", state="hidden")
        back()
        self.assertEqual(stored(), {ids["One"]: "mine", ids["Two"]: "theirs"})
        # What is typed after that goes on from there, and the change of the other window stays.
        opened()
        library.change_versions("update", group_id=self.group, changes={ids["Two"]: {"designation": ["theirs", "theirs again"]}})
        back = self.lose("**/api/versions", reachable=False)
        page.fill("#version-designation", "mine 2")
        page.click("#version-form .primary")
        self.idle()
        back()
        page.fill("#version-designation", "mine 3")
        page.click("#version-form .primary")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertEqual(stored(), {ids["One"]: "mine 3", ids["Two"]: "theirs again"})
        # Given up without knowing: the window opens with what is stored by then, and the old try counts no more.
        opened()
        back = self.lose("**/api/versions", reachable=False)
        page.fill("#version-designation", "mine 4")
        page.click("#version-form .primary")
        self.idle()
        page.click("#version-dialog > .close-dialog")
        page.click("#ask-ok")
        page.wait_for_selector("#version-dialog", state="hidden")
        back()
        page.evaluate("() => { const open = document.querySelector('.manage-versions'); open.click(); open.click(); }")  # it opens once
        page.wait_for_selector("#version-dialog[open]")
        self.pick_version(ids["One"])
        self.assertEqual(page.input_value("#version-designation"), "mine 4")
        page.fill("#version-designation", "mine 5")
        page.click("#version-form .primary")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertEqual(stored()[ids["One"]], "mine 5")
        # Nor for another group, when even its window opened without a connection.
        opened()
        back = self.lose("**/api/versions", reachable=False)
        page.fill("#version-name", "Castle 2")
        page.click("#version-form .primary")
        self.idle()
        page.click("#version-dialog > .close-dialog")
        page.click("#ask-ok")
        page.wait_for_selector("#version-dialog", state="hidden")
        others = [entry["id"] for entry in library.state()["entries"] if entry["metadata"]["kind"] == "map" and entry["id"] not in ids.values()]
        library.change_versions("assign", entry_ids=others[:2] if len(others) > 1 else others + [ids["Two"]], name="Another",
                                previous={} if len(others) > 1 else {ids["Two"]: self.group})
        page.evaluate("next => { state = {...next, number: state.number}; render(); }", library.state())
        page.evaluate("id => editVersion(id)", others[0])
        page.wait_for_selector("#version-dialog[open]")
        back()
        page.fill("#version-designation", "first")
        page.click("#version-form .primary")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertEqual({group["name"] for group in library.state()["version_groups"]}, {"Castle 2", "Another"})
        self.assertIn("first", [member["designation"] for group in library.state()["version_groups"] if group["name"] == "Another" for member in group["members"]])

    def test_an_own_note_makes_no_conflict_when_its_answer_is_lost(self):
        page, library = self.page, self.library
        entry = next(entry for entry in library.state()["entries"] if entry["metadata"]["kind"] == "map")
        note = lambda: next(one for one in library.state()["entries"] if one["id"] == entry["id"])["notes"]
        field, show = "#edit-form [name=notes]", lambda: page.evaluate("id => openDetail(`entry:${id}`)", entry["id"])
        save = lambda: page.click("#edit-form button.button")
        clean = lambda: self.assertEqual((page.is_visible("#edit-form .form-error"), page.locator("#edit-form[data-dirty]").count()), (False, 0))
        show()
        # Stored, and the state can be asked for: that is saved.
        back = self.lose("**/api/entry")
        page.fill(field, "one")
        save()
        self.idle()
        self.assertEqual((note(), page.input_value(field)), ("one", "one"))
        clean()
        back()
        # Nothing could be asked for; more is typed, and the next click saves it.
        back = self.lose("**/api/entry", reachable=False)
        page.fill(field, "two")
        save()
        self.idle()
        self.assertTrue(page.is_visible("#edit-form .form-error"))
        back()
        page.fill(field, "two and more")
        save()
        self.idle()
        self.assertEqual(note(), "two and more")
        clean()
        # The page is loaded again while the answer is on its way, with more typed already.
        waiting, _ = self.later("**/api/entry")
        page.fill(field, "three")
        save()
        self.wait_for_requests(waiting, 1)
        page.fill(field, "three and more")
        page.unroute("**/api/entry")
        page.reload()
        page.wait_for_selector(".card-open")
        self.assertEqual(note(), "three")
        show()
        self.assertEqual(page.input_value(field), "three and more")
        save()
        self.idle()
        self.assertEqual(note(), "three and more")
        clean()
        # Another window: that is a conflict as before, also after a lost answer.
        back = self.lose("**/api/entry", stored=False, reachable=False)
        page.fill(field, "mine")
        save()
        self.idle()
        back()
        library.edit_entry(entry["id"], {"notes": "theirs"})
        save()
        self.idle()
        self.assertEqual((note(), page.is_visible("#edit-form .form-error"), page.input_value(field)), ("theirs", True, "mine"))

    def test_a_note_keeps_its_first_empty_line(self):
        page, library = self.page, self.library
        entry = next(entry for entry in library.state()["entries"] if entry["metadata"]["kind"] == "map")
        library.edit_entry(entry["id"], {"notes": "\n\nsecond line"})
        page.reload()
        page.wait_for_selector(".card-open")
        page.evaluate("id => openDetail(`entry:${id}`)", entry["id"])
        self.assertEqual(page.input_value("#edit-form [name=notes]"), "\n\nsecond line")

    def test_a_late_picture_changes_neither_rating_nor_detail_level(self):
        page, library = self.page, self.library
        library.save_settings({"detail": 4, "show_ratings": True})
        entry = next(entry for entry in library.state()["entries"] if entry["metadata"]["kind"] == "map")
        library.rate_entry(entry["id"], 8)
        page.reload()
        page.wait_for_selector(".card-open")
        page.evaluate("id => openDetail(`entry:${id}`)", entry["id"])
        rated = lambda: page.get_attribute("#rating-stars", "aria-valuenow")
        stored = lambda: next(one for one in library.state()["entries"] if one["id"] == entry["id"])["rating"]
        waiting, answer = self.later("**/api/screenshot/upload?*")
        page.locator("#image-input").set_input_files([{"name": "shot.png", "mimeType": "image/png", "buffer": fixtures.PNG}])
        self.wait_for_requests(waiting, 1)
        page.focus("#rating-stars")
        page.keyboard.press("End")
        page.evaluate("() => { setDetail(5); setLook({theme: 'light'}); }")
        page.evaluate("Promise.all([ratingSave, displaySave])")
        self.assertEqual((stored(), library.config["detail"], library.config["theme"]), (10, 5, "light"))
        answer()
        page.wait_for_function("!uploads.current")
        shown = lambda: page.evaluate("[state.settings.detail, state.settings.theme, document.querySelector('.detail-slider').value]")
        self.assertEqual((page.locator("#detail-content .shot").count(), rated(), shown()), (1, "5", [5, "light", "5"]))
        # A click on four stars is meant as such.
        box = page.locator("#rating-stars").bounding_box()
        page.mouse.click(box["x"] + box["width"] * .75, box["y"] + box["height"] / 2)
        page.evaluate("ratingSave")
        self.assertEqual((stored(), rated()), (8, "4"))
        library.rate_entry(entry["id"], 2)  # another window; a state read after that counts
        page.evaluate("action(() => api('state'))")
        page.wait_for_function("document.querySelector('#rating-stars').getAttribute('aria-valuenow') === '1'")
        # WHFM was started again while the page stayed open: it has another name and counts from 1.
        # Everything it shows is from before, so the whole state comes along.
        for name, act in (("again", lambda: (page.focus("#rating-stars"), page.keyboard.press("End"))), ("once more", lambda: page.evaluate("setDetail(4)"))):
            library.edit_entry(entry["id"], {"notes": f"written {name}"})
            library.service, library.numbers = name, itertools.count(1)
            act()
            page.evaluate("Promise.all([ratingSave, displaySave])")
            page.wait_for_function("name => state.service === name", arg=name)
            self.assertEqual(page.input_value("#edit-form [name=notes]"), f"written {name}")
        self.assertEqual((stored(), rated(), shown()[0], library.config["detail"]), (10, "5", 4, 4))
        old = "() => { const before = state; changed({service: 'again', number: 999}, 'detail', () => { state.settings.detail = 1; }); return state === before && state.settings.detail; }"
        self.assertEqual(page.evaluate(old), 4)  # a service that has ended says nothing more

    def test_an_old_answer_leaves_a_newer_draft_alone(self):
        page, library = self.page, self.library
        entry = next(entry for entry in library.state()["entries"] if entry["metadata"]["kind"] == "map")
        note = lambda: next(one for one in library.state()["entries"] if one["id"] == entry["id"])["notes"]
        field, show = "#edit-form [name=notes]", lambda: page.evaluate("id => openDetail(`entry:${id}`)", entry["id"])
        picture = {"name": "shot.png", "mimeType": "image/png", "buffer": fixtures.PNG}
        show()
        for turn, reopen in enumerate((False, True)):
            waiting, answer = self.later("**/api/entry")
            page.fill(field, f"first {turn}")
            page.click("#edit-form button.button")
            self.wait_for_requests(waiting, 1)
            page.locator("#image-input").set_input_files([picture] * 2)  # their answers hold the stored note already
            page.wait_for_function("!uploads.current && !uploads.queue.length")
            if reopen:
                page.keyboard.press("Escape")
                show()
            page.fill(field, f"\nsecond {turn}")
            answer()
            self.idle()
            self.assertEqual((note(), page.input_value(field), page.locator("#edit-form[data-dirty]").count()), (f"first {turn}", f"\nsecond {turn}", 1))
            page.reload()
            page.wait_for_selector(".card-open")
            show()
            self.assertEqual(page.input_value(field), f"\nsecond {turn}")
            page.click("#edit-form button.button")
            self.idle()
            self.assertEqual((note(), page.is_visible("#edit-form .form-error")), (f"\nsecond {turn}", False))
        # Another window wrote after the save and before its answer: what is typed on top of that belongs to that.
        waiting, answer = self.later("**/api/entry")
        page.fill(field, "mine")
        page.click("#edit-form button.button")
        self.wait_for_requests(waiting, 1)
        library.edit_entry(entry["id"], {"notes": "theirs"})
        page.locator("#image-input").set_input_files([picture])
        page.wait_for_function("!uploads.current")
        answer()
        self.idle()
        self.assertEqual(note(), "theirs")

    def test_drafts_of_a_deleted_entry_leave_the_tab(self):
        page, library = self.page, self.library
        first, second = [entry["id"] for entry in library.state()["entries"]][:2]
        for key, text in ((first, "private text"), (second, "stays here")):
            page.evaluate("id => openDetail(`entry:${id}`)", key)
            page.fill("#edit-form [name=notes]", text)
            page.keyboard.press("Escape")
        stored = lambda: page.evaluate("sessionStorage.getItem('whfm-details') || ''")
        self.assertIn("private text", stored())
        page.evaluate("id => { deleteEntries([id]); }", first)
        page.click("#ask-ok")
        page.wait_for_function("id => !state.entries.some(entry => entry.id === id)", arg=first)
        self.assertEqual(("private text" in stored(), "stays here" in stored()), (False, True))
        library.delete_entries([second])  # another window, or while the page was closed
        page.reload()
        page.wait_for_function("window.state !== null && !document.body.classList.contains('busy') && document.querySelector('#empty')")
        page.wait_for_function("sessionStorage.getItem('whfm-details') === null")

    def without_state(self, name, **more):
        """From now on this call does its work, but no state can be read after it."""
        real = getattr(self.library, name)

        def done(*args, **values):
            result = real(*args, **values)
            return {**result, **{key: value(args) for key, value in more.items()}, "state": None, "service": self.library.service, "number": next(self.library.numbers)}
        patcher = mock.patch.object(self.library, name, done)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_what_was_done_is_said_even_when_the_library_cannot_be_read_after_it(self):
        page, library = self.page, self.library
        folder = self.mcc / "LocalFiles/profile-a/Halo3/Map"
        for name in ("Gamma", "Delta"):
            (folder / f"{name}.mvar").write_bytes(fixtures.sample(name))
        library.archive_sources([source["id"] for source in library.scan()["sources"] if source["metadata"]["name"] in ("Gamma", "Delta")])
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        ids = {entry["metadata"]["name"]: entry["id"] for entry in library.state()["entries"]}
        self.without_state("delete_entries", deleted=lambda args: list(args[0]), kept=lambda args: ["C:/Library/files/kept.mvar"])
        for name, reachable in (("Gamma", True), ("Delta", False)):
            page.evaluate("id => openDetail(`entry:${id}`)", ids[name])
            if not reachable:
                page.route("**/api/scan", lambda route: route.abort())
            page.click("#delete-entry")
            page.click("#ask-ok")
            page.wait_for_function("document.querySelector('#toast').textContent.includes('kept.mvar')")
            self.assertEqual((page.is_visible("#detail-dialog"), self.card(name).count()), (False, 0))
            self.assertEqual("Click Refresh" in page.inner_text("#toast"), not reachable)
            page.evaluate("() => { const toast = document.querySelector('#toast'); toast.hidden = true; toast.textContent = ''; }")
        page.click('[data-view="discover"][data-kind="map"]')
        self.without_state("delete_mcc_files")
        self.card("Gamma").locator(".card-open").click()
        page.click("#mcc-delete")
        page.click("#ask-ok")
        page.wait_for_function("!state.sources.some(source => source.metadata.name === 'Gamma')")
        self.assertEqual((self.card("Gamma").count(), self.card("Delta").count(), (folder / "Gamma.mvar").exists()), (0, 1, False))
        page.unroute("**/api/scan")

    def two_games(self):
        """A map of the same name for Halo 3 and Halo: Reach, archived and in MCC; returns the IDs by game."""
        for game, data in (("Halo3", fixtures.sample("Twin")), ("HaloReach", fixtures.sample_game("HaloReach", name="Twin"))):
            folder = self.mcc / f"LocalFiles/profile-a/{game}/Map"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "twin.mvar").write_bytes(data)
        self.library.archive_sources([source["id"] for source in self.library.scan()["sources"] if source["metadata"]["name"] == "Twin"])
        self.page.reload()
        self.page.wait_for_selector(".card-open")
        return {entry["metadata"].get("game", "Halo3"): entry["id"] for entry in self.library.state()["entries"] if entry["metadata"]["name"] == "Twin"}

    def test_a_question_means_only_what_is_seen_or_named(self):
        page, library = self.page, self.library
        ids = self.two_games()
        page.click('[data-view="discover"][data-kind="map"]')
        page.click('#game-filter [data-game="Halo3"]')
        self.card("Twin").locator("input[type=checkbox]").check()
        begun, go = self.held("unarchived")
        page.click("#mcc-delete-selected")
        begun()
        page.click('#game-filter [data-game="HaloReach"]')  # another game while the check runs
        go.set()
        page.wait_for_timeout(300)
        self.assertFalse(page.is_visible("#ask-dialog"))
        # Asked with the hidden selection: that is allowed, and the question says what is not seen.
        page.click("#mcc-delete-selected")
        page.wait_for_selector("#ask-dialog[open]")
        self.assertEqual(page.inner_text("#ask-title"), "Twin · Halo 3")
        self.assertIn("Hidden at the moment (1): Twin · Halo 3", page.inner_text("#ask-text"))
        page.click("#ask-cancel")
        page.click('[data-view="library"][data-kind="map"]')
        page.click('#game-filter [data-game="Halo3"]')
        self.card("Twin").locator("input[type=checkbox]").check()
        page.click("#delete-selected")
        self.assertEqual((page.inner_text("#ask-title"), "Hidden" in page.inner_text("#ask-text")), ("Twin · Halo 3", False))
        page.click("#ask-cancel")
        page.click('#game-filter [data-game="HaloReach"]')
        self.card("Twin").locator("input[type=checkbox]").check()
        page.click("#delete-selected")
        self.assertTrue(page.is_hidden("#ask-title"))
        self.assertIn("Hidden at the moment (1): Twin · Halo 3", page.inner_text("#ask-text"))
        page.click("#ask-cancel")
        page.evaluate("id => openDetail(`entry:${id}`)", ids["HaloReach"])
        page.click("#delete-entry")
        self.assertEqual((page.inner_text("#ask-title"), "Hidden" in page.inner_text("#ask-text")), ("Twin · Halo: Reach", False))
        page.click("#ask-ok")
        page.wait_for_function("id => !state.entries.some(entry => entry.id === id)", arg=ids["HaloReach"])
        self.assertIn(ids["Halo3"], [entry["id"] for entry in library.state()["entries"]])

    def test_another_target_drops_the_question_about_the_old_one(self):
        page, library = self.page, self.library
        library.save_settings({"allow_over_limit": True})
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        full = {"folder": "temporary", "kind": "map", "game": "Halo3", "count": 50, "limit": 50, "empty": 0, "needed": 1}
        entry = next(entry for entry in library.state()["entries"] if entry["metadata"]["kind"] == "map")
        waiting = []
        page.route("**/api/install", lambda route: waiting.append(route))
        page.route("**/api/install/batch/check", lambda route: waiting.append(route))

        def change(select):
            page.evaluate("""select => { const field = document.querySelector(select), other = [...field.options].find(option => option.value !== field.value);
                field.value = other.value; field.dispatchEvent(new Event('change', {bubbles: true})); }""", select)
        for moved in (True, False):
            page.evaluate("id => openDetail(`entry:${id}`)", entry["id"])
            page.select_option("#install-target", "temporary")
            page.click("#install-button")
            self.wait_for_requests(waiting, 1)
            if moved:
                change("#install-target")
            waiting.pop().fulfill(status=400, json={"error": "target_full", "values": full})
            if moved:
                self.idle()
                self.assertFalse(page.is_visible("#ask-dialog"))
            else:
                page.wait_for_selector("#ask-dialog[open]")
                self.assertIn(" · Halo 3", page.inner_text("#ask-title"))
                page.keyboard.press("Escape")
                self.idle()
            page.keyboard.press("Escape")
            page.wait_for_selector("#detail-dialog", state="hidden")
        page.click("#select-all")
        page.select_option("#batch-target", "temporary")
        page.click("#install-selected")
        self.wait_for_requests(waiting, 1)
        change("#batch-target")
        waiting.pop().fulfill(json={"full": [full], "count": 1})
        self.idle()
        self.assertFalse(page.is_visible("#ask-dialog"))

    def test_a_confirmed_action_is_never_lost(self):
        page, library = self.page, self.library
        entry = next(entry for entry in library.state()["entries"] if entry["metadata"]["kind"] == "map")
        source = self.mcc / "LocalFiles/profile-a/Halo3/Map/alpha.mvar"
        page.evaluate("id => openDetail(`entry:${id}`)", entry["id"])
        # Confirmed from the keyboard while the check before deleting from MCC still runs: done, and the old question is over.
        begun, go = self.held("unarchived")
        page.click("#mcc-delete")
        begun()
        page.focus("#delete-entry")
        page.keyboard.press("Enter")
        page.wait_for_selector("#ask-dialog[open]")
        page.keyboard.press("Tab")
        self.assertEqual(page.evaluate("document.activeElement.id"), "ask-ok")
        page.keyboard.press("Enter")
        page.wait_for_selector("#ask-dialog", state="hidden")
        go.set()
        page.wait_for_function("id => !state.entries.some(entry => entry.id === id)", arg=entry["id"])
        page.wait_for_timeout(200)
        self.assertEqual((page.locator("dialog[open]").count(), source.is_file()), (0, True))
        # While something runs, a button does no more from the keyboard than with the mouse; what was asked for otherwise waits its turn.
        page.click('[data-view="library"][data-kind="film"]')
        page.click("#select-all")
        begun, go = self.held("scan")
        page.click("#refresh-button")
        begun()
        page.focus("#delete-selected")
        page.keyboard.press("Enter")
        self.assertEqual(page.locator("dialog[open]").count(), 0)
        page.evaluate("() => { window.order = []; for (const name of ['one', 'two']) action(async () => { order.push(name); return state; }); }")
        self.assertEqual(page.evaluate("order"), [])
        go.set()
        page.wait_for_function("order.length === 2")
        self.assertEqual(page.evaluate("order"), ["one", "two"])
        self.idle()

    def test_a_waiting_rating_does_not_reach_a_film_archived_again(self):
        page, library = self.page, self.library
        library.save_settings({"show_ratings": True})
        page.reload()
        page.wait_for_selector(".card-open")
        film = next(entry for entry in library.state()["entries"] if entry["metadata"]["kind"] == "film")
        rated = []
        page.on("request", lambda request: rated.append(request.post_data_json) if request.url.endswith("/api/entry/rating") else None)
        page.evaluate("id => openDetail(`entry:${id}`)", film["id"])
        waiting, answer = self.later("**/api/settings")
        page.evaluate("setLook({theme: 'light'})")
        self.wait_for_requests(waiting, 1)
        page.focus("#rating-stars")
        page.keyboard.press("End")  # waits for the answer about the theme
        source = next(source for source in library.scan()["sources"] if source["metadata"]["kind"] == "film")
        library.delete_entries([film["id"]])
        with library.db() as db:  # the clock counts seconds
            self.assertEqual(db.execute("SELECT COUNT(*) FROM entries WHERE id = ?", (film["id"],)).fetchone()[0], 0)
        time.sleep(1.1)
        library.archive_sources([source["id"]])
        library.transfer.thread.join(10)
        page.evaluate("action(() => api('state'))")
        self.idle()
        answer()
        page.evaluate("Promise.all([ratingSave, displaySave])")
        again = next(entry for entry in library.state()["entries"] if entry["metadata"]["kind"] == "film")
        self.assertNotEqual(again["archived_at"], film["archived_at"])
        self.assertEqual((again["rating"], rated), (None, []))
        page.evaluate("id => { document.querySelector('#detail-dialog').close(); openDetail(`entry:${id}`); }", again["id"])
        page.focus("#rating-stars")
        page.keyboard.press("End")
        page.evaluate("ratingSave")
        self.assertEqual([(body["entry_id"], body["archived_at"], body["rating"]) for body in rated], [(again["id"], again["archived_at"], 10)])

    def test_nothing_of_a_service_that_ended_comes_back(self):
        page, library = self.page, self.library
        library.save_settings({"detail": 5, "show_ratings": True})
        entry = next(entry for entry in library.state()["entries"] if entry["metadata"]["kind"] == "map")
        library.rate_entry(entry["id"], 2)
        page.reload()
        page.wait_for_selector(".card-open")
        page.evaluate("id => openDetail(`entry:${id}`)", entry["id"])
        waiting, answer = self.later("**/api/screenshot/upload?*")
        page.locator("#image-input").set_input_files([{"name": "shot.png", "mimeType": "image/png", "buffer": fixtures.PNG}])
        self.wait_for_requests(waiting, 1)
        library.service, library.numbers = "started again", itertools.count(1)
        page.route("**/api/state", lambda route: route.abort())
        page.focus("#rating-stars")
        page.keyboard.press("End")
        page.evaluate("() => { setDetail(4); setLook({theme: 'light'}); }")
        page.evaluate("Promise.all([ratingSave, displaySave])")
        answer()
        page.wait_for_function("!uploads.current")
        shown = lambda: page.evaluate("[document.querySelector('#rating-stars').getAttribute('aria-valuenow'), state.settings.detail, state.settings.theme]")
        self.assertEqual(shown(), ["5", 4, "light"])
        page.unroute("**/api/state")
        page.wait_for_function("state.service === 'started again'", timeout=6000)  # fetched as soon as it can be
        self.assertEqual((shown(), page.locator("#detail-content .shot").count()), (["5", 4, "light"], 1))
        page.evaluate("() => { for (let turn = 0; turn < 6; turn++) setLook({theme: turn % 2 ? 'light' : 'dark'}); }")
        page.evaluate("displaySave")
        self.assertLessEqual(page.evaluate("changes.size"), 3)  # the last one of each

    def test_use_as_list_is_saved_as_it_was_clicked(self):
        page, library = self.page, self.library
        self.seed_lists()
        stored = lambda: {label["name"]: label["as_list"] for label in library.state()["labels"]}
        sent = []
        page.on("request", lambda request: sent.append(request.post_data_json["as_list"]) if request.url.endswith("/api/label/edit") else None)
        page.select_option("#label-filter", label="List A (3)")
        for clicks in ((False,), (True,), (False, True), (True, False)):
            sent.clear()
            begun, go = self.held("scan")
            page.click("#refresh-button")
            begun()
            for wanted in clicks:
                if page.is_checked("#label-as-list") != wanted:
                    page.click("#label-as-list")
            go.set()
            page.wait_for_function("() => lastAction.then(() => true)")
            self.idle()
            last = clicks[-1]
            self.assertEqual((stored()["List A"], page.is_checked("#label-as-list")), (last, last), clicks)
            self.assertEqual(sent[-1:], [last], clicks)
        # Another library was opened before its turn came: nothing of it goes there.
        sent.clear()
        begun, go = self.held("scan")
        page.click("#refresh-button")
        begun()
        page.click("#label-as-list")
        page.evaluate("state = {...state, archive: 'C:/another library'}")
        go.set()
        page.wait_for_function("() => lastAction.then(() => true)")
        self.assertEqual((sent, stored()["List A"]), ([], False))

    def test_saving_a_note_again_saves_what_stood_there_at_the_click(self):
        page, library = self.page, self.library
        entry = next(entry for entry in library.state()["entries"] if entry["metadata"]["kind"] == "map")
        field = "#edit-form [name=notes]"
        stored = lambda: next(one["notes"] for one in library.state()["entries"] if one["id"] == entry["id"])
        page.evaluate("id => openDetail(`entry:${id}`)", entry["id"])
        # typed while it waits: something new, or again what is stored by then
        for number, later in enumerate(("not finished", "first 1", "")):
            first, second = f"first {number}", f"second {number}"
            page.fill(field, first)
            back = self.lose("**/api/entry", reachable=False)
            page.click("#edit-form button.button")
            self.idle()
            back()
            self.assertEqual(stored(), first)
            page.fill(field, second)
            waiting, answer = self.later("**/api/state")
            page.click("#edit-form button.button")
            self.wait_for_requests(waiting, 1)
            page.fill(field, later)
            answer()
            self.idle()
            self.assertEqual((stored(), page.input_value(field)), (second, later))
            self.assertIn(json.dumps(later), page.evaluate("sessionStorage.getItem('whfm-details') || ''"))
            page.click("#edit-form button.button")
            self.idle()
            self.assertEqual((stored(), page.input_value(field), page.get_attribute("#edit-form", "data-dirty")), (later, later, None))

    def test_a_rating_does_not_fall_with_the_one_before_it(self):
        page, library = self.page, self.library
        library.save_settings({"show_ratings": True})
        page.reload()
        page.wait_for_selector(".card-open")
        entry = next(entry for entry in library.state()["entries"] if entry["metadata"]["kind"] == "map")
        page.evaluate("id => openDetail(`entry:${id}`)", entry["id"])
        waiting = []
        page.route("**/api/entry/rating", lambda route: waiting.append(route) if not waiting else route.continue_())
        page.focus("#rating-stars")
        for name in ("End", "Home", "End"):
            page.keyboard.press(name)
        self.wait_for_requests(waiting, 1)
        waiting[0].abort()
        page.evaluate("ratingSave")
        self.assertEqual((next(one["rating"] for one in library.state()["entries"] if one["id"] == entry["id"]), page.get_attribute("#rating-stars", "aria-valuenow"),
                          page.inner_text("#rating-error")), (10, "5", ""))

    def test_an_older_answer_does_not_bring_a_deleted_map_back(self):
        page, library = self.page, self.library
        ids = {entry["metadata"]["name"]: entry["id"] for entry in library.state()["entries"]}
        (self.mcc / "LocalFiles/profile-a/Halo3/Map/Gamma.mvar").write_bytes(fixtures.sample("Gamma"))
        library.archive_sources([source["id"] for source in library.scan()["sources"] if source["metadata"]["name"] == "Gamma"])
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        gone = next(entry["id"] for entry in library.state()["entries"] if entry["metadata"]["name"] == "Gamma")
        page.evaluate("id => openDetail(`entry:${id}`)", ids["Alpha"])
        waiting, answer = self.later("**/api/screenshot/upload?*")
        page.locator("#image-input").set_input_files([{"name": "shot.png", "mimeType": "image/png", "buffer": fixtures.PNG}])
        self.wait_for_requests(waiting, 1)
        page.keyboard.press("Escape")
        self.without_state("delete_entries")
        page.route("**/api/scan", lambda route: route.abort())
        page.evaluate("id => openDetail(`entry:${id}`)", gone)
        page.click("#delete-entry")
        page.click("#ask-ok")
        page.wait_for_function("id => !state.entries.some(entry => entry.id === id)", arg=gone)
        self.idle()
        answer()
        page.wait_for_function("!uploads.current")
        self.assertEqual((page.evaluate("id => state.entries.some(entry => entry.id === id)", gone), self.card("Gamma").count()), (False, 0))
        page.unroute("**/api/scan")
        page.click("#refresh-button")
        self.idle()
        page.evaluate("id => openDetail(`entry:${id}`)", ids["Alpha"])
        self.assertEqual(page.locator("#detail-content .shot").count(), 1)

    def test_refreshed_is_said_only_when_the_folders_were_read(self):
        page, library = self.page, self.library
        real, failed = library.scan, [True]
        patcher = mock.patch.object(library, "scan", lambda: {**real(), "scan_failed": failed[0]})
        patcher.start()
        self.addCleanup(patcher.stop)
        for says in ("could not refresh", "Refreshed."):
            page.evaluate("() => { const toast = document.querySelector('#toast'); if (!toast.hidden) toast.hidePopover(); toast.hidden = true; }")
            page.click("#refresh-button")
            page.wait_for_selector("#toast:not([hidden])")
            self.idle()
            self.assertIn(says, page.inner_text("#toast"))
            self.assertEqual("Refreshed." in page.inner_text("#toast"), not failed[0])
            failed[0] = False

    def test_a_long_report_of_files_that_stayed_is_kept_whole(self):
        page, library = self.page, self.library
        ids = {entry["metadata"]["name"]: entry["id"] for entry in library.state()["entries"]}
        paths = [f"C:/Library/images/{number}/shot-{number}.webp" for number in range(15)]
        self.without_state("delete_entries", kept=lambda args: paths, unchecked=lambda args: ["C:/Library/images/unknown"])
        page.evaluate("id => openDetail(`entry:${id}`)", ids["Alpha"])
        page.click("#delete-entry")
        page.click("#ask-ok")
        page.wait_for_function("document.querySelector('#toast').textContent.includes('shot-14')")
        self.idle()
        page.click("#refresh-button")
        page.wait_for_function("document.querySelector('#toast').textContent.includes('Refreshed.')")
        lines = page.evaluate("document.querySelector('#toast').textContent").split("\n")
        self.assertEqual(lines, ["15 files could not be deleted.", *paths, "WHFM could not check whether files are left here:", "C:/Library/images/unknown", "Refreshed."])
        # A short message after it does not take it away sooner.
        page.evaluate("() => { document.querySelector('#toast').hidden = true; toast('long', true, 1200); toast('short', false, 50); }")
        page.wait_for_timeout(500)
        self.assertEqual(page.evaluate("document.querySelector('#toast').textContent"), "long\nshort")
        page.wait_for_selector("#toast", state="hidden", timeout=3000)
        # Without a file that is known to be there, only what could not be checked is named.
        self.without_state("delete_entries", kept=lambda args: [], unchecked=lambda args: ["C:/Library/images/unknown"])
        page.evaluate("id => openDetail(`entry:${id}`)", ids["Beta"])
        page.click("#delete-entry")
        page.click("#ask-ok")
        page.wait_for_function("document.querySelector('#toast').textContent.includes('unknown')")
        self.assertNotIn("could not be deleted", page.inner_text("#toast"))
        # What an unfinished import left is named once, not after each deletion.
        for name in ("Gamma", "Delta"):
            (self.mcc / f"LocalFiles/profile-a/Halo3/Map/{name}.mvar").write_bytes(fixtures.sample(name))
        library.archive_sources([source["id"] for source in library.scan()["sources"] if source["metadata"]["name"] in ("Gamma", "Delta")])
        page.unroute_all()
        page.reload()
        page.wait_for_selector(".card-open")
        left = "C:\\Library\\.whfm-import-" + "0a" * 16
        self.without_state("delete_entries", kept=lambda args: [], unchecked=lambda args: [left])
        for name, says in (("Gamma", left), ("Delta", "Deleted")):
            page.evaluate("() => { const toast = document.querySelector('#toast'); if (!toast.hidden) toast.hidePopover(); toast.hidden = true; }")
            page.evaluate("id => openDetail(`entry:${id}`)", next(entry["id"] for entry in library.state()["entries"] if entry["metadata"]["name"] == name))
            page.click("#delete-entry")
            page.click("#ask-ok")
            page.wait_for_selector("#toast:not([hidden])")
            self.idle()
            text = page.evaluate("document.querySelector('#toast').textContent")
            self.assertEqual((left in text, says in text), (name == "Gamma", True), text)

    def test_the_question_for_several_places_counts_as_one(self):
        page, library = self.page, self.library
        for profile, name in (("profile-a", "Gamma"), ("profile-b", "Gamma"), ("profile-b", "Delta")):
            (self.mcc / f"LocalFiles/{profile}/Halo3/Map/{name}.mvar").write_bytes(fixtures.sample(name))
        library.scan()
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="discover"][data-kind="map"]')
        self.card("Gamma").locator("input[type=checkbox]").check()
        waiting = []
        page.route("**/api/mcc/delete/check", lambda route: waiting.append(route))
        page.focus("#mcc-delete-selected")
        page.keyboard.press("Enter")
        page.keyboard.press("Enter")
        self.wait_for_requests(waiting, 2)
        waiting[1].continue_()
        page.wait_for_selector("#delete-dialog[open]")
        page.keyboard.press("Escape")
        page.wait_for_selector("#delete-dialog", state="hidden")
        waiting[0].continue_()
        page.wait_for_timeout(300)
        self.assertFalse(page.is_visible("#delete-dialog"))
        page.unroute("**/api/mcc/delete/check")
        # What is hidden follows the places that are still ticked.
        self.card("Delta").locator("input[type=checkbox]").check()
        page.fill("#search", "Gamma")
        page.click("#mcc-delete-selected")
        page.wait_for_selector("#delete-dialog[open]")
        self.assertIn("Hidden at the moment (1): Delta", page.inner_text("#delete-note"))
        page.locator('#delete-places [value="profile-b"]').uncheck()
        self.assertNotIn("Hidden", page.inner_text("#delete-dialog"))
        page.locator('#delete-places [value="profile-b"]').check()
        self.assertIn("Hidden at the moment (1): Delta", page.inner_text("#delete-note"))

    def test_base_maps_and_films_say_what_went_and_where(self):
        page, library = self.page, self.library
        paths = [str(self.mcc / f"LocalFiles/profile-a/Halo3/Map/base-{number}.mvar") for number in range(2)]
        for path in paths:
            Path(path).write_bytes(fixtures.sample_base_map())
        library.scan()
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="discover"][data-kind="map"]')
        shown = page.evaluate("state.skipped_files.map(file => file.path)")
        self.assertEqual(len(shown), 2)
        answer = {"state": None, "moved": shown[:1], "failed": [{"path": shown[1], "reason": "in_use", "code": 32}]}
        page.route("**/api/mcc/delete-empty", lambda route: route.fulfill(json=answer))
        page.route("**/api/scan", lambda route: route.abort())
        page.evaluate("() => { deleteEmptyFiles(state.skipped_files); }")
        page.click("#ask-ok")
        page.wait_for_function("document.querySelector('#toast').textContent.includes('recycle bin')")
        text = page.evaluate("document.querySelector('#toast').textContent")
        self.assertIn("In the recycle bin: 1 file.", text)
        self.assertIn(f"{shown[1]} (open in another program)", text)
        self.assertNotIn(shown[0], text)
        self.assertEqual(page.evaluate("[state.skipped, state.skipped_files.length]"), [1, 1])
        # Nothing went, as one of them cannot be read: that one is named.
        page.unroute("**/api/mcc/delete-empty")
        page.route("**/api/mcc/delete-empty", lambda route: route.fulfill(status=400, json={"error": "file_access", "values": {"path": shown[1]}}))
        page.evaluate("() => { document.querySelector('#toast').hidden = true; deleteEmptyFiles(state.skipped_files); }")
        page.click("#ask-ok")
        page.wait_for_function("path => document.querySelector('#toast').textContent.endsWith('\\n' + path)", arg=shown[1])
        film = {"status": "rejected", "reason": "file_access", "values": {}}
        page.evaluate("results => showBatchResult({results})", [{**film, "name": "To MCC", "destination": "mcc"}, {**film, "name": "To Reclaimer", "destination": "reclaimer"},
                      {**film, "name": "Taken", "reason": "target_exists", "destination": "mcc", "values": {"destination": "MCC"}}])
        lines = page.locator("#batch-failures li").all_inner_texts()
        self.assertEqual([line.split(":")[0] for line in lines], ["To MCC · MCC", "To Reclaimer · Project Reclaimer", "Taken"])

    def test_moving_to_a_folder_leaves_the_rest_of_the_selection(self):
        page, library = self.page, self.library
        library.create_folder("map", "Best")
        folder = library.state()["folders"][0]["id"]
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        chosen = lambda: page.evaluate("[...selection].length")
        self.card("Alpha").locator("input[type=checkbox]").check()
        page.route("**/api/folder/move", lambda route: route.abort())
        page.evaluate("([ids, folder]) => moveEntries(ids, folder)", [[page.evaluate("[...selection][0].slice(6)")], folder])
        page.wait_for_selector("#toast.error:not([hidden])")
        self.idle()
        self.assertEqual(chosen(), 1)
        page.unroute("**/api/folder/move")
        begun, go = self.held("scan")
        page.click("#refresh-button")
        begun()
        page.evaluate("([ids, folder]) => { moveEntries(ids, folder); }", [[page.evaluate("[...selection][0].slice(6)")], folder])
        self.card("Beta").locator("input[type=checkbox]").check()
        go.set()
        page.wait_for_function("() => lastAction.then(() => true)")
        self.idle()
        self.assertEqual(page.evaluate("[...selection].map(key => title({entry: state.entries.find(entry => `entry:${entry.id}` === key), metadata: state.entries.find(entry => `entry:${entry.id}` === key).metadata}))"), ["Beta"])

    def test_what_a_deletion_did_is_told_before_the_folders_are_read_again(self):
        page, library = self.page, self.library
        for profile, name in (("profile-a", "Gamma"), ("profile-b", "Gamma"), ("profile-a", "Delta")):
            (self.mcc / f"LocalFiles/{profile}/Halo3/Map/{name}.mvar").write_bytes(fixtures.sample(name))
        library.archive_sources([source["id"] for source in library.scan()["sources"]])
        library.transfer.thread.join(10)
        page.reload()
        page.wait_for_selector(".card-open")
        counted = lambda: page.evaluate("['profile-a', 'profile-b'].map(name => state.game_counts[name].Halo3.map)")
        toast = lambda: page.evaluate("document.querySelector('#toast').textContent")
        before = counted()
        # The second reading hangs, as with a drive that does not answer.
        waiting = []
        page.route("**/api/scan", lambda route: waiting.append(route))
        self.without_state("delete_entries", kept=lambda args: ["C:/Library/files/kept.mvar"])
        entry = next(entry for entry in library.state()["entries"] if entry["metadata"]["name"] == "Delta")
        page.evaluate("id => openDetail(`entry:${id}`)", entry["id"])
        page.click("#delete-entry")
        page.click("#ask-ok")
        page.wait_for_function("document.querySelector('#toast').textContent.includes('kept.mvar')", timeout=3000)
        self.idle()
        self.assertEqual((len(waiting), page.is_visible("#detail-dialog"), "Click Refresh" in toast(), page.evaluate("id => state.entries.some(entry => entry.id === id)", entry["id"])), (1, False, False, False))
        waiting.pop().abort()
        page.wait_for_function("document.querySelector('#toast').textContent.includes('Click Refresh')")
        self.assertIn("kept.mvar", toast())
        # Files of several places: they are gone from the counts, too, although nothing could be read.
        self.without_state("delete_mcc_files")
        page.click('[data-view="discover"][data-kind="map"]')
        self.card("Gamma").locator("input[type=checkbox]").check()
        page.click("#mcc-delete-selected")
        page.wait_for_selector("#delete-dialog[open]")
        page.click("#delete-form .danger")
        self.wait_for_requests(waiting, 1)
        self.idle()
        self.assertEqual((counted(), self.card("Gamma").count(), page.evaluate("state.scan_failed")), ([before[0] - 1, before[1] - 1], 0, True))
        waiting.pop().abort()
        page.unroute("**/api/scan")
        page.click("#refresh-button")
        page.wait_for_function("state.scan_failed === false || state.scan_failed === undefined")
        self.idle()
        self.assertEqual(counted(), [before[0] - 1, before[1] - 1])

    def test_a_list_switch_without_a_new_state_shows_what_went(self):
        page, library = self.page, self.library
        folder = self.seed_lists()
        ids = {source["filename"]: key for key, source in library.sources.items()}
        real = library.apply_list

        def apply(*args):
            result = real(*args)
            return {**result, "state": None, "moved": [ids["map-2.mvar"], ids["map-3.mvar"]], "service": library.service, "number": next(library.numbers)}
        patcher = mock.patch.object(library, "apply_list", apply)
        patcher.start()
        self.addCleanup(patcher.stop)
        page.select_option("#label-filter", label="List B (3)")
        page.click("#list-switch")
        page.wait_for_selector("#list-dialog[open]")
        page.select_option("#list-dialog [name=list_from]", label="List A")
        page.wait_for_selector("#list-go:not([hidden])")
        page.route("**/api/scan", lambda route: route.abort())
        page.click("#list-go")
        page.wait_for_selector("#list-dialog", state="hidden")
        page.wait_for_function("document.querySelector('#toast').textContent.includes('Click Refresh')")
        self.assertIn("WHFM moved 2 map variants to the recycle bin.", page.inner_text("#toast"))
        self.assertFalse((folder / "map-2.mvar").exists())
        self.assertEqual(page.evaluate("ids => state.sources.filter(source => ids.includes(source.id)).length", [ids["map-2.mvar"], ids["map-3.mvar"]]), 0)
        page.unroute("**/api/scan")

    def test_only_what_was_archived_leaves_the_selection(self):
        page, library = self.page, self.library
        folder = self.mcc / "LocalFiles/profile-a/Halo3/Map"
        for name in ("Gamma", "Delta", "Epsilon"):
            (folder / f"{name}.mvar").write_bytes(fixtures.sample(name))
        library.scan()
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="discover"][data-kind="map"]')
        chosen = lambda: sorted(page.evaluate("items().filter(item => selection.has(item.key)).map(item => item.metadata.name)"))
        tick = lambda name: self.card(name).locator("input[type=checkbox]").check()
        # One of two changed meanwhile: nothing is archived, and the other one stays chosen.
        tick("Gamma")
        tick("Delta")
        (folder / "Gamma.mvar").write_bytes(fixtures.sample("Gamma", "written anew"))
        page.click("#archive-selected")
        page.wait_for_selector("#toast.error:not([hidden])")
        self.idle()
        self.assertEqual(chosen(), ["Delta"])
        # One chosen while the archiving runs stays chosen.
        begun, go = self.held("archive_sources")
        page.click("#archive-selected")
        begun()
        tick("Epsilon")
        go.set()
        page.wait_for_function("state.entries.some(entry => entry.metadata.name === 'Delta')")
        self.idle()
        self.assertEqual(chosen(), ["Epsilon"])
        # Archived, but the folders could not be read after it: it says both, and what was archived is no longer chosen.
        real = library.archive_sources

        def archive(ids):
            result = real(ids)
            return {"entry_ids": result["entry_ids"], "archived_sources": ids, "state": None, "service": library.service, "number": next(library.numbers)}
        patcher = mock.patch.object(library, "archive_sources", archive)
        patcher.start()
        self.addCleanup(patcher.stop)
        page.route("**/api/scan", lambda route: route.abort())
        page.evaluate("() => { const box = document.querySelector('#toast'); if (!box.hidden) box.hidePopover(); box.hidden = true; }")
        page.click("#archive-selected")
        self.told("Click Refresh")
        self.assertEqual((chosen(), page.evaluate("document.querySelector('#toast').textContent").split("\n")[0]), ([], "Archived."))
        page.unroute("**/api/scan")

    def test_films_that_could_not_be_archived_stay_chosen(self):
        page, library = self.page, self.library
        folder = self.mcc / "Temporary/UserContent/Halo3/Movie"
        for number in range(3):
            (folder / f"new-{number}.mov").write_bytes(fixtures.sample_film(f"New {number}"))
        library.scan()
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="discover"][data-kind="film"]')
        for number in range(3):
            self.card(f"New {number}").locator("input[type=checkbox]").check()
        chosen = lambda: sorted(page.evaluate("items().filter(item => selection.has(item.key)).map(item => title(item))"))
        copied = []
        import whfm.library as whfm_library
        copy = whfm_library.copy_file

        def broken(source, *args, **values):
            copied.append(source)
            if len(copied) > 1:
                raise OSError("unreadable")
            return copy(source, *args, **values)
        with mock.patch.object(whfm_library, "copy_file", broken):
            page.click("#archive-selected")
            page.wait_for_selector("#toast.error:not([hidden])", timeout=15000)
            library.transfer.thread.join(10)
        self.idle()
        stored = {entry["metadata"].get("title") or entry["metadata"]["name"] for entry in library.state()["entries"] if entry["metadata"]["kind"] == "film"}
        self.assertEqual(len(chosen()), 2, (chosen(), stored))

    def test_a_folder_that_cannot_be_listed_is_not_shown_as_empty(self):
        page, library = self.page, self.library
        real = library.state

        def state():
            result = json.loads(json.dumps(real()))
            result["game_counts"]["profile-a"]["Halo3"]["map"] = None
            result["game_counts"]["profile-a"].setdefault("HaloReach", {})["map"] = None
            result["scan_failed"] = True
            result["warnings"] = [{"code": "scan_file", "path": "C:/MCC/LocalFiles/profile-a/Halo3/Map", "detail": ""}, {"code": "unlisted_original", "path": "C:/Library/files/abc/orphan.mvar"}]
            return result
        patcher = mock.patch.object(library, "state", state)
        patcher.start()
        self.addCleanup(patcher.stop)
        page.reload()
        page.wait_for_selector(".card-open")
        self.assertEqual(page.evaluate("[fullness('profile-a', 'map'), fullness('profile-a', 'map', 'HaloReach'), fullness('profile-b', 'map'), fullness('unknown', 'map')]"), ["?/50", "?", "1/50", "?/50"])
        self.assertIn("? / 50", page.inner_text("#stat-installed"))
        # A file of the library that no entry knows is listed apart, without a way to delete it here.
        page.evaluate("openFiles()")
        self.assertIn("Files in the library without an entry (1)", page.inner_text("#files-content"))
        row = page.locator("#files-content .file-row", has_text="orphan.mvar")
        self.assertEqual((row.locator(".reveal-file").count(), row.locator(".danger").count()), (1, 0))
        self.assertEqual(page.locator("#files-content .file-row", has_text="Map").count(), 1)

    def test_a_folder_that_can_never_be_read_is_named_and_nothing_else(self):
        page, library = self.page, self.library
        locked = str(self.mcc / "LocalFiles/profile-b/Halo3/Map")
        real = library.read_folders

        def read_folders():
            real()
            library.scan_result = {**library.scan_result, "scan_failed": True, "unreadable_folders": [locked]}
        patcher = mock.patch.object(library, "read_folders", read_folders)
        patcher.start()
        self.addCleanup(patcher.stop)
        toast = lambda: page.evaluate("document.querySelector('#toast').textContent")
        hide = lambda: page.evaluate("() => { const box = document.querySelector('#toast'); if (!box.hidden) box.hidePopover(); box.hidden = true; }")
        page.click("#refresh-button")
        self.idle()
        page.wait_for_selector("#toast:not([hidden])")
        self.assertEqual(toast(), f"WHFM cannot read these folders:\n{locked}")
        # The search for names says the same: refreshing would not help.
        hide()
        requests = []

        def incomplete(route):
            requests.append(route.request.url)
            route.fulfill(status=400, json={"error": "scan_incomplete", "values": {"unreadable_folders": [locked]}})

        page.route("**/api/creators/scan", incomplete)
        # A disabled lookup must stop before HTTP. Only enable the UI under the mock.
        page.evaluate("() => startCreatorScan(false)")
        self.assertEqual(requests, [])
        self.assertTrue(library.config["never_lookup"])
        page.evaluate("() => { state.settings.never_lookup = false; }")
        page.evaluate("() => { startCreatorScan(false); }")
        page.wait_for_selector("#toast:not([hidden])")
        self.assertEqual(len(requests), 1)
        self.assertEqual(toast(), f"WHFM cannot read these folders:\n{locked}")
        hide()
        page.unroute("**/api/creators/scan")
        page.route("**/api/creators/scan", lambda route: route.fulfill(status=400, json={"error": "scan_incomplete", "values": {}}))
        page.evaluate("() => { startCreatorScan(false); }")
        page.wait_for_selector("#toast:not([hidden])")
        self.assertIn("Click Refresh, then start the search again", toast())
        page.evaluate("() => { state.settings.never_lookup = true; }")
        self.assertTrue(library.config["never_lookup"])
        # What is done elsewhere is done: no error each time.
        hide()
        entry = next(entry for entry in library.state()["entries"] if entry["metadata"]["name"] == "Alpha")
        page.evaluate("id => openDetail(`entry:${id}`)", entry["id"])
        page.click("#delete-entry")
        page.click("#ask-ok")
        page.wait_for_selector("#toast:not([hidden])")
        self.idle()
        page.wait_for_timeout(200)
        self.assertEqual((toast(), page.evaluate("document.querySelector('#toast').classList.contains('error')")), ("Deleted from the library.", False))
        # Broken off, that is something else, also when a folder was named before.
        hide()

        def broken():
            library.scan_result = {**library.scan_result, "scan_failed": True, "unreadable_folders": []}
            raise sqlite3.OperationalError("locked")
        library.read_folders = broken
        page.click("#refresh-button")
        self.idle()
        page.wait_for_selector("#toast:not([hidden])")
        self.assertIn("could not refresh", toast())

    def test_a_file_without_an_entry_has_a_line_of_its_own(self):
        import whfm.library as whfm_library
        page, library = self.page, self.library
        data = fixtures.sample("Left behind")
        name = whfm_library.hashlib.sha256(data).hexdigest() + ".mvar"
        orphan = library.archive / "files" / ("0a" * 16) / name
        orphan.parent.mkdir(parents=True)
        orphan.write_bytes(data)
        library.save_settings({"detail": 1})
        library.scan()
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        line = page.locator("#unlisted-files")
        # On every level, and not as a file that could not be read: nobody tried to.
        self.assertEqual((line.inner_text(), page.inner_text("#warnings").strip()), ("Files in the library without an entry (1)",) * 2)
        line.click()
        page.wait_for_selector("#files-dialog[open]")
        self.assertEqual(page.locator("#files-content h2").all_inner_texts(), ["Files in the library without an entry (1)"])
        with mock.patch.object(whfm_library, "show_in_file_manager") as shown:
            page.click("#files-content .reveal-file")
            for _ in range(100):
                if shown.called:
                    break
                page.wait_for_timeout(20)
        self.assertTrue(Path(shown.call_args[0][0]).samefile(orphan))
        page.keyboard.press("Escape")
        # They are files of the library, so the line stands only there.
        page.click('[data-view="discover"][data-kind="map"]')
        self.assertEqual((line.count(), page.is_visible("#warnings")), (0, False))
        # Together with one that cannot be read: each by itself, and no heading for base maps where there are none.
        page.evaluate("() => { state.warnings.push({code: 'scan_file', path: 'C:/MCC/locked.mvar', detail: ''}); state.settings.detail = 5; changeView('library', 'map'); }")
        self.assertIn("1 file could not be read.", page.inner_text("#warnings"))
        self.assertNotIn(name, page.inner_text("#warnings"))
        line.click()
        self.assertEqual(page.locator("#files-content h2").all_inner_texts(), ["Unreadable files (1)", "Files in the library without an entry (1)"])
        self.assertEqual(page.locator("#files-content .reveal-file").count(), 2)
        page.keyboard.press("Escape")
        # A folder can only be named.
        page.evaluate("() => { state.warnings.push({code: 'scan_file', path: 'C:/MCC/locked', detail: ''}); state.unreadable_folders = ['C:/MCC/locked']; render(); openFiles(); }")
        self.assertEqual((page.locator("#files-content .file-row").count(), page.locator("#files-content .reveal-file").count()), (3, 2))
        page.keyboard.press("Escape")
        orphan.unlink()
        page.click("#refresh-button")
        self.idle()
        self.assertEqual(line.count(), 0)

    def test_the_report_tells_files_of_others_apart(self):
        page, library = self.page, self.library
        ids = {entry["metadata"]["name"]: entry["id"] for entry in library.state()["entries"]}
        self.without_state("delete_entries", kept=lambda args: ["C:/Library/images/a/shot.webp"], unchecked=lambda args: [], other_files=lambda args: ["C:/Library/images/a/notes.txt"])
        page.evaluate("id => openDetail(`entry:${id}`)", ids["Alpha"])
        page.click("#delete-entry")
        page.click("#ask-ok")
        page.wait_for_function("document.querySelector('#toast').textContent.includes('notes.txt')")
        self.assertEqual(page.evaluate("document.querySelector('#toast').textContent").split("\n")[:4],
                         ["1 file could not be deleted.", "C:/Library/images/a/shot.webp", "These other files were not removed:", "C:/Library/images/a/notes.txt"])

    def test_a_later_message_comes_into_sight_below_a_long_report(self):
        page = self.page
        # Where the message begins, measured from the top of the box, and how high the box is.
        begins = """message => { const box = document.querySelector('#toast'), text = box.firstChild, range = document.createRange();
            range.setStart(text, text.data.lastIndexOf(message)); range.setEnd(text, text.data.lastIndexOf(message) + 5);
            return [range.getBoundingClientRect().top - box.getBoundingClientRect().top, box.clientHeight, box.scrollHeight]; }"""
        report = "\\n".join(["40 files could not be deleted.", *(f"C:/Library/images/{number}/shot.webp" for number in range(40))])
        for width, height in ((1280, 800), (390, 700)):
            page.set_viewport_size({"width": width, "height": height})
            page.evaluate("() => { const box = document.querySelector('#toast'); if (!box.hidden) box.hidePopover(); box.hidden = true; }")
            page.evaluate(f"() => {{ toast('{report}', true); }}")
            top, seen, whole = page.evaluate(begins, "40 files")
            self.assertGreater(whole, seen)
            self.assertTrue(0 <= top < 40, top)  # a report begins at its beginning
            page.evaluate("() => { toast('second failed', true); }")
            top, seen, _ = page.evaluate(begins, "second failed")
            self.assertTrue(0 <= top < seen - 10, (width, top, seen))
            # Also one that is long itself: from its beginning.
            page.evaluate("() => { toast(Array.from({length: 40}, (_, number) => `third ${number}`).join('\\n'), true); }")
            top, seen, _ = page.evaluate(begins, "third 0")
            self.assertTrue(0 <= top < 40, (width, top))

    def test_a_later_message_does_not_hide_an_error(self):
        page = self.page
        text = lambda: page.inner_text("#toast").split("\n")
        error = "document.querySelector('#toast').classList.contains('error')"
        page.evaluate("() => { toast('first failed', true); toast('second done'); }")
        self.assertEqual((text(), page.evaluate(error)), (["first failed", "second done"], True))
        page.evaluate("() => { toast('first failed', true); toast('third failed', true); }")
        self.assertEqual(text(), ["second done", "first failed", "third failed"])  # said again, it is the later one
        page.evaluate("() => { toast('short', true, 50); }")
        page.wait_for_selector("#toast", state="hidden")
        page.evaluate("() => { toast('done'); toast('done again'); }")
        self.assertEqual((text(), page.evaluate(error)), (["done again"], False))

    def test_a_double_click_opens_a_window_and_leaves_it_open(self):
        page = self.page
        page.dblclick("#settings-button")
        page.wait_for_timeout(100)
        self.assertTrue(page.is_visible("#settings-dialog"))
        page.mouse.click(4, 4)
        page.wait_for_selector("#settings-dialog", state="hidden")

    def test_a_new_group_counts_only_when_it_is_new(self):
        page, library = self.page, self.library
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", None), ("Three", 3, "", None))
        groups = lambda: sorted((group["name"], len(group["members"])) for group in library.state()["version_groups"])
        posted = []
        page.on("request", lambda request: posted.append(request.post_data_json["operation"]) if request.url.endswith("/api/versions") else None)
        choose = "ids => { selection = new Set(ids.map(id => `entry:${id}`)); render(); openGroupDialog(); }"

        def save():
            page.click("#group-form .primary")
            self.idle()
        # Two of three into a new group of the same name; the first try never reached the service.
        page.evaluate(choose, [ids["One"], ids["Two"]])
        page.fill("#group-name", "Outpost")
        page.check("#group-confirm")
        back = self.lose("**/api/versions", stored=False, reachable=False)
        save()
        self.assertTrue(page.is_visible("#group-form .form-error"))
        back()
        save()
        page.wait_for_selector("#group-dialog", state="hidden")
        self.assertEqual((groups(), posted), ([("Outpost", 1), ("Outpost", 2)], ["assign", "assign"]))
        # Made without an answer, then given another name: that renames what was made.
        for group in library.state()["version_groups"]:
            library.change_versions("dissolve", group_id=group["id"])
        page.evaluate("action(() => api('state'))")
        self.idle()
        posted.clear()
        page.evaluate(choose, list(ids.values()))
        page.fill("#group-name", "Twins")
        back = self.lose("**/api/versions", reachable=False)
        save()
        self.assertEqual(groups(), [("Twins", 3)])
        back()
        page.fill("#group-name", "Trio")
        save()
        page.wait_for_selector("#group-dialog", state="hidden")
        self.assertEqual((groups(), posted), ([("Trio", 3)], ["assign", "update"]))

    def test_an_own_change_does_not_stand_in_the_way_of_removing_or_dissolving(self):
        page, library = self.page, self.library
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", "One"), ("Three", 3, "", None))
        members = lambda: {member["entry_id"] for group in library.state()["version_groups"] for member in group["members"]}

        def changed_without_answer(field, text):
            page.click(".manage-versions")
            self.pick_version(ids["One"])
            back = self.lose("**/api/versions", reachable=False)
            page.fill(field, text)
            page.click("#version-form .primary")
            self.idle()
            self.assertTrue(page.is_visible("#version-form .form-error"))
            back()

        def do(button, refused=False):
            page.click(button)
            page.click("#ask-ok")
            page.wait_for_selector("#ask-dialog", state="hidden")
            if refused:
                page.wait_for_selector("#version-form .form-error:not([hidden])")
            else:
                page.wait_for_selector("#version-dialog", state="hidden", timeout=5000)
            self.idle()
        for field, text in (("#version-designation", "v7"), ("#version-name", "Castle")):
            changed_without_answer(field, text)
            page.click('.version-row[data-entry="%s"] label' % ids["Three" if text == "v7" else "Two"])
            do("#remove-version")
        self.assertEqual(members(), {ids["One"]})
        library.change_versions("assign", entry_ids=[ids["Two"], ids["Three"]], group_id=self.group)
        page.evaluate("action(() => api('state'))")
        self.idle()
        changed_without_answer("#version-name", "Fort")
        # What another window changed there meanwhile is still asked about anew.
        library.change_versions("update", group_id=self.group, changes={ids["Two"]: {"designation": ["", "theirs"]}})
        do("#dissolve-versions", refused=True)
        self.assertEqual(len(members()), 3)
        page.click("#version-dialog > .close-dialog")
        if page.is_visible("#ask-dialog"):
            page.click("#ask-ok")
        page.wait_for_selector("#version-dialog", state="hidden")
        changed_without_answer("#version-name", "Fort 2")
        do("#dissolve-versions")
        self.assertEqual(members(), set())

    def test_the_folders_are_read_again_when_no_state_came_after_a_deletion(self):
        page, library = self.page, self.library
        folder = self.mcc / "LocalFiles/profile-a/Halo3/Map"
        for name in ("Gamma", "Delta"):
            (folder / f"{name}.mvar").write_bytes(fixtures.sample(name))
        library.archive_sources([source["id"] for source in library.scan()["sources"]])
        library.transfer.thread.join(10)
        real, failing = library.read_folders, []

        def read_folders():
            if failing:
                failing.pop()
                raise sqlite3.OperationalError("database is locked")
            return real()
        patcher = mock.patch.object(library, "read_folders", read_folders)
        patcher.start()
        self.addCleanup(patcher.stop)
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="discover"][data-kind="map"]')
        counted = lambda: page.evaluate("state.folder_counts['profile-a'].map")
        before = counted()
        # The service cannot read the folders right after it: once, and again when the page asks for it. What went is counted all the same.
        for name, failures, left, told in (("Gamma", 1, before - 1, False), ("Delta", 2, before - 2, True)):
            page.evaluate("() => { const toast = document.querySelector('#toast'); toast.hidden = true; toast.textContent = ''; }")
            self.card(name).locator(".card-open").click()
            page.click("#mcc-delete")
            page.wait_for_selector("#ask-dialog[open]")
            failing.extend([1] * failures)
            with page.expect_response("**/api/scan") as rescan:
                page.click("#ask-ok")
            self.assertTrue(rescan.value.ok)
            page.wait_for_function("name => !state.sources.some(source => source.metadata.name === name)", arg=name)
            self.idle()
            page.wait_for_selector("#toast:not([hidden])")
            # Deletion is reported before the follow-up scan. Wait until the page has handled that particular reply.
            page.wait_for_function("number => state.number >= number", arg=rescan.value.json()["number"])
            self.assertEqual((counted(), "Click Refresh" in page.inner_text("#toast"), self.card(name).count(), failing), (left, told, 0, []), name)
        page.click("#refresh-button")
        self.idle()
        self.assertEqual(counted(), before - 2)

    def test_a_deleted_version_leaves_its_group_although_no_state_comes(self):
        page, library = self.page, self.library
        ids, errors = self.seed_versions(("One", 1, "", None), ("Two", 2, "", "One"), ("Three", 3, "", "Two")), []
        page.on("pageerror", lambda error: errors.append(str(error)))
        self.without_state("delete_entries", kept=lambda args: ["C:/Library/files/kept.mvar"])
        group = lambda: page.evaluate("state.version_groups.map(group => group.members.map(member => [member.entry_id, member.parent_id]))")
        for name, left in (("One", [[[ids["Two"], None], [ids["Three"], ids["Two"]]]]), ("Three", [[[ids["Two"], None]]]), ("Two", [])):
            page.click("#refresh-button")
            self.idle()
            page.route("**/api/scan", lambda route: route.abort())
            page.evaluate("id => openDetail(`entry:${id}`)", ids[name])
            page.click("#delete-entry")
            page.click("#ask-ok")
            page.wait_for_function("document.querySelector('#toast').textContent.includes('kept.mvar')")
            page.unroute("**/api/scan")
            self.assertEqual((page.is_visible("#detail-dialog"), [sorted(one) for one in group()]), (False, [sorted(one) for one in left]), name)
            page.evaluate("() => { const toast = document.querySelector('#toast'); toast.hidden = true; toast.textContent = ''; }")
        page.click("#refresh-button")
        self.idle()
        self.assertEqual((group(), errors, {entry["metadata"]["name"] for entry in library.state()["entries"]} & set(ids)), ([], [], set()))

    def test_a_removal_without_an_answer_stands_in_nobodys_way(self):
        page, library = self.page, self.library
        names = ("One", "Two", "Three", "Four")
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", "One"), ("Three", 3, "", None), ("Four", 4, "", "Two"))
        members = lambda: {name for name in names for group in library.state()["version_groups"] for member in group["members"] if member["entry_id"] == ids[name]}

        def do(button, version=None, asked=True):
            if version:
                self.pick_version(ids[version])
            page.click(button)
            if asked:
                page.click("#ask-ok")
            page.wait_for_selector("#ask-dialog", state="hidden")

        def lost(version):
            """Taken out, but neither the answer nor a state came."""
            page.click(".manage-versions")
            back = self.lose("**/api/versions", reachable=False)
            do("#remove-version", version)
            page.wait_for_selector("#version-form .form-error:not([hidden])")
            self.idle()
            back()

        def done():
            page.wait_for_selector("#version-dialog", state="hidden", timeout=5000)
            self.idle()

        def again(*wanted):
            """The group as it was, with these versions."""
            for group in library.state()["version_groups"]:
                library.change_versions("dissolve", group_id=group["id"])
            made = library.change_versions("assign", entry_ids=[ids[name] for name in names], name="Outpost")["version_groups"][0]["id"]
            for name in set(names) - set(wanted):
                library.change_versions("remove", group_id=made, entry_id=ids[name])
            self.open_versions()
        lost("One")
        do("#remove-version", "Three")
        done()
        self.assertEqual(members(), {"Two", "Four"})
        # The same one again: that was done, so nothing is asked, and no other one goes in its place.
        again(*names)
        lost("One")
        do("#remove-version", asked=False)
        done()
        self.assertEqual(members(), {"Two", "Three", "Four"})
        # With something typed the window stays, and the version is out of it.
        again(*names)
        lost("One")
        self.pick_version(ids["Three"])
        page.fill("#version-designation", "typed")
        self.pick_version(ids["One"])
        do("#remove-version", asked=False)
        page.wait_for_function("id => !document.querySelector(`.version-row[data-entry='${id}']`)", arg=ids["One"])
        self.assertEqual((page.is_visible("#version-dialog"), page.is_visible("#version-form .form-error"), members()), (True, False, {"Two", "Three", "Four"}))
        page.click("#version-form .primary")
        done()
        self.assertIn("typed", [member["designation"] for member in library.state()["version_groups"][0]["members"]])
        again(*names)
        lost("One")
        do("#remove-version", asked=False)
        done()
        lost("Two")
        do("#dissolve-versions")
        done()
        self.assertEqual(members(), set())
        # The last one takes the group with it.
        again("One")
        lost("One")
        do("#dissolve-versions", asked=False)
        done()
        self.assertEqual(members(), set())
        # What is typed for another version after that is saved.
        again(*names)
        lost("One")
        self.pick_version(ids["Three"])
        page.fill("#version-designation", "v3")
        page.click("#version-form .primary")
        done()
        stored = {member["entry_id"]: member["designation"] for member in library.state()["version_groups"][0]["members"]}
        self.assertEqual((stored[ids["Three"]], members()), ("v3", {"Two", "Three", "Four"}))
        # What another window changed meanwhile is still asked about anew.
        lost("Two")
        library.change_versions("update", group_id=library.state()["version_groups"][0]["id"], changes={ids["Four"]: {"designation": ["", "theirs"]}})
        do("#dissolve-versions")
        page.wait_for_selector("#version-form .form-error:not([hidden])")
        self.idle()
        self.assertEqual(members(), {"Three", "Four"})

    def test_a_group_made_without_an_answer_belongs_to_its_own_maps(self):
        page, library = self.page, self.library
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", None), ("Three", 3, "", None), ("Four", 4, "", None))
        names = {entry_id: name for name, entry_id in ids.items()}
        groups = lambda: sorted((group["name"], sorted(names[member["entry_id"]] for member in group["members"])) for group in library.state()["version_groups"])
        library.change_versions("dissolve", group_id=self.group)
        page.click("#refresh-button")
        self.idle()

        def choose(*wanted):
            page.evaluate("ids => { selection = new Set(ids.map(id => `entry:${id}`)); render(); openGroupDialog(); }", [ids[name] for name in wanted])
            page.wait_for_selector("#group-dialog[open]")

        def save(name):
            page.fill("#group-name", name)
            page.click("#group-form .primary")
            self.idle()

        def give_up():
            page.wait_for_selector("#group-form .form-error:not([hidden])")
            page.keyboard.press("Escape")
            page.wait_for_selector("#group-dialog", state="hidden")
        # Made without an answer, given up, and then two others while the state still cannot be asked for.
        choose("One", "Two")
        back = self.lose("**/api/versions", reachable=False)
        save("Pair 1")
        give_up()
        choose("Three", "Four")
        back()
        save("Pair 2")
        page.wait_for_selector("#group-dialog", state="hidden")
        self.assertEqual(groups(), [("Pair 1", ["One", "Two"]), ("Pair 2", ["Four", "Three"])])
        # The same maps again with another name: that is the group made before, and it is renamed.
        for group in library.state()["version_groups"]:
            library.change_versions("dissolve", group_id=group["id"])
        page.click("#refresh-button")
        self.idle()
        choose("One", "Two")
        back = self.lose("**/api/versions", reachable=False)
        save("First")
        give_up()
        choose("Two", "One")
        back()
        save("Second")
        page.wait_for_selector("#group-dialog", state="hidden")
        self.assertEqual(groups(), [("Second", ["One", "Two"])])

    def test_a_second_lost_answer_does_not_leave_the_wrong_name(self):
        page, library = self.page, self.library
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", None))
        for last in ("A", "C"):
            for group in library.state()["version_groups"]:
                library.change_versions("dissolve", group_id=group["id"])
            page.click("#refresh-button")
            self.idle()
            page.evaluate("ids => { selection = new Set(ids.map(id => `entry:${id}`)); render(); openGroupDialog(); }", list(ids.values()))
            for step, name in enumerate(("A", "B", last)):
                asked = []
                if step < 2:
                    back = self.lose("**/api/versions")
                    # Before the second try the state can be asked for; after it that answer is lost, too.
                    page.route("**/api/state", lambda route: route.continue_() if asked.append(1) or len(asked) <= step else route.abort())
                page.fill("#group-name", name)
                page.click("#group-form .primary")
                self.idle()
                if step < 2:
                    self.assertTrue(page.is_visible("#group-form .form-error"))
                    self.assertEqual([group["name"] for group in library.state()["version_groups"]], [name])
                    back()
            page.wait_for_selector("#group-dialog", state="hidden")
            self.assertEqual([(group["name"], len(group["members"])) for group in library.state()["version_groups"]], [(last, 2)])

    def test_a_change_taken_back_before_its_answer_stays_a_draft(self):
        page, library = self.page, self.library
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", None), ("Three", 3, "", None))
        names = {entry_id: name for name, entry_id in ids.items()}
        listed = lambda: [names[entry_id] for entry_id in page.locator(".version-row").evaluate_all("rows => rows.map(row => row.dataset.entry)")]
        group = lambda: library.state()["version_groups"][0]
        kept = lambda: page.evaluate("sessionStorage.getItem('whfm-versions')")

        def opened():
            page.click(".manage-versions")
            self.pick_version(ids["One"])

        def changed_and_taken_back():
            """Saved without an answer, then everything as it was before."""
            opened()
            before = (page.input_value("#version-name"), page.input_value("#version-designation"), listed())
            page.fill("#version-name", "Castle")
            page.fill("#version-designation", "v1")
            page.locator(f'.version-row[data-entry="{ids["One"]}"] [data-step="up"]').click()
            back = self.lose("**/api/versions", reachable=False)
            page.click("#version-form .primary")
            self.idle()
            self.assertEqual(group()["name"], "Castle")
            back()
            page.fill("#version-name", before[0])
            page.fill("#version-designation", before[1])
            page.click("#version-sort-date")
            self.assertEqual(listed(), before[2])
            return before
        before = changed_and_taken_back()
        self.assertIsNotNone(kept())
        self.open_versions()  # loads the page again
        opened()
        self.assertEqual((page.input_value("#version-name"), page.input_value("#version-designation"), listed()), before)
        page.click("#version-form .primary")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertEqual((group()["name"], next(member["designation"] for member in group()["members"] if member["entry_id"] == ids["One"]), kept()), (before[0], "", None))
        self.assertTrue(all(member["position"] is None for member in group()["members"]))
        # Without a reload the same, and closing it asks first.
        self.open_versions()
        before = changed_and_taken_back()
        page.click("#version-dialog > .close-dialog")
        page.wait_for_selector("#ask-dialog[open]")
        page.click("#ask-cancel")
        page.click("#version-form .primary")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertEqual((group()["name"], kept()), (before[0], None))
        # A change that was refused is no such case: taken back, nothing is left of it.
        self.open_versions()
        opened()
        page.fill("#version-name", "Refused")
        page.route("**/api/versions", lambda route: route.fulfill(status=400, json={"error": "version_changed", "values": {}}))
        page.click("#version-form .primary")
        self.idle()
        page.unroute("**/api/versions")
        page.fill("#version-name", before[0])
        self.assertIsNone(kept())

    def test_what_was_typed_for_a_deleted_version_leaves_the_tab(self):
        page, library = self.page, self.library
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", None), ("Three", 3, "", None))
        kept = lambda: page.evaluate("sessionStorage.getItem('whfm-versions') || ''")
        page.click(".manage-versions")
        for name in ("One", "Two"):
            self.pick_version(ids[name])
            page.fill("#version-designation", f"private {name}")
        self.pick_version(ids["Three"])
        page.select_option("#version-parent", ids["One"])
        page.locator(f'.version-row[data-entry="{ids["Three"]}"] [data-step="down"]').click()
        self.open_versions()  # loads the page again
        self.assertIn("private One", kept())
        page.evaluate("id => openDetail(`entry:${id}`)", ids["One"])
        page.click("#delete-entry")
        page.click("#ask-ok")
        page.wait_for_function("id => !state.entries.some(entry => entry.id === id)", arg=ids["One"])
        self.idle()
        self.assertEqual((ids["One"] in kept(), "private One" in kept(), "private Two" in kept()), (False, False, True))
        page.click(".manage-versions")
        self.pick_version(ids["Two"])
        self.assertEqual(page.input_value("#version-designation"), "private Two")
        page.click("#version-form .primary")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertEqual({member["entry_id"]: member["designation"] for member in library.state()["version_groups"][0]["members"]}, {ids["Two"]: "private Two", ids["Three"]: ""})
        # Nothing is left when only the deleted one had a draft, and an open window does not put it back.
        page.click(".manage-versions")
        self.pick_version(ids["Three"])
        page.fill("#version-designation", "private Three")
        library.delete_entries([ids["Three"]])
        page.evaluate("() => { action(() => api('state')); }")
        page.wait_for_function("id => !state.entries.some(entry => entry.id === id)", arg=ids["Three"])
        self.idle()
        self.assertEqual(kept(), "")
        page.fill("#version-designation", "private Three again")
        self.assertNotIn("private", kept())

    def test_the_question_names_the_group_as_it_is_stored(self):
        page, library = self.page, self.library
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", None), ("Three", 3, "", None))
        page.click(".manage-versions")
        self.pick_version(ids["One"])

        def lost(name, designation):
            back = self.lose("**/api/versions", reachable=False)
            page.fill("#version-name", name)
            page.fill("#version-designation", designation)
            page.click("#version-form .primary")
            page.wait_for_selector("#version-form .form-error:not([hidden])")
            self.idle()
            return back
        lost("Castle", "v7")()
        page.click("#dissolve-versions")
        page.wait_for_selector("#ask-dialog[open]")
        self.assertIn("Castle", page.inner_text("#ask-text"))
        page.click("#ask-cancel")
        lost("Tower", "v8")()
        page.click("#remove-version")
        page.wait_for_selector("#ask-dialog[open]")
        self.assertIn("v8", page.inner_text("#ask-text"))
        page.click("#ask-cancel")
        lost("Fort", "v9")()
        page.click("#dissolve-versions")
        page.wait_for_selector("#ask-dialog[open]")
        self.assertIn("Fort", page.inner_text("#ask-text"))
        page.click("#ask-ok")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.idle()
        self.assertEqual(library.state()["version_groups"], [])

    def test_no_question_about_versions_without_knowing_what_is_stored(self):
        page, library = self.page, self.library
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", "One"), ("Three", 3, "", None))
        group = lambda: [(one["name"], len(one["members"])) for one in library.state()["version_groups"]]
        page.click(".manage-versions")
        self.pick_version(ids["One"])
        back = self.lose("**/api/versions", reachable=False)
        page.fill("#version-name", "Castle")
        page.fill("#version-designation", "v7")
        page.click("#version-form .primary")
        page.wait_for_selector("#version-form .form-error:not([hidden])")
        self.idle()
        self.assertEqual(group(), [("Castle", 3)])
        # The state still cannot be asked for: no question with the old name, and what is wrong is said.
        for button in ("#dissolve-versions", "#remove-version"):
            page.evaluate("document.querySelector('#version-form .form-error').hidden = true")
            page.click(button)
            page.wait_for_selector("#version-form .form-error:not([hidden])")
            self.assertEqual((page.is_visible("#ask-dialog"), page.is_visible("#version-dialog"), group()), (False, True, [("Castle", 3)]), button)
        back()
        page.click("#remove-version")
        page.wait_for_selector("#ask-dialog[open]")
        self.assertIn("v7", page.inner_text("#ask-text"))
        # Changed while the question stands: it does not count for that.
        library.change_versions("update", group_id=library.state()["version_groups"][0]["id"], changes={ids["One"]: {"designation": ["v7", "theirs"]}})
        page.click("#ask-ok")
        page.wait_for_selector("#version-form .form-error:not([hidden])")
        self.idle()
        self.assertEqual(group(), [("Castle", 3)])

    def test_a_group_window_asks_anew_when_its_maps_moved_meanwhile(self):
        page, library = self.page, self.library
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", None), ("Three", 3, "", None))
        names = {entry_id: name for name, entry_id in ids.items()}
        groups = lambda: sorted((group["name"], sorted(names[member["entry_id"]] for member in group["members"])) for group in library.state()["version_groups"])
        library.change_versions("dissolve", group_id=self.group)
        page.click("#refresh-button")
        self.idle()

        def choose(*wanted):
            page.evaluate("ids => { selection = new Set(ids.map(id => `entry:${id}`)); render(); openGroupDialog(); }", [ids[name] for name in wanted])
            page.wait_for_selector("#group-dialog[open]")

        def save():
            page.click("#group-form .primary")
            self.idle()
        choose("One", "Two")
        back = self.lose("**/api/versions", reachable=False)
        page.fill("#group-name", "Pair")
        save()
        page.keyboard.press("Escape")
        page.wait_for_selector("#group-dialog", state="hidden")
        choose("Two", "Three")
        back()
        page.fill("#group-name", "Other")
        save()
        # Refused, as one of them is in a group by now. The window says so and lets it be confirmed.
        page.wait_for_selector("#group-form .form-error:not([hidden])")
        self.assertEqual((groups(), page.input_value("#group-name"), page.is_visible("#group-warning"), page.is_disabled("#group-form .primary")), ([("Pair", ["One", "Two"])], "Other", True, True))
        self.assertIn("Pair", page.inner_text("#group-moves"))
        self.assertIn("Pair", page.locator("#group-target option").all_inner_texts())
        page.check("#group-confirm")
        save()
        page.wait_for_selector("#group-dialog", state="hidden")
        self.assertEqual(groups(), [("Other", ["Three", "Two"]), ("Pair", ["One"])])

    def test_text_for_a_deleted_entry_is_nowhere_on_the_page(self):
        page, library = self.page, self.library
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", None), ("Three", 3, "", None))
        everything = """() => [document.documentElement.innerHTML, ...[...document.querySelectorAll('input, textarea, select')].map(field => field.value),
            JSON.stringify([...unanswered.values()]), JSON.stringify([...detailDrafts]), JSON.stringify([...versionDrafts]), JSON.stringify({...sessionStorage})].join(' ')"""
        # A note that is stored and one that is typed, a version's name that is stored and one whose answer was lost.
        page.evaluate("id => openDetail(`entry:${id}`)", ids["One"])
        page.fill("#edit-form [name=notes]", "secret stored")
        page.click("#edit-form button.button")
        self.idle()
        page.fill("#edit-form [name=notes]", "secret typed")
        page.keyboard.press("Escape")
        page.wait_for_selector("#detail-dialog", state="hidden")
        page.click(".manage-versions")
        self.pick_version(ids["One"])
        back = self.lose("**/api/versions", reachable=False)
        page.fill("#version-designation", "secret mark")
        page.click("#version-form .primary")
        page.wait_for_selector("#version-form .form-error:not([hidden])")
        self.idle()
        back()
        page.keyboard.press("Escape")
        page.wait_for_function("document.querySelector('#ask-dialog').open || !document.querySelector('#version-dialog').open")
        if page.is_visible("#ask-dialog"):
            page.click("#ask-ok")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertIn("secret", page.evaluate(everything))
        page.click("#refresh-button")  # the group is another by now, and the question is to count for that
        self.idle()
        page.evaluate("id => openDetail(`entry:${id}`)", ids["One"])
        page.click("#delete-entry")
        page.click("#ask-ok")
        page.wait_for_function("id => !state.entries.some(entry => entry.id === id)", arg=ids["One"])
        self.idle()
        page.wait_for_timeout(100)
        text = page.evaluate(everything)
        self.assertNotIn("secret", text, text[max(0, text.find("secret") - 150):text.find("secret") + 60])
        # What is typed for the others is untouched.
        page.evaluate("id => openDetail(`entry:${id}`)", ids["Two"])
        page.fill("#edit-form [name=notes]", "kept")
        page.keyboard.press("Escape")
        page.wait_for_selector("#detail-dialog", state="hidden")
        page.evaluate("id => openDetail(`entry:${id}`)", ids["Two"])
        self.assertEqual(page.input_value("#edit-form [name=notes]"), "kept")

    def test_a_note_taken_back_is_no_draft_after_saving(self):
        page, library = self.page, self.library
        entry = next(entry for entry in library.state()["entries"] if entry["metadata"]["kind"] == "map")
        field = "#edit-form [name=notes]"
        stored = lambda: next(one["notes"] for one in library.state()["entries"] if one["id"] == entry["id"])
        page.evaluate("id => openDetail(`entry:${id}`)", entry["id"])
        for reached in (False, True):  # whether the first one was stored
            page.fill(field, "typed")
            back = self.lose("**/api/entry", stored=reached, reachable=False)
            page.click("#edit-form button.button")
            self.idle()
            back()
            page.fill(field, "")
            page.click("#edit-form button.button")
            page.wait_for_function("document.querySelector('#toast').textContent.includes('Changes saved')")
            self.idle()
            self.assertEqual((stored(), page.input_value(field), page.get_attribute("#edit-form", "data-dirty"), page.evaluate("sessionStorage.getItem('whfm-details')")), ("", "", None, None), reached)
        # Another window wrote something meanwhile: there is nothing of this one to save, and it shows that.
        page.fill(field, "typed")
        back = self.lose("**/api/entry", stored=False, reachable=False)
        page.click("#edit-form button.button")
        self.idle()
        back()
        library.edit_entry(entry["id"], {"notes": "theirs"})
        page.fill(field, "")
        page.click("#edit-form button.button")
        page.wait_for_function("document.querySelector('#edit-form [name=notes]').value === 'theirs'")
        self.idle()
        self.assertEqual((stored(), page.get_attribute("#edit-form", "data-dirty"), page.evaluate("sessionStorage.getItem('whfm-details')")), ("theirs", None, None))

    def test_the_question_for_several_places_names_the_one_that_is_left(self):
        page, library = self.page, self.library
        for profile, name in (("profile-a", "Gamma"), ("profile-b", "Gamma"), ("profile-b", "Delta")):
            (self.mcc / f"LocalFiles/{profile}/Halo3/Map/{name}.mvar").write_bytes(fixtures.sample(name))
        library.scan()
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="discover"][data-kind="map"]')
        for name in ("Gamma", "Delta"):
            self.card(name).locator("input[type=checkbox]").check()
        page.click("#mcc-delete-selected")
        page.wait_for_selector("#delete-dialog[open]")
        place = lambda name: page.locator(f'#delete-places [value="{name}"]')
        self.assertEqual(page.inner_text("#delete-dialog h2"), "Delete from MCC")
        place("profile-b").uncheck()
        self.assertEqual(page.inner_text("#delete-dialog h2"), "Gamma · Halo 3")
        place("profile-a").uncheck()
        self.assertEqual(page.inner_text("#delete-dialog h2"), "Delete from MCC")
        place("profile-b").check()
        self.assertEqual(page.inner_text("#delete-dialog h2"), "Delete from MCC")

    def test_a_draft_of_versions_outlives_a_reload(self):
        page, library = self.page, self.library
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", None), ("Three", 3, "", None))
        stored = lambda: {member["entry_id"]: member["designation"] for member in library.state()["version_groups"][0]["members"]}
        kept = lambda: page.evaluate("sessionStorage.getItem('whfm-versions')")
        names = {entry_id: name for name, entry_id in ids.items()}
        listed = lambda: [names[entry_id] for entry_id in page.locator(".version-row").evaluate_all("rows => rows.map(row => row.dataset.entry)")]

        def opened(name="One"):
            page.click(".manage-versions")
            self.pick_version(ids[name])
        opened()
        page.fill("#version-designation", "typed")
        page.fill("#version-name", "Castle")
        page.locator(f'.version-row[data-entry="{ids["One"]}"] [data-step="up"]').click()
        self.pick_version(ids["Two"])
        page.select_option("#version-parent", ids["One"])
        order = listed()
        self.open_versions()  # loads the page again
        opened()
        self.assertEqual((page.input_value("#version-designation"), page.input_value("#version-name"), listed()), ("typed", "Castle", order))
        self.pick_version(ids["Two"])
        self.assertEqual(page.input_value("#version-parent"), ids["One"])
        page.click("#version-form .primary")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertEqual((stored()[ids["One"]], library.state()["version_groups"][0]["name"], kept()), ("typed", "Castle", None))
        # Saved without an answer, typed on, loaded again: it goes on from what was stored.
        self.open_versions()
        opened()
        self.lose("**/api/versions", reachable=False)
        page.fill("#version-designation", "sent")
        page.click("#version-form .primary")
        self.idle()
        page.fill("#version-designation", "later")
        page.unroute("**/api/versions")
        page.unroute("**/api/state")
        self.open_versions()
        opened()
        self.assertEqual((stored()[ids["One"]], page.input_value("#version-designation")), ("sent", "later"))
        # What another window changed meanwhile is shown, not written over; the rest of the draft stays.
        self.pick_version(ids["Three"])
        page.fill("#version-designation", "mine")
        library.change_versions("update", group_id=self.group, changes={ids["Three"]: {"designation": ["", "theirs"]}})
        self.open_versions()
        opened("Three")
        self.assertEqual(page.input_value("#version-designation"), "theirs")
        page.click("#version-form .primary")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertEqual((stored()[ids["One"]], stored()[ids["Three"]]), ("later", "theirs"))
        # Discarded is discarded, and a group that is gone leaves nothing.
        opened()
        page.fill("#version-designation", "private")
        page.click("#version-dialog > .close-dialog")
        page.click("#ask-ok")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertIsNone(kept())
        opened()
        page.fill("#version-designation", "private")
        self.assertIn("private", kept())
        library.change_versions("dissolve", group_id=self.group)
        page.reload()
        page.wait_for_selector(".card-open")
        self.assertIsNone(kept())

    def test_a_version_window_outlives_a_version_taken_out_elsewhere(self):
        page, library, errors = self.page, self.library, []
        page.on("pageerror", lambda error: errors.append(str(error)))
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "v2", "One"), ("Three", 3, "", None))
        page.click(".manage-versions")
        self.pick_version(ids["Two"])
        library.change_versions("remove", group_id=self.group, entry_id=ids["Two"])
        page.evaluate("action(() => api('state'))")  # as after anything else that brings a new state
        page.wait_for_function("id => !versionIndex.has(id)", arg=ids["Two"])
        page.fill("#version-designation", "typed")
        self.assertEqual(page.locator(".version-row").count(), 3)
        page.click("#remove-version")
        self.assertIn("Two", page.inner_text("#ask-dialog"))
        page.click("#ask-ok")
        page.wait_for_selector("#version-form .form-error:not([hidden])")
        self.assertEqual((errors, len(library.state()["version_groups"][0]["members"])), ([], 2))

    def test_an_order_put_back_is_no_draft(self):
        page = self.page
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", None), ("Three", 3, "", None))
        self.library.change_versions("update", group_id=self.group, changes={}, order=[None, [ids["One"], ids["Three"], ids["Two"]]])
        self.open_versions()
        page.click(".manage-versions")
        step = lambda name, way: page.locator(f'.version-row[data-entry="{ids[name]}"] [data-step="{way}"]').click()
        self.pick_version(ids["One"])
        step("One", "up")
        page.keyboard.press("Escape")
        page.wait_for_selector("#ask-dialog[open]")
        page.click("#ask-cancel")
        step("One", "down")
        page.keyboard.press("Escape")
        page.wait_for_selector("#version-dialog", state="hidden", timeout=3000)

    def test_a_list_window_names_the_lists_as_they_are_now(self):
        self.seed_lists()
        page, library = self.page, self.library
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        lists = [label for label in library.state()["labels"] if label["as_list"]]
        page.select_option("#label-filter", lists[0]["id"])
        library.edit_label(lists[0]["id"], "Renamed A")
        library.edit_label(lists[1]["id"], "Renamed B")
        page.click("#list-switch")
        page.select_option("#list-form [name=list_from]", lists[1]["id"])
        page.wait_for_function("document.querySelector('#list-dialog-title').textContent.includes('Renamed A')", timeout=5000)
        self.assertEqual(page.locator("#list-form [name=list_from]").evaluate("field => field.selectedOptions[0].textContent"), "Renamed B")

    def test_the_language_of_map_names_shows_even_when_its_file_did_not_come(self):
        page = self.page
        self.library.save_settings({"map_names": "de"})
        page.route("**/locales/de.json", lambda route: route.abort())
        page.reload()
        page.wait_for_selector(".card-open")
        page.click("#settings-button")
        chosen = page.locator("#settings-form [name=map_names]").evaluate("field => [field.value, field.selectedOptions[0]?.textContent]")
        self.assertEqual(chosen, ["de", "Deutsch"])
        self.assertEqual(self.library.config["map_names"], "de")

    def test_one_new_copy_beyond_the_limit_is_one(self):
        values = "count => errorText('target_full', {folder: 'temporary', kind: 'film', count: 12, limit: 12, empty: 0, needed: count})"
        self.assertIn("1 new copy would exceed", self.page.evaluate(values, 1))
        self.assertIn("2 new copies would exceed", self.page.evaluate(values, 2))
        self.library.save_settings({"language": "de"})
        self.page.reload()
        self.page.wait_for_selector(".card-open")
        self.assertIn("1 neue Kopie würde", self.page.evaluate(values, 1))

    def test_a_refused_folder_keeps_what_was_typed_and_shows_the_rest_anew(self):
        page, library = self.page, self.library
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", None))
        folder = library.create_folder("map", "Forts", "old", "teal", games=["Halo3"])["folder_id"]
        library.move_to_folder([ids["One"]], folder)
        self.open_versions()
        page.locator(".folder-open").click()
        page.click("#edit-folder")
        page.fill("#folder-form [name=name]", "Castles")
        library.edit_folder(folder, "Bases", "written meanwhile", "", games=["Halo3", "HaloReach"], cover=library.convert_folder_cover(fixtures.PNG))
        page.click("#folder-form .primary")
        page.wait_for_selector("#folder-form .form-error:not([hidden])")
        shown = lambda: page.evaluate("""() => { const form = document.querySelector('#folder-form').elements;
            return [form.name.value, form.description.value, form.color.value, form.all_games.checked, [...document.querySelectorAll('#folder-game-options input:checked')].map(box => box.value).sort()]; }""")
        self.assertEqual(shown(), ["Castles", "written meanwhile", "", False, ["Halo3", "HaloReach"]])
        self.assertTrue(page.is_visible("#folder-preview"))  # the new picture, too
        page.click("#folder-form .primary")  # seen now, so this click counts
        page.wait_for_selector("#folder-dialog", state="hidden")
        saved = library.state()["folders"][0]
        self.assertEqual((saved["name"], saved["description"], saved["color"], saved["games"], bool(saved["cover_id"])), ("Castles", "written meanwhile", "", ["Halo3", "HaloReach"], True))

    def test_the_list_of_base_maps_deletes_what_it_shows(self):
        page, library = self.page, self.library
        folder = self.mcc / "Temporary/UserContent/Halo3/Map"
        folder.mkdir(parents=True, exist_ok=True)
        path = lambda name: folder / f"base-{name}.mvar"
        for name, map_id in (("a", 520), ("b", 740)):
            path(name).write_bytes(fixtures.sample_base_map(map_id))
        library.scan()
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="discover"][data-kind="map"]')
        page.click("#skipped-info")
        paths = lambda: [Path(text).name for text in page.locator("#files-content .file-path").all_inner_texts()]
        self.assertEqual(paths(), ["base-a.mvar", "base-b.mvar"])
        page.click("#delete-all-empty")
        path("a").unlink()  # while the question stands there, a refresh in the background
        path("c").write_bytes(fixtures.sample_base_map(300))
        library.scan()
        page.evaluate("async () => { state = await api('state'); render(); }")
        self.assertEqual(paths(), ["base-b.mvar", "base-c.mvar"])  # the open window follows
        with page.expect_request("**/api/mcc/delete-empty") as sent:
            page.click("#ask-ok")
        self.assertEqual([Path(file["path"]).name for file in sent.value.post_data_json["files"]], ["base-a.mvar", "base-b.mvar"])  # what the question meant
        page.wait_for_function("!document.body.classList.contains('busy')")
        self.assertTrue(path("b").is_file() and path("c").is_file())
        path("b").write_bytes(fixtures.sample_base_map(470))  # changed since the last refresh: the window learns it by itself
        shown = page.locator("#files-content .file-row strong").first.inner_text()
        page.locator("#files-content .delete-empty").first.click()
        page.click("#ask-ok")
        page.wait_for_function("name => document.querySelector('#files-content .file-row strong').textContent !== name", arg=shown)
        self.assertTrue(path("b").is_file())
        page.locator("#files-content .delete-empty").first.click()
        page.click("#ask-ok")
        page.wait_for_function("document.querySelectorAll('#files-content .file-row').length === 1")
        self.assertFalse(path("b").is_file())
        path("c").unlink()  # gone in MCC meanwhile: it leaves the window, too
        page.locator("#files-content .delete-empty").first.click()
        page.click("#ask-ok")
        page.wait_for_function("document.querySelectorAll('#files-content .file-row').length === 0")

    def test_a_drop_moves_only_what_was_dragged_here(self):
        page, library = self.page, self.library
        self.seed_maps(3)
        folder = library.create_folder("map", "Forts")["folder_id"]
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        drag = """([kind, from, payload]) => { const data = window.testData ||= {}, type = 'application/x-whfm-entries';
            const event = new DragEvent(kind, {bubbles: true, cancelable: true, dataTransfer: new DataTransfer()});
            if (payload !== null) event.dataTransfer.setData(type, payload);
            document.querySelector(from).dispatchEvent(event);
            if (kind === 'dragstart') data.payload = event.dataTransfer.getData(type);
            return [event.defaultPrevented, data.payload]; }"""
        card, target = "#grid .card[draggable=true]", f'.folder-card[data-folder="{folder}"]'
        _, own = page.evaluate(drag, ["dragstart", card, None])
        for payload in ("someone-else", own.replace(library.archive.name, "Another")):
            page.evaluate(drag, ["drop", target, payload])  # from another window, after an own drag that was given up
        page.wait_for_timeout(200)
        self.assertEqual([entry["folder_id"] for entry in library.state()["entries"] if entry["folder_id"]], [])
        page.evaluate(drag, ["dragstart", card, None])
        page.evaluate(drag, ["dragend", card, None])
        self.assertFalse(page.evaluate(drag, ["dragover", target, "x"])[0])  # over: nothing of this window is on its way
        _, own = page.evaluate(drag, ["dragstart", card, None])
        page.evaluate(drag, ["drop", target, own])
        page.wait_for_function("folder => state.entries.filter(entry => entry.folder_id === folder).length === 1", arg=folder)

    def test_a_list_window_of_another_mcc_folder_closes(self):
        self.seed_lists()
        page, library = self.page, self.library
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        second = self.root / "Second-MCC"
        shutil.copytree(self.mcc, second)
        label = next(label for label in library.state()["labels"] if label["as_list"])
        for change_first in (True, False):
            page.select_option("#label-filter", label["id"])
            if change_first:
                library.save_settings({"mcc_root": str(second)})  # another window
                page.click("#list-install")
            else:
                page.click("#list-install")
                page.wait_for_selector("#list-go:not([hidden])")
                library.save_settings({"mcc_root": str(self.mcc)})
                page.click("#list-go")
            page.wait_for_function("document.querySelector('#toast').textContent.includes('Nothing was installed')")
            page.wait_for_selector("#list-dialog", state="hidden")
            self.assertEqual(page.evaluate("state.settings.mcc_root"), library.config["mcc_root"])
            page.evaluate("document.querySelector('#toast').textContent = ''")

    def test_saving_the_settings_sends_only_what_was_changed(self):
        page, library = self.page, self.library
        page.click("#settings-button")
        page.click("#tab-mcc")
        other = self.root / "Other-MCC"
        (other / "LocalFiles/profile-a/Halo3/Map").mkdir(parents=True)
        library.save_settings({"mcc_root": str(other)})  # another window changes the folder, this one something else
        page.click("#tab-images")
        page.check("#settings-form [name=keep_originals]")
        with page.expect_request("**/api/settings") as sent:
            page.click("#settings-actions .primary")
        self.assertEqual(set(sent.value.post_data_json), {"archive", "keep_originals"})
        page.wait_for_selector("#settings-dialog", state="hidden")
        self.assertEqual((library.config["mcc_root"], library.config["keep_originals"]), (str(other), True))
        self.assertEqual(page.evaluate("state.settings.mcc_root"), str(other))

    def test_a_tall_header_lets_its_cards_be_seen(self):
        page = self.page
        page.set_viewport_size({"width": 1100, "height": 640})
        ids = self.seed_versions(("First", 1, "", None), *[(f"Fork {number:02d}", number + 1, "", "First") for number in range(1, 24)])
        self.assertGreater(page.locator(".version-tile").bounding_box()["height"], 500)
        for name in ("First", "Fork 08", "Fork 23"):
            card = self.card(name).locator(".card-open")
            card.evaluate("card => card.scrollIntoView({block: 'center'})")
            self.assertTrue(card.evaluate("""card => { const box = card.getBoundingClientRect();
                return card.contains(document.elementFromPoint(box.x + box.width / 2, Math.min(innerHeight, box.bottom) - 20)); }"""), name)
        page.locator(f'.version-point[data-entry="{ids["First"]}"]').focus()
        page.keyboard.press("End")
        place = lambda: page.locator(f'.version-point[data-entry="{ids["Fork 23"]}"]').bounding_box()
        self.assertTrue(0 <= place()["y"] and place()["y"] + place()["height"] <= 640, place())
        page.keyboard.press("Space")  # its card lies far below, but the keyboard is here
        page.wait_for_timeout(200)
        self.assertEqual(page.evaluate("[document.activeElement.dataset.entry, selection.size]"), [ids["Fork 23"], 1])
        self.assertTrue(0 <= place()["y"] and place()["y"] + place()["height"] <= 640, place())

    def test_going_back_through_the_cards_nothing_lies_behind_the_header(self):
        page = self.page
        page.set_viewport_size({"width": 1440, "height": 900})
        self.seed_versions(*[(f"Hangar {number:02d}", number, "", None) for number in range(1, 17)])
        self.card("Hangar 16").locator(".card-open").focus()
        hidden, stations = [], 0
        for _ in range(28):
            page.keyboard.press("Shift+Tab")
            page.wait_for_timeout(20)
            seen = page.evaluate("""() => { const own = document.activeElement, box = own.getBoundingClientRect(), head = document.querySelector('.version-tile').getBoundingClientRect();
                return own.closest('.version-member') ? [own.className, box.top >= head.bottom - 1] : null; }""")
            if seen is None:
                break
            stations += 1
            if not seen[1]:
                hidden.append(seen[0])
        self.assertGreater(stations, 20)
        self.assertEqual(hidden, [])

    def test_the_keyboard_starts_where_the_timeline_shows_and_only_its_keys_frame(self):
        page = self.page
        page.set_viewport_size({"width": 340, "height": 800})
        ids = self.seed_versions(*[(f"Hangar {number:02d}", number, "", None) for number in range(1, 25)])
        focused = lambda: page.evaluate("document.activeElement.dataset.entry")
        visible = """() => { const own = document.activeElement.getBoundingClientRect(), track = document.querySelector('.version-track').getBoundingClientRect();
            return own.left >= track.left - 1 && own.right <= track.right + 1; }"""
        page.locator(".version-move.older").evaluate("button => button.focus()")
        page.locator(".version-toggle").focus()
        page.keyboard.press("Tab")
        while not focused():
            page.keyboard.press("Tab")
        self.assertEqual(focused(), ids["Hangar 01"])
        for _ in range(6):
            page.keyboard.press("ArrowRight")
        page.keyboard.press("Space")
        page.wait_for_timeout(200)
        self.assertEqual((focused(), page.evaluate(visible)), (ids["Hangar 07"], True))
        page.set_viewport_size({"width": 1440, "height": 900})
        self.open_versions()
        page.locator(f'.version-point[data-entry="{ids["Hangar 02"]}"]').click()
        page.mouse.move(5, 5)
        page.wait_for_function("!document.querySelector('.card.pointed')")
        for key in ("Shift", "Control", "Alt", "a"):
            page.keyboard.press(key)
            self.assertEqual(page.locator(".card.pointed").count(), 0, key)
        page.keyboard.press("ArrowRight")
        self.assertEqual(page.locator(".card.pointed").count(), 1)

    def test_an_open_folder_closes_for_a_game_without_entries(self):
        page, library = self.page, self.library
        reach = self.mcc / "LocalFiles/profile-a/HaloReach/GameType"
        reach.mkdir(parents=True)
        (reach / "a.bin").write_bytes(fixtures.sample_game("HaloReach", "gametype", name="Reach slayer", category=1))
        library.archive_sources([source["id"] for source in library.scan()["sources"] if source["metadata"]["game"] == "HaloReach"])
        library.create_folder("map", "Forts")
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        page.click(".folder-open")
        self.assertTrue(page.is_visible("#delete-folder"))
        page.click('#game-filter [data-game="HaloReach"]')
        self.assertEqual([page.is_visible(selector) for selector in ("#folder-back", "#edit-folder", "#delete-folder", "#new-folder")], [False] * 4)
        self.assertNotIn("Forts", page.inner_text("#page-title"))
        page.click('#game-filter [data-game="all"]')
        self.assertEqual(page.locator(".folder-card h3").all_inner_texts(), ["Forts"])

    def test_the_cards_of_a_group_follow_the_timeline_or_start_with_the_newest(self):
        page = self.page
        self.seed_versions(("One", 1, "", None), ("Two", 2, "", None), ("Three", 3, "", None))
        cards = lambda: page.locator(".version-member h3").all_inner_texts()
        marks = lambda: page.locator(".version-point").all_inner_texts()
        self.assertEqual((cards(), marks()), (["One", "Two", "Three"], ["1", "2", "3"]))
        page.click("#settings-button")
        page.click("#tab-cards")
        page.click("#cards-tab-map")
        choice = page.locator("[data-setting=version_cards]")
        self.assertEqual(choice.locator("[aria-pressed=true]").inner_text().lower(), "oldest first")
        choice.locator('[data-value="newest"]').click()
        page.wait_for_function("state.settings.version_cards === 'newest'")
        page.locator("#settings-dialog .close-dialog").first.click()
        self.assertEqual((cards(), marks()), (["Three", "Two", "One"], ["1", "2", "3"]))
        page.click(".manage-versions")  # the list of the dialog keeps its order
        self.assertEqual(page.locator(".version-row strong").all_inner_texts(), ["3", "2", "1"])
        page.locator("#version-form .close-dialog").click()
        self.open_versions()
        self.assertEqual(cards(), ["Three", "Two", "One"])
        self.assertEqual(json.loads(self.library.config_file.read_text(encoding="utf-8"))["version_cards"], "newest")

    def test_the_card_of_the_version_under_the_mouse_has_its_own_frame(self):
        page = self.page
        page.set_viewport_size({"width": 1440, "height": 900})
        ids = self.seed_versions(*[(f"Hangar {number:02d}", number, "", None) for number in range(1, 13)])
        point = lambda number: page.locator(f'.version-point[data-entry="{ids[f"Hangar {number:02d}"]}"]')
        framed = lambda: page.locator(".card.pointed h3").all_inner_texts()
        look = lambda name: self.card(name).evaluate("card => { const style = getComputedStyle(card); return [style.outlineStyle, style.outlineColor, style.borderTopColor, style.boxShadow]; }")
        plain, top = look("Hangar 11"), page.evaluate("scrollY")
        self.assertEqual(framed(), [])
        point(11).hover()
        self.assertEqual(framed(), ["Hangar 11"])
        pointed = look("Hangar 11")
        point(12).hover()
        self.assertEqual(framed(), ["Hangar 12"])
        self.assertEqual(page.evaluate("scrollY"), top)  # only a frame, nothing moves
        point(12).click()
        page.mouse.move(5, 5)
        page.wait_for_function("!document.querySelector('.card.pointed')")  # chosen, but the mouse has gone
        page.wait_for_function("name => [...document.querySelectorAll('.card.selected h3')].some(title => title.textContent === name)", arg="Hangar 12")
        self.assertEqual(len({str(look(name)) for name in ("Hangar 11", "Hangar 12")} | {str(pointed)}), 3)  # plain, chosen and pointed at look different
        self.assertEqual(look("Hangar 11")[0], plain[0])
        point(12).hover()  # both at once
        self.assertEqual(framed(), ["Hangar 12"])
        page.mouse.move(5, 5)
        page.keyboard.press("ArrowLeft")  # the keyboard shows it, too
        self.assertEqual(framed(), ["Hangar 11"])
        page.keyboard.press("ArrowRight")  # and back at the one that was clicked before
        self.assertEqual(framed(), ["Hangar 12"])
        self.assertEqual(point(12).evaluate("point => getComputedStyle(point).outlineStyle"), "solid")
        point(12).click()
        page.mouse.move(5, 5)
        page.wait_for_function("!document.querySelector('.card.pointed')")
        page.keyboard.press("ArrowRight")  # the last one: a key that leads nowhere shows at least where it is
        self.assertEqual(framed(), ["Hangar 12"])
        point(12).click()
        page.mouse.move(5, 5)
        page.keyboard.press("ArrowLeft")
        page.keyboard.press("Space")
        self.assertEqual(framed(), ["Hangar 11"])
        page.keyboard.press("Tab")
        self.assertEqual(framed(), [])

    def test_version_picture_uses_the_timeline_and_can_be_pinned_or_reset(self):
        page = self.page
        ids = self.seed_versions(("First", 1, "v1", None), ("Latest", 2, "v2", None), ("Empty", 3, "v3", None))
        for i, name in enumerate(("First", "First", "Latest")):
            self.library.add_screenshot(ids[name], f"{i}.png", fixtures.picture((600 + i, 360)))
        pictures = {entry["id"]: [s["id"] for s in entry["screenshots"]] for entry in self.library.state()["entries"]}
        first, other = pictures[ids["First"]]
        latest, = pictures[ids["Latest"]]
        self.open_versions()
        def shown(shot):
            self.assertIn(f"/api/image/{shot}?", page.get_attribute(".version-toggle img", "src"))
        def select(shot):
            page.click(".manage-versions")
            page.click("#version-picture summary")
            page.check(f'#version-picture-options input[value="{shot}"]')
        def save():
            page.click("#version-form .primary")
            page.wait_for_selector("#version-dialog", state="hidden")
        shown(latest)
        page.fill("#search", "First")
        self.assertEqual(page.locator(".version-member").count(), 1)
        shown(latest)
        page.fill("#search", "")
        select(other)
        self.assertIsNone(self.library.state()["version_groups"][0]["cover_id"])
        self.open_versions()  # a picture-only draft survives a reload
        page.click(".manage-versions")
        self.assertIn(other, page.get_attribute("#version-picture-preview img", "src"))
        save()
        self.open_versions()
        shown(other)
        self.assertEqual(self.library.state()["version_groups"][0]["cover_id"], other)
        self.assertEqual(page.evaluate("id => versionIndex.get(id).item.entry.screenshots[0].id", ids["First"]), first)
        page.set_viewport_size({"width": 320, "height": 640})
        select("")
        self.assertTrue(page.eval_on_selector("#version-scroll", "el => el.scrollWidth <= el.clientWidth"))
        save()
        shown(latest)
        select(other)
        save()
        self.library.remove_screenshot(ids["First"], other)
        self.open_versions()
        shown(latest)
        self.assertIsNone(self.library.state()["version_groups"][0]["cover_id"])

    def test_the_picture_of_an_open_group_fills_its_header(self):
        page = self.page
        ids = self.seed_versions(*self.SKETCH)
        self.library.add_screenshot(ids["One"], "one.png", fixtures.picture((1600, 900)))
        for width in (1920, 1440, 1100, 700, 390):
            page.set_viewport_size({"width": width, "height": 900})
            self.open_versions()
            tile, visual, image = (page.locator(selector).first.bounding_box() for selector in (".version-tile", ".version-tile .card-visual", ".version-tile .card-visual img"))
            for box in (visual, image):
                self.assertLessEqual(abs(box["y"] - tile["y"]), 1.5, width)
                self.assertLessEqual(abs(box["y"] + box["height"] - tile["y"] - tile["height"]), 1.5, width)
                self.assertLessEqual(abs(box["x"] - tile["x"]), 1.5, width)
            for selector in (".version-line", ".version-tile .card-body", ".manage-versions"):  # nothing lies on the picture
                self.assertGreaterEqual(page.locator(selector).first.bounding_box()["x"], visual["x"] + visual["width"] - 1, (selector, width))
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width)
        page.mouse.click(visual["x"] + 20, visual["y"] + 20)  # it still opens and closes the group
        self.assertEqual(page.get_attribute(".version-toggle", "aria-expanded"), "false")

    def test_the_header_of_an_open_group_stays_while_its_cards_are_chosen(self):
        page = self.page
        page.set_viewport_size({"width": 1440, "height": 900})
        ids = self.seed_versions(*[(f"Hangar {number:02d}", number, "", None) for number in range(1, 25)])
        tile = page.locator(".version-tile")
        for number in (2, 23, 12):
            point = page.locator(f'.version-point[data-entry="{ids[f"Hangar {number:02d}"]}"]')
            point.evaluate("point => { const track = point.closest('.version-track'); track.scrollLeft = point.offsetLeft - track.clientWidth / 2; }")
            point.click()
            box, head, bar = self.card(f"Hangar {number:02d}").bounding_box(), tile.bounding_box(), page.locator("#selection-bar").bounding_box()
            self.assertGreaterEqual(head["y"], 0, number)  # the timeline is there for the next one
            self.assertGreaterEqual(box["y"], head["y"] + head["height"] - 1, number)  # and the card in full between it and the bar
            self.assertLessEqual(box["y"] + box["height"], bar["y"] + 1, number)
        self.assertEqual(page.evaluate("selection.size"), 3)
        covered = page.evaluate("""() => { const tile = document.querySelector('.version-tile'), checks = [...document.querySelectorAll('.version-member .card-check')];
            window.scrollBy(0, checks[8].getBoundingClientRect().top - 40);  // the boxes of one row lie under the header
            const boxes = checks.map(check => check.getBoundingClientRect()).filter(box => box.top > 0 && box.bottom < tile.getBoundingClientRect().bottom);
            return boxes.map(box => tile.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2))); }""")
        self.assertTrue(covered and all(covered), covered)

    def test_a_timeline_has_room_in_every_window_and_says_only_what_is_true(self):
        page = self.page
        ids = self.seed_versions(*[(f"Hangar {number:02d}", number, "", None) for number in range(1, 25)])
        inside = """() => { const track = document.querySelector('.version-track').getBoundingClientRect();
            return [...document.querySelectorAll('button.version-point')].filter(point => { const box = point.getBoundingClientRect();
                return box.left >= track.left - 1 && box.right <= track.right + 1; }).map(point => point.textContent); }"""
        for width, least in ((900, 6), (1100, 8), (1280, 12), (1400, 12), (1440, 7), (390, 4)):  # beside the picture
            page.set_viewport_size({"width": width, "height": 900})
            self.open_versions()
            self.assertGreaterEqual(len(page.evaluate(inside)), least, width)
        self.library.save_settings({"version_cards": "newest"})
        page.set_viewport_size({"width": 1100, "height": 900})
        self.open_versions()
        self.assertIn("24", page.evaluate(inside))
        page.fill("#search", "Hangar 0")  # the hits lie far to the left of what was shown
        self.assertIn("9", page.evaluate(inside))
        page.fill("#search", "")
        self.assertRegex(page.locator(".version-range").inner_text(), r"^\d+\u2013\d+ of 24$")
        # With branches "1 to 16" would count some that are out of sight.
        self.library.change_versions("update", group_id=self.group, changes={ids["Hangar 20"]: {"parent_id": [None, ids["Hangar 03"]]}})
        self.open_versions()
        self.assertTrue(page.is_visible(".version-move.newer"))
        self.assertEqual(page.locator(".version-range").inner_text(), "")

    def test_a_short_timeline_stays_beside_the_name_and_the_dialog_keeps_its_buttons(self):
        page = self.page
        self.seed_versions(("One", 1, "", None), ("Two", 2, "", None), ("Three", 3, "", None))
        page.set_viewport_size({"width": 1100, "height": 900})
        self.open_versions()
        line, name = page.locator(".version-line").bounding_box(), page.locator(".version-toggle").bounding_box()
        self.assertLess(line["y"], name["y"] + name["height"])
        for height in (900, 700, 480):
            page.set_viewport_size({"width": 1100, "height": height})
            page.click(".manage-versions")
            for button in ("#version-form .primary", "#version-form .close-dialog"):
                box = page.locator(button).bounding_box()
                self.assertLessEqual(box["y"] + box["height"], height, (button, height))
                self.assertTrue(page.locator(button).evaluate("""button => { const box = button.getBoundingClientRect();
                    return button.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2)); }"""), (button, height))
            page.locator("#version-form .close-dialog").click()

    def test_versions_are_sorted_by_hand_in_the_dialog(self):
        page, library = self.page, self.library
        ids = self.seed_versions(("One", 1, "", None), ("Two", 2, "", "One"), ("Three", 3, "", None), ("Four", 4, "", None))
        rows = lambda: page.locator(".version-row").evaluate_all("rows => rows.map(row => row.dataset.entry)")
        names = {entry_id: name for name, entry_id in ids.items()}
        listed = lambda: [names[entry_id] for entry_id in rows()]
        places = lambda: {names[member["entry_id"]]: member["position"] for member in library.state()["version_groups"][0]["members"]}
        step = lambda name, way: page.locator(f'.version-row[data-entry="{ids[name]}"] [data-step="{way}"]').click()
        page.click(".manage-versions")
        self.assertEqual((listed(), page.inner_text("#version-sorted"), page.is_visible("#version-sort-date")), (["Four", "Three", "Two", "One"], "Sorted by date", False))
        self.pick_version(ids["Three"])
        step("Three", "down")
        self.assertEqual((listed(), page.inner_text("#version-sorted"), page.is_visible("#version-sort-date")), (["Four", "Two", "Three", "One"], "Custom order", True))
        self.assertEqual(page.evaluate("document.activeElement.dataset.step"), "down")
        self.pick_version(ids["One"])
        step("One", "up")
        self.assertEqual(listed(), ["Four", "Two", "One", "Three"])
        step("One", "up")  # Two is based on One
        self.assertEqual(listed(), ["Four", "Two", "One", "Three"])
        self.assertIn("must stay above", page.inner_text("#version-form .form-error"))
        page.locator(f'.version-row[data-entry="{ids["Four"]}"]').drag_to(page.locator(f'.version-row[data-entry="{ids["Three"]}"]'), target_position={"x": 60, "y": 38})
        self.assertEqual(listed(), ["Two", "One", "Three", "Four"])
        self.assertFalse(page.is_visible("#version-form .form-error"))
        page.keyboard.press("Escape")  # a changed order is a draft, too
        page.wait_for_selector("#ask-dialog[open]")
        page.click("#ask-cancel")
        page.click("#version-form .primary")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertEqual(places(), {"Four": 0, "Three": 1, "One": 2, "Two": 3})
        self.assertEqual(page.locator(".version-member h3").all_inner_texts(), ["Four", "Three", "One", "Two"])
        self.assertEqual(self.timeline()[1:], [1, 2])
        page.click(".manage-versions")
        page.click("#version-sort-date")
        self.assertEqual(listed(), ["Four", "Three", "Two", "One"])
        library.change_versions("update", group_id=self.group, changes={}, order=[[ids[name] for name in ("Four", "Three", "One", "Two")], [ids[name] for name in ("Three", "Four", "One", "Two")]])
        page.click("#version-form .primary")  # another window sorted meanwhile
        page.wait_for_selector("#version-form .form-error:not([hidden])")
        self.assertEqual(places(), {"Three": 0, "Four": 1, "One": 2, "Two": 3})
        page.click("#version-dialog > .close-dialog")
        page.click("#ask-ok")
        self.open_versions()
        page.click(".manage-versions")
        page.click("#version-sort-date")
        page.click("#version-form .primary")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertEqual(set(places().values()), {None})
        # An origin chosen here while another window sorts the group: that order was not shown here, so nothing is stored.
        page.click(".manage-versions")
        self.pick_version(ids["Three"])
        page.select_option("#version-parent", ids["Four"])
        library.change_versions("update", group_id=self.group, changes={}, order=[None, [ids[name] for name in ("One", "Two", "Three", "Four")]])
        page.click("#version-form .primary")
        page.wait_for_selector("#version-form .form-error:not([hidden])")
        self.assertEqual(places(), {"One": 0, "Two": 1, "Three": 2, "Four": 3})
        page.click("#version-dialog > .close-dialog")
        page.click("#ask-ok")
        self.open_versions()
        page.click(".manage-versions")
        self.pick_version(ids["Three"])
        page.select_option("#version-parent", ids["Four"])
        page.click("#version-form .primary")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertEqual(places(), {"One": 0, "Two": 1, "Four": 2, "Three": 3})
        self.assertEqual(page.locator(".version-member h3").all_inner_texts(), ["One", "Two", "Four", "Three"])
        # In an order by hand the list shows at once where a version goes with its new origin, and what is based on it follows.
        page.click(".manage-versions")
        self.pick_version(ids["One"])
        page.select_option("#version-parent", ids["Four"])
        self.assertEqual(listed(), ["Three", "Two", "One", "Four"])
        page.select_option("#version-parent", ids["Two"])  # a loop until it is saved or taken back
        page.select_option("#version-parent", ids["Four"])
        page.click("#version-form .primary")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertEqual(places(), {"Four": 0, "One": 1, "Two": 2, "Three": 3})
        (self.mcc / "LocalFiles/profile-a/Halo3/Map/Five.mvar").write_bytes(fixtures.sample("Five"))
        library.archive_sources([source["id"] for source in library.scan()["sources"] if source["metadata"]["name"] == "Five"])
        ids["Five"] = next(entry["id"] for entry in library.state()["entries"] if entry["metadata"]["name"] == "Five")
        names[ids["Five"]] = "Five"
        library.change_versions("assign", entry_ids=[ids["Five"]], group_id=self.group)
        self.open_versions()
        page.click(".manage-versions")
        self.pick_version(ids["Four"])
        page.select_option("#version-parent", ids["Five"])
        self.assertEqual(listed(), ["Three", "Two", "One", "Four", "Five"])  # all that is based on it comes along, in its order
        page.click("#version-form .primary")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertEqual(places(), {"Five": 0, "Four": 1, "One": 2, "Two": 3, "Three": 4})

    def test_ratings_mouse_keyboard_and_switches(self):
        page = self.page
        self.assertTrue(page.locator("#rating-filter").is_hidden())
        self.assertEqual(page.locator("#sort option[value=rating]").count(), 0)
        page.click("#settings-button")
        page.click("#tab-cards")
        page.click("#cards-tab-general")
        self.assertTrue(page.locator("[name=half_stars]").is_hidden())
        page.check("[name=show_ratings]")
        self.assertFalse(page.is_checked("[name=half_stars]"))
        page.check("[name=half_stars]")
        page.evaluate("displaySave")
        page.locator("#settings-dialog .close-dialog").first.click()
        page.locator(".card-open").first.click()
        slider = page.locator("#rating-stars")
        self.assertEqual(slider.get_attribute("aria-valuetext"), "Unrated")
        self.assertTrue(page.locator("#remove-rating").is_hidden())
        self.assertTrue(page.locator("#rating-help").is_hidden())
        self.assertIn("Home", page.locator("#" + slider.get_attribute("aria-describedby")).text_content())
        for key in ("ArrowLeft", "ArrowDown"):
            slider.press(key)
            self.assertEqual(slider.get_attribute("aria-valuetext"), "Unrated")
        page.fill("#edit-form textarea", "Not saved yet")
        star = slider.locator(".star").nth(3)
        star.click(position={"x": 4, "y": 12})
        page.wait_for_selector('#rating-stars[aria-valuenow="3.5"]')
        self.assertEqual(slider.get_attribute("aria-valuetext"), "3.5 out of 5 stars")
        self.assertTrue(page.locator("#remove-rating").is_visible())
        slider.press("End")
        page.wait_for_selector('#rating-stars[aria-valuenow="5"]')
        slider.press("Home")
        page.wait_for_selector('#rating-stars[aria-valuenow="0.5"]')
        page.wait_for_function("document.querySelector('#grid .card-rating')?.title === '0.5 out of 5 stars'")
        slider.press("End")
        for _ in range(3):
            page.keyboard.press("ArrowLeft")
        page.wait_for_function("document.querySelector('#grid .card-rating')?.title === '3.5 out of 5 stars'")
        self.assertTrue(slider.evaluate("s => document.activeElement === s"))
        self.assertEqual(page.input_value("#edit-form textarea"), "Not saved yet")
        page.locator("#detail-dialog .close-dialog").first.click()
        page.evaluate("() => { setDisplay({half_stars: false, language:'de'}); return displaySave; }")
        page.reload()
        page.wait_for_selector('.card-rating[title="3,5 von 5 Sternen"]')
        page.locator(".card-open").first.click()
        self.assertEqual(slider.get_attribute("aria-valuenow"), "3.5")
        slider.press("ArrowRight")
        page.wait_for_selector('#rating-stars[aria-valuenow="4"]')
        slider.press("ArrowLeft")
        page.wait_for_selector('#rating-stars[aria-valuenow="3"]')
        slider.press("Delete")
        page.wait_for_selector('#rating-stars[aria-valuetext="Unbewertet"]')
        star.click(position={"x": 4, "y": 12})
        page.wait_for_selector('#rating-stars[aria-valuenow="4"]')
        page.click("#remove-rating")
        page.wait_for_selector('#rating-stars[aria-valuetext="Unbewertet"]')
        page.wait_for_function("!document.querySelector('#grid .card-rating')")
        page.evaluate("ratingSave")
        self.assertTrue(all(entry["rating"] is None for entry in self.library.state()["entries"]))

    def test_rating_filters_and_direction_are_reset_in_every_view_when_disabled(self):
        page = self.page
        self.seed_dated_maps()
        self.library.save_settings({"show_ratings": True, "half_stars": True})
        for entry in self.library.state()["entries"]:
            value = {"Alpha": 7, "Delta": 8, "Charlie": 6}.get(entry["metadata"]["name"])
            if value:
                self.library.rate_entry(entry["id"], value)
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        names = lambda: page.locator("#grid .card h3").all_inner_texts()
        page.select_option("#sort", "rating")
        self.assertEqual(names(), ["Delta", "Alpha", "Charlie", "Bravo"])
        page.click("#sort-direction")
        self.assertEqual(names(), ["Charlie", "Alpha", "Delta", "Bravo"])
        page.select_option("#rating-filter", "7")
        self.assertEqual(names(), ["Alpha", "Delta"])
        page.reload()
        page.click('[data-view="library"][data-kind="map"]')
        # A click can now select this view before the initial state has arrived.
        page.wait_for_selector("#grid .card-open")
        self.assertEqual(names(), ["Alpha", "Delta"])
        page.select_option("#rating-filter", "10")
        self.assertTrue(page.is_visible("#empty-action"))
        page.click("#empty-action")
        self.assertEqual(len(names()), 4)
        page.select_option("#rating-filter", "7")
        page.click('[data-view="library"][data-kind="film"]')
        page.select_option("#sort", "rating")
        page.select_option("#rating-filter", "10")
        page.evaluate("() => { setDisplay({show_ratings:false}); return displaySave; }")
        self.assertEqual(len(names()), 1)
        self.assertEqual(page.input_value("#sort"), "name")
        self.assertTrue(page.locator("#rating-filter").is_hidden())
        page.evaluate("() => { setDisplay({show_ratings:true}); return displaySave; }")
        page.click('[data-view="library"][data-kind="map"]')
        self.assertEqual(names(), ["Alpha", "Bravo", "Charlie", "Delta"])
        self.assertEqual(page.input_value("#rating-filter"), "all")
        self.assertEqual(page.locator("#grid .card-rating").count(), 3)

    def test_a_click_while_the_page_still_loads_counts(self):
        page, held = self.page, []
        page.route("**/api/state", lambda route: held.append(route))
        page.reload()
        while not held:
            page.wait_for_timeout(20)
        page.click('[data-view="discover"][data-kind="gametype"]')
        held[0].continue_()
        page.wait_for_function("typeof state !== 'undefined' && state")
        self.assertEqual(page.evaluate("[view, kind]"), ["discover", "gametype"])
        self.assertEqual(page.locator(".nav-item.active").evaluate_all("nodes => nodes.map(node => [node.dataset.view, node.dataset.kind])"), [["discover", "gametype"]])

    def test_sorting_names_the_field_and_the_button_its_direction(self):
        page = self.page
        self.seed_dated_maps()
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        names = lambda: page.locator("#grid .card h3").all_inner_texts()
        direction = lambda: page.locator("#sort-direction").get_attribute("aria-label")
        self.assertEqual(page.locator("#sort option").all_inner_texts(), ["Name", "Created", "Archived", "Map"])
        self.assertEqual((names(), direction()), (["Alpha", "Bravo", "Charlie", "Delta"], "Order: A–Z"))
        for field, first, then, labels in (("created", ["Delta", "Bravo", "Charlie", "Alpha"], ["Charlie", "Bravo", "Delta", "Alpha"], ("newest first", "oldest first")),
                                           ("archived", ["Charlie", "Alpha", "Delta", "Bravo"], ["Bravo", "Delta", "Alpha", "Charlie"], ("newest first", "oldest first")),
                                           ("name", ["Alpha", "Bravo", "Charlie", "Delta"], ["Delta", "Charlie", "Bravo", "Alpha"], ("A–Z", "Z–A")),
                                           ("map", ["Alpha", "Delta", "Charlie", "Bravo"], ["Charlie", "Delta", "Alpha", "Bravo"], ("A–Z", "Z–A"))):
            page.select_option("#sort", field)  # Avalanche, Construct, Ghost Town and one without a map
            self.assertEqual((names(), direction()), (first, f"Order: {labels[0]}"), field)
            page.click("#sort-direction")
            self.assertEqual((names(), direction()), (then, f"Order: {labels[1]}"), field)
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        self.assertEqual((page.locator("#sort").input_value(), direction()), ("map", "Order: Z–A"))  # remembered, with its direction
        page.click('[data-view="discover"][data-kind="map"]')
        self.assertEqual(page.locator('#sort option[value="archived"]').count(), 0)
        page.evaluate("setDisplay({language: 'de'})")
        page.select_option("#sort", "created")
        self.assertEqual(page.locator("#sort option").all_inner_texts(), ["Name", "Erstellt", "Karte"])
        self.assertEqual((names(), direction()), (["Delta", "Bravo", "Charlie", "Alpha"], "Reihenfolge: neueste zuerst"))
        page.wait_for_function("Object.keys(pendingDisplay).length === 0")
        page.evaluate("setDisplay({language: 'en', detail: 1})")
        self.assertTrue(page.locator("#sort-direction").is_hidden())
        self.assertEqual(names(), ["Alpha", "Bravo", "Charlie", "Delta"])
        page.evaluate("setDisplay({detail: 3})")
        page.select_option("#sort", "name")
        page.click("#sort-direction")
        self.assertEqual(names(), ["Delta", "Charlie", "Bravo", "Alpha"])
        page.evaluate("setDisplay({detail: 1})")  # neither list nor button there: always by name, A to Z, also when only the direction was changed
        self.assertEqual(names(), ["Alpha", "Bravo", "Charlie", "Delta"])
        page.wait_for_function("Object.keys(pendingDisplay).length === 0")
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="discover"][data-kind="map"]')
        self.assertEqual(names(), ["Alpha", "Bravo", "Charlie", "Delta"])

    def test_a_sorting_remembered_by_an_older_version_is_taken_over(self):
        page = self.page
        old = {"library:map": "date", "library:film": "date_asc", "discover:map": "date", "discover:film": "date_asc", "library:all": "name_desc", "discover:all": "length"}
        page.evaluate("old => localStorage.setItem('whfm-filters', JSON.stringify(Object.fromEntries(Object.entries(old).map(([view, sort]) => [view, {sort}]))))", old)
        page.reload()
        page.wait_for_selector(".card-open")
        now = lambda: [page.locator("#sort").input_value(), page.evaluate("sortDescending")]
        self.assertEqual(now(), ["name", True])
        for view, expected in (("library:map", ["archived", True]), ("library:film", ["archived", False]), ("discover:map", ["created", True]), ("discover:film", ["created", False])):
            area, kind = view.split(":")
            page.click(f'[data-view="{area}"][data-kind="{kind}"]')
            self.assertEqual(now(), expected, view)

    def test_the_creator_is_the_name_for_the_id_and_else_the_one_in_the_file(self):
        page = self.page
        folder = self.mcc / "LocalFiles/profile-a/Halo3/Map"
        ids = {status: 0x0009000000000100 + index for index, status in enumerate(("found", "not_found", "open", "error"))}
        cases = {"Known": ("TestMaker", "found", "Gamertag"), "Known Bungie": ("Bungie", "found", "Gamertag"), "Gone": ("TestMaker", "not_found", "TestMaker"),
                 "Gone Bungie": ("Bungie", "not_found", None), "Open": ("TestMaker", "open", None), "Open Bungie": ("Bungie", "open", None),
                 "Failed": ("TestMaker", "error", None), "No ID": ("TestMaker", None, "TestMaker"), "No ID Bungie": ("Bungie", None, "Bungie"), "Nothing": ("", None, None)}
        for name, (author, status, _) in cases.items():
            (folder / f"{name}.mvar").write_bytes(fixtures.sample(name, author=author, xuid=ids.get(status, 0)))
        self.library.scan()
        with self.library.db() as db:
            for status, xuid in ids.items():
                db.execute("INSERT OR REPLACE INTO creator_names (xuid, gamertag, source, status) VALUES (?, ?, 'playerdb', ?)",
                           (f"{xuid:016x}", "Gamertag" if status == "found" else "", status))
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="discover"][data-kind="map"]')
        for detail in (3, 5):
            page.evaluate("detail => setDisplay({detail})", detail)
            for name, (_, _, expected) in cases.items():
                card = page.locator("#grid .card", has=page.locator("h3", has_text=re.compile(f"^{name}$")))
                shown = card.locator(".card-creator").all_inner_texts()
                self.assertEqual(shown, [expected] if expected else ["-"] if detail == 5 else [], (name, detail))
                card.locator(".card-open").click()
                page.wait_for_selector("#detail-dialog[open]")
                details = page.locator("#detail-dialog .metadata").first.inner_text()
                self.assertNotIn("author", details.lower())
                labels = [label for label in page.locator("#detail-dialog .metadata dt").all_inner_texts() if label.startswith("Creator") and "XUID" not in label]
                self.assertEqual(len(labels), int(bool(expected)), (name, detail, labels))  # no name, no line, never "Unknown"
                if expected:
                    self.assertIn(f"{labels[0]}\n{expected}", details)
                    self.assertEqual(labels[0], "Creator · PlayerDB" if expected == "Gamertag" else "Creator · File")
                page.locator("#detail-dialog .close-dialog").first.click()

    def test_the_installation_result_names_only_what_happened(self):
        page = self.page
        cases = (((2, 0, 0), "2 von 2 installiert", None), ((1, 2, 0), "1 von 3 installiert · 2 schon vorhanden", None),
                 ((0, 3, 0), "3 schon vorhanden", None), ((1, 0, 1), "1 von 2 installiert", "1 abgelehnt"),
                 ((0, 0, 2), "0 von 2 installiert", "2 abgelehnt"), ((0, 1, 1), "0 von 2 installiert · 1 schon vorhanden", "1 abgelehnt"))
        page.evaluate("setDisplay({language: 'de'})")
        for (installed, present, rejected), summary, warning in cases:
            results = [{"status": status, "name": f"{status} {index}", "reason": "archive_missing" if status == "rejected" else "", "values": {}}
                       for status, count in (("installed", installed), ("present", present), ("rejected", rejected)) for index in range(count)]
            page.evaluate("results => showBatchResult({results})", results)
            self.assertEqual(page.locator("#batch-summary").inner_text(), summary)
            box = page.locator("#batch-rejected")
            self.assertEqual(box.is_visible(), warning is not None, summary)
            if warning:
                self.assertEqual(box.locator("strong").first.inner_text(), warning)
                self.assertEqual(box.locator("li").count(), rejected)
                self.assertEqual(box.get_attribute("role"), "alert")
                red = page.evaluate("""() => { const probe = document.createElement('i'); probe.style.color = 'var(--danger-text)'; document.body.append(probe);
                  const color = getComputedStyle(probe).color; probe.remove(); return [color, getComputedStyle(document.querySelector('#batch-rejected strong')).color]; }""")
                self.assertEqual(red[0], red[1])
            page.locator("#batch-result .close-dialog").click()

    def test_folder_color_is_reset_between_edits_and_on_creation(self):
        page = self.page
        self.library.create_folder("map", "Blue", color="blue")
        self.library.create_folder("map", "Plain")
        page.reload()
        page.click('[data-view="library"][data-kind="map"]')

        def open_blue():
            page.locator('.folder-open[aria-label="Blue"]').click()
            page.click("#edit-folder")
            self.assertTrue(page.is_checked('#folder-form [name=color][value=blue]'))
            page.locator("#folder-dialog .button.close-dialog").click()
            page.click("#folder-back")

        open_blue()
        page.locator('.folder-open[aria-label="Plain"]').click()
        page.click("#edit-folder")
        page.click("#folder-form .button.primary")
        page.wait_for_selector("#folder-dialog", state="hidden")
        page.click("#folder-back")
        colors = lambda: {f["name"]: f["color"] for f in self.library.state()["folders"]}
        self.assertEqual(colors(), {"Blue": "blue", "Plain": ""})
        open_blue()
        page.click("#new-folder")
        self.assertTrue(page.is_checked('#folder-form [name=color][value=""]'))
        page.fill("#folder-form input[name=name]", "New")
        page.click("#folder-form .button.primary")
        page.wait_for_selector("#folder-dialog", state="hidden")
        self.assertEqual(colors(), {"Blue": "blue", "Plain": "", "New": ""})

    def test_folder_cover_from_upload_or_member_and_return_to_mosaic(self):
        page = self.page
        library = self.library
        entry = next(e["id"] for e in library.state()["entries"] if e["metadata"]["name"] == "Alpha")
        library.add_screenshot(entry, "Alpha.png", fixtures.picture((400, 250)))
        for index in range(4):
            library.add_screenshot(entry, f"extra-{index}.png", fixtures.PNG)
        folder = library.create_folder("map", "Target", "A test folder", "purple")["folder_id"]
        library.move_to_folder([entry], folder)
        page.reload()
        page.click('[data-view="library"][data-kind="map"]')
        page.click(".folder-open")
        page.click("#edit-folder")
        page.click("#folder-picker summary")
        # Five shots just fit one row here. The open picker should end at that row.
        self.assertEqual(page.locator("#folder-shots button").count(), 5)
        gap = page.locator("#folder-picker").evaluate("n => n.getBoundingClientRect().bottom - n.lastElementChild.getBoundingClientRect().bottom")
        self.assertLessEqual(gap, 1)
        page.locator("#folder-shots button").first.click()
        page.click("#folder-form .button.primary")
        page.wait_for_selector("#folder-dialog", state="hidden")
        original = library.state()["folders"][0]["cover_id"]
        self.assertTrue(original)
        page.click("#folder-back")
        page.wait_for_function("document.querySelector('.folder-cover')?.naturalWidth === 400")
        self.assertTrue(page.is_visible(".folder-card.colored .folder-mark"))
        self.assertIn("1 entry", page.locator(".folder-card").inner_text())
        page.click(".folder-open")
        page.click("#edit-folder")
        page.fill("#folder-form [name=name]", "Castle & Maze")
        file = page.locator("#folder-upload")
        file.set_input_files({"name": "broken.png", "mimeType": "image/png", "buffer": b"not readable"})
        page.click("#folder-form .button.primary")
        page.wait_for_selector("#folder-form .form-error:not([hidden])")
        self.assertEqual(library.state()["folders"][0]["cover_id"], original)
        self.assertEqual(library.state()["folders"][0]["name"], "Target")
        upload = {"name": "cover.png", "mimeType": "image/png", "buffer": fixtures.picture((1250, 650))}
        file.set_input_files(upload)
        page.locator("#folder-dialog .button.close-dialog").click()
        self.assertEqual(library.state()["folders"][0]["cover_id"], original)
        page.click("#edit-folder")
        page.fill("#folder-form [name=name]", "Castle & Maze")
        file.set_input_files(upload)
        page.click("#folder-form .button.primary")
        page.wait_for_selector("#folder-dialog", state="hidden")
        page.click("#folder-back")
        page.wait_for_function("document.querySelector('.folder-cover')?.naturalWidth === 960")
        self.assertIn("Castle & Maze", page.locator(".folder-card").inner_text())
        page.locator("#grid .card-check").first.check()
        page.locator("#grid .card[draggable=true] .card-visual").drag_to(page.locator(".folder-cover"))
        page.wait_for_function("state.entries.filter(e => e.folder_id).length === 2")
        page.click(".folder-open")
        page.click("#edit-folder")
        page.click("#folder-remove")
        page.click("#folder-form .button.primary")
        page.wait_for_selector("#folder-dialog", state="hidden")
        page.click("#folder-back")
        page.wait_for_selector(".folder-mosaic img")
        self.assertEqual(page.locator(".folder-cover").count(), 0)
        self.assertEqual(sum(len(e["screenshots"]) for e in library.state()["entries"]), 5)

    def test_a_group_tile_is_dragged_into_a_folder_like_a_card(self):
        page = self.page
        self.seed_maps(6)
        entries = {entry["metadata"]["name"]: entry["id"] for entry in self.library.state()["entries"] if entry["metadata"]["kind"] == "map"}
        folders = {name: self.library.create_folder("map", name)["folder_id"] for name in ("Elsewhere", "Target")}
        self.library.add_screenshot(entries["Alpha"], "alpha.png", fixtures.picture((900, 600)))
        self.library.change_versions("assign", entry_ids=[entries[name] for name in ("Alpha", "Beta", "Extra 0")], name="Castle")
        page.on("dialog", lambda dialog: dialog.dismiss())

        def start(**places):
            """Everything back to its place, nothing selected."""
            self.library.move_to_folder(list(entries.values()), None)
            for name, folder in places.items():
                self.library.move_to_folder([entries[name.replace("_", " ")]], folders[folder])
            page.reload()
            page.wait_for_selector(".card-open, .version-toggle")
            page.click('[data-view="library"][data-kind="map"]')

        def drag(source):
            begin, end = source.bounding_box(), page.locator(f'.folder-card[data-folder="{folders["Target"]}"]').bounding_box()
            page.mouse.move(begin["x"] + 60, begin["y"] + 110)
            page.mouse.down()
            page.mouse.move(begin["x"] + 80, begin["y"] + 100, steps=4)
            page.mouse.move(end["x"] + end["width"] / 2, end["y"] + end["height"] / 2, steps=8)
            page.mouse.up()

        def moved(*names):
            """Exactly these lie in the target now."""
            page.wait_for_function("([folder, count]) => state.entries.filter(entry => entry.folder_id === folder).length === count", arg=[folders["Target"], len(names)], timeout=3000)
            page.wait_for_function("!document.body.classList.contains('busy')")
            inside = {name for name, entry_id in entries.items() if any(entry["id"] == entry_id and entry["folder_id"] == folders["Target"] for entry in self.library.state()["entries"])}
            self.assertEqual(inside, set(names))
        tile, pick = page.locator(".version-tile .card-visual"), lambda name: page.locator("#grid .card[data-key]", has=page.locator("h3", has_text=name)).locator(".card-check").check()
        start(Extra_0="Elsewhere")  # only the versions shown here move, the one in another folder stays there
        self.assertIn("2 of 3", page.locator(".version-count").inner_text())
        drag(tile)
        moved("Alpha", "Beta")
        self.assertEqual(next(entry["folder_id"] for entry in self.library.state()["entries"] if entry["id"] == entries["Extra 0"]), folders["Elsewhere"])
        start()  # selected as a whole, it takes the selection along
        page.check(".version-check")
        pick("Extra 1")
        drag(tile)
        moved("Alpha", "Beta", "Extra 0", "Extra 1")
        self.assertEqual(page.evaluate("selection.size"), 0)
        start()  # not selected itself: only its own versions, as with a card
        pick("Extra 2")
        drag(tile)
        moved("Alpha", "Beta", "Extra 0")
        start()  # opened, a single version still goes on its own
        page.click(".version-toggle")
        page.locator(".version-member .card", has=page.locator("h3", has_text="Beta")).locator(".card-visual").drag_to(page.locator(f'.folder-card[data-folder="{folders["Target"]}"]'))
        moved("Beta")
        page.click('[data-view="library"][data-kind="all"]')  # a click on the tile still opens and closes the group
        expanded = page.locator(".version-toggle").get_attribute("aria-expanded")
        page.click(".version-toggle")
        self.assertNotEqual(page.locator(".version-toggle").get_attribute("aria-expanded"), expanded)

    def test_a_card_is_dragged_into_a_folder_with_and_without_a_picture(self):
        page = self.page
        entries = {entry["metadata"]["name"]: entry["id"] for entry in self.library.state()["entries"]}
        self.library.add_screenshot(entries["Alpha"], "alpha.png", fixtures.picture((900, 600)))
        self.library.create_folder("map", "Target")
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        page.wait_for_function("(() => { const image = document.querySelector('.card[draggable=true] .card-visual img'); return image?.complete && image.naturalWidth; })()")
        page.evaluate("window.addEventListener('dragstart', event => { window.dragged_from = [event.target.tagName, [...event.dataTransfer.types]]; })")
        for name in ("Beta", "Alpha"):  # without a picture, then with one, held at the picture both times
            card = page.locator("#grid .card[draggable=true]", has=page.locator("h3", has_text=name))
            self.assertEqual(card.locator("img").count(), int(name == "Alpha"))
            start, end = card.locator(".card-visual").bounding_box(), page.locator("[data-folder]").first.bounding_box()
            page.mouse.move(start["x"] + 60, start["y"] + 110)
            page.mouse.down()
            page.mouse.move(start["x"] + 80, start["y"] + 100, steps=4)
            page.mouse.move(end["x"] + end["width"] / 2, end["y"] + end["height"] / 2, steps=8)
            page.mouse.up()
            try:
                page.wait_for_function("id => state.entries.find(entry => entry.id === id).folder_id", arg=entries[name], timeout=3000)
            except Exception:
                self.fail(f"{name} was not moved into the folder")
            # The card is what is dragged, never its picture, which would bring its own address and file along.
            self.assertEqual(page.evaluate("window.dragged_from"), ["ARTICLE", ["application/x-whfm-entries"]], name)
        page.locator("#grid [data-folder] .folder-open").first.click()
        page.locator("#grid .card", has=page.locator("h3", has_text="Alpha")).locator(".card-open").click()
        page.wait_for_selector("#detail-dialog[open] .shot img")
        self.assertEqual(page.evaluate("[...document.querySelectorAll('#detail-dialog :is(.shot, .detail-hero) img')].map(image => image.draggable)"), [False, False])
        self.assertEqual(page.evaluate("document.querySelector('#gallery-info-image').draggable"), False)

    def test_details_keep_the_target_and_a_draft_per_entry_until_saved(self):
        page = self.page
        self.card("Alpha").locator(".card-open").click()
        page.select_option("#install-target", "temporary")
        page.fill("#edit-form textarea", "Not yet saved")
        page.set_input_files("#image-input", {"name": "sample.png", "mimeType": "image/png", "buffer": fixtures.PNG})
        page.wait_for_selector("#detail-dialog .shot-open")
        self.assertEqual(page.input_value("#install-target"), "temporary")
        self.assertEqual(page.input_value("#edit-form textarea"), "Not yet saved")
        page.keyboard.press("Escape")
        self.card("Beta").locator(".card-open").click()
        self.assertEqual(page.input_value("#edit-form textarea"), "")
        page.fill("#edit-form textarea", "Other draft")
        page.click("#detail-dialog .close-dialog")
        self.card("Alpha").locator(".card-open").click()
        self.assertEqual(page.input_value("#edit-form textarea"), "Not yet saved")
        with page.expect_request("**/api/entry") as sent:
            page.click("#edit-form button")
        self.assertEqual(sent.value.post_data_json["values"], {"notes": "Not yet saved"})
        self.assertEqual(sent.value.post_data_json["previous"], {"notes": ""})
        self.assertEqual(sent.value.post_data_json["archive"], str(self.library.archive))
        page.wait_for_function("!document.body.classList.contains('busy')")
        page.keyboard.press("Escape")
        self.card("Beta").locator(".card-open").click()
        self.assertEqual(page.input_value("#edit-form textarea"), "Other draft")
        self.assertEqual({e["metadata"]["name"]: e["notes"] for e in self.library.state()["entries"] if e["notes"]},
                         {"Alpha": "Not yet saved"})

    def test_separate_fields_survive_another_window_and_conflicts_keep_the_draft(self):
        page, lib = self.page, self.library
        entry = next(e for e in lib.state()["entries"] if e["metadata"]["name"] == "Alpha")
        self.card("Alpha").locator(".card-open").click()
        lib.edit_entry(entry["id"], {"notes": "New note"})
        page.fill("#edit-form input[name=display_name]", "First name")
        page.click("#edit-form button")
        page.wait_for_function("!document.body.classList.contains('busy')")
        self.assertEqual(page.input_value("#edit-form textarea"), "New note")
        self.assertEqual(page.input_value("#edit-form input[name=display_name]"), "First name")
        page.fill("#edit-form textarea", "My draft")
        lib.edit_entry(entry["id"], {"notes": "Later note", "display_name": "First name"})
        page.click("#edit-form button")
        page.wait_for_selector("#edit-form .form-error")
        self.assertIn("another window", page.inner_text("#edit-form .form-error"))
        self.assertEqual(page.input_value("#edit-form textarea"), "My draft")
        stored = next(e for e in lib.state()["entries"] if e["id"] == entry["id"])
        self.assertEqual(stored["notes"], "Later note")
        page.reload()
        self.card("First name").locator(".card-open").click()
        self.assertEqual(page.input_value("#edit-form textarea"), "Later note")
        page.fill("#edit-form textarea", "My draft")
        page.click("#edit-form button")
        page.wait_for_function("!document.body.classList.contains('busy')")
        self.assertEqual(next(e["notes"] for e in lib.state()["entries"] if e["id"] == entry["id"]), "My draft")

    def test_an_old_window_never_deletes_the_same_id_in_a_different_library(self):
        page, lib = self.page, self.library
        self.card("Alpha").locator(".card-open").click()
        page.click("#delete-entry")
        page.wait_for_selector("#ask-dialog[open]")
        original = lib.archive
        import shutil
        copied = self.root / "Copy"
        shutil.copytree(original, copied)
        lib.save_settings({"archive_root": str(copied)})
        entry = next(e for e in lib.state()["entries"] if e["metadata"]["name"] == "Alpha")
        lib.edit_entry(entry["id"], {"notes": "Keep this"})
        with page.expect_request("**/api/entry/delete") as sent:
            page.click("#ask-ok")
        self.assertEqual(sent.value.post_data_json["archive"], str(original))
        page.wait_for_function("path => state.archive === path", arg=str(copied))
        self.assertIn("Another library", page.inner_text("#toast"))
        self.assertFalse(page.is_visible("#detail-dialog"))
        self.assertEqual(next(e["notes"] for e in lib.state()["entries"] if e["id"] == entry["id"]), "Keep this")

    def test_folder_deletion_needs_a_decision_and_leaves_the_entries(self):
        page, lib = self.page, self.library
        folder = lib.create_folder("map", "My folder")["folder_id"]
        entry = next(e for e in lib.state()["entries"] if e["metadata"]["name"] == "Alpha")
        lib.move_to_folder([entry["id"]], folder)
        page.reload()
        page.click('[data-view="library"][data-kind="map"]')
        page.click(".folder-open")
        page.click("#delete-folder")
        self.assertIn("My folder", page.inner_text("#ask-text"))
        page.keyboard.press("Escape")
        self.assertEqual(len(lib.state()["folders"]), 1)
        page.click("#delete-folder")
        page.click("#ask-ok")
        page.wait_for_function("state.folders.length === 0")
        self.assertTrue(self.card("Alpha").is_visible())

    def test_changed_confirmation_requires_a_fresh_check_before_deletion(self):
        page = self.page
        self.card("Alpha").locator(".card-open").click()
        posted = []
        def check(route):
            source_ids = route.request.post_data_json["source_ids"]
            route.fulfill(json={"unarchived": source_ids if posted else []})
        def remove(route):
            posted.append(route.request.post_data_json)
            route.fulfill(status=400, json={"error": "confirm_changed"})
        page.route("**/api/mcc/delete/check", check)
        page.route("**/api/mcc/delete", remove)
        page.click("#mcc-delete")
        page.click("#ask-ok")
        page.wait_for_function("document.querySelector('#ask-text').textContent.includes('archive status has changed')")
        page.click("#ask-cancel")
        self.assertEqual(len(posted), 1)
        self.assertEqual(posted[0]["unarchived"], [])
        self.assertEqual(posted[0]["archive"], str(self.library.archive))

    def test_a_film_from_two_places_offers_each_missing_destination(self):
        page = self.page
        page.click('[data-view="library"][data-kind="film"]')
        page.locator("#grid .card-open").first.click()
        page.evaluate("""() => {
            currentItem().entry.places = ["mcc", "reclaimer"];
            renderDetail();
        }""")
        self.assertEqual(page.locator("#install-button").get_attribute("data-target"), "reclaimer")
        page.evaluate("""() => {
            state.sources = state.sources.filter(source => source.metadata.kind !== "film");
            renderDetail();
        }""")
        self.assertEqual(page.locator("#install-button, #install-other").evaluate_all("nodes => nodes.map(n => n.dataset.target)"),
                         ["temporary", "reclaimer"])
        page.route("**/api/install", lambda route: route.fulfill(status=400, json={"error": "file_access"}))
        with page.expect_request("**/api/install") as sent:
            page.click("#install-other")
        self.assertEqual(sent.value.post_data_json["target"], "reclaimer")

    def test_a_film_of_mcc_and_reclaimer_goes_back_to_both_from_the_page(self):
        page, movies, films = self.page, self.mcc / "Temporary/UserContent/Halo3/Movie", self.root / "Reclaimer/Films"
        films.mkdir(parents=True)
        shutil.copyfile(movies / "film.mov", films / "saved.film")
        self.library.save_settings({"reclaimer_root": str(self.root / "Reclaimer")})
        wait = lambda path: page.wait_for_function("async wanted => (await api('state')).sources.some(source => source.path === wanted)", arg=str(path))

        def opened():
            self.library.scan()
            page.reload()
            page.wait_for_selector(".card-open")
            page.click('[data-view="library"][data-kind="film"]')
        for path in (movies / "film.mov", films / "saved.film"):
            path.unlink()
        opened()
        page.locator("#grid .card-open").first.click()
        for button, path in (("#install-button", movies / "film.mov"), ("#install-button", films / "saved.film")):
            page.click(button)
            wait(path)
            page.wait_for_function("wanted => state.sources.some(source => source.path === wanted)", arg=str(path))
        page.locator("#detail-dialog .close-dialog").first.click()
        self.assertEqual((movies / "film.mov").read_bytes(), (films / "saved.film").read_bytes())
        for path in (movies / "film.mov", films / "saved.film"):
            path.unlink()
        opened()
        page.locator("#grid .card-check").first.check()
        page.select_option("#batch-target", "reclaimer")
        page.click("#install-selected")
        wait(films / "saved.film")
        self.assertFalse((movies / "film.mov").exists())

    def test_the_settings_show_a_chosen_profile_that_is_away(self):
        page = self.page
        self.library.save_settings({"profile": "profile-b"})
        (self.mcc / "LocalFiles/profile-b").rename(self.root / "away")
        self.library.scan()
        page.reload()
        page.wait_for_selector(".card-open")
        self.assertEqual(page.evaluate("state.settings.profile"), "profile-a")

        def save(choose=None):
            page.click("#settings-button")
            page.click("[data-tab=mcc]")
            shown = page.locator("#profile option:checked").inner_text()
            if choose:
                page.select_option("#profile", choose)
            with page.expect_response("**/api/settings"):
                page.click("#settings-form button.primary[type=submit], #settings-form button.primary:not([type=button])")
            page.wait_for_selector("#settings-dialog", state="hidden")
            return shown
        self.assertEqual(save(), "profile-b · Not in MCC")
        self.assertEqual(self.library.config["profile"], "profile-b")
        save("profile-a")
        self.assertEqual(self.library.config["profile"], "profile-a")

    def test_messages_lie_above_an_open_window_and_unsaved_details_are_seen(self):
        page = self.page
        page.click('[data-view="library"][data-kind="map"]')
        self.card("Alpha").locator(".card-open").click()
        save = page.locator("#edit-form button.button")
        green = lambda: "primary" in save.get_attribute("class").split()
        self.assertFalse(green())
        for size in ((1440, 900), (390, 844)):
            page.set_viewport_size({"width": size[0], "height": size[1]})
            page.fill("#edit-form [name=notes]", f"mine {size[0]}")
            self.assertTrue(green())
            entry = next(entry for entry in self.library.state()["entries"] if entry["metadata"]["name"] == "Alpha")
            self.library.edit_entry(entry["id"], {"notes": f"from another window {size[0]}"})
            save.click()
            page.wait_for_function("!document.body.classList.contains('busy')")  # the message of the round before still stands there
            page.wait_for_selector("#edit-form .form-error:not([hidden])")
            box = page.locator("#edit-form .form-error").bounding_box()
            self.assertTrue(0 <= box["y"] and box["y"] + box["height"] <= size[1], (size, box))
            self.assertTrue(page.locator("#toast").is_hidden())  # said once, where it belongs
            page.evaluate("toast('This file was changed meanwhile and stays where it is. '.repeat(3), true)")
            self.assertTrue(page.evaluate("document.querySelector('#toast').matches(':popover-open')"))  # in the top layer, above the window
            toast = page.locator("#toast").bounding_box()
            self.assertTrue(0 <= toast["x"] and toast["x"] + toast["width"] <= size[0] and size[1] / 2 < toast["y"] < size[1], (size, toast))
            self.assertGreater(toast["width"], min(600, size[0] - 60))
            page.evaluate("document.querySelector('#toast').hidePopover(), document.querySelector('#toast').hidden = true")
        page.fill("#edit-form [name=notes]", "")  # as it was stored: nothing waits any more
        self.assertFalse(green())
        page.evaluate("async () => { state = await api('state'); detailDrafts.clear(); render(); renderDetail(); }")
        page.fill("#edit-form [name=notes]", "last")
        save.click()
        page.wait_for_function("!document.querySelector('#edit-form').dataset.dirty")
        self.assertFalse(green())

    def test_an_error_of_the_settings_is_said_once_and_in_sight(self):
        page = self.page
        for size in ((1440, 900), (390, 844)):
            page.set_viewport_size({"width": size[0], "height": size[1]})
            page.click("#settings-button")
            page.click("[data-tab=mcc]")
            page.fill("#settings-form [name=archive_root]", str(self.mcc / "Library"))
            page.locator("#settings-form button.primary:not([type=button])").click()
            page.wait_for_selector("#settings-form .form-error:not([hidden])")
            box = page.locator("#settings-form .form-error").bounding_box()
            self.assertTrue(0 <= box["y"] and box["y"] + box["height"] <= size[1], (size, box))
            self.assertTrue(page.locator("#toast").is_hidden())
            page.keyboard.press("Escape")

    def test_stats_for_a_single_other_game_and_a_readable_start_error(self):
        page = self.page
        page.evaluate("""() => {
            state.sources = [];
            state.entries = [{...state.entries[0], metadata:{...state.entries[0].metadata, game:"Halo4"}}];
            state.game_counts.temporary.Halo4 = {map:0, gametype:0, film:1};
            state.game_counts[state.settings.profile].Halo4 = {map:2, gametype:0, film:0};
            render();
        }""")
        if page.is_hidden("#stats"):
            page.click("#stats-toggle")
        self.assertEqual(re.findall(r"\d+", page.inner_text("#stat-installed")), ["2", "0", "1"])
        self.assertNotIn("/", page.inner_text("#stat-installed"))
        page.route("**/api/state", lambda route: route.abort())
        page.reload()
        page.wait_for_selector("#toast.error")
        self.assertIn("Cannot reach WHFM", page.inner_text("#toast"))

    def test_text_typed_in_the_details_stays_until_it_is_saved(self):
        page = self.page
        page.click('[data-view="library"][data-kind="map"]')
        page.locator("#grid .card", has=page.locator("h3", has_text="Alpha")).locator(".card-open").click()
        name = page.locator("#edit-form input[name=display_name]")
        name.fill("Typed while busy")
        page.evaluate("document.body.classList.add('busy')")  # another action is running: Enter saves nothing now
        name.press("Enter")
        page.evaluate("document.body.classList.remove('busy'); renderDetail()")
        self.assertEqual(name.input_value(), "Typed while busy")
        page.route("**/api/entry", lambda route: route.fulfill(status=400, content_type="application/json", body='{"error": "file_access"}'))
        name.press("Enter")
        page.wait_for_selector("#edit-form .form-error:not([hidden])")
        page.evaluate("renderDetail()")
        self.assertEqual(name.input_value(), "Typed while busy")
        page.unroute("**/api/entry")
        held = []
        page.route("**/api/entry", lambda route: held.append(route))
        name.press("Enter")
        self.wait_for_requests(held, 1)
        name.fill("Typed while saving")
        held[0].continue_()
        page.wait_for_function("!document.body.classList.contains('busy')")
        self.assertEqual(name.input_value(), "Typed while saving")  # the later text is not saved yet and not lost
        self.assertEqual(page.evaluate("state.entries.find(entry => entry.metadata.name === 'Alpha').display_name"), "Typed while busy")
        page.unroute("**/api/entry")
        name.press("Enter")
        page.wait_for_function("state.entries.some(entry => entry.display_name === 'Typed while saving') && !document.querySelector('#edit-form').dataset.dirty")

    def test_a_click_well_beside_the_box_still_ticks_it(self):
        page = self.page
        page.click('[data-view="library"][data-kind="map"]')
        for width in (1440, 390):
            page.set_viewport_size({"width": width, "height": 1000})
            card = page.locator("#grid .card").first
            card.scroll_into_view_if_needed()
            frame, box = card.bounding_box(), card.locator(".card-check").bounding_box()
            right, top = frame["x"] + frame["width"], frame["y"]
            self.assertAlmostEqual(right - box["x"] - box["width"], box["y"] - top, delta=1)  # the box itself stays in its corner
            for left, down in ((68, 68), (68, 5), (5, 68), (8, 8)):
                before = page.locator(".card-check").first.is_checked()
                page.mouse.click(right - left, top + down)
                self.assertEqual(page.locator(".card-check").first.is_checked(), not before, (width, left, down))
                self.assertFalse(page.locator("#detail-dialog").is_visible(), (width, left, down))
            page.mouse.click(right - 100, top + 100)
            page.wait_for_selector("#detail-dialog[open]")  # the rest of the card still opens it
            page.locator("#detail-dialog .close-dialog").first.click()

    def test_everything_shown_that_is_archived_goes_from_mcc_at_one_click(self):
        page = self.page
        local, temporary = self.mcc / "LocalFiles/profile-a/Halo3/Map", self.mcc / "Temporary/UserContent/Halo3/Map"
        temporary.mkdir(parents=True)
        (local / "again.mvar").write_bytes(fixtures.download(fixtures.sample("Alpha", map_id=300), 1))
        (temporary / "alpha.mvar").write_bytes(fixtures.sample("Alpha", map_id=300))
        (local / "new.mvar").write_bytes(fixtures.sample("Newcomer", map_id=470))
        self.library.scan()
        page.reload()
        page.wait_for_selector(".card-open")
        button = page.locator("#delete-archived")
        self.assertFalse(button.is_visible())  # not in the library
        page.click('[data-view="discover"][data-kind="map"]')
        self.assertEqual(button.inner_text(), "Delete 2 archived from MCC")  # Alpha (three files) and Beta; not Newcomer
        page.evaluate("setDisplay({detail: 1})")
        self.assertFalse(button.is_visible())
        page.evaluate("setDisplay({detail: 5})")
        page.click("#select-all")
        self.assertEqual(page.locator("#archive-selected").inner_text(), "Archive 1")  # the download of Alpha is no new content
        page.click("#select-all")
        page.fill("#search", "Newcomer")
        self.assertFalse(button.is_visible())
        page.fill("#search", "Alpha")
        self.assertEqual(button.inner_text(), "Delete 1 archived from MCC")
        page.select_option("#source-filter", "temporary")
        count = len(fixtures.TRASHED)
        button.click()
        page.wait_for_function("document.querySelector('#toast').textContent.includes('recycle bin')")
        self.assertFalse(page.locator("#ask-dialog").is_visible())  # the bulk action runs immediately
        self.assertEqual([Path(path) for path, _ in fixtures.TRASHED[count:]], [temporary / "alpha.mvar"])  # only the chosen source
        page.select_option("#source-filter", "all")
        page.evaluate("setDisplay({language: 'de'})")
        self.assertEqual(button.inner_text(), "1 archivierte aus MCC löschen")
        button.click()
        page.wait_for_function("document.querySelector('#toast').textContent.includes('Papierkorb: 2 Dateien')")
        page.fill("#search", "")
        self.assertEqual(page.locator("#grid .card h3").all_inner_texts(), ["Beta", "Newcomer"])
        self.assertTrue((local / "new.mvar").is_file())

    def test_the_message_after_deleting_names_what_is_locked_and_what_stayed(self):
        page = self.page
        folder = self.mcc / "LocalFiles/profile-a/Halo3/Map"
        (folder / "gamma.mvar").write_bytes(fixtures.sample("Gamma"))
        self.library.scan()
        self.library.archive_sources([source["id"] for source in self.library.sources.values() if source["filename"] == "gamma.mvar"])
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="discover"][data-kind="map"]')
        gamma, held, real = folder / "gamma.mvar", [], fixtures.fake_trash
        facts, data = gamma.stat(), bytearray(gamma.read_bytes())
        data[70] ^= 1  # changed since the scan, unseen by size and date
        gamma.write_bytes(data)
        os.utime(gamma, ns=(facts.st_atime_ns, facts.st_mtime_ns))

        def locked(path):
            if Path(path).name == "Alpha.mvar":
                error = OSError(32, "in use")
                raise error
            real(path)
        page.route("**/api/mcc/delete-archived", lambda route: held.append(route))
        with fixtures.mock.patch("whfm.library.move_to_trash", locked):
            page.click("#delete-archived")
            self.wait_for_requests(held, 1)
            # While it runs the button is dimmed and takes no second click. Wait for the browser to paint the transition.
            page.wait_for_function("Number(getComputedStyle(document.querySelector('#delete-archived')).opacity) < 1", timeout=3000)
            self.assertEqual(page.locator("#delete-archived").evaluate("button => [getComputedStyle(button).pointerEvents, Number(getComputedStyle(button).opacity) < 1]"), ["none", True])
            held[0].continue_()
            page.wait_for_selector("#toast.error")
        message = page.locator("#toast").inner_text()
        for part in ("1 file", "Alpha", "1 file stayed: the library does not hold its current content."):
            self.assertIn(part, message)
        self.assertEqual(page.locator("#delete-archived").evaluate("button => getComputedStyle(button).pointerEvents"), "auto")
        for language, one, two in (("de", "davon 1 unveränderte Grundkarte", "davon 2 unveränderte Grundkarten"), ("en", "1 of them an untouched base map", "2 of them untouched base maps")):
            text = lambda empty: page.evaluate("([language, empty]) => { lang = language; return limitValues({kind: 'map', folder: 'temporary', count: 50, limit: 50, empty}).fullness; }", [language, empty])
            self.assertTrue(text(1).endswith(one), text(1))
            self.assertTrue(text(2).endswith(two), text(2))

    def test_untouched_base_maps_show_their_map_and_go_all_at_once(self):
        page = self.page
        folder = self.mcc / "Temporary/UserContent/Halo3/Map"
        folder.mkdir(parents=True)
        for index, map_id in enumerate((520, 740, 740)):
            (folder / f"base-{index}.mvar").write_bytes(fixtures.sample_base_map(map_id))
        self.library.save_settings({"language": "de"})
        self.library.scan()
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="discover"][data-kind="map"]')
        self.assertEqual(page.locator("#skipped-text").inner_text(), "3 unveränderte Grundkarten in MCC.")
        page.click("#skipped-info")
        names = {entry["map_id"]: fixtures.whfm_texts.text("de", f"map.Halo3.{entry['file']}") for entry in json.loads((Path(fixtures.whfm_library.__file__).parent / "resources/mapnames.json").read_text(encoding="utf-8"))["entries"]
                 if entry["game"] == "Halo3"}
        self.assertEqual(sorted(page.locator("#files-content .file-row strong").all_inner_texts()), sorted([names[520], names[740], names[740]]))
        self.assertIn("Unveränderte Grundkarten (3)", page.locator("#files-content").inner_text())
        count = len(fixtures.TRASHED)
        page.click("#delete-all-empty")
        page.wait_for_selector("#ask-dialog[open]")
        self.assertEqual(page.locator("#ask-text").inner_text(), "Alle 3 unveränderten Grundkarten in den Papierkorb legen?")
        page.click("#ask-ok")
        page.wait_for_function("document.querySelectorAll('#files-content .file-row').length === 0")
        self.assertEqual(len(fixtures.TRASHED), count + 3)
        self.assertEqual(page.locator("#delete-all-empty").count(), 0)

    def test_a_merge_that_failed_is_named_on_the_page(self):
        page = self.page
        self.assertFalse(page.locator("#warnings").is_visible())
        self.library.merge_problems[self.library.archive] = "disk full"
        page.reload()
        page.wait_for_selector(".card-open")
        self.assertIn("Double entries could not be brought together; the library is unchanged.", page.locator("#warnings").inner_text())
        self.assertIn("disk full", page.locator("#warnings").inner_text())

    def test_the_language_box_holds_what_is_ticked_in_the_order_it_was_ticked(self):
        page, box = self.page, self.page.locator("#language-switch")
        self.assertEqual(box.locator("button").all_inner_texts(), ["EN", "ES", "DE"])
        self.assertEqual([button.get_attribute("title") for button in box.locator("button").all()], ["English", "Español", "Deutsch"])
        page.click('#language-switch [data-language-value="de"]')
        self.assertEqual((page.locator("html").get_attribute("lang"), page.locator("#page-title").inner_text()), ("de", "Bibliothek"))
        self.assertEqual(page.locator('#language-switch [aria-pressed="true"]').all_inner_texts(), ["DE"])
        page.click("#settings-button")
        tick = lambda code: page.locator(f'#language-choices input[value="{code}"]')
        self.assertEqual(page.locator("#language-choices input:checked").count(), 3)
        tick("en").uncheck()
        tick("es").uncheck()  # one left: no box, the settings alone change the language
        self.assertTrue(box.is_hidden())
        tick("fr").check()
        tick("en").check()
        self.assertEqual(box.locator("button").all_inner_texts(), ["DE", "FR", "EN"])
        page.select_option("#settings-form select[name=language]", "nb")  # in use without a tick: it stands in the box, too
        self.assertEqual((box.locator("button").all_inner_texts(), page.locator('#language-switch [aria-pressed="true"]').all_inner_texts()), (["DE", "FR", "EN", "NO"], ["NO"]))
        page.wait_for_function("Object.keys(pendingDisplay).length === 0")
        self.assertEqual((self.library.config["languages"], self.library.config["language"]), (["de", "fr", "en"], "nb"))
        page.reload()
        page.wait_for_selector(".card-open")
        self.assertEqual((box.locator("button").all_inner_texts(), page.locator("html").get_attribute("lang")), (["DE", "FR", "EN", "NO"], "nb"))  # opens with the last one

    def test_start_retries_a_failed_request_for_the_chosen_language_once(self):
        page, attempts = self.page, []
        self.library.save_settings({"language": "de"})

        def once(route):
            attempts.append(route.request.url)
            if len(attempts) == 1:
                route.abort()
            else:
                route.continue_()

        page.route("**/locales/de.json", once)
        page.reload()
        page.wait_for_selector(".card-open")
        self.assertEqual(page.inner_text("#page-title"), "Bibliothek")
        self.assertEqual(len(attempts), 2)
        self.assertTrue(page.is_hidden("#toast.error"))

    def test_start_reports_a_language_that_stays_unavailable_without_changing_the_preference(self):
        page, attempts = self.page, []
        self.library.save_settings({"language": "de"})

        def missing(route):
            attempts.append(route.request.url)
            route.fulfill(status=404, content_type="application/json", body='{"error":"not_found"}')

        page.route("**/locales/de.json", missing)
        page.reload()
        page.wait_for_selector(".card-open")
        self.assertEqual(page.inner_text("#page-title"), "Library")
        self.assertTrue(page.is_visible("#toast.error"))
        self.assertIn("auf Englisch", page.inner_text("#toast"))
        self.assertEqual(page.get_attribute("html", "lang"), "en")
        self.assertEqual(len(attempts), 2)
        self.assertEqual(self.library.config["language"], "de")
        page.unroute("**/locales/de.json")
        page.reload()
        page.wait_for_selector(".card-open")
        self.assertEqual(page.inner_text("#page-title"), "Bibliothek")

    def test_a_language_file_that_breaks_while_whfm_runs_leaves_the_others(self):
        page = self.page
        page.route("**/locales/es.json", lambda route: route.fulfill(status=200, content_type="application/json", body="{broken"))
        page.route("**/locales/fr.json", lambda route: route.abort())
        self.library.save_settings({"languages": ["en", "es", "de", "fr"], "language": "de"})
        page.reload()
        page.wait_for_selector(".card-open")
        self.assertEqual((page.locator("#page-title").inner_text(), page.locator("#language-switch button").all_inner_texts()), ("Bibliothek", ["EN", "DE"]))
        page.click("#settings-button")
        self.assertEqual(page.locator("#settings-form select[name=language] option").all_inner_texts(),
                         [language["name"] for language in fixtures.whfm_texts.languages() if language["code"] not in ("es", "fr")])
        self.library.save_settings({"language": "es"})  # the one in use is broken: English, not an empty page
        page.reload()
        page.wait_for_selector(".card-open")
        self.assertEqual(page.locator("#page-title").inner_text(), "Library")

    def test_missing_texts_appear_in_english_and_every_language_counts_its_own_way(self):
        page = self.page
        said = page.evaluate("""() => {
          dictionaries.pl = {language_name: "Polski", files_test: "{count} plików", files_test_one: "{count} plik", files_test_few: "{count} pliki"};
          dictionaries.en.files_test = "{count} files"; dictionaries.en.files_test_one = "1 file";
          dictionaries.fr = {language_name: "Français", files_test: "{count} fichiers", files_test_one: "{count} fichier", settings: ""};
          const all = {};
          for (const [language, counts] of [["en", [0, 1, 2]], ["pl", [1, 3, 5, 22]], ["fr", [0, 1, 2]], ["nb", [1, 2]]]) {
            lang = language; all[language] = counts.map(count => counted("files_test", count));
          }
          lang = "fr"; all.missing = [t("settings"), t("cancel"), t("nowhere")]; lang = "en";
          return all;
        }""")
        self.assertEqual(said, {"en": ["0 files", "1 file", "2 files"], "pl": ["1 plik", "3 pliki", "5 plików", "22 pliki"], "fr": ["0 fichier", "1 fichier", "2 fichiers"],
                                "nb": ["1 file", "2 files"], "missing": ["Settings", "Cancel", "nowhere"]})

    def test_map_names_are_found_in_english_too_and_can_have_their_own_language(self):
        page = self.page
        page.evaluate("""() => { Object.assign(dictionaries.es, {"map.Halo3.construct": "Constructo", "map.Halo3.sidewinder": "Otro nombre"}); setDisplay({language: "es"}); }""")
        page.click('[data-view="library"][data-kind="map"]')
        maps = lambda: page.locator("#grid .card .card-map").all_inner_texts()
        self.assertIn("Constructo", maps())
        for words in ("otro nombre", "avalanche", "sidewinder"):  # as shown, in English and as .map name
            page.fill("#search", words)
            self.assertEqual(page.locator("#grid .card h3").all_inner_texts(), ["Beta"], words)
        page.fill("#search", "")
        page.click("#settings-button")
        page.click("[data-tab=cards]")
        page.click('[data-cards-tab="general"]')
        choice = page.locator("#settings-form select[name=map_names]")
        self.assertEqual(choice.locator("option").count(), 2 + len(fixtures.whfm_texts.TEXTS))
        for value, shown in (("de", "Konstrukt"), ("file", "construct"), ("auto", "Constructo")):
            choice.select_option(value)
            self.assertIn(shown, maps(), value)
        choice.select_option("de")
        page.keyboard.press("Escape")
        for words in ("lawine", "otro nombre", "avalanche", "sidewinder"):  # with a language of their own: as shown, too
            page.fill("#search", words)
            self.assertEqual(page.locator("#grid .card h3").all_inner_texts(), ["Beta"], words)

    def test_texts_forty_percent_longer_break_nothing(self):
        """A made-up language, so that the page is ready for longer ones: every English text with its placeholders and 40 % more."""
        page = self.page
        folder = self.seed_lists()
        types = folder.parent / "GameType"
        types.mkdir()
        (types / "a.bin").write_bytes(fixtures.sample_rules(10, fixtures.RulesTest.INFECTION, name="Infection test", standard=True))
        self.library.scan()
        self.library.archive_sources([source["id"] for source in self.library.sources.values() if source["filename"] == "a.bin"])
        self.library.save_settings({"show_ratings": True, "half_stars": True, "languages": ["en", "es", "de", "fr", "nb"]})
        page.reload()
        page.wait_for_selector(".card-open")
        page.evaluate("""() => {
          const longer = text => { const words = "lorem ipsum dolor sit amet consetetur ".repeat(12), more = Math.ceil(text.length * .4); return more ? text + " " + words.slice(0, more).trim() : text; };
          dictionaries.nb = Object.fromEntries(Object.entries(dictionaries.en).map(([key, text]) => [key, key.startsWith("language_") || key.startsWith("map.") || key.startsWith("unit_") ? text : longer(text)]));
          dictionaries.nb.language_short = "NO"; setDisplay({language: "nb", detail: 5});
        }""")
        # Lines that end in "…" on purpose (on the cards) are no finding.
        cut = """selector => [...document.querySelectorAll(selector)].filter(node => node.checkVisibility() && node.scrollWidth > node.clientWidth + 1 && getComputedStyle(node).textOverflow !== "ellipsis" &&
          !["auto", "scroll"].includes(getComputedStyle(node).overflowX)).map(node => (node.id || node.className || node.tagName) + ": " + node.textContent.trim().slice(0, 60))"""
        wide = """root => { const edge = document.querySelector(root).getBoundingClientRect(); return [...document.querySelectorAll(root + " *")].filter(node => { const box = node.getBoundingClientRect();
          if (!node.checkVisibility() || !box.width || box.right <= edge.right + 1) return false;
          for (let up = node.parentElement; up && up !== document.body; up = up.parentElement) if (["auto", "scroll", "hidden", "clip"].includes(getComputedStyle(up).overflowX)) return false;
          return true; }).map(node => (node.id || node.className || node.tagName) + ": " + node.textContent.trim().slice(0, 60)); }"""

        def fits(what, root):
            self.assertEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0, True, what)
            self.assertEqual(page.evaluate(wide, root), [], what)
            self.assertEqual(page.evaluate(cut, f"{root} button, {root} h2, {root} h3, {root} legend, {root} label > span"), [], what)
        from whfm import sharing  # a data package to look into
        package = sharing.prepare(self.library, [])
        self.addCleanup(package.close)
        package.file.seek(0)
        data = package.file.read()
        for width in (390, 700, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            page.click("#share-button")
            page.click("#export-button")
            page.wait_for_selector("#share-dialog[open]")
            page.locator('[data-export-cell="Halo3-map"] button').click()
            page.click("#export-create")
            page.wait_for_selector("#export-data:not([hidden])")
            fits((width, "export"), "#share-dialog")
            page.locator("#share-dialog > .close-dialog").click()
            page.click("#share-button")
            page.set_input_files("#import-file", {"name": "WHFM-Daten.zip", "mimeType": "application/zip", "buffer": data})
            page.wait_for_function("document.querySelector('#import-preview').textContent.trim()")
            fits((width, "import"), "#share-dialog")
            page.locator("#share-dialog > .close-dialog").click()
            for kind in ("all", "map", "gametype", "film"):
                page.click(f'[data-view="library"][data-kind="{kind}"]')
                fits((width, kind), "body")
            page.click('[data-view="library"][data-kind="map"]')
            page.select_option("#label-filter", index=3)
            fits((width, "list tools"), "body")
            page.click("#list-switch")
            page.wait_for_selector("#list-dialog[open]")
            fits((width, "switch lists"), "#list-dialog")
            page.keyboard.press("Escape")
            page.select_option("#label-filter", "all")
            page.click('[data-view="library"][data-kind="gametype"]')
            self.card("Infection test").locator(".card-open").click()
            page.wait_for_selector("#rules summary")
            fits((width, "details"), "#detail-dialog")
            page.locator("#detail-dialog .close-dialog").first.click()
            page.click("#settings-button")
            for tab in ("design", "cards", "mcc", "images", "creators"):
                page.click(f"[data-tab={tab}]")
                fits((width, tab), "#settings-dialog")
            page.keyboard.press("Escape")

    def test_the_very_first_start_takes_the_language_of_the_browser(self):
        page = self.page
        prefer = """languages => { Object.defineProperty(navigator, "languages", {configurable: true, get: () => languages}); return browserLanguage(); }"""
        for wanted, language in ((["nb-NO"], "nb"), (["no"], "nb"), (["nn-NO", "en"], "nb"), (["pt"], "pt-BR"), (["pt-PT"], "pt-BR"), (["pt-br"], "pt-BR"), (["es-419"], "es"),
                                 (["fr-CA"], "fr"), (["de-AT", "en"], "de"), (["ru"], "ru"), (["en-GB", "de"], "en"), (["sv-SE", "de"], "de"), (["ja"], "en"), ([], "en")):
            self.assertEqual(page.evaluate(prefer, wanted), language, wanted)
        # A WHFM without settings, opened by a Norwegian and later by a French browser.
        settings = self.library.config_file
        settings.unlink()
        self.assertEqual(self.library.config["language"], "en")

        def opened(locale):
            other = page.context.browser.new_context(locale=locale)
            self.addCleanup(other.close)
            other.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.url) else route.abort())
            other_page = other.new_page()
            other_page.goto(self.url)
            other_page.wait_for_selector(".card-open")
            other_page.evaluate("displaySave")
            return other_page

        self.assertEqual(opened("ja-JP").get_attribute("html", "lang"), "en")
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8"))["language"], "en")
        self.assertEqual(opened("fr-FR").get_attribute("html", "lang"), "en")
        settings.unlink()
        first = opened("nn-NO")
        self.assertEqual((first.inner_text("#page-title"), first.get_attribute("html", "lang")), ("Bibliotek", "nb"))
        self.assertEqual(first.locator("#language-switch button").all_inner_texts(), ["EN", "ES", "DE", "NO"])
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8"))["language"], "nb")
        self.assertEqual(opened("fr-FR").get_attribute("html", "lang"), "nb")  # chosen once, it stays
        self.library.save_settings({"language": "en"})
        self.assertEqual(opened("nb-NO").get_attribute("html", "lang"), "en")

    def test_the_very_first_start_keeps_a_language_whose_file_does_not_come(self):
        settings = self.library.config_file
        settings.unlink()
        context = self.page.context.browser.new_context(locale="nb-NO")
        self.addCleanup(context.close)
        context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.url) else route.abort())
        context.route("**/locales/nb.json", lambda route: route.abort())
        page = context.new_page()
        for again in (False, True):  # it stays so until the file comes, and is said each time
            page.reload() if again else page.goto(self.url)
            page.wait_for_selector(".card-open")
            page.evaluate("displaySave")
            self.assertEqual((page.inner_text("#page-title"), page.get_attribute("html", "lang")), ("Library", "en"))
            self.assertIn("på engelsk", page.inner_text("#toast.error"))
            self.assertEqual(json.loads(settings.read_text(encoding="utf-8"))["language"], "nb")
        context.unroute("**/locales/nb.json")
        page.reload()
        page.wait_for_selector(".card-open")
        self.assertEqual((page.inner_text("#page-title"), page.get_attribute("html", "lang")), ("Bibliotek", "nb"))
        self.assertTrue(page.is_hidden("#toast.error"))

    def test_the_filters_show_their_whole_words_in_every_language(self):
        page = self.page
        self.seed_lists()
        self.library.save_settings({"show_ratings": True})
        page.reload()
        page.wait_for_selector(".card-open")
        # A select cuts its chosen text without a trace in the page: text against the room beside the arrow.
        tight = """() => { const pen = document.createElement("canvas").getContext("2d"); return [...document.querySelectorAll(".filters select")].filter(node => node.checkVisibility()).filter(node => {
          const style = getComputedStyle(node); pen.font = style.font;
          return pen.measureText(node.selectedOptions[0].text).width > node.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight) - 16; }).map(node => node.id + ": " + node.selectedOptions[0].text); }"""
        for language in fixtures.whfm_texts.languages():
            page.evaluate("language => { setDisplay({language}); return displaySave; }", language["code"])
            for width in (1000, 1440, 1920):  # narrower windows show two filters side by side and end a long text in "…"
                page.set_viewport_size({"width": width, "height": 900})
                for kind in ("all", "map", "gametype"):
                    page.click(f'[data-view="library"][data-kind="{kind}"]')
                    self.assertGreater(page.locator(".filters select:visible").count(), 3)
                    self.assertEqual(page.evaluate(tight), [], (language["code"], width, kind))

    def test_no_view_is_wider_than_a_narrow_window_in_any_language(self):
        page = self.page
        self.seed_lists()
        page.set_viewport_size({"width": 390, "height": 900})
        page.reload()
        page.wait_for_selector(".card-open")
        for language in fixtures.whfm_texts.languages():
            page.evaluate("language => { setDisplay({language}); return displaySave; }", language["code"])
            for view in ("library", "discover"):
                for kind in ("all", "map"):
                    page.click(f'[data-view="{view}"][data-kind="{kind}"]')
                    if view == "discover":
                        self.assertTrue(page.is_visible("#delete-archived"))
                    page.locator("#select-all").click()  # the bar for what is selected scrolls sideways by itself
                    self.assertEqual(page.evaluate("[...document.querySelectorAll('main button, main select')].filter(node => !node.closest('#selection-bar') && node.checkVisibility() && node.getBoundingClientRect().right > innerWidth).map(node => node.textContent.trim().slice(0, 50))"), [], (language["code"], view, kind))
                    self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0, (language["code"], view, kind))

    def test_the_rules_of_a_game_type_stand_in_its_details(self):
        page, rules = self.page, fixtures.RulesTest.INFECTION
        folder = self.mcc / "LocalFiles/profile-a/Halo3/GameType"
        folder.mkdir(parents=True)
        (folder / "a.bin").write_bytes(fixtures.sample_rules(10, {**rules, "base_traits.primary_weapon": 99, "social.flag_4": 1}, name="Infection test", standard=True))
        (folder / "b.bin").write_bytes(fixtures.sample_rules(2, name="Plain Slayer", standard=True))
        (folder / "c.bin").write_bytes(fixtures.sample_gametype("Without rules"))
        (folder / "d.bin").write_bytes(fixtures.sample_rules(12, {"round.minutes": 12}, name="Guns", more="1" * 1891))
        self.library.scan()
        self.library.archive_sources([source["id"] for source in self.library.sources.values() if source["filename"] == "a.bin"])
        self.library.save_settings({"detail": 3})
        asked = []
        page.on("request", lambda request: asked.append(request.url) if "/api/rules" in request.url else None)
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="gametype"]')
        self.assertEqual(asked, [])  # only an open details window reads a file
        self.card("Infection test").locator(".card-open").click()
        page.wait_for_selector("#rules:not([hidden])")
        section = page.locator("#rules")
        self.assertEqual(section.locator("> .metadata div").all_inner_texts(), ["Rounds\n9", "Time Limit\n7 min", "Lives per Round\n7", "Respawn Time\n4 s", "Initial Zombie Count\n50%"])
        self.assertEqual(section.locator("summary").all_inner_texts()[0], "Different from MCC's standard (10)")
        self.assertEqual(section.locator("details[open]").count(), 0)  # short until asked
        section.locator("summary").first.click()
        lines = section.locator(".rule-lines div").all_inner_texts()
        self.assertEqual(lines[0], "General Settings\nRounds 3 → 9 · Time Limit No Limit → 7 min")
        self.assertIn("Player Traits\nDamage Resistance 100% → 110% · Player Gravity 100% → 150%", lines)
        self.assertEqual(section.locator("details p").inner_text(), "WHFM does not know 2 more differences yet.")
        # Drawn again in the same moment as the click, before the browser tells that something was folded out.
        self.assertEqual(page.evaluate("""() => { const fold = $("#rules details"); fold.open = false; $("#rules summary").click(); renderDetail(); return $("#rules details").open; }"""), True)
        self.assertEqual(page.evaluate("""() => { $("#rules summary").click(); renderDetail(); const open = $("#rules details").open; $("#rules summary").click(); return open; }"""), False)
        page.evaluate("setDisplay({language: 'de'})")
        page.wait_for_function("document.querySelector('#rules h3').textContent === 'Spielregeln'")
        self.assertEqual(section.locator("details[open] summary").inner_text(), "Anders als im MCC-Standard (10)")  # still folded out
        self.assertIn("2 weitere Abweichungen kennt WHFM noch nicht.", section.inner_text())
        section.locator("summary").nth(1).click()
        bold = section.locator(".rule-group dd.strong")
        self.assertEqual((bold.count(), bold.first.inner_text(), bold.first.get_attribute("title")), (10, "9", "MCC-Standard: 3"))
        self.assertEqual(len(asked), 1)  # the other language and drawing again need no second reading
        for width in (390, 900, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            self.assertTrue(page.locator("#detail-dialog").evaluate("node => node.scrollWidth <= node.clientWidth"), width)
            self.assertTrue(section.evaluate("node => [...node.querySelectorAll('dt, dd, span')].every(part => part.getBoundingClientRect().right <= node.getBoundingClientRect().right + 1)"), width)
        page.evaluate("setDisplay({detail: 1})")
        page.wait_for_function("!document.querySelector('#rules')")
        page.evaluate("setDisplay({detail: 3, language: 'en'})")
        page.locator("#detail-dialog .close-dialog").first.click()
        page.click('[data-view="discover"][data-kind="gametype"]')  # also what is not archived
        self.card("Plain Slayer").locator(".card-open").click()
        page.wait_for_selector("#rules:not([hidden])")
        self.assertIn("Same as MCC's standard.", section.inner_text())
        self.assertEqual(section.locator("details").count(), 1)
        page.locator("#detail-dialog .close-dialog").first.click()
        self.card("Guns").locator(".card-open").click()
        page.wait_for_selector("#rules:not([hidden])")
        self.assertNotIn("standard", section.inner_text())  # nothing to compare with
        page.locator("#detail-dialog .close-dialog").first.click()
        with page.expect_response("**/api/rules*"):
            self.card("Without rules").locator(".card-open").click()
        page.wait_for_timeout(100)
        self.assertTrue(section.is_hidden())
        self.assertIn("Without rules", page.locator("#detail-dialog").inner_text())
        self.assertEqual(len(asked), 4)
        # When asking fails, the details say so, and opening them again asks again.
        (folder / "e.bin").write_bytes(fixtures.sample_rules(2, name="Second Slayer", standard=True))
        self.library.scan()
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="discover"][data-kind="gametype"]')
        page.route("**/api/rules*", lambda route: route.abort())
        self.card("Second Slayer").locator(".card-open").click()
        page.wait_for_selector("#rules:not([hidden])")
        self.assertEqual(section.inner_text(), "Rules\n\nThe rules could not be loaded.")
        page.evaluate("renderDetail()")
        self.assertEqual(len(asked), 5)  # drawing again does not ask again
        page.unroute("**/api/rules*")
        page.locator("#detail-dialog .close-dialog").first.click()
        self.card("Second Slayer").locator(".card-open").click()
        page.wait_for_selector("#rules summary")
        self.assertEqual(len(asked), 6)

    def test_screenshots_are_made_again_in_the_background(self):
        page = self.page
        self.library.save_settings({"keep_originals": True, "large_size": 1080, "detail": 3})
        entry = next(entry for entry in self.library.state()["entries"] if entry["metadata"]["name"] == "Alpha")
        for index in range(4):
            self.library.add_screenshot(entry["id"], f"view-{index}.png", fixtures.picture((1700 + index, 900)))
        with self.library.db() as db:
            broken = db.execute("SELECT relative_path FROM screenshot_variants WHERE name = 'original' ORDER BY rowid DESC LIMIT 1").fetchone()[0]
        (self.library.archive / broken).write_bytes(b"not a picture")
        self.library.save_settings({"large_size": 1600})
        self.library.rebuild.workers = 1
        turn, real = threading.Semaphore(0), fixtures.whfm_library.make_variants
        self.addCleanup(turn.release, 20)

        def one_by_one(data, size):
            turn.acquire(timeout=30)
            return real(data, size)
        patcher = fixtures.mock.patch("whfm.library.make_variants", one_by_one)
        patcher.start()
        self.addCleanup(patcher.stop)
        page.reload()
        page.wait_for_selector(".card-open")
        page.click("#settings-button")
        page.click("[data-tab=images]")
        page.click("#rebuild-shots")
        page.wait_for_function("document.querySelector('#rebuild-status').textContent === '0 of 4'")
        self.assertTrue(page.locator("#rebuild-shots").is_hidden())
        turn.release()
        page.wait_for_function("document.querySelector('#rebuild-status').textContent === '1 of 4'")
        page.keyboard.press("Escape")
        self.card("Alpha").locator(".card-open").click()  # everything else goes on, also after loading the page again
        page.wait_for_selector("#detail-dialog[open]")
        page.reload()
        page.wait_for_selector(".card-open")
        page.click("#settings-button")
        page.click("[data-tab=images]")
        page.wait_for_function("document.querySelector('#rebuild-status').textContent === '1 of 4'")
        page.click("#rebuild-cancel")
        page.wait_for_selector("#rebuild-cancel", state="hidden")
        turn.release()
        page.wait_for_function("document.querySelector('#rebuild-status').textContent === '2 large views made again.'")
        self.assertEqual(page.locator("#rebuild-shots").inner_text(), "Make 2 large views again from their originals")
        turn.release(2)
        page.click("#rebuild-shots")
        page.wait_for_function("document.querySelector('#rebuild-status').textContent === '1 large view made again.'")
        self.assertEqual(page.locator("#rebuild-missing").inner_text(), "1 without a readable original. Alpha (view-3.png)")
        self.assertTrue(page.locator("#rebuild-shots").is_hidden())
        self.assertTrue(page.locator("#rebuild-cancel").is_hidden())

    def seed_lists(self):
        """Six archived maps: list A holds 1 to 3, list B 1, 4 and 5; 1 to 3 and 6 lie in profile-a. Returns their folder."""
        folder = self.mcc / "LocalFiles/profile-a/Halo3/Map"
        for number in range(1, 7):
            (folder / f"map-{number}.mvar").write_bytes(fixtures.sample(f"Map {number}", map_id=300))
        self.library.scan()
        self.library.archive_sources([source["id"] for source in self.library.sources.values() if source["filename"].startswith("map-")])
        ids = {entry["metadata"]["name"]: entry["id"] for entry in self.library.state()["entries"]}
        for name, numbers in (("List A", (1, 2, 3)), ("List B", (1, 4, 5)), ("best maps", (6,)), ("fourth", (1,))):
            self.library.label_entries([ids[f"Map {number}"] for number in numbers], name=name, as_list=True)
        for number in (4, 5):
            (folder / f"map-{number}.mvar").unlink()
        self.library.scan()
        self.page.reload()
        self.page.wait_for_selector(".card-open")
        self.page.click('[data-view="library"][data-kind="map"]')
        return folder

    def card(self, name):
        return self.page.locator("#grid .card", has=self.page.locator("h3", has_text=re.compile(f"^{re.escape(name)}$")))

    def test_import_preserves_exact_export_selection_and_options(self):
        from whfm import sharing
        page, lib = self.page, self.library
        ids = {e["metadata"]["name"]: e["id"] for e in lib.state()["entries"]}
        (self.mcc / "LocalFiles/profile-a/Halo3/Map/extra.mvar").write_bytes(fixtures.sample("Gamma", map_id=400))
        source = next(s for s in lib.scan()["sources"] if s["filename"] == "extra.mvar")
        extra = lib.archive_sources([source["id"]])["entry_ids"][0]
        package = sharing.prepare(lib, selection=[extra])
        self.addCleanup(package.close)
        package.file.seek(0)
        data = package.file.read()
        lib.delete_entries([extra])
        self.card("Alpha").locator(".card-check").check()
        page.click("#export-selected")
        page.uncheck("#export-options [name=pictures]")
        page.check("#export-options [name=ratings]")
        page.click("#import-button")
        page.set_input_files("#import-file", {"name":"WHFM-Daten.zip", "mimeType":"application/zip", "buffer":data})
        page.click("#import-apply", timeout=5000)
        page.wait_for_selector("#import-close", timeout=5000)
        page.click("#export-button")
        with page.expect_request("**/api/export/preview") as pending:
            page.click("#export-create")
        body = pending.value.post_data_json
        self.assertEqual(body["selection"], [ids["Alpha"]])
        self.assertFalse(body["options"]["pictures"])
        self.assertTrue(body["options"]["ratings"])
        page.wait_for_selector("#export-data")

    def test_patch_draft_conflict_keeps_other_fields_and_later_edits(self):
        page, lib = self.page, self.library
        entry = next(e for e in lib.state()["entries"] if e["metadata"]["name"] == "Alpha")
        self.card("Alpha").locator(".card-open").click()
        page.fill("#edit-form [name=display_name]", "Keep name")
        page.fill("#edit-form [name=creator]", "My creator")
        lib.edit_entry(entry["id"], {"creator": "Elsewhere"})
        page.click("#edit-form button")
        page.wait_for_selector("#edit-form .form-error")
        self.assertEqual(page.input_value("#edit-form [name=creator]"), "My creator")
        page.fill("#edit-form textarea", "Keep note too")
        page.reload()
        self.card("Alpha").locator(".card-open").click()
        self.assertEqual(page.input_value("#edit-form [name=creator]"), "Elsewhere")
        self.assertEqual(page.input_value("#edit-form [name=display_name]"), "Keep name")
        self.assertEqual(page.input_value("#edit-form textarea"), "Keep note too")
        with page.expect_request("**/api/entry") as sent:
            page.click("#edit-form button")
        self.assertEqual(sent.value.post_data_json["previous"], {"display_name": "", "notes": ""})
        page.wait_for_function("!document.querySelector('#edit-form').dataset.dirty")

    def test_patch_draft_for_creator_is_visible_even_at_level_one(self):
        page, lib = self.page, self.library
        entry = next(e for e in lib.state()["entries"] if e["metadata"]["name"] == "Alpha")
        self.card("Alpha").locator(".card-open").click()
        page.fill("#edit-form [name=creator]", "Draft")
        page.evaluate("setDisplay({detail: 1})")
        lib.edit_entry(entry["id"], {"creator": "Elsewhere"})
        page.click("#edit-form button")
        page.wait_for_selector("#edit-form .form-error")
        self.assertTrue(page.is_visible("#edit-form [name=creator]"))
        self.assertEqual(page.input_value("#edit-form [name=creator]"), "Draft")

    def test_patch_draft_does_not_follow_a_rearchived_film_with_the_same_id(self):
        page, lib = self.page, self.library
        entry = next(e for e in lib.state()["entries"] if e["metadata"]["kind"] == "film")
        page.click('[data-view="library"][data-kind="film"]')
        page.locator("#grid .card-open").first.click()
        page.fill("#edit-form textarea", "Old draft")
        page.keyboard.press("Escape")
        lib.delete_entries([entry["id"]])
        source = next(s for s in lib.scan()["sources"] if s["filename"] == "film.mov")
        lib.archive_sources([source["id"]])
        lib.transfer.thread.join(10)
        page.click("#refresh-button")
        page.wait_for_function("old => state.entries.some(e => e.id === old.id && e.archived_at !== old.archived_at)", arg=entry)
        page.locator("#grid .card-open").first.click()
        with self.subTest("same tab"):
            self.assertEqual(page.input_value("#edit-form textarea"), "")
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="film"]')
        page.locator("#grid .card-open").first.click()
        self.assertEqual(page.input_value("#edit-form textarea"), "")

    def test_unsaved_details_survive_a_tab_reload(self):
        page = self.page
        self.card("Alpha").locator(".card-open").click()
        page.fill("#edit-form [name=notes]", "Notes before reload")
        page.reload()
        self.card("Alpha").locator(".card-open").click()
        self.assertEqual(page.input_value("#edit-form [name=notes]"), "Notes before reload")
        page.click("#edit-form button.button")
        page.wait_for_function("!document.querySelector('#edit-form').dataset.dirty")
        self.assertFalse(page.evaluate("Object.values(sessionStorage).some(value => value.includes('Notes before reload'))"))

    def test_preview_updates_replaced_original_and_revision_without_reloading(self):
        from whfm import sharing
        page, lib = self.page, self.library
        entry = next(e for e in lib.state()["entries"] if e["metadata"]["name"] == "Alpha")
        package = sharing.prepare(lib, [], selection=[entry["id"]], options=sharing.OPTIONS)
        self.addCleanup(package.close)
        package.file.seek(0)
        data = {"name": "check.zip", "mimeType": "application/zip", "buffer": package.file.read()}
        path = Path(entry["originals"][0]["path"])
        original = path.read_bytes()
        for content, selector in ((fixtures.sample("Other", map_id=470), "#import-form .form-error"),
                                  (b"damaged", "#import-preview .import-notice")):
            path.write_bytes(content)
            page.click("#share-button")
            page.set_input_files("#import-file", data)
            page.wait_for_selector(selector)
            current = next(e for e in lib.state()["entries"] if e["id"] == entry["id"])
            self.assertFalse(current["originals"][0]["present"])
            shown = page.evaluate("id => state.entries.find(e => e.id === id)", entry["id"])
            self.assertFalse(shown["originals"][0]["present"])
            self.assertEqual(shown["revision"], current["revision"])
            self.assertEqual(path.read_bytes(), content)
            page.keyboard.press("Escape")
            page.wait_for_selector("#share-dialog", state="hidden")
            path.write_bytes(original)
            page.evaluate("async () => { take(await api('scan', {})); render(); }")
            self.assertTrue(page.evaluate("id => state.entries.find(e => e.id === id).originals[0].present", entry["id"]))

    def test_direct_variants_from_picker_name_skips_open_existing_and_apply_only_once(self):
        page, lib = self.page, self.library
        page.set_viewport_size({"width": 390, "height": 820})
        page.click("#share-button")
        before = len(lib.state()["entries"])
        files = [{"name": name, "mimeType": "application/octet-stream", "buffer": data} for name, data in (
            ("0000.MVAR", fixtures.download(fixtures.sample("New map", map_id=300), 7)),
            ("type.bin", fixtures.sample_gametype("Duel")),
            ("there.mvar", fixtures.sample("Alpha", map_id=300)),
            ("also.mvar", fixtures.sample("New map", map_id=300)),
            ("<img>.bin", b"unreadable"), ("empty.bin", b""))]
        page.set_input_files("#import-file", files)
        page.wait_for_selector("#import-apply:visible")
        preview = page.locator("#import-preview")
        for text in ("New map · New", "Halo 3 · Map variant · Construct", "Duel", "0000.MVAR", "type.bin", "there.mvar",
                     "Alpha · Already in library", "also.mvar", "Already selected", "<img>.bin", "empty.bin", "Could not import"):
            self.assertIn(text, preview.inner_text())
        self.assertEqual(preview.locator("img, select").count(), 0)
        self.assertTrue(page.locator("#import-form").evaluate("el => el.scrollWidth <= el.clientWidth + 1"))
        preview.locator("button[data-known-variant]").click()
        self.assertIn("Alpha", page.inner_text("#detail-dialog .detail-hero"))
        page.keyboard.press("Escape")
        page.wait_for_selector("#import-apply:visible")
        self.assertEqual(len(lib.state()["entries"]), before)
        page.click("#import-apply")
        page.wait_for_selector("#import-close:visible")
        state = lib.state()
        self.assertEqual(len(state["entries"]), before + 2)
        entry = next(e for e in state["entries"] if e["metadata"]["name"] == "New map")
        self.assertEqual(Path(entry["originals"][0]["path"]).read_bytes(), files[0]["buffer"])
        page.click("#import-close")
        page.click("#share-button")
        page.set_input_files("#import-file", files[:1])
        page.wait_for_selector("[data-known-variant]")
        self.assertTrue(page.is_hidden("#import-apply"))

    def test_direct_variants_ask_once_for_a_game_and_cancel_without_writing(self):
        from unittest.mock import patch
        from whfm import package
        page = self.page
        page.click("#share-button")
        example = fixtures.sample("Ask")
        matches = package.variant_games(example, "map")
        choose = page.locator("#import-preview select[data-variant]")
        file = {"name":"ask.mvar", "mimeType":"application/octet-stream", "buffer":example}
        with patch.object(package, "variant_games", return_value={**matches, "Halo4": {}}):
            page.set_input_files("#import-file", file)
            choose.wait_for()
            self.assertEqual(choose.locator("option").all_inner_texts(), ["Choose a game", "Halo 3", "Halo 4"])
            self.assertTrue(page.is_hidden("#import-apply"))
            choose.select_option("Halo3")
            page.wait_for_selector("#import-apply:visible")
            self.assertIn("Ask · New", page.inner_text("#import-preview"))
            self.assertNotIn("Unpacked", page.inner_text("#import-preview"))
        page.click("#import-cancel")
        self.assertNotIn("Ask", [e["metadata"]["name"] for e in self.library.state()["entries"]])

    def test_direct_variants_keep_actions_in_view_and_report_unsupported_files(self):
        page = self.page
        page.click("#share-button")
        for name in ("bad.txt", "film.mov", "picture.png"):
            page.set_input_files("#import-file", {"name": name, "mimeType": "application/octet-stream", "buffer": b"data"})
            self.assertIn("Choose one WHFM ZIP", page.inner_text("#import-form .form-error"))
        page.set_input_files("#import-file", [{"name": f"{n}.mvar", "mimeType": "application/octet-stream",
                                               "buffer": fixtures.sample(f"File {n}")} for n in range(24)])
        page.wait_for_selector("#import-apply:visible")
        for width, height in ((1360, 900), (1920, 1080), (390, 760), (320, 640)):
            page.set_viewport_size({"width":width, "height":height})
            for position in (0, 0.5, 1):
                self.assertTrue(page.evaluate("""position => {
                    const form = $('#import-form'), list = $('#import-preview .variant-files');
                    form.scrollTop = position * (form.scrollHeight - form.clientHeight);
                    const button = $('#import-apply'), r = button.getBoundingClientRect();
                    return list.scrollHeight <= list.clientHeight + 1 && form.scrollHeight > form.clientHeight
                        && r.bottom <= innerHeight && r.right <= innerWidth && r.left >= 0
                        && document.elementFromPoint(r.left + 5, r.top + 5) === button;
                }""", position), (width, position))
        page.evaluate("""() => {
            const transfer = new DataTransfer();
            transfer.items.add(new File(['hello'], 'notes.txt'));
            $('#import-form').dispatchEvent(new DragEvent('drop', {bubbles:true, cancelable:true, dataTransfer:transfer}));
        }""")
        self.assertIn("Choose one WHFM ZIP", page.inner_text("#import-form .form-error"))
        self.assertTrue(page.is_hidden("#import-apply"))
        self.assertEqual(page.inner_text("#import-preview"), "")

    def test_direct_variants_dropped_anywhere_never_become_images_or_mix_with_a_zip(self):
        page, lib = self.page, self.library
        file = self.root / "example.mvar"
        data = fixtures.sample("Dropped", map_id=300)
        file.write_bytes(data)
        before = len(lib.state()["entries"])

        def drop():
            session = page.context.new_cdp_session(page)
            for kind in ("dragEnter", "dragOver", "drop"):
                session.send("Input.dispatchDragEvent", {"type": kind, "x": 720, "y": 500,
                             "data": {"items": [], "files": [str(file)], "dragOperationsMask": 1}})
            session.detach()
            page.wait_for_selector("#import-apply:visible")
            self.assertIn("Dropped", page.inner_text("#import-preview"))
            self.assertEqual(page.evaluate("$('#import-file').files[0].name"), "example.mvar")

        drop()
        page.click("#import-cancel")
        self.assertEqual(len(lib.state()["entries"]), before)
        self.card("Alpha").locator(".card-open").click()
        drop()
        self.assertFalse(any(e["screenshots"] for e in lib.state()["entries"]))
        mixed = self.root / "other.zip"
        mixed.write_bytes(b"not a zip")
        page.set_input_files("#import-file", [file, mixed])
        self.assertIn("Choose one WHFM ZIP", page.inner_text("#import-form .form-error"))
        self.assertTrue(page.is_hidden("#import-apply"))
        self.assertEqual(page.inner_text("#import-preview"), "")
        page.set_input_files("#import-file", {"name":"bad.bin", "mimeType":"application/octet-stream", "buffer":b"bad"})
        page.wait_for_selector("#import-preview .import-notice")
        self.assertIn("bad.bin", page.inner_text("#import-preview"))
        self.assertTrue(page.is_hidden("#import-apply"))
        self.assertEqual(file.read_bytes(), data)
        self.assertEqual(len(lib.state()["entries"]), before)

    def test_share_import_confirm_cancel_conflicts_and_expiration(self):
        from unittest.mock import patch
        from whfm import sharing
        page, lib = self.page, self.library
        lib.save_settings({"show_ratings": True, "half_stars": True})
        entries = {e["metadata"]["name"]: e for e in lib.state()["entries"]}
        lib.rate_entry(entries["Alpha"]["id"], 6)
        package = sharing.prepare(lib, [], options={**sharing.OPTIONS, "ratings": True})
        self.addCleanup(package.close)
        package.file.seek(0)
        data = package.file.read()
        lib.save_settings({"archive_root": str(self.root / "recipient"), "show_ratings": False})
        page.reload()
        page.wait_for_function("typeof state !== 'undefined' && state?.entries.length === 0")
        page.click("#empty-import")
        file = {"name": "WHFM-Daten.zip", "mimeType": "application/zip", "buffer": data}
        page.set_input_files("#import-file", dict(file, buffer=data[:100]))
        page.wait_for_selector("#import-form .form-error")
        self.assertTrue(page.locator("#import-apply").is_hidden())
        page.set_input_files("#import-file", file)
        page.wait_for_selector("#import-apply")
        self.assertEqual(self.share_counts(), {"New": 2, "Already in library": 0, "Ratings": 1})
        self.assertEqual(page.evaluate("bound('Pictures 0 · 0.27 MB')"), "Pictures\u00a00\u00a0· 0.27\u00a0MB")
        page.keyboard.press("Escape")
        page.wait_for_function("!importId")
        self.assertEqual(lib.state()["entries"], [])
        page.click('[data-view="discover"][data-kind="map"]')
        page.fill("#search", "no matches")
        page.click("#share-button")
        page.set_input_files("#import-file", file)
        page.wait_for_selector("#import-apply")
        self.assertEqual(self.share_counts()["Ratings"], 1)
        self.assertNotIn("Folders", page.inner_text("#import-preview"))
        from whfm.importing import Import
        release = threading.Event()
        apply = Import.apply

        def delayed(plan):
            release.wait(10)
            return apply(plan)

        with patch.object(Import, "apply", delayed):
            try:
                page.click("#import-apply")
                page.wait_for_selector('#share-dialog[aria-busy="true"]')
                self.assertIn("Importing", page.inner_text("#import-preview"))
                page.keyboard.press("Escape")
                self.assertTrue(page.locator("#share-dialog").is_visible())
            finally:
                release.set()
            page.wait_for_selector("#import-close")
        self.assertIn("Settings → Cards → General → Show ratings", page.inner_text("#import-preview"))
        self.assertEqual(self.share_counts(), {"New": 2, "Already in library": 0, "Ratings": 1})
        self.assertFalse(lib.config["show_ratings"])
        page.click("#import-close")
        self.assertTrue(page.evaluate("view === 'library' && game === 'all' && kind === 'all' && !folder && !$('#search').value"))
        self.assertEqual(page.locator("#grid .card-open").count(), 2)
        lib.save_settings({"show_ratings": True, "half_stars": True})
        a = next(e for e in lib.state()["entries"] if e["metadata"]["name"] == "Alpha")
        self.assertEqual(a["rating"], 6)
        lib.rate_entry(a["id"], 9)
        page.evaluate("() => { setDisplay({language: 'de'}); return displaySave; }")
        page.click("#share-button")
        page.set_input_files("#import-file", file)
        page.wait_for_selector("#import-preview strong")
        self.assertEqual(self.share_counts(), {"Neu": 0, "Bereits vorhanden": 2})
        self.assertTrue(page.locator("#import-apply").is_hidden())  # nothing in it is new
        self.assertNotIn("Der Import ergänzt", page.inner_text("#import-preview"))
        self.assertNotIn("Neue Zuordnungen", page.inner_text("#import-preview"))
        self.assertIn("Alpha · Bewertung", page.inner_text("#import-preview .import-notice"))
        self.assertFalse(page.locator("#import-preview details").evaluate("n => n.open"))
        for width in (390, 900, 1440):
            page.set_viewport_size({"width":width, "height":780})
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            self.assertTrue(page.locator("#import-form").evaluate("n => n.scrollWidth <= n.clientWidth"))
        page.click("#import-cancel")
        self.assertEqual(len(lib.state()["entries"]), 2)
        self.assertEqual(next(e for e in lib.state()["entries"] if e["id"] == a["id"])["rating"], 9)
        with patch("whfm.server.PREVIEW_SECONDS", 0):
            page.click("#share-button")
            page.click("#export-button")
            page.click("#export-create")
            page.wait_for_selector("#export-data")
            page.wait_for_timeout(1100)
            page.click("#export-data")
            page.wait_for_selector("#export-form .form-error")
            page.keyboard.press("Escape")
            page.click("#share-button")
            page.set_input_files("#import-file", file)
            page.wait_for_selector("#import-preview strong")
            page.wait_for_timeout(1100)
            self.assertEqual(page.evaluate("""async () => {
                try { await api("import/apply", {id:importId,archive:state.archive}); }
                catch (e) { return e.code; }
            }"""), "import_expired")

    def test_sharing_tabs_search_row_and_detail_height(self):
        page = self.page
        self.assertEqual(page.locator(".sidebar-bottom .nav-item").count(), 2)
        page.click("#share-button")
        self.assertTrue(page.is_visible("#import-file"))
        tab_top = page.locator("#import-button").bounding_box()["y"]
        page.keyboard.press("ArrowRight")
        self.assertTrue(page.is_visible("#export-create"))
        self.assertEqual(page.locator("#import-button").bounding_box()["y"], tab_top)
        self.assertTrue(page.is_hidden("#import-file"))
        page.keyboard.press("Home")
        self.assertTrue(page.is_visible("#import-file"))
        page.keyboard.press("Escape")
        page.wait_for_selector("#share-dialog", state="hidden")
        page.click("#settings-button")
        page.click("[data-tab=cards]")
        page.click("[data-cards-tab=general]")
        self.assertEqual(page.locator("[data-setting=detail_image_height] button").all_inner_texts(),
                         [str(height) for height in range(200, 351, 25)])
        page.click('[data-setting=detail_image_height] [data-value="350"]')
        page.evaluate("displaySave")
        page.keyboard.press("Escape")
        self.card("Alpha").locator(".card-open").click()
        self.assertEqual(page.locator("#detail-dialog .detail-hero").bounding_box()["height"], 350)
        page.keyboard.press("Escape")
        entry = next(entry for entry in self.library.state()["entries"] if entry["metadata"]["name"] == "Alpha")
        self.library.add_screenshot(entry["id"], "view.png", fixtures.picture((1920, 1080)))
        retina = page.context.browser.new_page(device_scale_factor=2, viewport={"width": 1456, "height": 900})
        try:
            retina.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.url) else route.abort())
            retina.goto(self.url)
            retina.locator(".card").filter(has_text="Alpha").locator(".card-open").first.click(timeout=5000)
            retina.wait_for_function("""() => {
                const picture = document.querySelector(".detail-hero img");
                return picture?.complete && picture.naturalWidth && new URL(picture.currentSrc).searchParams.get("size") === "gr";
            }""", timeout=5000)
        finally:
            retina.context.close()
        page.evaluate("""() => {
            const item = state.entries[0];
            for (const game of ["Halo2", "Halo2A", "Halo3ODST", "Halo4", "HaloReach"])
                state.entries.push({...item, id:game, metadata:{...item.metadata, game}});
            render();
        }""")
        for width, beside in [(1456, True), (1000, False), (390, False)]:
            page.set_viewport_size({"width":width, "height":900})
            bar, search = [page.locator(selector).bounding_box() for selector in ("#game-filter", "#files-view .search")]
            if beside:
                self.assertLessEqual(abs(search["y"] - bar["y"]), 1)
                self.assertGreater(search["x"], bar["x"] + bar["width"])
            else:
                self.assertGreater(search["y"], bar["y"] + bar["height"])
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

    def test_edit_folder_buttons_stay_visible_for_short_windows(self):
        page = self.page
        self.library.create_folder("map", "Forts")
        page.reload()
        page.click('[data-view="library"][data-kind="map"]')
        page.click(".folder-open")
        for width, height in ((1440, 640), (390, 640), (700, 480)):
            page.set_viewport_size({"width": width, "height": height})
            page.click("#edit-folder")
            for button in ("#folder-form .primary", "#folder-form .close-dialog"):
                self.assertTrue(page.locator(button).evaluate("""button => {
                    const box = button.getBoundingClientRect();
                    return button.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2));
                }"""), (width, height, button))
            page.click("#folder-form .close-dialog")

    def test_list_change_in_another_tab_shows_one_message_and_refreshes_buttons(self):
        page = self.page
        self.seed_lists()
        page.select_option("#label-filter", label="List B (3)")
        page.click("#list-install")
        page.wait_for_selector("#list-go")
        self.library.edit_label(page.input_value("#label-filter"), as_list=False)
        page.click("#list-go")
        page.wait_for_selector("#list-preview .blocked")
        page.wait_for_function("!document.body.classList.contains('busy')")
        self.assertEqual(page.inner_text("#list-preview").count("This label is not a list."), 1)
        page.click("#list-dialog .button.close-dialog")
        self.assertFalse(page.is_checked("#label-as-list"))
        self.assertFalse(page.is_visible("#list-install"))

    def test_a_label_changed_elsewhere_can_be_saved_with_the_next_click(self):
        """A conflict updates the revision but keeps the user's draft for the next save."""
        page, lib = self.page, self.library
        self.seed_lists()
        page.select_option("#label-filter", label="List A (3)")
        label = page.input_value("#label-filter")
        form = page.locator("#label-edit-form")

        def refused_then_saved(elsewhere, wanted):
            lib.edit_label(label, elsewhere)
            form.locator("[name=name]").fill(wanted)
            form.locator(".primary").click()
            page.wait_for_selector("#label-edit-form .form-error:not([hidden])")
            self.assertIn("Nothing was saved", form.locator(".form-error").inner_text())
            self.assertEqual(form.locator("[name=name]").input_value(), wanted)
            form.locator(".primary").click()
            page.wait_for_selector("#label-edit-dialog", state="hidden")
            self.assertEqual(next(item["name"] for item in lib.state()["labels"] if item["id"] == label), wanted)
        page.click("#label-edit")
        refused_then_saved("Elsewhere", "Mine")
        self.card("Map 1").locator(".card-check").check()
        page.click("#label-selected")
        page.click(f'[data-edit-label="{label}"]')
        refused_then_saved("Elsewhere again", "Mine again")
        self.assertIn("Mine again", page.inner_text("#label-list"))
        page.locator("#label-dialog .close-dialog").first.click()
        page.click("#label-edit")
        page.click("#label-edit-delete")
        page.click("#ask-ok")
        page.wait_for_selector("#label-edit-dialog", state="hidden")
        self.assertEqual(page.evaluate("document.activeElement.id"), "label-filter")

    def test_label_assignment_conflict_keeps_name_and_tick_and_missing_label_closes_editor(self):
        page, lib = self.page, self.library
        self.seed_lists()
        page.select_option("#label-filter", label="List A (3)")
        label = page.input_value("#label-filter")
        page.click("#label-edit")
        form = page.locator("#label-edit-form")
        form.locator("[name=name]").fill("My draft")
        form.locator("[name=as_list]").uncheck()
        entry = next(e["id"] for e in lib.state()["entries"] if e["metadata"]["name"] == "Map 6")
        lib.label_entries([entry], add=[label])
        form.locator(".primary").click()
        page.wait_for_selector("#label-edit-form .form-error")
        self.assertEqual(form.locator("[name=name]").input_value(), "My draft")
        self.assertFalse(form.locator("[name=as_list]").is_checked())
        form.locator(".primary").click()
        page.wait_for_selector("#label-edit-dialog", state="hidden")
        saved = next(e for e in lib.state()["labels"] if e["id"] == label)
        self.assertEqual((saved["name"], saved["as_list"], saved["count"]), ("My draft", False, 4))
        page.click("#label-edit")
        lib.delete_label(label)
        form.locator("[name=name]").fill("No longer there")
        form.locator(".primary").click()
        page.wait_for_selector("#label-edit-dialog", state="hidden")
        self.assertEqual(page.input_value("#label-filter"), "all")
        self.assertNotIn("My draft", page.inner_text("#label-filter"))
        self.assertEqual(page.evaluate("document.activeElement.id"), "label-filter")
        self.assertIn("This label no longer exists", page.inner_text("#toast"))
        self.card("Map 1").locator(".card-check").check()
        page.click("#label-selected")
        button = page.locator("[data-edit-label]").first
        also_gone = button.get_attribute("data-edit-label")
        button.click()
        lib.delete_label(also_gone)
        form.locator("[name=name]").fill("Also missing")
        form.locator(".primary").click()
        page.wait_for_selector("#label-edit-dialog", state="hidden")
        self.assertTrue(page.is_visible("#label-dialog"))
        self.assertFalse(page.locator(f'[data-edit-label="{also_gone}"]').count())
        self.assertIn("This label no longer exists", page.inner_text("#label-form .form-error"))

    def test_label_actions_fit_in_two_rows_at_desktop_width(self):
        page = self.page
        self.seed_lists()
        page.select_option("#label-filter", label="List B (3)")
        self.assertEqual(page.locator("#list-tools button:visible").evaluate_all("buttons => buttons.map(button => button.id)"),
                         ["list-install", "list-switch", "label-edit", "list-remove"])  # installing and deleting never side by side
        for language in ("de", "fr", "ru", "en", "es", "it", "nb", "pl", "pt-BR"):
            page.evaluate("language => setDisplay({language})", language)
            page.wait_for_function("Object.keys(pendingDisplay).length === 0")
            rows = page.evaluate("""() => {
                const controls = [...document.querySelectorAll('#results-count, #label-as-list, .results-actions button')];
                const heights = controls.filter(node => node.offsetWidth).map(node => {
                    const box = node.getBoundingClientRect();
                    return Math.round(box.y + box.height / 2);
                }).sort((a,b) => a - b);
                return heights.filter((v,i) => !i || v - heights[i - 1] > 10);
            }""")
            with self.subTest(language=language):
                self.assertLessEqual(len(rows), 2, (language, rows))

    def test_folder_games_limit_choices_and_keep_older_assignments(self):
        page, lib = self.page, self.library
        reach = self.mcc / "LocalFiles/profile-a/HaloReach/Map"
        reach.mkdir(parents=True)
        (reach / "a.mvar").write_bytes(fixtures.sample_game("HaloReach", name="Reach map"))
        lib.archive_sources([s["id"] for s in lib.scan()["sources"] if s["filename"] == "a.mvar"])
        page.reload()
        page.click('[data-view="library"][data-kind="map"]')
        page.click("#new-folder")
        page.fill("#folder-form input[name=name]", "Just Reach")
        self.assertTrue(page.is_checked("[name=all_games]"))
        page.check('#folder-game-options [value="HaloReach"]')
        self.assertFalse(page.is_checked("[name=all_games]"))
        page.click("#folder-form .button.primary")
        page.wait_for_selector("#folder-dialog", state="hidden")
        page.click('#game-filter [data-game="Halo3"]')
        self.assertEqual(page.locator("#grid .folder-card").count(), 0)
        page.click('#game-filter [data-game="all"]')
        page.click("#select-all")
        self.assertNotIn("Just Reach", page.locator("#move-selected option").all_inner_texts())
        page.click("#select-all")
        self.card("Alpha").locator(".card-open").click()
        self.assertNotIn("Just Reach", page.locator("#entry-folder option").all_inner_texts())
        page.keyboard.press("Escape")
        self.card("Reach map").locator(".card-check").check()
        page.select_option("#move-selected", label="Just Reach")
        page.wait_for_function("state.entries.some(e => e.metadata.name === 'Reach map' && e.folder_id)")
        page.click(".folder-open")
        page.click("#edit-folder")
        page.check('#folder-game-options [value="Halo3"]')
        page.uncheck('#folder-game-options [value="HaloReach"]')
        page.click("#folder-form .button.primary")
        page.wait_for_selector("#folder-dialog", state="hidden")
        page.click("#folder-back")
        page.click('#game-filter [data-game="HaloReach"]')
        page.click(".folder-open")
        self.assertTrue(self.card("Reach map").is_visible())
        self.card("Reach map").locator(".card-open").click()
        self.assertEqual(page.locator("#entry-folder option:checked").text_content(), "Just Reach")

    def test_new_label_becomes_a_list_only_when_checked_and_triggers_format3(self):
        page = self.page
        self.card("Alpha").locator(".card-check").check()
        page.click("#label-selected")
        page.fill("#label-form input[name=name]", "   ")
        self.assertFalse(page.is_visible("#label-form [name=as_list]"))
        page.fill("#label-form input[name=name]", "Practice")
        self.assertTrue(page.is_visible("#label-form [name=as_list]"))
        self.assertFalse(page.is_checked("#label-form [name=as_list]"))
        page.click("#label-form .button.primary")
        page.wait_for_selector("#label-dialog", state="hidden")
        page.select_option("#label-filter", label="Practice (1)")
        self.assertFalse(page.is_visible("#list-install"))
        self.assertFalse(page.is_checked("#label-as-list"))
        page.click("#export-selected")
        page.click("#export-create")
        page.wait_for_selector("#export-data")
        self.assertIn("0.29.0", page.inner_text("#export-preview"))
        self.assertIn("Labels not used as lists", page.text_content("#export-preview"))
        page.keyboard.press("Escape")
        page.check("#label-as-list")
        page.wait_for_selector("#list-install")
        self.assertTrue(self.card("Alpha").locator(".list-icon").is_visible())
        page.reload()
        page.wait_for_selector("#list-install")
        self.assertTrue(page.is_checked("#label-as-list"))
        page.uncheck("#label-as-list")
        page.wait_for_selector("#list-install", state="hidden")
        self.assertTrue(self.card("Alpha").is_visible())

    def test_folder_tiles_require_one_entry_matching_all_active_filters(self):
        page, lib = self.page, self.library
        ids = {e["metadata"]["name"]: e["id"] for e in lib.state()["entries"]}
        mixed = lib.create_folder("map", "Mixed")["folder_id"]
        lib.create_folder("map", "Empty")
        lib.move_to_folder([ids["Alpha"], ids["Beta"]], mixed)
        lib.add_screenshot(ids["Alpha"], "only.png", fixtures.PNG)
        page.reload()
        page.click('[data-view="library"][data-kind="map"]')
        folders = page.locator(".folder-open h3")
        self.assertEqual(folders.all_inner_texts(), ["Empty", "Mixed"])
        page.select_option("#creator-filter", label="Beta")  # only present inside the folder
        self.assertEqual(folders.all_inner_texts(), ["Mixed"])
        self.assertIn("1 entry", page.inner_text(".folder-card"))
        self.assertEqual(page.locator(".folder-card img").count(), 0)
        self.assertEqual(page.locator("#grid .card-open").count(), 0)
        page.select_option("#map-filter", label="Construct")  # Alpha has the map, Beta has the creator
        self.assertEqual(folders.count(), 0)
        self.assertTrue(page.is_visible("#empty"))
        page.select_option("#creator-filter", label="Alpha")
        self.assertEqual(folders.all_inner_texts(), ["Mixed"])
        self.assertEqual(page.locator(".folder-card img").count(), 1)
        page.click(".folder-open")
        self.assertEqual(page.locator("#grid .card-open h3").all_inner_texts(), ["Alpha"])
        page.click("#folder-back")
        page.select_option("#image-filter", "missing")
        self.assertEqual(folders.count(), 0)
        page.click("#empty-action")
        self.assertEqual(folders.all_inner_texts(), ["Empty", "Mixed"])

    def test_a_game_without_entries_shows_no_folders(self):
        page, lib = self.page, self.library
        reach = self.mcc / "LocalFiles/profile-a/HaloReach/GameType"
        reach.mkdir(parents=True)
        (reach / "a.bin").write_bytes(fixtures.sample_game("HaloReach", "gametype", name="Reach slayer", category=1))
        lib.create_folder("map", "Forts")
        lib.create_folder("gametype", "Modes")
        lib.archive_sources([source["id"] for source in lib.scan()["sources"] if source["metadata"]["game"] == "HaloReach"])
        page.reload()
        page.wait_for_selector(".card-open")
        folders = lambda: page.locator("#grid .folder-card h3").all_inner_texts()
        page.click('[data-view="library"][data-kind="map"]')
        self.assertEqual(folders(), ["Forts"])
        page.click('#game-filter [data-game="HaloReach"]')  # no map variant of this game
        self.assertEqual((folders(), page.is_visible("#empty"), page.is_visible("#new-folder")), ([], True, False))
        self.assertTrue(page.is_visible("#clear-filters"))
        self.assertEqual(page.inner_text("#empty-action"), "Clear filters")
        page.click("#empty-action")
        self.assertEqual(page.evaluate("localStorage.getItem('whfm-game')"), "all")
        self.assertEqual(folders(), ["Forts"])
        page.click('#game-filter [data-game="HaloReach"]')
        page.click('[data-view="library"][data-kind="gametype"]')  # but one game type
        self.assertEqual((folders(), page.is_visible("#new-folder")), (["Modes"], True))
        page.fill("#search", "nothing is called so")  # searching changes nothing about that
        page.fill("#search", "")
        self.assertEqual(folders(), ["Modes"])
        page.click('#game-filter [data-game="Halo3"]')
        self.assertEqual(folders(), [])
        page.click('#game-filter [data-game="all"]')
        self.assertEqual(folders(), ["Modes"])

    def test_stars_sit_in_the_middle_and_labels_follow_their_button(self):
        page, lib = self.page, self.library
        entry = next(entry for entry in lib.state()["entries"] if entry["metadata"]["name"] == "Alpha")
        lib.save_settings({"show_ratings": True, "half_stars": True})
        lib.rate_entry(entry["id"], 7)
        lib.label_entries([entry["id"]], [], [], "HLG")
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        page.wait_for_selector("#grid .card-rating")

        def ink(selector):
            """Empty pixels above, below, left and right of what is drawn there."""
            image = Image.open(BytesIO(page.locator(selector).first.screenshot())).convert("RGB")
            ground = image.getpixel((image.width // 2, 1))
            drawn = [(x, y) for x in range(4, image.width - 4) for y in range(1, image.height - 1)
                     if sum(abs(a - b) for a, b in zip(image.getpixel((x, y)), ground)) > 90]
            xs, ys = [x for x, _ in drawn], [y for _, y in drawn]
            return min(ys), image.height - 1 - max(ys), min(xs), image.width - 1 - max(xs)
        above, below, left, right = ink("#grid .card-rating")
        self.assertLessEqual(abs(above - below), 1, (above, below))
        self.assertLessEqual(abs(left - right), 2, (left, right))
        halves = page.locator("#grid .card-rating .star").evaluate_all("stars => stars.map(star => star.style.getPropertyValue('--empty'))")
        self.assertEqual(halves, ["0%", "0%", "0%", "50%", "100%"])
        self.card("Alpha").locator(".card-open").click()
        row = page.locator("#detail-dialog .label-row", has=page.locator("#edit-labels"))
        self.assertEqual(row.evaluate("row => [...row.children].map(child => child.textContent)"), ["Labels", "HLG"])

    def test_a_damaged_original_is_not_archived_everywhere_in_the_page(self):
        page = self.page
        entry = next(entry for entry in self.library.state()["entries"] if entry["metadata"]["name"] == "Alpha")
        Path(entry["originals"][0]["path"]).write_bytes(b"damaged")
        self.library.scan()
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="discover"][data-kind="map"]')
        names = lambda: page.locator("#grid .card h3").all_inner_texts()
        badges = lambda name: self.card(name).locator(".card-badges").inner_text()
        self.assertIn("Archived", badges("Beta"))
        self.assertNotIn("Archived", badges("Alpha"))
        page.select_option("#status-filter", "archived")
        self.assertEqual(names(), ["Beta"])
        page.select_option("#status-filter", "new")
        self.assertEqual(names(), ["Alpha"])
        self.card("Alpha").locator(".card-open").click()
        self.assertEqual(page.locator("#install-button").count(), 0)  # nothing whole is there to install
        page.click("#archive-one")
        page.wait_for_function("!document.body.classList.contains('busy')")
        self.assertEqual(page.locator("#archive-one").count(), 0)
        self.assertTrue(next(entry for entry in self.library.state()["entries"] if entry["metadata"]["name"] == "Alpha")["originals"][0]["present"])

    def test_the_number_of_unsaved_files_follows_the_chosen_places(self):
        page = self.page
        temporary = self.mcc / "Temporary/UserContent/Halo3/Map"
        temporary.mkdir(parents=True, exist_ok=True)
        for folder in (self.mcc / "LocalFiles/profile-a/Halo3/Map", temporary):
            (folder / "gamma.mvar").write_bytes(fixtures.sample("Gamma"))
        self.library.scan()
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="discover"][data-kind="map"]')
        self.card("Gamma").locator(".card-open").click()
        page.click("#mcc-delete")
        page.wait_for_selector("#delete-dialog[open]")
        self.assertEqual(page.inner_text("#delete-note"), "Not archived: 2.")
        page.uncheck('#delete-places input[value="temporary"]')
        self.assertEqual(page.inner_text("#delete-note"), "Not archived: 1.")
        page.uncheck('#delete-places input[value="profile-a"]')
        self.assertTrue(page.is_hidden("#delete-note"))

    def test_batch_keeps_selection_when_settings_change(self):
        page, lib = self.page, self.library
        page.click("#select-all")
        chosen = page.evaluate("[...selection]")
        self.assertGreater(len(chosen), 1)
        other = self.root / "Other-MCC"
        (other / "LocalFiles/profile-a/Halo3/Map").mkdir(parents=True)
        lib.save_settings({"mcc_root": str(other)})
        page.click("#install-selected")
        page.wait_for_function("document.querySelector('#toast').textContent.includes('Nothing was installed')")
        self.assertEqual(list(other.rglob("*.mvar")), [])
        self.assertEqual(page.evaluate("[...selection]"), chosen)
        self.assertTrue(page.is_visible("#install-selected"))

    def test_batch_delete_names_the_changed_entry(self):
        page, lib = self.page, self.library
        entry = next(e for e in lib.state()["entries"] if e["metadata"]["name"] == "Beta")
        page.click("#select-all")
        page.click("#delete-selected")
        page.wait_for_selector("#ask-dialog[open]")
        lib.edit_entry(entry["id"], {"notes": "written meanwhile"})
        page.click("#ask-ok")
        page.wait_for_function("document.querySelector('#toast').textContent.includes('Nothing was deleted')")
        self.assertIn("Beta", page.inner_text("#toast"))
        self.assertEqual(len(lib.state()["entries"]), 3)

    def test_an_old_window_deletes_no_changed_entry_and_installs_into_no_new_folder(self):
        page, lib = self.page, self.library
        page.click('[data-view="library"][data-kind="map"]')
        entry = next(entry for entry in lib.state()["entries"] if entry["metadata"]["name"] == "Alpha")
        self.card("Alpha").locator(".card-open").click()
        page.click("#delete-entry")
        page.wait_for_selector("#ask-dialog[open]")
        lib.edit_entry(entry["id"], {"notes": "written meanwhile"})  # a second window
        page.click("#ask-ok")
        page.wait_for_function("document.querySelector('#toast').textContent.includes('Nothing was deleted')")
        self.assertIn("written meanwhile", page.input_value("#edit-form [name=notes]"))  # shown as it is now
        other = self.root / "Other-MCC"
        (other / "LocalFiles/profile-b/Halo3/Map").mkdir(parents=True)
        (other / "LocalFiles/profile-a").mkdir()
        lib.save_settings({"mcc_root": str(other)})
        page.click("#install-button")
        page.wait_for_function("document.querySelector('#toast').textContent.includes('Nothing was installed')")
        self.assertEqual([path for path in other.rglob("*.mvar")], [])
        self.assertEqual(page.evaluate("state.settings.mcc_root"), str(other))
        page.click("#install-button")  # seen now, so the next click counts
        page.wait_for_function("!document.body.classList.contains('busy')")
        self.assertEqual(len([path for path in other.rglob("*.mvar")]), 1)
        page.click("#delete-entry")
        page.click("#ask-ok")
        page.wait_for_function("!state.entries.some(entry => entry.metadata.name === 'Alpha')")

    def test_no_word_breaks_in_the_export_table_of_a_narrow_window(self):
        page = self.page
        page.evaluate("""() => {
            const item = state.entries.find(entry => entry.metadata.kind === "map");
            for (const game of ["Halo2", "Halo2A", "Halo3", "Halo3ODST", "Halo4", "HaloReach"]) for (const kind of ["map", "gametype", "film"])
                for (let n = 0; n < 12; n++) state.entries.push({...item, id: `${game}-${kind}-${n}`, metadata: {...item.metadata, game, kind}});
            render();
        }""")
        broken = """() => [...document.querySelectorAll("#export-games th, #export-games td")].flatMap(cell => {
          const words = [], walk = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
          while (walk.nextNode()) for (const word of walk.currentNode.data.matchAll(/[^ \\s]+/g)) {
            const range = document.createRange(); range.setStart(walk.currentNode, word.index); range.setEnd(walk.currentNode, word.index + word[0].length);
            if (new Set([...range.getClientRects()].map(box => Math.round(box.top))).size > 1) words.push(word[0]);
          }
          return words; })"""
        for language in fixtures.whfm_texts.languages():
            page.evaluate("language => { setDisplay({language}); return displaySave; }", language["code"])
            for width in (390, 700):
                page.set_viewport_size({"width": width, "height": 900})
                page.click("#share-button")
                page.click("#export-button")
                self.assertEqual(page.locator("#export-games tbody tr").count(), 6)
                self.assertEqual(sorted(set(page.evaluate(broken))), [], (language["code"], width))
                self.assertTrue(page.locator("#export-scroll").evaluate("node => node.scrollWidth <= node.clientWidth"), (language["code"], width))
                page.keyboard.press("Escape")

    def test_share_export_columns_pinned_buttons_and_recording_names(self):
        page, lib = self.page, self.library
        for game in ("HaloReach", "Halo4", "Halo2A", "Halo3ODST"):
            path = self.mcc / f"Temporary/UserContent/{game}/Movie/test.mov"
            path.parent.mkdir(parents=True)
            data = bytearray(fixtures.sample_game_film(game, title=game))
            if game == "HaloReach":
                data[984:1112] = b"Sun_12132026_012935@x64@Sender<1>@Desk".ljust(128, b"\0")
            path.write_bytes(data)
        lib.archive_sources([s["id"] for s in lib.scan()["sources"] if s["filename"] == "test.mov"])
        lib.transfer.thread.join(10)
        page.reload()
        page.wait_for_selector(".card-open")

        def visible(selector):
            button = page.locator(selector).bounding_box()
            self.assertTrue(button and 0 <= button["y"] and button["y"] + button["height"] <= page.viewport_size["height"], selector)

        for width, height in ((1440, 900), (1366, 768), (390, 844)):
            page.set_viewport_size({"width":width, "height":height})
            page.click("#share-button")
            page.click("#export-button")
            visible("#export-create")
            self.assertTrue(page.is_hidden("[data-i18n=export_types_hint]"))
            page.uncheck("[data-export-kind=map]")
            self.assertTrue(page.is_disabled("#export-create"))
            page.check("[data-export-kind=film]")
            self.assertEqual(page.locator('[data-export-cell$="-film"] input:checked').count(), 5)
            page.click('[data-export-cell="HaloReach-film"] button')
            visible("#export-search")
            page.uncheck("#export-types input")
            self.assertTrue(page.locator("[data-export-kind=film]").evaluate("node => node.indeterminate"))
            page.check("#export-types input")
            page.click("#export-create")
            page.wait_for_selector("#export-data")
            visible("#export-data")
            self.assertIn("Sender<1> · Desk (1)", page.inner_text("#export-preview"))
            self.assertTrue(page.locator("#export-scroll").evaluate("node => node.scrollWidth <= node.clientWidth"))
            page.keyboard.press("Escape")

    def test_one_tick_switches_all_files_seen_in_the_export_list(self):
        page, library = self.page, self.library
        folder = self.mcc / "LocalFiles/profile-a/Halo3/Map"
        for number in range(1, 5):
            (folder / f"level-{number}.mvar").write_bytes(fixtures.sample(f"Level {number}"))
        library.archive_sources([source["id"] for source in library.scan()["sources"] if source["filename"].startswith("level-")])
        page.reload()
        page.wait_for_selector(".card-open")
        page.click("#share-button")
        page.click("#export-button")
        page.locator('[data-export-cell="Halo3-map"] button').click()
        tick = page.locator("#export-visible")
        names = {entry["id"]: entry["metadata"]["name"] for entry in library.state()["entries"] if entry["metadata"]["kind"] == "map"}
        chosen = lambda: sorted(names.get(entry_id, "film") for entry_id in page.evaluate("[...exportChosen]"))
        shown = lambda: tick.evaluate("node => [node.checked, node.indeterminate, node.disabled]")
        everything = ["Alpha", "Beta", "Level 1", "Level 2", "Level 3", "Level 4"]
        self.assertEqual((chosen(), shown(), page.inner_text("label:has(#export-visible)")), (everything, [True, False, False], "Select visible"))
        # Without a search it means the whole group, and a film chosen elsewhere stays.
        page.locator('[data-export-cell="Halo3-film"] input').check()
        tick.click()
        self.assertEqual((chosen(), shown(), page.locator('[data-export-cell="Halo3-map"] input').is_checked()), (["film"], [False, False, False], False))
        page.locator('[data-export-cell="Halo3-film"] input').uncheck()
        self.assertTrue(page.is_disabled("#export-create"))
        # With one it means what is seen; the rest keeps its tick.
        page.locator("#export-types label", has_text="Beta").locator("input").check()
        size = page.inner_text("#export-size")
        page.fill("#export-search", "level")
        self.assertEqual(shown(), [False, False, False])
        tick.click()
        self.assertEqual((chosen(), shown()), (everything[1:], [True, False, False]))
        self.assertNotEqual(page.inner_text("#export-size"), size)
        self.assertEqual(page.inner_text('[data-export-cell="Halo3-map"] button'), "5 of 6")
        # A mixed tick switches all on first, then all off, also from the keyboard.
        page.locator("#export-types label:visible input").first.uncheck()
        self.assertEqual(shown(), [False, True, False])
        tick.click()
        self.assertEqual((chosen(), shown()), (everything[1:], [True, False, False]))
        tick.focus()
        page.keyboard.press("Space")
        self.assertEqual((chosen(), shown()), (["Beta"], [False, False, False]))
        page.fill("#export-search", "nothing like this")
        self.assertEqual((shown(), page.is_visible("#export-no-results")), ([False, False, True], True))
        page.fill("#export-search", "")
        self.assertEqual(shown(), [False, True, False])
        # A preview made before no longer counts, as after any other tick.
        page.click("#export-create")
        page.wait_for_selector("#export-data")
        tick.click()
        self.assertTrue(page.is_hidden("#export-data"))
        page.click("#export-create")
        page.wait_for_selector("#export-data")
        self.assertEqual(self.share_counts("export")["Maps"], 6)
        page.fill("#export-search", "level")
        page.locator('[data-export-cell="Halo3-film"] button').click()
        self.assertEqual((shown(), page.input_value("#export-search")), ([False, False, False], ""))

    def test_the_preview_button_is_there_only_for_a_new_preview(self):
        page = self.page
        asked = []
        page.on("request", lambda request: asked.append(1) if request.url.endswith("/api/export/preview") else None)
        page.click("#share-button")
        page.click("#export-button")
        shown = lambda: (page.is_visible("#export-create"), page.is_visible("#export-data"))
        # At each step there is one way on.
        buttons = lambda: page.locator("#export-form footer button:visible").all_inner_texts()
        self.assertEqual((shown(), buttons()), ((True, False), ["Cancel", "Next (preview)"]))

        def preview():
            page.click("#export-create")
            page.wait_for_selector("#export-data")
            self.assertEqual(shown(), (False, True))
        preview()
        self.assertEqual([text.split(" · ")[0] for text in buttons()], ["Cancel", "Download data package"])
        # Enter in a tick of the form does not make the same one again.
        page.focus("#export-options [name=labels]")
        page.keyboard.press("Enter")
        page.wait_for_timeout(200)
        self.assertEqual((shown(), len(asked)), ((False, True), 1))
        # Another option or another choice: a new one is needed.
        page.uncheck("#export-options [name=labels]")
        self.assertEqual(shown(), (True, False))
        preview()
        page.uncheck("[data-export-kind=map]")
        self.assertEqual((shown(), page.is_disabled("#export-create")), ((True, False), True))
        page.check("[data-export-kind=map]")
        # After an error it can be tried again.
        page.route("**/api/export/preview", lambda route: route.abort())
        page.click("#export-create")
        page.wait_for_selector("#export-form .form-error:not([hidden])")
        page.wait_for_function("!document.querySelector('#export-create').disabled")
        self.assertEqual(shown(), (True, False))
        page.unroute("**/api/export/preview")
        preview()
        # One that is no longer available says so and leaves the way to a new one.
        page.route("**/api/export/link", lambda route: route.fulfill(status=400, json={"error": "export_expired", "values": {}}))
        page.click("#export-data")
        page.wait_for_selector("#export-form .form-error:not([hidden])")
        self.assertIn("Open a new preview", page.inner_text("#export-form .form-error"))
        self.assertEqual((shown(), page.is_enabled("#export-create")), ((True, False), True))
        page.unroute("**/api/export/link")
        preview()
        # A lost reply can mean the service has already consumed the preview.
        def lose_link(route):
            route.fetch()
            route.abort()

        page.route("**/api/export/link", lose_link)
        page.click("#export-data")
        page.wait_for_selector("#export-form .form-error:not([hidden])")
        self.assertEqual((shown(), page.is_enabled("#export-create")), ((True, False), True))
        page.unroute("**/api/export/link")
        preview()
        with page.expect_download():
            page.click("#export-data")
        page.click("#share-button")
        page.click("#export-button")
        self.assertEqual((shown(), page.is_enabled("#export-create")), ((True, False), True))

    def test_the_preview_button_stays_when_nothing_can_be_exported(self):
        page = self.page
        page.click("#share-button")
        page.click("#export-button")
        real, skipped = {}, [{"name": "Alpha", "kind": "map", "reason": "missing"}]

        def answer(route):
            result = route.fetch().json()
            route.fulfill(json={**result, **real, "skipped": skipped})
        page.route("**/api/export/preview", answer)
        real.update(maps=0, gametypes=0, films=0, pictures=0, items=[], images=[])
        page.click("#export-create")
        page.wait_for_selector("#export-preview .blocked")
        page.wait_for_function("!document.querySelector('#export-create').disabled")
        self.assertEqual((page.is_visible("#export-create"), page.is_visible("#export-confirm"), page.is_visible("#export-data")), (True, False, False))
        # Some were left out: that is to be confirmed first, and this preview counts.
        real.clear()
        page.click("#export-create")
        page.wait_for_selector("#export-confirm:not([hidden])")
        self.assertEqual((page.is_visible("#export-create"), page.is_visible("#export-data")), (False, False))
        page.click("#export-confirm")
        self.assertEqual((page.is_visible("#export-create"), page.is_visible("#export-data")), (False, True))

    def test_clear_selection_also_removes_hidden_cards_after_an_upload(self):
        page = self.page
        page.click('[data-view="library"][data-kind="map"]')
        page.select_option("#image-filter", "missing")
        page.click("#select-all")
        self.card("Alpha").locator(".card-open").click()
        page.set_input_files("#image-input", {"name":"map.png", "mimeType":"image/png", "buffer":fixtures.PNG})
        page.wait_for_function("() => uploads.current === null && !uploads.queue.length")
        page.locator("#detail-dialog .close-dialog").first.click()
        self.assertIn("Currently hidden (1)", page.inner_text("#selection-count"))
        page.fill("#search", "no matches")
        self.assertTrue(page.is_visible("#selection-bar"))
        self.assertEqual(page.inner_text("#select-all"), "Clear selection")
        page.click("#select-all")
        self.assertEqual(page.evaluate("selection.size"), 0)
        page.fill("#search", "")
        page.click("#select-all")
        page.click("#export-selected")
        self.assertEqual(page.evaluate("[...exportChosen].map(id => exportEntries.get(id).metadata.name)"), ["Beta"])

    def test_image_filter_finds_missing_previews_and_updates_after_upload(self):
        page = self.page
        page.set_default_timeout(6000)
        page.select_option("#image-filter", "missing")
        initial = page.locator("#grid .card-open").count()
        self.assertGreater(initial, 0)
        self.card("Alpha").locator(".card-open").click()
        page.set_input_files("#image-input", {"name":"map.png", "mimeType":"image/png", "buffer":fixtures.PNG})
        page.wait_for_function("() => uploads.current === null && !uploads.queue.length")
        page.locator("#detail-dialog .close-dialog").first.click()
        self.assertEqual(page.locator("#grid .card-open").count(), initial - 1)
        page.select_option("#image-filter", "present")
        self.assertEqual(page.locator("#grid .card-open").count(), 1)
        page.reload()
        page.wait_for_selector("#grid .card-open")
        self.assertEqual(page.input_value("#image-filter"), "present")
        shot = next(entry for entry in self.library.state()["entries"] if entry["metadata"]["name"] == "Alpha")["screenshots"][0]
        (self.library.archive / shot["thumbnail_path"]).unlink()
        page.click("#refresh-button")
        page.wait_for_selector("#empty")
        page.select_option("#image-filter", "missing")
        self.assertEqual(page.locator("#grid .card-open").count(), initial)
        page.click('[data-view="discover"][data-kind="all"]')
        self.assertTrue(page.is_hidden("#image-filter"))

    def test_pack_replacements_preserve_manual_choices_and_survive_an_unrelated_import(self):
        from whfm import sharing
        page, lib = self.page, self.library
        page.set_default_timeout(7000)
        folder = self.mcc / "LocalFiles/profile-a/Halo3/Map"
        for name in ("Gamma", "Delta", "Extra"):
            (folder / f"{name}.mvar").write_bytes(fixtures.sample(name))
        sources = [entry["id"] for entry in lib.scan()["sources"] if entry["metadata"]["name"] in ("Gamma", "Delta", "Extra")]
        lib.archive_sources(sources)
        ids = {e["metadata"]["name"]: e["id"] for e in lib.state()["entries"]}
        ordinary = sharing.prepare(lib, selection=[ids["Extra"]])
        self.addCleanup(ordinary.close)
        ordinary.file.seek(0)
        other = ordinary.file.read()
        lib.delete_entries([ids["Extra"]])
        page.reload()
        page.click("#packs-button")
        page.click("#pack-create")
        page.fill("#pack-name", "Friday")
        page.click('[data-export-cell="Halo3-map"] button')
        for name in ("Alpha", "Beta"):
            page.locator("#export-types label", has_text=name).locator("input").check()
        page.click("#export-create")
        with page.expect_download():
            page.click("#export-data")
        page.click("#pack-list .pack-edit")
        page.click("#pack-replacements summary")
        page.click('[data-export-cell="Halo3-map"] button')
        gamma = page.locator("#export-types label", has_text="Gamma").locator("input")
        gamma.check()
        alpha = page.locator("#pack-replacements label", has_text="Alpha").locator("select")
        beta = page.locator("#pack-replacements label", has_text="Beta").locator("select")
        alpha.focus()
        alpha.select_option(label="Gamma")
        alpha.select_option(value="")
        self.assertTrue(gamma.is_checked())
        alpha.select_option(label="Gamma")
        beta.focus()
        self.assertTrue(beta.locator("option", has_text="Gamma").evaluate("option => option.disabled"))
        beta.select_option(label="Delta")
        page.uncheck("#export-pack")
        page.check("#export-pack")
        self.assertEqual(alpha.input_value(), ids["Gamma"])
        self.assertEqual(beta.input_value(), ids["Delta"])
        page.fill("#pack-name", "Friday 2")
        page.click("#import-button")
        page.set_input_files("#import-file", {"name":"extra.zip", "mimeType":"application/zip", "buffer":other})
        page.click("#import-apply")
        page.wait_for_selector("#import-close")
        page.click("#export-button")
        self.assertTrue(page.is_checked("#export-pack"))
        self.assertEqual(page.input_value("#pack-name"), "Friday 2")
        self.assertEqual(alpha.input_value(), ids["Gamma"])
        self.assertEqual(beta.input_value(), ids["Delta"])
        page.click("#export-create")
        page.wait_for_selector("#export-data")
        self.assertIn("0.30.1", page.inner_text("#export-preview"))
        with page.expect_download() as downloaded:
            page.click("#export-data")
        with ZipFile(downloaded.value.path()) as archive:
            manifest = json.loads(archive.read("manifest.json"))
        self.assertEqual((manifest["format"], manifest["pack"]["version"], len(manifest["entries"])), (5, 2, 2))
        edition = lib.state()["packs"][0]["versions"][0]
        self.assertEqual({item["name"] for item in edition["items"]}, {"Gamma", "Delta"})

    def test_plain_export_does_not_restore_hidden_originals_when_deselecting_a_replacement(self):
        page = self.page
        page.set_default_timeout(7000)
        self.card("Alpha").locator(".card-check").check()
        page.click("#export-selected")
        page.check("#export-pack")
        page.fill("#pack-name", "Friday")
        page.click("#export-create")
        with page.expect_download():
            page.click("#export-data")
        page.click("#packs-button")
        page.click(".pack-edit")
        page.click("#pack-replacements summary")
        choice = page.locator("#pack-replacements select")
        choice.focus()
        choice.select_option(label="Beta")
        page.uncheck("#export-pack")
        page.click('[data-export-cell="Halo3-map"] button')
        page.fill("#export-search", "Beta")
        page.uncheck("#export-visible")
        self.assertTrue(page.is_disabled("#export-create"))
        self.assertEqual(page.evaluate("[...exportChosen]"), [])
        page.check("#export-pack")
        self.assertEqual(choice.locator("option:checked").text_content(), "Beta")
        page.fill("#export-search", "Alpha")
        page.uncheck("#export-pack")
        self.assertEqual(page.evaluate("[...exportChosen]"), [])
        self.assertTrue(page.is_disabled("#export-create"))
        page.check("#export-pack")
        page.click("#export-create")
        page.wait_for_selector("#export-data")
        self.assertIn("Alpha → Beta", page.text_content("#export-preview"))

    def test_new_pack_and_data_selections_are_independent_in_both_directions(self):
        page = self.page
        page.set_default_timeout(7000)
        self.card("Alpha").locator(".card-check").check()
        page.click("#export-selected")
        page.check("#export-pack")
        page.fill("#pack-name", "Draft")
        page.click('[data-export-cell="Halo3-map"] button')
        page.locator("#export-types label", has_text="Beta").locator("input").check()
        page.uncheck("#export-pack")
        selected = lambda: sorted(page.evaluate("[...exportChosen].map(id => exportEntries.get(id).metadata.name)"))
        self.assertEqual(selected(), ["Alpha"])
        page.locator("#export-types label", has_text="Alpha").locator("input").uncheck()
        page.check("#export-pack")
        self.assertEqual(selected(), ["Alpha", "Beta"])
        page.uncheck("#export-pack")
        self.assertEqual(selected(), [])
        page.keyboard.press("Escape")
        page.click("#packs-button")
        page.click("#pack-create")
        page.fill("#pack-name", "New")
        page.click('[data-export-cell="Halo3-map"] button')
        page.locator("#export-types label", has_text="Beta").locator("input").check()
        page.uncheck("#export-pack")
        page.locator("#export-types label", has_text="Alpha").locator("input").check()
        page.check("#export-pack")
        self.assertEqual(selected(), ["Beta"])
        page.uncheck("#export-pack")
        self.assertEqual(selected(), ["Alpha", "Beta"])

    def test_a_lost_pack_link_reply_reuses_the_saved_project_and_blocks_cancel(self):
        page = self.page
        page.set_default_timeout(8000)
        held, operations = [], []

        def intercept(route):
            operations.append(route.request.post_data_json["operation_id"])
            if len(operations) == 1:
                held.append((route, route.fetch()))
            else:
                route.continue_()

        page.route("**/api/export/link", intercept)
        self.card("Alpha").locator(".card-check").check()
        page.click("#export-selected")
        page.check("#export-pack")
        page.fill("#pack-name", "Friday")
        page.click("#export-create")
        page.click("#export-data")
        self.wait_for_requests(held, 1)
        route, response = held[0]
        self.assertTrue(response.ok)
        self.assertEqual(len(self.library.state()["packs"]), 1)
        self.assertTrue(page.locator("#export-form .close-dialog").is_disabled())
        page.keyboard.press("Escape")
        self.assertTrue(page.is_visible("#share-dialog"))
        with page.expect_download() as downloaded:
            route.abort()
        page.wait_for_selector("#share-dialog", state="hidden")
        self.assertEqual(len(operations), 2)
        self.assertEqual(operations[0], operations[1])
        project, = self.library.state()["packs"]
        self.assertEqual(page.evaluate("state.packs[0].id"), project["id"])
        with ZipFile(downloaded.value.path()) as archive:
            self.assertEqual(json.loads(archive.read("manifest.json"))["pack"]["id"], project["source_id"])

    def test_gallery_picture_zip_for_owned_pack_and_collection(self):
        import hashlib
        from whfm import sharing
        page = self.page
        page.set_default_timeout(6500)
        alpha = next(e["id"] for e in self.library.state()["entries"] if e["metadata"]["name"] == "Alpha")
        with closing(sharing.prepare(self.library, selection=[alpha], pack={"name": "Friday"})) as package:
            package.project.commit(self.library, str(self.library.archive))
        self.library.save_settings({"detail": 4})
        page.reload()
        page.click("#packs-button")
        pack, = self.library.state()["packs"]
        for kind, identifier, selector in (("pack", pack["source_id"], ".pack-picture"),
                                           ("collection", "weekly", "#gallery-folder-picture")):
            page.click(selector)
            self.assertEqual(page.is_visible("#gallery-folder-id"), kind == "collection")
            if kind == "collection":
                page.fill("#gallery-folder-id", identifier)
            self.assertTrue(page.is_disabled("#gallery-picture-form .primary"))
            page.set_input_files("#gallery-picture-file", {"name":"personal.png", "mimeType":"image/png", "buffer":fixtures.PNG})
            page.wait_for_selector("#gallery-picture-preview")
            with page.expect_download() as downloaded:
                page.click("#gallery-picture-form .primary")
            with ZipFile(downloaded.value.path()) as archive:
                self.assertEqual(set(archive.namelist()), {"cover.json", identifier + ".webp"})
                raw = archive.read(identifier + ".webp")
                self.assertTrue(sharing.simple_webp(raw))
                self.assertEqual(json.loads(archive.read("cover.json")), {
                    "format":1, "id":identifier, "kind":kind, "thumbnail":hashlib.sha256(raw).hexdigest()})
            self.assertEqual(self.library.state()["packs"], [pack])
            self.assertTrue(page.is_hidden("#gallery-picture-dialog"))

    def test_publishing_and_codes_of_packs_show_only_where_they_serve(self):
        """The pictures for a gallery from level 4, a pack's code on level 5 or beside another pack of the same name."""
        from whfm import sharing
        page = self.page
        page.set_default_timeout(6500)
        ids = {entry["metadata"]["name"]: entry["id"] for entry in self.library.state()["entries"]}

        def save(name, entry):
            with closing(sharing.prepare(self.library, selection=[ids[entry]], pack={"name": name})) as package:
                package.project.commit(self.library, str(self.library.archive))
        save("Friday", "Alpha")
        for level in (3, 4, 5):
            self.library.save_settings({"detail": level})
            page.reload()
            page.click("#packs-button")
            page.wait_for_selector("#pack-list .pack-edit")
            self.assertEqual((page.is_visible("#gallery-folder-picture"), page.is_visible(".pack-picture"), "#" in page.inner_text("#pack-list .muted")),
                             (level >= 4, level >= 4, level == 5), level)
        self.library.save_settings({"detail": 3})
        save("Friday", "Beta")
        page.reload()
        page.click("#packs-button")
        page.wait_for_function("document.querySelectorAll('.pack-remove').length === 2")
        self.assertEqual(len({text for text in page.locator("#pack-list .muted").all_inner_texts() if "#" in text}), 2)
        page.locator(".pack-remove").first.click()
        self.assertIn("#", page.inner_text("#ask-dialog"))
        page.click("#ask-cancel")
        look = page.locator(".pack-remove").first.evaluate("button => [getComputedStyle(button).paddingLeft, getComputedStyle(button).borderTopWidth]")
        self.assertEqual(look, page.locator(".pack-edit").first.evaluate("button => [getComputedStyle(button).paddingLeft, getComputedStyle(button).borderTopWidth]"))

    def test_sharing_is_disabled_until_the_page_has_its_library(self):
        page, held = self.page, []
        page.route("**/api/state", lambda route: held.append(route), times=1)
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#share-button:disabled", state="attached")
        self.assertTrue(page.is_disabled("#empty-import"))
        self.assertTrue(held)
        held[0].continue_()
        page.click("#share-button")
        self.assertTrue(page.is_visible("#import-file"))

    def test_a_check_that_is_off_says_so_only_by_its_tick(self):
        page = self.page
        page.evaluate("""() => { updateState = {configured:true, preference:false, status:'offline', release:null};
            galleryState = {configured:true, preference:false, status:'offline', items:[]}; renderUpdates(); showPackSettings(); }""")
        self.assertEqual((page.text_content("#update-status"), page.text_content("#pack-update-status")), ("", ""))
        page.evaluate("""() => { updateState = {...updateState, preference:true, status:'current'}; galleryState = {...galleryState, preference:true, status:'unavailable'};
            renderUpdates(); showPackSettings(); }""")
        self.assertEqual(page.text_content("#update-status"), "You have the latest version.")
        self.assertNotEqual(page.text_content("#pack-update-status"), "")

    def test_a_picture_filter_shows_every_card_once(self):
        """The cards of the folders come to the front then, so their tiles would show them again."""
        page, lib = self.page, self.library
        ids = {entry["metadata"]["name"]: entry["id"] for entry in lib.state()["entries"]}
        lib.move_to_folder([ids["Alpha"]], lib.create_folder("map", "Forts")["folder_id"])
        page.reload()
        page.click('[data-view="library"][data-kind="map"]')
        page.wait_for_selector(".folder-open")
        page.select_option("#image-filter", "missing")
        self.assertEqual((page.locator(".folder-open").count(), self.card("Alpha").count()), (0, 1))
        page.select_option("#image-filter", "all")
        self.assertEqual((page.locator(".folder-open").count(), self.card("Alpha").count()), (1, 0))
        page.click(".folder-open")
        page.select_option("#image-filter", "missing")
        self.assertEqual(self.card("Alpha").count(), 1)
        page.click("#folder-back")
        self.assertEqual((page.locator(".folder-open").count(), self.card("Alpha").count()), (0, 1))

    def test_a_label_counts_what_the_view_shows_and_lists_are_for_maps(self):
        page, lib = self.page, self.library
        (self.mcc / "LocalFiles/profile-a/Halo3/GameType").mkdir(parents=True, exist_ok=True)
        (self.mcc / "LocalFiles/profile-a/Halo3/GameType/mode.bin").write_bytes(fixtures.sample_gametype("Mode"))
        source = next(source for source in lib.scan()["sources"] if source["filename"] == "mode.bin")
        mode, = lib.archive_sources([source["id"]])["entry_ids"]
        maps = [entry["id"] for entry in lib.state()["entries"] if entry["metadata"]["name"] in ("Alpha", "Beta")]
        lib.label_entries([*maps, mode], name="Mixed")
        lib.label_entries([mode], name="Modes")
        page.reload()
        page.wait_for_selector(".card-open")  # before that, the page has no labels yet
        for kind, labels in (("all", ["Mixed (3)", "Modes (1)"]), ("map", ["Mixed (2)", "Modes (0)"]), ("gametype", ["Mixed (1)", "Modes (1)"])):
            page.click(f'[data-view="library"][data-kind="{kind}"]')
            self.assertEqual(page.locator("#label-filter option").all_inner_texts()[1:], labels, kind)
            for label in labels:
                page.select_option("#label-filter", label=label)
                self.assertEqual(page.is_visible("#label-as-list"), kind != "gametype" and label.startswith("Mixed"), (kind, label))
        self.card("Mode").locator(".card-check").check()
        page.click("#label-selected")
        page.fill("#label-form input[name=name]", "Another")
        self.assertFalse(page.is_visible("#label-form [name=as_list]"))

    def test_pack_create_reopen_replace_and_import_as_an_update(self):
        page = self.page
        page.set_default_timeout(6000)
        page.click("#packs-button")
        page.click("#pack-create")
        page.fill("#pack-name", "Friday")
        page.click('[data-export-cell="Halo3-map"] button')
        page.locator("#export-types label", has_text="Alpha").locator("input").check()
        page.click("#export-create")
        page.wait_for_selector("#export-data")
        self.assertIn("Friday", page.inner_text("#export-preview"))
        self.assertEqual(self.library.state()["packs"], [])

        names = []

        def download():
            with page.expect_download() as downloaded:
                page.click("#export-data")
            names.append(downloaded.value.suggested_filename)
            return downloaded.value.path().read_bytes()

        first = download()
        page.wait_for_selector("#pack-list .pack-edit")
        page.fill("#pack-search", "absent")
        self.assertTrue(page.is_hidden("#clear-pack-filters"))
        page.click('[data-pack-type="received"]')
        self.assertTrue(page.is_visible("#clear-pack-filters svg"))
        page.click("#clear-pack-filters")
        self.assertTrue(page.is_hidden("#clear-pack-filters"))
        self.assertEqual(page.input_value("#pack-filter"), "all")
        self.assertTrue(page.evaluate("document.activeElement.id === 'pack-search'"))
        self.assertTrue(page.is_visible("#pack-list .pack-edit"))
        page.reload()
        page.click("#packs-button")
        page.click("#pack-list .pack-edit")
        page.click("#pack-replacements summary")
        choice = page.locator("#pack-replacements select")
        choice.focus()
        choice.select_option(label="Beta")
        page.click("#export-create")
        page.wait_for_selector("#export-data")
        self.assertIn("Alpha → Beta", page.text_content("#export-preview"))
        second = download()
        self.assertEqual(names, ["WHFM-Pack-Friday-v1.zip", "WHFM-Pack-Friday-v2.zip"])
        page.wait_for_function("state.packs[0]?.version === 2")
        self.library.save_settings({"archive_root": str(self.root / "friend")})
        page.reload()
        page.wait_for_function("state?.packs.length === 0")
        for edition, data in enumerate([first, second], 1):
            page.click("#share-button")
            page.set_input_files("#import-file", {"name":"edition.zip", "mimeType":"application/zip", "buffer":data})
            page.wait_for_selector("#import-apply")
            if edition == 2:
                self.assertTrue(page.is_disabled("#import-apply"))
                page.check("#pack-confirm")
            page.click("#import-apply")
            page.click("#import-close")
            self.assertIn("Friday", page.inner_text("#pack-list"))
        pack, = self.library.state()["packs"]
        self.assertFalse(pack["owned"])
        self.assertEqual([edition["version"] for edition in pack["versions"]], [2, 1])
        self.assertEqual(len(self.library.state()["entries"]), 2)
        page.click(".pack-remove")
        page.click("#ask-cancel")
        self.assertEqual(len(self.library.state()["packs"]), 1)
        page.click(".pack-remove")
        page.click("#ask-ok")
        page.wait_for_function("state.packs.length === 0")
        self.assertEqual(len(self.library.state()["entries"]), 2)

    def test_share_export_selection_from_library_lists_and_films(self):
        page = self.page
        self.card("Alpha").locator(".card-check").check()
        page.click("#export-selected")
        maps = page.locator('[data-export-cell="Halo3-map"]')
        films = page.locator('[data-export-cell="Halo3-film"]')
        self.assertTrue(maps.locator("input").evaluate("node => node.indeterminate"))
        self.assertFalse(films.locator("input").is_checked())
        maps.locator("button").click()
        self.assertEqual(page.locator("#export-types label:has(input:checked)").all_inner_texts()[0].split()[0], "Alpha")
        page.fill("#export-search", "beta")
        self.assertEqual(page.locator("#export-types label:visible").count(), 1)
        page.check("#export-types label:visible input")
        self.assertTrue(maps.locator("input").is_checked())
        maps.locator("input").uncheck()
        self.assertTrue(page.is_disabled("#export-create"))
        before = page.inner_text("#export-size")
        films.locator("input").check()
        self.assertNotEqual(before, page.inner_text("#export-size"))
        page.click("#export-create")
        page.wait_for_selector("#export-data")
        preview = page.inner_text("#export-preview")
        self.assertIn("0.28.0", preview)
        self.assertIn("Xbox IDs of all players", preview)
        self.assertEqual(self.share_counts("export"), {"Films": 1})
        page.click("#import-button")
        page.click("#export-button")
        with page.expect_download() as downloaded:
            page.click("#export-data")
        self.assertEqual(downloaded.value.suggested_filename, "WHFM-Daten.zip")
        with ZipFile(downloaded.value.path()) as data:
            manifest = json.loads(data.read("manifest.json"))
            self.assertEqual(manifest["format"], 2)
            self.assertEqual([e["kind"] for e in manifest["entries"]], ["film"])
            self.assertEqual(data.read("files/1.mov"), fixtures.sample_film())
        page.wait_for_selector("#share-dialog", state="hidden")
        page.click("#share-button")
        page.set_input_files("#import-file", {"name": downloaded.value.suggested_filename, "mimeType": "application/zip",
                                             "buffer": downloaded.value.path().read_bytes()})
        page.wait_for_selector("#import-preview strong")
        self.assertTrue(page.is_hidden("#import-apply"))
        page.locator("#import-preview summary").click()
        self.assertIn("Film", page.inner_text("#import-preview li"))
        page.keyboard.press("Escape")
        page.click("#share-button")
        page.click("#export-button")
        page.click("#export-create")
        page.wait_for_selector("#export-data")
        self.assertNotIn("0.28.0", page.inner_text("#export-preview"))
        self.assertNotIn("Xbox IDs of all players", page.inner_text("#export-preview"))

    def test_share_export_previews_all_maps_despite_filters_and_only_selected_game_types(self):
        from io import BytesIO
        page = self.page
        library = self.library
        types = self.mcc / "LocalFiles/profile-a/Halo3/GameType"
        types.mkdir()
        (types / "Example.bin").write_bytes(fixtures.sample_gametype("Example"))
        library.scan()
        library.archive_sources([s["id"] for s in library.sources.values() if s["filename"] == "Example.bin"])
        entries = {e["metadata"]["name"]: e for e in library.state()["entries"]}
        library.add_screenshot(entries["Alpha"]["id"], "personal.png", fixtures.PNG)
        page.reload()
        page.wait_for_selector(".card-open")
        page.fill("#search", "Only a single match")
        self.assertEqual(page.locator("#grid .card-open").count(), 0)
        page.click("#share-button")
        page.click("#export-button")
        page.click('[data-export-cell="Halo3-gametype"] button')
        self.assertFalse(page.is_checked('#export-options input[name="ratings"]'))
        self.assertEqual(page.locator("#export-options input:checked").count(), 4)
        self.assertEqual(page.locator("#export-types input:checked").count(), 0)
        page.click("#export-create")
        page.wait_for_selector("#export-data")
        self.assertEqual(self.share_counts("export")["Maps"], 2)
        self.assertNotIn("Game types", self.share_counts("export"))
        page.wait_for_function("document.querySelector('.export-images img')?.naturalWidth > 0")
        self.assertTrue(page.locator("#export-preview").evaluate("node => node === document.activeElement"))
        page.click(".export-images button")
        self.assertEqual(page.inner_text("#share-caption"), "Alpha")
        page.keyboard.press("Escape")
        page.wait_for_selector("#share-picture", state="hidden")
        page.check("#export-types input")
        self.assertTrue(page.locator("#export-data").is_hidden())
        page.click("#export-create")
        page.wait_for_selector("#export-data")
        self.assertEqual(self.share_counts("export")["Game types"], 1)
        with page.expect_download() as downloaded:
            page.click("#export-data")
        self.assertEqual(downloaded.value.suggested_filename, "WHFM-Daten.zip")
        with ZipFile(downloaded.value.path()) as data:
            self.assertEqual(len(json.loads(data.read("manifest.json"))["entries"]), 3)
        page.wait_for_selector("#share-dialog", state="hidden")
        (library.archive / entries["Beta"]["originals"][0]["relative_path"]).unlink()
        page.evaluate("() => { setDisplay({language: 'de'}); return displaySave; }")
        page.click("#share-button")
        page.click("#export-button")
        page.click("#export-create")
        page.wait_for_selector("#export-confirm")
        self.assertIn("Beta", page.inner_text("#export-preview .blocked"))
        self.assertEqual(page.inner_text("#export-confirm"), "Ohne diese Karte exportieren")
        self.assertTrue(page.locator("#export-data").is_hidden())
        self.assertFalse(page.evaluate("""async () => (await fetch("/api/export/download", {method:"POST",
            headers:{"Content-Type":"application/json"}, body: JSON.stringify({id:exportId, archive:state.archive})})).ok"""))
        page.click("#export-confirm")
        self.assertIn("Datenpaket herunterladen", page.inner_text("#export-data"))
        for width in (390, 900, 1440):
            page.set_viewport_size({"width": width, "height": 850})
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            self.assertTrue(page.locator("#export-form").evaluate("n => n.scrollWidth <= n.clientWidth"))
        with page.expect_download() as downloaded:
            page.click("#export-data")
        self.assertEqual(downloaded.value.suggested_filename, "WHFM-Daten.zip")
        with ZipFile(downloaded.value.path()) as data:
            manifest = json.loads(data.read("manifest.json"))
            self.assertEqual(len(manifest["entries"]), 1)
            self.assertEqual(set(data.namelist()), {"manifest.json", *manifest["files"]})

    def test_map_version_tiles_count_and_select_only_matching_cards(self):
        page = self.page
        self.seed_dated_maps()
        page.reload()
        page.click('[data-view="library"][data-kind="map"]')
        for name in ("Alpha", "Bravo", "Charlie"):
            self.card(name).locator(".card-check").check()
        page.click("#group-selected")
        page.fill("#group-name", "Mint Valley")
        page.click("#group-form .primary")
        page.wait_for_selector(".version-toggle")
        self.assertEqual(page.locator("#grid .card-open").count(), 1)
        self.assertIn("3 versions", page.locator(".version-toggle").inner_text())
        page.locator(".version-toggle").press("Enter")
        self.assertEqual(page.locator(".version-member").count(), 3)
        self.card("Alpha").locator(".card-open").click()
        page.click("#edit-version")
        page.fill("#version-designation", "v2")
        parent = page.locator("#version-parent option", has_text="Bravo").get_attribute("value")
        page.select_option("#version-parent", parent)
        page.click("#version-form .primary")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertIn("v2", page.locator("#edit-version").inner_text())
        page.locator("#detail-dialog .close-dialog").first.click()
        self.assertEqual(page.locator(".version-member h3").all_inner_texts(), ["Charlie", "Bravo", "Alpha"])  # the oldest first; Alpha has no date, so that of Bravo counts
        self.assertIn("Based on 2 \u00b7 Bravo", page.locator(".version-member", has=page.locator("h3", has_text="Alpha")).inner_text())
        page.fill("#search", "v2")
        self.assertEqual(page.locator(".version-member h3").all_inner_texts(), ["Alpha"])
        self.assertIn("1 of 3 versions", page.locator(".version-toggle").inner_text())
        page.check(".version-check")
        self.assertEqual(page.evaluate("selection.size"), 1)
        page.fill("#search", "")
        self.assertTrue(page.locator(".version-check").evaluate("n => n.indeterminate"))
        page.check(".version-check")
        self.assertEqual(page.evaluate("selection.size"), 3)
        page.uncheck(".version-check")
        self.assertEqual(page.evaluate("selection.size"), 0)
        page.fill("#search", "Mint Valley")
        self.assertEqual(page.locator("#grid .card-open").count(), 3)
        page.fill("#search", "")
        page.click(".manage-versions")
        page.fill("#version-name", "Mint Fort")
        page.click("#version-form .primary")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertIn("Mint Fort", page.locator(".version-toggle").inner_text())
        page.evaluate("() => { setDisplay({language:'de',detail:1}); return displaySave; }")
        self.assertIn("3 Versionen", page.locator(".version-toggle").inner_text())
        self.assertEqual(page.locator(".manage-versions,.version-check").count(), 0)
        page.evaluate("() => {setDisplay({detail:2});return displaySave;}")
        page.click(".manage-versions")
        page.click("#dissolve-versions")
        page.click("#ask-ok")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertEqual(page.locator("#grid .card-open").count(), 4)
        self.assertEqual(page.locator(".version-toggle").count(), 0)

    def test_escape_again_and_again_never_drops_a_version_draft(self):
        # A browser lets a page keep a dialog open against Escape only once until the next click or key; then it closes it itself.
        page = self.page
        self.seed_maps(3)
        maps = [entry["id"] for entry in self.library.state()["entries"] if entry["metadata"]["kind"] == "map"][:3]
        self.library.change_versions("assign", entry_ids=maps, name="XCastle")
        page.reload()
        page.click('[data-view="library"][data-kind="map"]')
        page.click(".version-toggle")
        page.click(".manage-versions")
        page.keyboard.press("Escape")  # nothing typed: it closes at once
        page.wait_for_function("!document.querySelector('#version-dialog').open")
        page.click(".manage-versions")
        page.fill("#version-designation", "New label")
        for count in range(1, 13):
            page.keyboard.press("Escape")
            page.wait_for_function("open => document.querySelector('#ask-dialog').open === open", arg=count % 2 == 1, timeout=3000)
            self.assertTrue(page.is_visible("#version-dialog"), count)
        self.assertEqual(page.input_value("#version-designation"), "New label")
        page.evaluate("document.activeElement.blur()")
        page.keyboard.press("Escape")  # also when no field has the focus
        page.wait_for_selector("#ask-dialog[open]", timeout=3000)
        page.click("#ask-ok")
        page.wait_for_function("!document.querySelector('#version-dialog').open")

    def test_map_version_discard_confirmation_live_choices_and_cycle_location(self):
        page = self.page
        self.seed_maps(12)
        maps = [e["id"] for e in self.library.state()["entries"] if e["metadata"]["kind"] == "map"][:10]
        self.assertEqual(len(maps), 10)
        self.library.change_versions("assign", entry_ids=maps, name="XCastle")
        self.library.save_settings({"language": "de"})
        page.reload()
        page.click('[data-view="library"][data-kind="map"]')
        page.click(".version-toggle")
        for width in (390, 900, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            lines = page.locator(".version-count").evaluate("""n => {
                const r=document.createRange(); r.selectNodeContents(n); return r.getClientRects().length;
            }""")
            self.assertEqual(lines, 1, width)
        page.click(".manage-versions")
        self.pick_version(maps[0])
        page.fill("#version-designation", "New label")
        self.assertIn("New label", page.locator(".version-row:has(input:checked)").inner_text())
        page.select_option("#version-parent", maps[1])
        self.pick_version(maps[1])
        self.assertIn("New label", page.locator(f'#version-parent option[value="{maps[0]}"]').inner_text())
        page.select_option("#version-parent", maps[0])
        self.pick_version(maps[2])
        page.click("#version-form .primary")
        page.wait_for_selector("#version-form .form-error:not([hidden])")
        self.assertIn(page.locator("#version-rows input:checked").input_value(), maps[:2])
        self.assertEqual(page.evaluate("document.activeElement.id"), "version-parent")
        for how in ("escape", "outside", "close", "cancel"):
            if how == "escape":
                page.keyboard.press("Escape")
            elif how == "outside":
                page.mouse.click(2, 2)
            else:
                page.click("#version-dialog > .close-dialog" if how == "close" else "#version-form .close-dialog")
            page.wait_for_selector("#ask-dialog[open]", timeout=3000)
            page.click("#ask-cancel")
            self.assertTrue(page.is_visible("#version-dialog"))
            self.pick_version(maps[0])
            self.assertEqual(page.input_value("#version-designation"), "New label")
        page.keyboard.press("Escape")
        page.click("#ask-ok")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertTrue(all(not v["designation"] for v in self.library.state()["version_groups"][0]["members"]))
        page.click(".manage-versions")
        page.keyboard.press("Escape")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertFalse(page.is_visible("#ask-dialog"))

    def test_map_version_edits_survive_switching_maps_and_other_windows(self):
        self.seed_lists()
        library, page = self.library, self.page
        ids = {e["metadata"]["name"]: e["id"] for e in library.state()["entries"]}
        a, b, c = [ids[f"Map {i}"] for i in range(1, 4)]
        group = library.change_versions("assign", entry_ids=[a, b, c], name="Zebra")["version_groups"][0]["id"]
        page.reload()
        page.click('[data-view="library"][data-kind="map"]')
        self.assertIn("Zebra", page.locator("#grid h3").last.inner_text())
        self.assertIn("Construct", page.locator(".version-toggle").inner_text())
        page.click(".manage-versions")
        self.pick_version(a)
        page.fill("#version-designation", "v1")
        self.pick_version(b)
        page.fill("#version-designation", "v2")
        page.select_option("#version-parent", a)
        self.pick_version(a)
        self.assertEqual(page.input_value("#version-designation"), "v1")
        page.click("#remove-version")
        self.assertIn("unsaved changes", page.locator("#ask-text").inner_text())
        page.click("#ask-cancel")
        library.change_versions("update", group_id=group, name="Renamed", previous_name="Zebra", changes={})
        with page.expect_request("**/api/versions") as request:
            page.click("#version-form .primary")
        page.wait_for_selector("#version-dialog", state="hidden")
        payload = request.value.post_data_json
        self.assertNotIn("name", payload)
        self.assertEqual(payload["changes"], {a: {"designation": ["", "v1"]}, b: {"designation": ["", "v2"], "parent_id": [None, a]}})
        self.assertIn("Renamed", page.locator(".version-toggle").inner_text())
        page.click(".manage-versions")
        self.pick_version(b)
        page.fill("#version-designation", "v3")
        library.change_versions("update", group_id=group, changes={b: {"designation": ["v2", "v4"]}})
        page.click("#version-form .primary")
        page.wait_for_selector("#version-form .form-error:not([hidden])")
        self.assertEqual(page.input_value("#version-designation"), "v3")
        page.click("#version-dialog > .close-dialog")
        page.click("#ask-ok")
        self.card("Map 4").locator(".card-check").check()
        page.click("#group-selected")
        self.assertEqual(page.input_value("#group-target"), "")
        self.assertTrue(page.is_disabled("#group-form .primary"))
        page.select_option("#group-target", group)
        self.assertFalse(page.is_disabled("#group-form .primary"))
        page.click("#group-dialog > .close-dialog")
        self.assertEqual(len(library.state()["version_groups"][0]["members"]), 3)

    def test_map_versions_change_group_only_after_showing_and_confirming_the_old_one(self):
        page = self.page
        self.seed_dated_maps()
        ids = {e["metadata"]["name"]: e["id"] for e in self.library.state()["entries"]}
        for name, pair in (("First", ["Alpha", "Bravo"]), ("Second", ["Charlie", "Delta"])):
            self.library.change_versions("assign", entry_ids=[ids[item] for item in pair], name=name)
        page.reload()
        page.click('[data-view="library"][data-kind="map"]')
        page.locator(".version-toggle", has_text="First").click()
        self.card("Alpha").locator(".card-check").check()
        page.click("#group-selected")
        self.assertEqual(page.input_value("#group-target"), "")
        self.assertTrue(page.is_disabled("#group-form .primary"))
        page.select_option("#group-target", label="Second")
        self.assertIn("First", page.locator("#group-moves").inner_text())
        self.assertIn("Alpha", page.locator("#group-moves").inner_text())
        self.assertTrue(page.locator("#group-form .primary").is_disabled())
        first = next(group for group in self.library.state()["version_groups"] if group["name"] == "First")
        based = {"parent_id": [None, ids["Alpha"]]}
        self.library.change_versions("update", group_id=first["id"], changes={ids["Bravo"]: based})  # another window
        page.check("#group-confirm")
        page.click("#group-form .primary")
        page.wait_for_selector("#group-form .form-error:not([hidden])")
        self.assertEqual({member["entry_id"]: member["parent_id"] for group in self.library.state()["version_groups"] if group["name"] == "First" for member in group["members"]},
                         {ids["Alpha"]: None, ids["Bravo"]: ids["Alpha"]})
        page.click("#group-dialog > .close-dialog")
        page.reload()
        page.click('[data-view="library"][data-kind="map"]')
        page.locator(".version-toggle", has_text="First").click()
        self.card("Alpha").locator(".card-check").check()
        page.click("#group-selected")
        page.select_option("#group-target", label="Second")
        page.check("#group-confirm")
        page.click("#group-form .primary")
        page.wait_for_selector("#group-dialog", state="hidden")
        self.assertIn("1 version", page.locator(".version-toggle", has_text="First").inner_text())
        self.assertIn("3 versions", page.locator(".version-toggle", has_text="Second").inner_text())
        page.locator(".version-tile", has_text="First").locator(".manage-versions").click()
        page.click("#remove-version")
        page.click("#ask-ok")
        page.wait_for_selector("#version-dialog", state="hidden")
        self.assertEqual(page.locator(".version-toggle").count(), 1)
        self.assertTrue(self.card("Bravo").is_visible())

    def test_map_version_forks_keep_their_own_creators_and_folders_with_filters(self):
        page = self.page
        self.seed_dated_maps()
        ids = {e["metadata"]["name"]: e["id"] for e in self.library.state()["entries"]}
        maps = [ids[n] for n in ("Alpha", "Bravo", "Charlie", "Delta")]
        for entry, name, creator in zip(maps, ["Valley v2", "Valley v2", "MintValley v3", "Mint Valley Snow"], ["Aster", "Birch", "Birch", "Cedar"]):
            self.library.edit_entry(entry, {"display_name": name, "creator": creator})
        group = self.library.change_versions("assign", entry_ids=maps, name="Mint Valley")["version_groups"][0]
        self.library.change_versions("update", group_id=group["id"], changes={maps[2]: {"designation": ["", "v3"], "parent_id": [None, maps[1]]}})
        self.library.move_to_folder(maps[:2], self.library.create_folder("map", "Older")["folder_id"])
        page.reload()
        page.click('[data-view="library"][data-kind="map"]')
        page.click(".folder-open")
        page.click(".version-toggle")
        self.assertEqual(page.locator(".version-member h3").all_inner_texts(), ["Valley v2", "Valley v2"])
        page.click('[data-view="library"][data-kind="all"]')
        page.select_option("#creator-filter", "Birch")
        self.assertIn("2 of 4 versions", page.locator(".version-toggle").inner_text())
        page.locator(".version-check").check()
        self.assertEqual(set(page.evaluate("[...selection]")), {f"entry:{e}" for e in maps[1:3]})
        self.assertEqual(page.locator("#selection-count").inner_text(), "2 selected")
        page.select_option("#creator-filter", "all")
        self.assertIn("4 versions", page.locator(".version-toggle").inner_text())
        for lang in ("de", "en"):
            page.evaluate("language => {setDisplay({language});return displaySave;}", lang)
            for width in (390, 900, 1440):
                page.set_viewport_size({"width": width, "height": 900})
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                page.click(".manage-versions")
                self.assertTrue(page.locator("#version-form").evaluate("n => n.scrollWidth <= n.clientWidth"))
                page.locator("#version-form .close-dialog").click()

    def test_manage_shared_labels_without_discarding_assignment_drafts(self):
        page = self.page
        ids = [e["id"] for e in self.library.state()["entries"] if e["metadata"]["kind"] == "map"]
        first, = self.library.label_entries(ids[:1], name="Arena")["labels"]
        self.library.label_entries(ids, name="Doubles")
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        page.click("#select-all")
        page.click("#label-selected")
        page.fill("#label-form input[name=name]", "Draft")
        choice = page.locator(f'#label-list input[value="{first["id"]}"]')
        self.assertTrue(choice.evaluate("box => box.indeterminate"))
        choice.check()
        page.locator("[data-edit-label]").nth(1).click()
        page.fill("#label-edit-form input[name=name]", "Arena")
        page.click("#label-edit-form .primary")
        page.wait_for_selector("#label-edit-form .form-error")
        page.fill("#label-edit-form input[name=name]", "Practice")
        page.check("#label-edit-form input[name=as_list]")
        self.assertEqual(page.evaluate("desktopCloseState()"), "draft")
        page.click("#label-edit-form .primary")
        page.wait_for_selector("#label-edit-dialog", state="hidden")
        self.assertEqual(page.input_value("#label-form input[name=name]"), "Draft")
        self.assertTrue(choice.is_checked())
        self.assertTrue(next(l for l in self.library.state()["labels"] if l["name"] == "Practice")["as_list"])
        page.locator("[data-edit-label]").nth(1).click()
        page.click("#label-edit-delete")
        page.click("#ask-cancel")
        self.assertTrue(page.is_visible("#label-edit-dialog"))
        page.click("#label-edit-delete")
        page.click("#ask-ok")
        page.wait_for_selector("#label-edit-dialog", state="hidden")
        self.assertTrue(choice.is_checked())
        self.assertEqual(page.locator("#label-list input").count(), 1)
        page.click("#label-form .primary")
        page.wait_for_selector("#label-dialog", state="hidden")
        self.assertEqual([(l["name"], l["count"]) for l in self.library.state()["labels"]], [("Arena", 2), ("Draft", 2)])

    def test_reclaimer_visibility_persists_without_changing_content(self):
        page = self.page
        self.assertTrue(page.is_visible("#reclaimer-nav"))
        self.assertTrue(page.is_hidden("#reclaimer-nav .nav-sub"))
        self.seed_reclaimer()
        page.click('[data-view="reclaimer"][data-kind="map"]')
        page.click("#settings-button")
        page.click("#tab-design")
        page.uncheck("[name=show_reclaimer]")
        page.evaluate("displaySave")
        self.assertTrue(page.is_hidden("#reclaimer-nav"))
        self.assertEqual(page.evaluate("view"), "library")
        page.reload()
        page.wait_for_selector(".card-open")
        self.assertTrue(page.is_hidden("#reclaimer-nav"))
        page.click("#settings-button")
        page.click("#tab-design")
        page.check("[name=show_reclaimer]")
        page.evaluate("displaySave")
        self.assertTrue(page.is_visible("#reclaimer-nav .nav-sub"))
        self.assertEqual(self.counts("reclaimer")["all"], "4")

    def test_labels_are_given_to_a_selection_and_in_the_details(self):
        page = self.page
        page.click('[data-view="library"][data-kind="map"]')
        self.assertTrue(page.locator("#label-filter").is_hidden())  # no labels yet
        self.card("Alpha").locator(".card-check").check()
        page.click("#label-selected")
        self.assertEqual(page.locator("#label-dialog-title").inner_text(), "Alpha")
        self.assertTrue(page.locator("#label-choices").is_hidden())
        page.fill("#label-form input[name=name]", "Hiding maps")
        page.click("#label-form .button.primary")
        page.wait_for_function("!document.querySelector('#label-dialog').open")
        self.assertEqual(self.card("Alpha").locator(".badge.label").all_inner_texts(), ["Hiding maps"])
        self.assertEqual(self.card("Beta").locator(".badge.label").count(), 0)
        self.card("Beta").locator(".card-check").check()
        page.click("#label-selected")
        self.assertEqual(page.locator("#label-dialog-title").inner_text(), "Labels for 2 map variants")
        box = page.locator("#label-list input")
        self.assertTrue(box.evaluate("box => box.indeterminate && !box.checked"))  # only one of the two has it
        page.click("#label-form .button.primary")  # untouched: nothing changes
        self.assertEqual(self.card("Beta").locator(".badge.label").count(), 0)
        page.click("#label-selected")
        box.check()
        page.click("#label-form .button.primary")
        page.wait_for_function("!document.querySelector('#label-dialog').open")
        self.assertEqual(self.card("Beta").locator(".badge.label").all_inner_texts(), ["Hiding maps"])
        page.fill("#search", "hiding")
        self.assertEqual(page.locator("#grid .card h3").all_inner_texts(), ["Alpha", "Beta"])  # found by the label
        page.fill("#search", "")
        self.card("Beta").locator(".card-open").click()
        self.assertEqual(page.locator("#detail-dialog .badge.label").all_inner_texts(), ["Hiding maps"])
        page.click("#edit-labels")
        box.uncheck()
        for index in range(4):
            page.fill("#label-form input[name=name]", f"Label {index}")
            page.click("#label-form .button.primary")
            page.wait_for_function("!document.querySelector('#label-dialog').open")
            self.assertEqual(page.locator("#detail-dialog .badge.label").count(), index + 1)
            if index < 3:
                page.click("#edit-labels")
        page.locator("#detail-dialog .close-dialog").first.click()
        badges = self.card("Beta").locator(".badge.label")
        self.assertEqual(badges.all_inner_texts(), ["Label 0", "Label 1", "+2"])
        self.assertEqual(badges.last.get_attribute("title"), "Label 2, Label 3")
        page.evaluate("setDisplay({hidden_badges: ['labels']})")
        self.assertEqual(badges.count(), 0)
        page.click('[data-view="library"][data-kind="film"]')
        page.locator(".card-check").first.check()
        self.assertTrue(page.locator("#label-selected").is_hidden())
        self.assertTrue(page.locator("#label-filter").is_hidden())

    def test_a_label_opens_its_list_whatever_folder_and_filters_say(self):
        page = self.page
        self.seed_lists()
        folder = self.library.create_folder("map", "Forts")["folder_id"]
        entry = next(entry["id"] for entry in self.library.state()["entries"] if entry["metadata"]["name"] == "Map 2")
        self.library.move_to_folder([entry], folder)
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        self.assertTrue(page.locator("#list-tools").is_hidden())
        self.assertEqual(page.locator("#label-filter option").all_inner_texts(), ["All labels", "best maps (1)", "fourth (1)", "List A (3)", "List B (3)"])
        page.select_option("#label-filter", label="List A (3)")
        self.assertEqual(page.locator("#grid .card h3").all_inner_texts(), ["Map 1", "Map 2", "Map 3"])  # Map 2 from its folder too
        self.assertTrue(page.locator("#folder-tools").is_hidden())
        page.fill("#search", "Map 1")
        self.assertEqual(page.locator("#grid .card h3").all_inner_texts(), ["Map 1"])
        page.click("#list-install")
        page.wait_for_function("listWindow.plan !== null")
        self.assertIn("Stays (3)", page.locator("#list-preview").inner_text())  # the list is always the whole one
        self.assertEqual(page.locator("#list-go").text_content(), "Install")
        page.locator("#list-dialog .button.close-dialog").click()
        page.fill("#search", "")
        page.click("#label-edit")
        self.assertTrue(page.is_checked("#label-edit-form [name=as_list]"))
        page.fill("#label-edit-form [name=name]", "Monday")
        page.click("#label-edit-form .primary")
        page.wait_for_selector("#label-edit-dialog", state="hidden")
        page.wait_for_function("state.labels.some(label => label.name === 'Monday')")
        self.assertEqual(page.evaluate("document.activeElement.id"), "label-edit")
        self.assertEqual(page.locator("#label-filter").evaluate("select => select.selectedOptions[0].textContent"), "Monday (3)")
        before = {path: path.read_bytes() for path in self.mcc.rglob("*.mvar")}
        page.click("#label-edit")
        page.click("#label-edit-delete")
        page.wait_for_selector("#ask-dialog[open]")
        self.assertIn("Monday", page.locator("#ask-text").inner_text())
        page.click("#ask-ok")
        page.wait_for_function("state.labels.length === 3")
        self.assertEqual((page.locator("#label-filter").input_value(), page.locator("#list-tools").is_hidden()), ("all", True))
        self.assertEqual({path: path.read_bytes() for path in self.mcc.rglob("*.mvar")}, before)

    def test_a_label_chosen_in_an_open_folder_leaves_the_folder_behind_it(self):
        page = self.page
        self.seed_lists()
        folder = self.library.create_folder("map", "Forts")["folder_id"]
        entry = next(entry["id"] for entry in self.library.state()["entries"] if entry["metadata"]["name"] == "Map 6")
        self.library.move_to_folder([entry], folder)
        other = self.library.create_folder("map", "Outside")["folder_id"]
        member = next(e["id"] for e in self.library.state()["entries"] if e["metadata"]["name"] == "Map 1")
        self.library.move_to_folder([member], other)
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        page.evaluate("id => openFolderView(id)", folder)
        self.assertEqual((page.locator("#page-title").inner_text(), page.locator("#grid .card h3").all_inner_texts()), ("Forts", ["Map 6"]))
        page.select_option("#label-filter", label="List A (3)")
        self.assertEqual(page.locator("#page-title").inner_text(), "Library")
        self.assertTrue(page.locator("#folder-back").is_hidden())
        self.assertEqual(page.locator("#grid .badge.folder").all_inner_texts(), ["Outside"])
        self.assertEqual(page.locator("#grid .card h3").all_inner_texts(), ["Map 1", "Map 2", "Map 3"])
        page.select_option("#label-filter", "all")
        self.assertEqual((page.locator("#page-title").inner_text(), page.locator("#grid .card h3").all_inner_texts()), ("Forts", ["Map 6"]))

    def test_a_name_that_exists_is_refused_in_the_window_itself(self):
        page = self.page
        self.seed_lists()
        self.library.create_folder("map", "Forts")
        self.card("Map 6").locator(".card-check").check()
        page.click("#label-selected")
        page.set_viewport_size({"width": 390, "height": 844})
        self.library.edit_label(next(label["id"] for label in self.library.state()["labels"] if label["name"] == "fourth"), "Friday with the long round after eight")
        page.evaluate("api('state').then(result => { state = result; render(); $('#label-dialog').close(); openLabelDialog(items().filter(item => selection.has(item.key))); })")
        page.wait_for_function("document.querySelector('#label-list').textContent.includes('Friday')")
        for span in page.locator("#label-list span").all():  # a long name wraps instead of being cut
            box, window = span.bounding_box(), page.locator("#label-dialog").bounding_box()
            self.assertLessEqual(box["x"] + box["width"], window["x"] + window["width"] - 20)
            self.assertTrue(span.evaluate("node => node.scrollWidth <= node.clientWidth || getComputedStyle(node).display === 'inline'"))
        page.set_viewport_size({"width": 1440, "height": 900})
        page.fill("#label-form input[name=name]", "LIST a")
        page.click("#label-form .button.primary")
        page.wait_for_selector("#label-form .form-error:not([hidden])")
        self.assertEqual(page.locator("#label-form .form-error").inner_text(), "This label exists already.")
        self.assertTrue(page.locator("#toast").is_hidden())  # it would lie blurred behind the window
        page.fill("#label-form input[name=name]", "List C")
        page.click("#label-form .button.primary")
        page.wait_for_function("!document.querySelector('#label-dialog').open")
        page.click("#label-selected")
        self.assertTrue(page.locator("#label-form .form-error").is_hidden())
        page.locator("#label-dialog .button.close-dialog").click()
        page.click("#new-folder")
        page.fill("#folder-form input[name=name]", "FORTS")
        page.evaluate("$('#toast').hidden = true")
        page.click("#folder-form .button.primary")
        page.wait_for_selector("#folder-form .form-error:not([hidden])")
        self.assertIn("folder", page.locator("#folder-form .form-error").inner_text().lower())
        self.assertTrue(page.locator("#toast").is_hidden())
        page.locator("#folder-dialog .button.close-dialog").click()
        page.click("#new-folder")
        self.assertTrue(page.locator("#folder-form .form-error").is_hidden())

    def test_a_list_of_several_games_names_the_game_with_the_limit(self):
        page = self.page
        self.seed_lists()
        reach = self.mcc / "LocalFiles/profile-a/HaloReach/Map"
        reach.mkdir(parents=True)
        (reach / "ridge.mvar").write_bytes(fixtures.sample_game("HaloReach", name="Ridge"))
        source = next(source["id"] for source in self.library.scan()["sources"] if source["metadata"]["game"] == "HaloReach")
        entry = self.library.archive_sources([source])["entry_ids"][0]
        self.library.label_entries([entry], add=[next(label["id"] for label in self.library.state()["labels"] if label["name"] == "List B")])
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        page.select_option("#label-filter", label="List B (4)")
        page.click("#list-install")
        page.wait_for_function("listWindow.plan !== null")
        self.assertIn("Halo 3: 5 of 50 places used now, 7 afterwards", page.locator("#list-preview").inner_text())
        page.locator("#list-dialog .button.close-dialog").click()

    def test_list_removal_names_the_only_game_even_when_filtered_out(self):
        page, lib = self.page, self.library
        folder = self.mcc / "LocalFiles/profile-a/HaloReach/Map"
        folder.mkdir(parents=True)
        for n in (1, 2):
            (folder / f"copy-{n}.mvar").write_bytes(fixtures.sample_game("HaloReach", name="Beta"))
        reach = next(s for s in lib.scan()["sources"] if s["metadata"]["game"] == "HaloReach")
        entry, = lib.archive_sources([reach["id"]])["entry_ids"]
        other = next(e["id"] for e in lib.state()["entries"] if e["metadata"]["name"] == "Beta" and e["id"] != entry)
        lib.label_entries([entry, other], name="Twin", as_list=True)
        lib.label_entries([entry], name="Second", as_list=True)
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        page.select_option("#label-filter", label="Twin (2)")
        page.click('[data-game="Halo3"]')
        self.assertEqual(page.inner_text("#label-filter option:checked"), "Twin (1)")
        self.assertIn("Second (0)", page.locator("#label-filter option").all_inner_texts())
        page.click("#list-remove")
        page.select_option("#list-form select[name=list_profile]", "profile-a")
        page.wait_for_function("listWindow.plan?.profile === 'profile-a'")
        text = page.inner_text("#list-preview")
        self.assertIn("Goes to the recycle bin (1) · 2 files", text)
        self.assertIn("Halo: Reach (1)", text)
        self.assertIn("Beta (2 files, also on another list)", text)
        page.click("#list-dialog .button.close-dialog")
        page.click('[data-game="HaloReach"]')
        self.assertIn("Second (1)", page.locator("#label-filter option").all_inner_texts())
        page.click("#clear-filters")
        self.assertIn("Twin (2)", page.locator("#label-filter option").all_inner_texts())
        self.assertEqual(len(list(folder.glob("*.mvar"))), 2)

    def test_a_list_is_taken_out_of_the_profile_where_it_lies(self):
        page = self.page
        folder = self.seed_lists()
        other = self.mcc / "LocalFiles/profile-b/Halo3/Map"
        self.assertTrue(other.is_dir())
        page.select_option("#label-filter", label="List A (3)")
        self.assertEqual(page.inner_text("#list-remove"), "Delete list from MCC")
        page.click("#list-remove")
        page.wait_for_function("listWindow.plan !== null")
        self.assertEqual(page.inner_text("#list-dialog-title"), "Delete list from MCC · List A")
        self.assertEqual(page.locator("#list-form select[name=list_profile] option").count(), 1)  # nothing of it lies in the other profile
        self.assertTrue(page.is_hidden("#list-from-row"))
        self.assertEqual(page.inner_text("#list-form label:visible span"), "From profile")
        preview = page.inner_text("#list-preview")
        for part in ("Goes to the recycle bin (3) · 3 files", "Halo 3 (3)", "Map 1 (also on another list), Map 2, Map 3"):
            self.assertIn(part, preview)
        self.assertEqual(preview.count("Halo 3"), 1)
        self.assertEqual((page.inner_text("#list-go"), page.evaluate("$('#list-go').classList.contains('danger')")), ("Delete list from MCC", True))
        # Another program adds a copy meanwhile: first the new preview, nothing happens yet.
        (folder / "again.mvar").write_bytes(fixtures.sample("Map 2", map_id=300))
        page.click("#list-go")
        page.wait_for_selector("#list-preview .blocked")
        self.assertEqual(len(list(folder.glob("map-*.mvar"))), 4)
        self.assertIn("Map 2 (2 files)", page.inner_text("#list-preview"))
        self.assertIn("Goes to the recycle bin (3) · 4 files", page.inner_text("#list-preview"))
        page.click("#list-go")
        page.wait_for_selector("#list-dialog", state="hidden")
        self.assertEqual(page.evaluate("document.activeElement.id"), "label-filter")
        self.assertEqual(page.inner_text("#toast"), "WHFM moved 3 map variants to the recycle bin. A total of 4 files were moved.")
        names = sorted(fixtures.parse_variant(path.read_bytes())["name"] for path in folder.glob("*.mvar"))
        self.assertEqual([name for name in names if name.startswith("Map")], ["Map 6"])
        self.assertTrue(page.is_hidden("#list-remove"))
        self.assertTrue(page.is_visible("#list-install"))
        self.assertEqual(page.locator("#grid .card h3").all_inner_texts(), ["Map 1", "Map 2", "Map 3"])  # the library keeps them
        # Opened while the last map went elsewhere: it says so and offers nothing.
        page.select_option("#label-filter", label="best maps (1)")
        page.click("#list-remove")
        page.wait_for_function("listWindow.plan !== null")
        (folder / "map-6.mvar").unlink()
        page.click("#list-go")
        page.wait_for_function("listWindow.plan && !listWindow.plan.leaving.length")
        self.assertIn("Nothing from this list is in this profile.", page.inner_text("#list-preview"))
        self.assertTrue(page.is_hidden("#list-go"))

    def test_what_a_stopped_switch_did_is_all_named(self):
        page = self.page
        self.seed_lists()
        page.select_option("#label-filter", label="List B (3)")
        page.click("#list-switch")
        page.select_option("#list-form select[name=list_from]", label="List A")
        page.wait_for_function("listWindow.plan !== null")
        real = self.library.apply_list
        answers = [{"done": False, "changed": False, "installed": [], "removed": [], "failed": {"name": "Map 2", "reason": "in_use"}, "partly": {"name": "Map 2", "gone": 1, "copies": 2}, "state": None},
                   {"done": False, "changed": False, "installed": [], "removed": ["Map 2"], "failed": {"name": "", "reason": "changed"}, "partly": None, "state": None},
                   {"done": False, "changed": False, "installed": [], "removed": ["Map 2"], "failed": {"name": "Map 2", "reason": "database"}, "partly": None, "state": None}]
        expected = [["Stopped.", "Map 2: open in another program", "Map 2 · Copies missing from the profile: 1 of 2", "Nothing was installed."],
                    ["Stopped.", "Something changed since the preview.", "In the recycle bin already: Map 2"],
                    ["Map 2: the library could not be written"]]
        for answer, parts in zip(answers, expected):
            self.library.apply_list = lambda *arguments, answer=answer: answer
            page.click("#list-go")
            page.wait_for_function("part => document.querySelector('#list-preview .blocked')?.textContent.includes(part) && listWindow.plan", arg=parts[-1])
            text = page.locator("#list-preview .blocked").first.inner_text()
            for part in parts:
                self.assertIn(part, text)
            self.assertNotIn("Nothing was removed.", text)

        path = str(self.root / "Unconfirmed & retained.mvar")
        self.library.apply_list = lambda *args: {
            "done": False, "changed": False, "installed": [], "removed": [], "partly": None, "state": None,
            "failed": {"name": "Map 4", "reason": "file_access"},
            "unconfirmed": [{"name": "Map 4", "path": path, "reason": "batch_check"}],
        }
        page.click("#list-go")
        page.wait_for_function("p => document.querySelector('#list-preview .blocked')?.textContent.includes(p) && listWindow.plan", arg=path)
        text = page.locator("#list-preview .blocked").first.inner_text()
        self.assertIn(page.evaluate("path => t('list_check_copy', {path})", path), text)
        self.assertNotIn("Nothing was installed.", text)

        self.library.apply_list = lambda *args: {
            "done": False, "changed": False, "installed": [], "removed": [], "partly": None, "state": None,
            "failed": {"name": "Map 3", "reason": "file_changed"},
            "unconfirmed_restores": [{"name": "Map 2", "path": path, "reason": "batch_check"}],
        }
        page.click("#list-go")
        message = page.evaluate("path => t('list_check_restore', {path})", path)
        page.wait_for_function("m => document.querySelector('#list-preview .blocked')?.textContent.includes(m) && listWindow.plan", arg=message)
        text = page.locator("#list-preview .blocked").first.inner_text()
        self.assertIn(page.evaluate("t('list_changed')"), text)
        self.assertNotIn(page.evaluate("t('error_file_changed')"), text)
        self.assertNotIn(page.evaluate("t('list_done_removed_none')"), text)

        self.library.apply_list = lambda *args: {
            "done": False, "changed": False, "installed": [], "removed": [], "partly": None, "state": None,
            "failed": {"name": "Map 1", "reason": "in_use", "path":path},
            "catalog_errors": [{"name": "Map 8", "path":"entry-8.mvar"}],
        }
        page.click("#list-go")
        page.wait_for_function("() => document.querySelector('#list-preview .blocked')?.textContent.includes('entry-8.mvar') && listWindow.plan")
        text = page.locator("#list-preview .blocked").first.inner_text()
        self.assertIn(path, text)
        self.assertIn("Map 8", text)
        for reason in ("batch_rollback", "batch_check"):
            for catalog in (False, True):
                message = page.evaluate("([code,catalog_error]) => errorText(code,{path:'test.mov',count:13,limit:12,catalog_error})",
                                        [reason,catalog])
                self.assertEqual(message.count("13/12"), 1)
                self.assertEqual(message.count("test.mov"), 1)

        def busy(*arguments):
            raise self.library.error("transfer_running")
        self.library.apply_list = busy
        page.click("#list-go")
        page.wait_for_function("document.querySelector('#list-preview .blocked')?.textContent.includes('Another copy operation') && listWindow.plan")
        self.assertTrue(page.locator("#toast").is_hidden())  # the reason stands in the window, not behind it
        self.library.apply_list = real

    def test_switching_shows_what_goes_stays_and_comes_and_does_just_that(self):
        page = self.page
        folder = self.seed_lists()
        page.select_option("#label-filter", label="List B (3)")
        page.click("#list-switch")
        self.assertTrue(page.locator("#list-go").is_hidden())  # nothing installed yet, so the start list has to be chosen
        self.assertEqual(page.locator("#list-form select[name=list_from]").input_value(), "")
        page.select_option("#list-form select[name=list_from]", label="List A")
        page.wait_for_function("listWindow.plan !== null")
        text = page.locator("#list-preview").inner_text()
        for part in ("Goes to the recycle bin (2) · 2 files", "Halo 3 (2)\nMap 2, Map 3", "Will be added (2)\nMap 4, Map 5", "Stays (1)\nMap 1", "2 other files in the profile stay", "5 of 50 places used now, 5 afterwards"):
            self.assertIn(part, " ".join(text.split("  ")).replace("\n\n", "\n"))
        (folder / "late.mvar").write_bytes(fixtures.sample("Late"))  # something changes after the preview
        count = len(fixtures.TRASHED)
        page.click("#list-go")
        page.wait_for_selector("#list-preview .blocked")
        self.assertIn("Something changed since the preview", page.locator("#list-preview").inner_text())
        self.assertIn("6 of 50 places used now", page.locator("#list-preview").inner_text())
        self.assertEqual(len(fixtures.TRASHED), count)
        page.click("#list-go")
        page.wait_for_function("!document.querySelector('#list-dialog').open")
        self.assertIn("2 installed. WHFM moved 2 map variants to the recycle bin.", page.locator("#toast").inner_text())
        names = lambda: sorted(fixtures.parse_variant(path.read_bytes())["name"] for path in folder.iterdir())
        self.assertEqual(names(), ["Alpha", "Late", "Map 1", "Map 4", "Map 5", "Map 6"])
        page.select_option("#label-filter", label="List A (3)")
        page.click("#list-switch")
        page.wait_for_function("listWindow.plan !== null")  # List B is suggested now
        self.assertEqual(page.locator("#list-form select[name=list_from]").evaluate("select => select.selectedOptions[0].textContent"), "List B")
        page.select_option("#list-form select[name=list_profile]", "profile-b")
        self.assertEqual(page.locator("#list-form select[name=list_from]").input_value(), "")  # each profile has its own
        self.assertTrue(page.locator("#list-go").is_hidden())
        page.locator("#list-dialog .button.close-dialog").click()

    def test_a_list_that_does_not_fit_or_stops_says_why_in_both_languages(self):
        page = self.page
        folder = self.seed_lists()
        for index in range(45):
            (folder / f"other-{index}.mvar").write_bytes(fixtures.sample(f"Other {index}"))
        page.evaluate("setDisplay({language: 'de'})")
        page.select_option("#label-filter", label="List B (3)")
        page.click("#list-install")
        page.wait_for_function("listWindow.plan !== null")
        text = page.locator("#list-preview").inner_text()
        self.assertIn("So geht es nicht, es wurde nichts geändert.", text)
        self.assertIn("fehlen 2 Plätze.", text)
        self.assertTrue(page.locator("#list-go").is_hidden())
        page.locator("#list-dialog .button.close-dialog").click()
        for path in folder.glob("other-*.mvar"):
            path.unlink()
        page.click("#list-switch")
        page.select_option("#list-form select[name=list_from]", label="List A")
        page.wait_for_function("listWindow.plan !== null")
        real = fixtures.fake_trash

        def third_is_locked(path):
            if fixtures.parse_variant(Path(path).read_bytes())["name"] == "Map 3":
                raise OSError(32, "in use")
            real(path)
        with fixtures.mock.patch("whfm.library.move_to_trash", third_is_locked):
            page.click("#list-go")
            page.wait_for_function("document.querySelector('#list-preview .blocked') && listWindow.plan")
        text = page.locator("#list-preview .blocked").first.inner_text()
        for part in ("Angehalten.", "Map 3: von einem Programm geöffnet", "Schon im Papierkorb: Map 2", "Installiert wurde nichts."):
            self.assertIn(part, text)
        self.assertIn("Geht in den Papierkorb (1)", page.locator("#list-preview").inner_text())  # what is left to do
        page.click("#list-go")
        page.wait_for_function("!document.querySelector('#list-dialog').open")
        self.assertEqual(sorted(fixtures.parse_variant(path.read_bytes())["name"] for path in folder.iterdir()), ["Alpha", "Map 1", "Map 4", "Map 5", "Map 6"])

    def test_the_line_below_a_films_title_is_taken_apart_where_the_names_end(self):
        cases = (("Team on Fire", "Team on Fire auf Guardian, Samstag, 26. September 2026, 04:25:08", "Team on Fire on Guardian"),
                 ("$GT_INFECT", "$GT_INFECT film on Close on Me, Sunday September 27, 2026 22:01:32", "Infection on Close on Me"),
                 ("Parkour Standard", "Parkour Standard on Choose Your Own Parkour, Sonntag Dezember 13, 2026 01:43:46", "Parkour Standard on Choose Your Own Parkour"),
                 ("Team on Fire", "Team on Fire on Ridge, Sunday December 13, 2026 01:43:46", "Team on Fire on Ridge"),
                 ("Schmiede", "Schmiede-Film von Ragnarok, Sonntag, 13. Dezember 2026, 01:31:33", "Schmiede on Ragnarok"),
                 ("Schmiede", "Schmiede-Film von , Sonntag, 13. Dezember 2026, 01:29:44", "Schmiede on Lockdown"),  # no variant name: the map
                 ("Other", "Something else, Sunday", "Something else, Sunday"))
        for name, description, expected in cases:
            shown = self.page.evaluate("([name, description]) => descriptionOf({kind: 'film', name, description, map: {key: 'map.Halo2A.ca_lockout', file: 'ca_lockout'}})", [name, description])
            self.assertEqual(shown, expected)
        bare = "Schmiede-Film von , Sonntag, 13. Dezember 2026, 01:29:44"
        self.assertEqual(self.page.evaluate("description => descriptionOf({kind: 'film', name: 'Schmiede', description})", bare), bare)  # the map unknown too: as MCC wrote it

    def test_other_games_are_told_apart_and_show_no_limit(self):
        page = self.page
        local, temporary = self.mcc / "LocalFiles/profile-a", self.mcc / "Temporary/UserContent"
        for base, folder, name, data in ((local, "HaloReach/Map", "a.mvar", fixtures.sample_game("HaloReach", name="Reach map", xuid=0x0009000000000001)),
                                         (local, "HaloReach/GameType", "b.bin", fixtures.sample_game("HaloReach", "gametype", name="Reach slayer", category=1)),
                                         (local, "HaloReach/GameType", "c.bin", fixtures.sample_game("HaloReach", "gametype", name="Reach invasion", category=9)),
                                         (local, "Halo3/GameType", "d.bin", fixtures.sample_gametype("Three slayer", mode=2)),
                                         (temporary, "HaloReach/Movie", "e.mov", fixtures.sample_game_film("HaloReach", title="Reach film"))):
            (base / folder).mkdir(parents=True, exist_ok=True)
            (base / folder / name).write_bytes(data)
        self.library.scan()
        self.library.archive_sources([source["id"] for source in self.library.sources.values() if source["metadata"]["game"] == "HaloReach"])
        self.library.transfer.thread.join(10)
        page.reload()
        page.wait_for_selector(".card-open")
        self.assertEqual(page.locator("#game-filter button").all_inner_texts()[1:], ["Halo 3", "Halo: Reach"])
        page.click('[data-view="discover"][data-kind="gametype"]')
        labels = page.locator("#mode-filter option").all_inner_texts()
        self.assertEqual(labels[1:], ["Invasion", "Slayer"])  # Slayer once, for both games
        page.select_option("#mode-filter", label="Slayer")
        self.assertEqual(page.locator("#grid .card h3").all_inner_texts(), ["Reach slayer", "Three slayer"])
        page.select_option("#mode-filter", "all")
        page.click('#game-filter [data-game="HaloReach"]')
        self.assertEqual(page.locator("#grid .card h3").all_inner_texts(), ["Reach invasion", "Reach slayer"])
        self.assertEqual(page.locator("#grid .card .card-kind").first.inner_text(), "REACH \u2022 Game type \u2022 Invasion")
        if page.locator("#stats").is_hidden():
            page.click("#stats-toggle")
        self.assertIn("In MCC \u00b7 Halo: Reach", page.locator("#stats").inner_text())
        self.assertNotIn("/", page.locator("#stat-installed").inner_text())
        self.assertEqual(re.findall(r"\d+", page.locator("#stat-installed").inner_text()), ["1", "2", "1"])
        page.click('#game-filter [data-game="all"]')
        self.assertEqual(re.findall(r"\d+", page.locator("#stat-installed").inner_text()), ["1", "50", "1", "50", "1", "12"])  # Halo 3's
        page.click('[data-view="library"][data-kind="map"]')
        page.locator("#grid .card", has=page.locator("h3", has_text="Reach map")).locator(".card-open").click()
        details = page.locator("#detail-dialog .metadata").first.inner_text()
        self.assertIn("Forge World", details)
        self.assertEqual(page.locator("#detail-dialog .eyebrow").first.inner_text(), "HALO: REACH \u2022 Map variant")  # the full name
        options = page.locator("#install-target option").all_inner_texts()
        self.assertEqual([text.rsplit(" · ", 1)[1] for text in options], ["0", "0"])  # profile-b and Temporary, no "/50"
        page.locator("#detail-dialog .close-dialog").first.click()
        page.click("#select-all")
        target = lambda: page.locator('#batch-target option[value="profile-a"]').inner_text().split(" \u00b7 ", 1)[1]
        self.assertEqual(target(), "Halo 3: Map variants 1/50")  # of several games only the one with a limit
        page.evaluate("selection.clear()")
        page.click('#game-filter [data-game="HaloReach"]')
        page.click("#select-all")
        self.assertEqual(target(), "Map variants 1")
        page.evaluate("selection.clear()")
        page.click('#game-filter [data-game="Halo3"]')
        page.click("#select-all")
        self.assertEqual(target(), "Map variants 1/50")
        page.click('#game-filter [data-game="all"]')
        # The numbers of another game: one is one, in both languages.
        page.click('#game-filter [data-game="HaloReach"]')
        for language, expected in (("en", ["1 Map", "2 Game types", "1 Film"]), ("de", ["1 Karte", "2 Spieltypen", "1 Film"])):
            page.evaluate("language => setDisplay({language})", language)
            self.assertEqual([" ".join(text.split()) for text in page.locator("#stat-installed .stat-count").all_inner_texts()], expected)
        page.evaluate("setDisplay({language: 'en'})")
        page.click('#game-filter [data-game="all"]')
        # All six games on a narrow screen: the buttons take more lines, nothing leaves the page.
        page.evaluate("""() => { for (const [index, id] of ["Halo2", "Halo2A", "Halo3ODST", "Halo4"].entries())
          state.sources.push({...state.sources[0], id: `extra-${index}`, metadata: {...state.sources[0].metadata, game: id, digest: `0${index}`}}); render(); }""")
        for width in (390, 520, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            boxes = [button.bounding_box() for button in page.locator("#game-filter button").all()]
            self.assertEqual(len(boxes), 7)
            self.assertTrue(all(box["x"] >= 0 and box["x"] + box["width"] <= width for box in boxes), (width, boxes))
            self.assertEqual(len({round(box["y"]) for box in boxes}) > 1, width < 600, width)
            self.assertFalse(page.evaluate("document.documentElement.scrollWidth > innerWidth"), width)
        page.set_viewport_size({"width": 1440, "height": 1000})
        page.click('[data-view="library"][data-kind="film"]')
        film = page.locator("#grid .card", has=page.locator("h3", has_text="Reach film"))
        self.assertIn("Slayer on Ridge", film.inner_text())
        self.assertNotIn("Sunday", film.inner_text())

    def test_a_name_with_dollar_signs_is_shown_as_it_is(self):
        self.assertIn("A $$ B $& C $1", self.page.evaluate("t('select_variant', {name: 'A $$ B $& C $1'})"))

    def test_library_delete_asks_twice_at_ten_and_cancel_keeps_every_entry(self):
        page = self.page
        for count in (9, 10):
            self.seed_maps(count)
            page.click('[data-view="library"][data-kind="map"]')
            page.click("#select-all")
            page.click("#delete-selected")
            self.assertEqual(page.evaluate("document.activeElement.id"), "#ask-cancel".lstrip("#"))
            page.click("#ask-ok")
            if count == 10:
                page.wait_for_function("document.querySelector('#ask-dialog').open && document.querySelector('#ask-text').textContent.includes('at once')")
                self.assertEqual(page.evaluate("document.activeElement.id"), "ask-cancel")
                page.click("#ask-cancel")
                self.assertEqual(page.locator(".card-open").count(), 10)
            else:
                page.wait_for_function("state.entries.filter(entry => entry.metadata.kind === 'map').length === 0")

    def test_mcc_delete_uses_variant_count_after_place_selection_not_copy_count(self):
        page = self.page
        for count in (9, 10):
            self.seed_maps(count, duplicate=True)
            page.click('[data-view="discover"][data-kind="map"]')
            page.click("#select-all")
            page.click("#mcc-delete-selected")
            page.wait_for_selector("#delete-dialog[open]")
            self.assertTrue(page.evaluate("document.activeElement.matches('#delete-form .close-dialog')"))
            page.click("#delete-form .button.danger")
            if count == 10:
                page.wait_for_function("document.querySelector('#ask-dialog').open && document.querySelector('#ask-text').textContent.includes('at once')")
                self.assertEqual(page.evaluate("document.activeElement.id"), "ask-cancel")
                page.click("#ask-cancel")
                self.assertEqual(page.locator(".card-open").count(), 10)
            else:
                page.wait_for_function("state.sources.filter(source => source.metadata.kind === 'map').length === 0")
        # Keeping every place except profile-a reduces the actual deletion to one variant: no second warning.
        page.click("#mcc-delete-selected")
        page.wait_for_selector("#delete-dialog[open]")
        for box in page.locator('#delete-places input:not([value="profile-a"])').all():
            box.uncheck()
        page.click("#delete-form .button.danger")
        page.wait_for_function("!state.sources.some(source => source.profile === 'profile-a')")
        self.assertFalse(page.locator("#ask-dialog").is_visible())
        self.assertTrue((self.mcc / "Temporary/UserContent/Halo3/Map/alpha-copy.mvar").is_file())

    def test_batch_over_limit_requires_confirmation_and_cancel_installs_nothing(self):
        folder = self.mcc / "LocalFiles/profile-a/Halo3/Map"
        for index in range(49):
            (folder / f"full-{index}.mvar").write_bytes(fixtures.sample(f"Full {index}"))
        self.library.save_settings({"allow_over_limit": True})
        page = self.page
        page.reload()
        page.wait_for_selector(".card-open")
        page.click("#select-all")
        self.assertEqual(page.locator("#install-selected").count(), 1)
        page.click("#install-selected")
        page.wait_for_selector("#ask-dialog[open]")
        self.assertEqual(page.evaluate("document.activeElement.id"), "ask-cancel")
        self.assertIn("Halo 3", page.locator("#ask-dialog").inner_text())
        page.click("#ask-cancel")
        page.wait_for_function("!document.body.classList.contains('busy')")
        self.assertEqual(len(list(folder.glob("*.mvar"))), 50)
        self.assertFalse(page.locator("#batch-result").is_visible())
        page.click("#install-selected")
        page.wait_for_selector("#ask-dialog[open]")
        page.click("#ask-ok")
        page.wait_for_selector("#batch-result[open]")
        self.assertEqual(len(list(folder.glob("*.mvar"))), 51)
        self.assertEqual(page.locator("#batch-summary").inner_text(), "1 of 3 installed · 2 already present")

    def test_card_dates_film_size_and_debug_only_archive_date(self):
        page = self.page
        page.click('[data-view="library"][data-kind="map"]')
        self.assertEqual(page.locator("#grid .card-date").count(), 2)
        self.assertNotIn("KB", page.locator("#grid .card-meta").first.inner_text())
        page.locator(".card-open").first.click()
        dates = page.locator(".metadata-dates > div")
        self.assertEqual(dates.count(), 3)
        places = dates.evaluate_all("nodes => nodes.map(node => { const box = node.getBoundingClientRect(); return [Math.round(box.x), Math.round(box.y)]; })")  # all at one moment
        self.assertEqual(len({y for x, y in places}), 1, places)
        page.evaluate("setDetail(4)")
        page.wait_for_function("Object.keys(pendingDisplay).length === 0")
        self.assertNotIn("Archived", page.locator(".metadata-dates").inner_text())
        self.assertEqual(page.locator(".metadata-dates > div").count(), 2)
        page.locator("#detail-dialog .close-dialog").first.click()
        page.click('[data-view="library"][data-kind="film"]')
        self.assertIn("MB", page.locator("#grid .card-kind-line .card-size").inner_text())
        self.assertNotIn("MB", page.locator("#grid .card-meta").inner_text())
        page.evaluate("setDisplay({show_date:false, show_time:false})")
        page.wait_for_function("Object.keys(pendingDisplay).length === 0")
        self.assertEqual(page.locator("#grid .card-date").count(), 0)
        for width in (390, 700, 1440):
            page.set_viewport_size({"width": width, "height": 1000})
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

    def test_batch_reports_a_full_group_once_with_empty_shell_count_in_both_languages(self):
        self.seed_maps(6)
        for path in self.mcc.rglob("*.mvar"):
            path.unlink()
        folder = self.mcc / "Temporary/UserContent/Halo3/Map"
        shell = fixtures.sample_base_map()
        for index in range(48):
            data = shell if index < 10 else fixtures.sample(f"Existing {index}")
            (folder / f"existing-{index}.mvar").write_bytes(data)
        self.library.scan()
        page = self.page
        for language, empty, requested in (("en", "10 of them untouched base maps", "6 new copies"),
                                            ("de", "davon 10 unveränderte Grundkarten", "6 neue Kopien")):
            self.library.save_settings({"language": language, "allow_over_limit": False})
            page.reload()
            page.wait_for_selector(".card-open")
            page.click('[data-view="library"][data-kind="map"]')
            page.click("#select-all")
            page.select_option("#batch-target", "temporary")
            page.click("#install-selected")
            page.wait_for_selector("#batch-result[open]")
            self.assertEqual(page.locator("#batch-failures li").count(), 1)
            self.assertIn(empty, page.locator("#batch-failures").inner_text())
            self.assertIn(requested, page.locator("#batch-failures").inner_text())
            self.assertEqual(len(list(folder.glob("*.mvar"))), 48)
            page.locator("#batch-result .close-dialog").click()
            self.library.save_settings({"allow_over_limit": True})
            page.reload()
            page.wait_for_selector(".card-open")
            page.click('[data-view="library"][data-kind="map"]')
            page.click("#select-all")
            page.select_option("#batch-target", "temporary")
            page.click("#install-selected")
            page.wait_for_selector("#ask-dialog[open]")
            self.assertIn(empty, page.locator("#ask-text").inner_text())
            self.assertIn(requested, page.locator("#ask-text").inner_text())
            page.click("#ask-cancel")
            page.wait_for_function("!document.body.classList.contains('busy')")
            self.assertEqual(len(list(folder.glob("*.mvar"))), 48)

    def test_pages_without_a_type_still_show_and_open_the_settings(self):
        # 0.17.0 at first broke the whole page when no film existed: the blank sample card had no name.
        layouts = {"nothing": [], "maps": ["map"], "game types": ["gametype"], "no films": ["map", "gametype"]}
        def local_only(url):  # Playwright passes the request as a second argument when a handler takes two
            return lambda route: route.continue_() if route.request.url.startswith(url) else route.abort()
        for label, kinds in layouts.items():
            with self.subTest(label):
                root = self.root / f"inventory-{len(kinds)}-{kinds[0] if kinds else 'none'}"
                mcc = root / "MCC"
                (mcc / "LocalFiles/profile-x/Halo3").mkdir(parents=True)
                for kind in kinds:
                    folder, suffix, data = (("Map", ".mvar", fixtures.sample("Only map")) if kind == "map"
                                            else ("GameType", ".bin", fixtures.sample_gametype("Only type")))
                    (mcc / "LocalFiles/profile-x/Halo3" / folder).mkdir()
                    (mcc / "LocalFiles/profile-x/Halo3" / folder / f"one{suffix}").write_bytes(data)
                library = Library(root / "state")
                self.addCleanup(library.close)
                library.save_settings({"mcc_root": str(mcc), "archive_root": str(root / "Library"),
                                       "never_lookup": True, "detail": 3, "check_updates": False})
                server = Server(("127.0.0.1", 0), library)
                threading.Thread(target=server.serve_forever, daemon=True).start()
                self.addCleanup(server.server_close)
                self.addCleanup(server.shutdown)
                url = f"http://127.0.0.1:{server.server_port}"
                page = self.page.context.browser.new_page(viewport={"width": 1440, "height": 1000})
                self.addCleanup(page.close)
                page.route("**/*", local_only(url))
                errors = []
                page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
                page.goto(url)
                page.wait_for_function("() => document.querySelector('#page-title').textContent.length > 0")
                page.click('[data-view="discover"][data-kind="all"]')
                self.assertEqual(page.locator("#grid > .card").count(), len(kinds))
                page.click("#settings-button")
                page.click("[data-tab=cards]")
                page.click("[data-cards-tab=map]")
                self.assertEqual(page.locator("#card-samples .card-sample").count(), 3)
                self.assertEqual(errors, [])

    def test_settings_tabs_fit_on_one_row_on_desktop_in_all_languages(self):
        page = self.page
        page.set_viewport_size({"width": 900, "height": 640})
        page.click("#settings-button")
        for language in fixtures.whfm_texts.languages():
            page.evaluate("language => {setDisplay({language});return displaySave;}", language["code"])
            for font in ("", "Arial, sans-serif"):
                sizes = page.evaluate("""font => {
                    const tabs = $$("#settings-form [data-tab]");
                    tabs.forEach(tab => tab.style.fontFamily = font);
                    return [tabs.length, new Set(tabs.map(tab => tab.getBoundingClientRect().top)).size,
                            $("#settings-form").scrollWidth <= $("#settings-form").clientWidth];
                }""", font)
                self.assertEqual(sizes, [6, 1, True], (language["code"], font))
        page.set_viewport_size({"width": 780, "height": 640})
        self.assertEqual(page.locator("#settings-dialog").bounding_box()["width"], 640)
        page.keyboard.press("Escape")
        gallery = page.locator(".nav-svg:has(+ span[data-i18n=online_gallery]) svg")
        self.assertEqual(gallery.evaluate("svg => {const b=svg.getBBox(); return b.y+b.height/2}"), 12)

    def test_cards_settings_tabs_keep_size_and_match_the_gallery_card(self):
        page = self.page
        self.assertEqual(page.locator('[data-tab="cards"]').count(), 1)
        page.click("#settings-button")
        self.assertGreaterEqual(page.locator("#settings-dialog").bounding_box()["width"], 620)
        self.assertEqual(page.locator('#panel-design [data-setting]').count(), 0)
        page.click('[data-tab="mcc"]')
        pending = str(self.root / "unsaved-MCC")
        page.fill('input[name="mcc_root"]', pending)
        page.click('[data-tab="cards"]')
        page.click('[data-cards-tab="general"]')
        page.uncheck('input[name="badge_folder"]')
        page.wait_for_function("Object.keys(pendingDisplay).length === 0")
        self.assertIn("folder", self.library.config["hidden_badges"])
        for language in ("en", "de"):
            page.evaluate("language => setDisplay({language})", language)
            page.wait_for_function("Object.keys(pendingDisplay).length === 0")
            for width in (390, 700, 1440):
                page.set_viewport_size({"width": width, "height": 1000})
                heights = []
                for tab in ("design", "cards", "mcc", "images", "creators"):
                    page.click(f'[data-tab="{tab}"]')
                    heights.append(page.locator("#settings-dialog").bounding_box()["height"])
                page.click('[data-tab="cards"]')
                for tab in ("general", "map", "gametype", "film"):
                    page.click(f'[data-cards-tab="{tab}"]')
                    heights.append(page.locator("#settings-dialog").bounding_box()["height"])
                    self.assertEqual(page.locator("#card-samples .card-sample-card:visible").count(), int(tab != "general"))
                self.assertLess(max(heights) - min(heights), 1, (language, width, heights))
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                self.assertTrue(page.locator("#settings-form").evaluate("node => node.scrollWidth <= node.clientWidth"))
                page.click('[data-cards-tab="map"]')
                metrics = page.evaluate("""() => {
                  const sample = document.querySelector('#card-samples .card[data-kind=map]');
                  const gallery = document.querySelector('#grid .card[data-kind=map]');
                  const style = node => [getComputedStyle(node.querySelector('.card-visual')).height,
                    getComputedStyle(node.querySelector('h3')).fontSize,
                    getComputedStyle(node.querySelector('.card-body')).padding];
                  return {sample: style(sample), gallery: style(gallery), sw: sample.getBoundingClientRect().width,
                    gw: gallery.getBoundingClientRect().width};
                }""")
                self.assertEqual(metrics["sample"], metrics["gallery"])
                if width == 1440:
                    self.assertAlmostEqual(metrics["sw"], metrics["gw"], delta=1)
        self.assertEqual(page.locator('input[name="mcc_root"]').input_value(), pending)
        self.assertNotEqual(self.library.config["mcc_root"], pending)
        page.set_viewport_size({"width": 1440, "height": 900})
        page.click('[data-cards-tab="general"]')
        self.assertTrue(page.locator("#settings-form").evaluate("node => node.scrollHeight <= node.clientHeight"))

    def test_type_word_can_be_hidden_per_kind_from_sample_or_debug_menu(self):
        page = self.page
        self.assertEqual(page.locator('[data-tab="cards"]').count(), 1)
        path = self.mcc / "LocalFiles/profile-a/Halo3/GameType/test.bin"
        path.parent.mkdir(parents=True)
        path.write_bytes(fixtures.sample_gametype("Test type"))
        self.library.scan()
        self.library.archive_sources([source["id"] for source in self.library.sources.values() if source["metadata"]["kind"] == "gametype"])
        page.reload()
        page.wait_for_selector(".card-open")
        original = {kind: page.locator(f'#grid .card[data-kind="{kind}"] .card-kind').first.inner_text()
                    for kind in ("map", "gametype", "film")}
        page.evaluate("setDetail(1)")
        page.wait_for_function("Object.keys(pendingDisplay).length === 0")
        page.click("#settings-button")
        page.click('[data-tab="cards"]')
        for kind in ("map", "gametype", "film"):
            page.click(f'[data-cards-tab="{kind}"]')
            line = page.locator(f'#card-samples .card[data-kind="{kind}"] .card-kind')
            line.focus()
            page.keyboard.press("Enter")
            page.wait_for_selector("#field-menu:popover-open")
            self.assertEqual(page.locator('#field-menu [aria-checked="true"]').get_attribute("data-value"), "show")
            page.keyboard.press("End")
            page.keyboard.press("Enter")
            page.wait_for_function("Object.keys(pendingDisplay).length === 0")
            self.assertFalse(self.library.config["card_type_labels"][kind])
            self.assertTrue(page.evaluate("document.activeElement.matches('.card-kind')"))
        page.locator("#settings-dialog > .close-dialog").click()
        self.assertEqual(page.locator('#grid .card[data-kind="map"] .card-kind').first.inner_text(), "HALO 3")
        self.assertEqual(page.locator('#grid .card[data-kind="gametype"] .card-kind').first.inner_text(), original["gametype"].replace(" • Game type", ""))
        self.assertEqual(page.locator('#grid .card[data-kind="film"] .card-kind').first.inner_text(), original["film"].replace(" • Film", ""))
        page.locator('#grid .card[data-kind="map"] .card-kind').first.click(button="right")
        self.assertFalse(page.evaluate("document.querySelector('#field-menu').matches(':popover-open')"))
        page.reload()
        page.wait_for_selector(".card-open")
        self.assertEqual(page.locator('#grid .card[data-kind="map"] .card-kind').first.inner_text(), "HALO 3")
        page.evaluate("setDetail(5)")
        page.wait_for_function("Object.keys(pendingDisplay).length === 0")
        page.locator('#grid .card[data-kind="map"] .card-kind').first.click(button="right")
        page.wait_for_selector("#field-menu:popover-open")
        page.click('#field-menu [data-value="show"]')
        page.wait_for_function("Object.keys(pendingDisplay).length === 0")
        self.assertEqual(page.locator('#grid .card[data-kind="map"] .card-kind').first.inner_text(), original["map"])
        self.assertFalse(self.library.config["card_type_labels"]["film"])

    def test_two_dates_on_the_bottom_line_stay_whole_inside_the_card(self):
        self.library.save_settings({"card_fields": {"map": {"b": "archived_date", "c": "variant_date"}}, "show_seconds": True})
        page = self.page
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        for width in (1440, 700, 390):
            page.set_viewport_size({"width": width, "height": 1000})
            places = page.evaluate("""[...document.querySelectorAll('#grid .card[data-kind=map]')].map(card => {
              const box = card.getBoundingClientRect();
              return [...card.querySelectorAll('.card-meta .card-slot')].map(place => { const r = place.getBoundingClientRect();
                return [place.textContent.length > 0, r.left >= box.left - 0.5 && r.right <= box.right + 0.5, place.scrollWidth <= place.clientWidth]; }); })""")
            self.assertTrue(places and all(all(place) for card in places for place in card), (width, places))

    def test_card_places_are_chosen_per_type_by_right_click_and_in_the_settings(self):
        page = self.page
        page.click('[data-view="library"][data-kind="map"]')
        slot = lambda place: page.locator(f'#grid .card[data-kind="map"] .card-slot[data-slot="{place}"]')
        texts = lambda place: sorted(slot(place).all_inner_texts())
        defaults = texts("c")
        self.assertTrue(all(defaults))  # the variant date, as before
        slot("c").first.click(button="right")
        page.wait_for_selector("#field-menu:popover-open")
        self.assertEqual(page.locator('#field-menu [aria-checked="true"]').get_attribute("data-value"), "default")
        self.assertEqual(page.evaluate("document.activeElement.getAttribute('aria-checked')"), "true")
        page.click('#field-menu [data-value="map_id"]')
        page.wait_for_function("() => !document.querySelector('#field-menu').matches(':popover-open')")
        self.assertEqual(texts("c"), ["300", "470"])
        deadline = time.monotonic() + 5
        while self.library.config["card_fields"] != {"map": {"c": "map_id"}} and time.monotonic() < deadline:
            page.wait_for_timeout(20)
        self.assertEqual(self.library.config["card_fields"], {"map": {"c": "map_id"}})
        # Below level 5 the map ID is not shown: the place shows the default, and a right-click opens no menu.
        page.evaluate("setDetail(3)")
        self.assertEqual(texts("c"), defaults)
        slot("c").first.click(button="right")
        self.assertFalse(page.evaluate("document.querySelector('#field-menu').matches(':popover-open')"))
        page.evaluate("setDetail(5)")
        # "Empty" keeps the place's room at level 5 only; every card keeps the same height.
        slot("a").first.click(button="right")
        page.click('#field-menu [data-value="none"]')
        self.assertEqual(texts("a"), ["", ""])
        box = slot("a").first.bounding_box()
        self.assertGreater(box["width"], 100)
        self.assertGreater(box["height"], 10)
        heights = page.evaluate("[...document.querySelectorAll('#grid > .card')].map(card => Math.round(card.getBoundingClientRect().height))")
        self.assertEqual(len(set(heights)), 1)
        page.evaluate("setDetail(4)")
        self.assertEqual(slot("a").count(), 0)
        page.evaluate("setDetail(5)")
        # Search and sorting do not depend on the places.
        page.fill("#search", "Beta")
        self.assertEqual(page.locator("#grid > .card").count(), 1)
        page.fill("#search", "")
        # A film's length on a place leaves the type line; Escape closes the menu and returns to the card.
        page.click('[data-view="library"][data-kind="film"]')
        kind_line = page.locator("#grid .card .card-kind").first.inner_text()
        film_place = page.locator('#grid .card[data-kind="film"] .card-slot[data-slot="b"]').first
        film_place.click(button="right")
        page.keyboard.press("Escape")
        self.assertFalse(page.evaluate("document.querySelector('#field-menu').matches(':popover-open')"))
        film_place.click(button="right")
        page.click('#field-menu [data-value="film_length"]')
        self.assertEqual(kind_line.count("•") - 1, page.locator("#grid .card .card-kind").first.inner_text().count("•"))
        self.assertRegex(film_place.inner_text(), r"^\d+:\d\d$")  # the short form, as the type line had it
        # Settings -> Cards: each type has its own preview tab; the blank game type works by keyboard too.
        page.click("#settings-button")
        page.click("[data-tab=cards]")
        page.click("[data-cards-tab=gametype]")
        self.assertEqual(page.locator("#card-samples .card-sample").count(), 3)
        self.assertEqual(page.locator('#card-samples .card[data-kind="gametype"] .card-slot.placeholder').count(), 3)
        page.locator('#card-samples .card-slot[data-kind="gametype"][data-slot="b"]').focus()
        page.keyboard.press("Enter")
        page.wait_for_selector("#field-menu:popover-open")
        page.wait_for_function("Object.keys(pendingDisplay).length === 0")
        self.assertEqual(self.library.config["card_fields"]["film"], {"b": "film_length"})
        page.keyboard.press("Home")
        page.keyboard.press("Enter")
        deadline = time.monotonic() + 5
        while self.library.config["card_fields"].get("gametype") != {"b": "base_mode"} and time.monotonic() < deadline:
            page.wait_for_timeout(20)
        self.assertEqual(self.library.config["card_fields"]["gametype"], {"b": "base_mode"})
        self.assertEqual(page.evaluate("document.activeElement.dataset.slot"), "b")  # focus back on the place
        self.assertEqual(page.locator("#field-menu [role=menuitemradio]").count(), 9)  # the menu stays built, closed
        self.assertFalse(page.evaluate("document.querySelector('#field-menu').matches(':popover-open')"))

    def test_hidden_type_word_is_hidden_in_the_open_details_too(self):
        folder = self.mcc / "LocalFiles/profile-a/Halo3/GameType"
        folder.mkdir(parents=True)
        (folder / "type.bin").write_bytes(fixtures.sample_gametype("Team Slayer", mode=2))
        self.library.scan()
        self.library.archive_sources([source["id"] for source in self.library.scan()["sources"] if source["metadata"]["kind"] == "gametype"])
        page = self.page
        for language, words in (("en", ("Map variant", "Game type", "Film")), ("de", ("Kartenvariante", "Spieltyp", "Film"))):
            for hidden in (False, True):
                self.library.save_settings({"language": language, "card_type_labels": {kind: not hidden for kind in ("map", "gametype", "film")}})
                page.reload()
                page.wait_for_selector(".card-open")
                for view in ("library", "discover"):
                    for kind, word in zip(("map", "gametype", "film"), words):
                        page.click(f'[data-view="{view}"][data-kind="{kind}"]')
                        card = page.locator(f'#grid .card[data-kind="{kind}"]').first
                        kind_line = card.locator(".card-kind").inner_text()
                        card.locator(".card-open").click()
                        page.wait_for_selector("#detail-dialog[open]")
                        eyebrow = page.locator("#detail-dialog .eyebrow").inner_text()
                        page.locator("#detail-dialog .close-dialog").first.click()
                        label = (language, hidden, view, kind)
                        self.assertEqual(eyebrow, kind_line, label)  # the same line as on the card
                        self.assertEqual(f" • {word}" in eyebrow, not hidden, label)
                        self.assertTrue(eyebrow.startswith("HALO 3"), label)
                        if kind == "gametype":
                            self.assertIn("Slayer", eyebrow, label)  # the base mode stays

    def test_archive_counts_only_selected_entries_that_are_not_archived(self):
        folder = self.mcc / "LocalFiles/profile-a/Halo3/Map"
        for name in ("Gamma", "Delta"):
            (folder / f"{name}.mvar").write_bytes(fixtures.sample(name, map_id=31))
        self.library.scan()
        page = self.page
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="discover"][data-kind="map"]')
        page.click("#select-all")
        self.assertEqual(page.locator("#mcc-delete-selected").inner_text(), "Delete 4 from MCC")
        self.assertEqual(page.locator("#archive-selected").inner_text(), "Archive 2")
        new_sources = {source["id"] for source in self.library.sources.values() if source["metadata"].get("name") in ("Gamma", "Delta")}
        with page.expect_request("**/api/archive") as request:
            page.click("#archive-selected")
        self.assertEqual(set(json.loads(request.value.post_data)["source_ids"]), new_sources)
        page.wait_for_function("!document.body.classList.contains('busy')")
        page.click("#select-all")
        self.assertEqual(page.locator("#mcc-delete-selected").inner_text(), "Delete 4 from MCC")
        self.assertFalse(page.locator("#archive-selected").is_visible())  # all archived now

    def test_a_wrapped_selection_row_keeps_space_above_the_cards(self):
        page = self.page
        page.click('[data-view="library"][data-kind="map"]')
        page.click("#select-all")
        most_rows = 0
        for width in (1440, 1100, 900, 700, 390):
            page.set_viewport_size({"width": width, "height": 1000})
            rows, gap = page.evaluate("""(() => {
              const parts = [...document.querySelectorAll('.results-line button, .results-line select, .results-line #results-count')]
                .filter(element => element.getClientRects().length && getComputedStyle(element).visibility !== 'hidden');
              const rows = new Set(parts.map(element => Math.round(element.getBoundingClientRect().top))).size;
              return [rows, document.querySelector('#grid').getBoundingClientRect().top - Math.max(...parts.map(element => element.getBoundingClientRect().bottom))]; })()""")
            most_rows = max(most_rows, rows)
            self.assertGreaterEqual(gap, 12, (width, rows))
        self.assertGreater(most_rows, 1)  # the row did wrap at some width

    def test_install_result_has_the_inner_margin_of_the_other_windows(self):
        page = self.page
        page.evaluate("() => { ask('Margin'); }")
        page.wait_for_selector("#ask-dialog[open]")
        insets = """id => { const box = document.getElementById(id).getBoundingClientRect();
          return [...document.querySelectorAll(`#${id} h2:not([hidden]), #${id} p, #${id} .dialog-actions .button`)].filter(element => element.getClientRects().length)
            .map(element => { const r = element.getBoundingClientRect(); return [r.left - box.left, box.right - r.right, r.top - box.top, box.bottom - r.bottom]; }); }"""
        asked = page.evaluate(insets, "ask-dialog")
        page.click("#ask-cancel")
        page.click('[data-view="library"][data-kind="map"]')
        page.click("#select-all")
        page.select_option("#batch-target", "profile-b")
        page.click("#install-selected")
        page.wait_for_selector("#batch-result[open]")
        result = page.evaluate(insets, "batch-result")
        self.assertEqual(len(result), 3)  # heading, summary, close
        side = min(min(inset[0], inset[1]) for inset in asked)
        for inset in result:
            self.assertGreaterEqual(min(inset), side - 1, (result, asked))
        self.assertAlmostEqual(min(inset[0] for inset in result), side, delta=1)

    def test_base_mode_12_shows_as_gun_game(self):
        folder = self.mcc / "LocalFiles/profile-a/Halo3/GameType"
        folder.mkdir(parents=True)
        (folder / "gun.bin").write_bytes(fixtures.sample_gametype("Gun Game Team", mode=12))
        self.library.scan()
        page = self.page
        for language in ("en", "de"):
            self.library.save_settings({"language": language})
            page.reload()
            page.wait_for_selector(".card-open")
            page.click('[data-view="discover"][data-kind="gametype"]')
            line = page.locator('#grid .card[data-kind="gametype"] .card-kind').first.inner_text()
            self.assertIn("Gun Game", line, language)
            self.assertNotIn("12", line, language)

    def test_archive_offers_the_plain_original_after_an_earlier_padded_copy(self):
        page = self.page
        folder = self.mcc / "LocalFiles/profile-a/Halo3/Map"
        data = fixtures.sample("Plain copy", map_id=300)
        padded = folder / "earlier.mvar"
        padded.write_bytes(data + bytes(12))
        sources = self.library.scan()["sources"]
        row = next(s for s in sources if s["filename"] == padded.name)
        self.library.archive_sources([row["id"]])
        clean = folder / "plain.mvar"
        clean.write_bytes(data)
        self.library.scan()
        page.reload()
        page.click('[data-view="discover"][data-kind="map"]')
        page.select_option("#status-filter", "new")
        self.assertTrue(self.card("Plain copy").is_visible())
        page.select_option("#status-filter", "archived")
        self.assertFalse(self.card("Plain copy").is_visible())
        page.select_option("#status-filter", "all")
        self.card("Plain copy").locator(".card-check").check()
        self.assertEqual(page.inner_text("#archive-selected"), "Archive 1")
        self.assertEqual(page.evaluate("""() => archivedSources(items().find(item =>
            item.metadata.name === 'Plain copy')).map(s => s.filename)"""), ["earlier.mvar"])
        # A concurrent refresh still reports the archive copy that was already present.
        page.evaluate("""() => {
            const key = [...selection][0];
            archiving.set("pending", {key, upgrade:true});
            settleArchived();
            archiving.delete("pending");
        }""")
        self.assertTrue(self.card("Plain copy").locator(".card-check").is_checked())
        self.card("Plain copy").locator(".card-open").click()
        self.assertEqual(page.inner_text("#archive-one"), "Archive copy without trailing data")
        page.click("#archive-one")
        page.wait_for_selector("#archive-one", state="hidden")
        entry = next(e for e in self.library.state()["entries"] if e["metadata"]["name"] == "Plain copy")
        original, = entry["originals"]
        self.assertEqual(Path(original["path"]).read_bytes(), data)
        self.assertEqual((clean.read_bytes(), padded.read_bytes()), (data, data + bytes(12)))
        page.keyboard.press("Escape")
        self.assertTrue(page.is_hidden("#archive-selected"))
        self.assertFalse(self.card("Plain copy").locator(".card-check").is_checked())

    def test_archive_uses_only_the_chosen_source_and_keeps_first_blocked_selection(self):
        page = self.page
        page.set_default_timeout(6500)
        local = self.mcc / "LocalFiles/profile-a/Halo3/Map"
        temporary = self.mcc / "Temporary/UserContent/Halo3/Map"
        temporary.mkdir(exist_ok=True, parents=True)
        names = ["Detail retry", "Batch retry"]
        (temporary / "new-only.mvar").write_bytes(fixtures.sample("New map only", map_id=300))
        for i, name in enumerate(names):
            payload = fixtures.sample(name, map_id=300)
            (local / f"old{i}.mvar").write_bytes(payload + bytes(8))
            key = next(s["id"] for s in self.library.scan()["sources"] if s["filename"] == f"old{i}.mvar")
            self.library.archive_sources([key])
            (temporary / f"new{i}.mvar").write_bytes(payload)
        self.library.scan()
        page.reload()
        page.click('[data-view="discover"][data-kind="map"]')
        page.select_option("#source-filter", "local")
        page.select_option("#status-filter", "archived")
        self.card(names[0]).locator(".card-check").check()
        self.assertTrue(page.is_hidden("#archive-selected"))
        self.card(names[0]).locator(".card-open").click()
        self.assertTrue(page.is_hidden("#archive-one"))
        page.keyboard.press("Escape")
        page.select_option("#status-filter", "new")
        page.select_option("#source-filter", "temporary")
        self.assertTrue(self.card(names[0]).is_visible())
        self.assertTrue(page.is_hidden("#delete-archived"))
        page.select_option("#status-filter", "all")
        with mock.patch("whfm.importing.remove_checked", return_value=False):
            self.card(names[0]).locator(".card-open").click()
            with page.expect_response("**/api/archive") as first:
                page.click("#archive-one")
            page.wait_for_function("!document.body.classList.contains('busy')")
            self.assertEqual(len(first.value.json()["archived_sources"]), 1)
            page.keyboard.press("Escape")
            self.assertTrue(self.card(names[0]).locator(".card-check").is_checked())
            self.card(names[1]).locator(".card-check").check()
            self.card("New map only").locator(".card-check").check()
            with page.expect_response("**/api/archive") as second:
                page.click("#archive-selected")
            page.wait_for_function("!document.body.classList.contains('busy')")
            self.assertEqual(len(second.value.json()["archived_sources"]), 3)
            self.assertFalse(self.card("New map only").locator(".card-check").is_checked())
            for name in names:
                self.assertTrue(self.card(name).locator(".card-check").is_checked())
        page.click("#archive-selected")
        page.wait_for_selector("#archive-selected", state="hidden")
        for name in names:
            self.assertFalse(self.card(name).locator(".card-check").is_checked())

    def test_filtered_source_drives_size_and_show_file(self):
        page = self.page
        data = fixtures.sample("Filtered size", map_id=300)
        paths = {"local":self.mcc / "LocalFiles/profile-a/Halo3/Map/older.mvar",
                 "temporary":self.mcc / "Temporary/UserContent/Halo3/Map/new.mvar"}
        paths["temporary"].parent.mkdir(parents=True, exist_ok=True)
        paths["local"].write_bytes(data + bytes(8192))
        paths["temporary"].write_bytes(data)
        self.library.scan()
        page.reload()
        page.click('[data-view="discover"][data-kind="map"]')
        page.route("**/api/reveal", lambda route: route.fulfill(json={"shown":""}))
        for source, path in paths.items():
            page.select_option("#source-filter", source)
            self.card("Filtered size").locator(".card-open").click()
            size = page.evaluate("n => fileSize({kind:'map'},n)", path.stat().st_size)
            self.assertIn(size, page.inner_text("#detail-dialog .metadata"))
            with page.expect_response("**/api/reveal") as answer:
                page.click("#show-file")
            self.assertEqual(Path(answer.value.request.post_data_json["path"]), path)
            page.keyboard.press("Escape")

    def test_first_cleanup_with_a_missing_response_state_uses_the_refresh_receipt(self):
        page = self.page
        page.set_default_timeout(7000)
        folder = self.mcc / "LocalFiles/profile-a/Halo3/Map"
        data = fixtures.sample("Retry pending", map_id=300)
        path = folder / "first.mvar"
        path.write_bytes(data + bytes(12))
        src = next(s for s in self.library.scan()["sources"] if s["filename"] == path.name)
        self.library.archive_sources([src["id"]])
        path.write_bytes(data)
        (folder / "other.mvar").write_bytes(fixtures.sample("Successful", map_id=300))
        self.library.scan()
        self.without_state("archive_sources")
        page.reload()
        page.click('[data-view="discover"][data-kind="map"]')
        for name in ("Retry pending", "Successful"):
            self.card(name).locator(".card-check").check()
        with mock.patch("whfm.importing.remove_checked", return_value=False), page.expect_response("**/api/scan"):
            page.click("#archive-selected")
        page.wait_for_function("state.entries.some(e => e.archive_cleanup) && selection.size === 1")
        self.assertTrue(self.card("Retry pending").locator(".card-check").is_checked())
        self.assertFalse(self.card("Successful").locator(".card-check").is_checked())

    def test_export_preview_refreshes_original_status_without_changing_selection(self):
        page = self.page
        page.set_default_timeout(6500)
        entries = {e["metadata"]["name"]:e for e in self.library.state()["entries"]}
        alpha, beta = (Path(entries[n]["originals"][0]["path"]) for n in ("Alpha","Beta"))
        raw = alpha.read_bytes()
        alpha.write_bytes(b"damaged")
        self.library.scan()
        page.reload()
        page.click('[data-view="library"][data-kind="map"]')
        page.wait_for_function("state.entries.some(e => e.metadata.name === 'Alpha' && !e.originals[0].present)")
        alpha.write_bytes(raw)
        beta.write_bytes(fixtures.sample("A different map"))
        page.click("#share-button")
        page.click("#export-button")
        chosen = page.evaluate("[...exportChosen]")
        page.click("#export-create")
        page.wait_for_selector("#export-confirm")
        self.assertEqual(page.evaluate("[...exportChosen]"), chosen)
        page.keyboard.press("Escape")
        for name, valid in (("Alpha",True), ("Beta",False)):
            self.card(name).locator(".card-open").click()
            self.assertEqual(page.evaluate("openEntry().originals[0].present"), valid)
            self.assertEqual(page.is_visible("#archive-one"), not valid)
            self.assertEqual(page.is_visible("#install-button"), valid)
            page.keyboard.press("Escape")

    def test_returned_cleanup_copy_is_visible_before_reconfirming_deletion(self):
        page = self.page
        page.set_default_timeout(6500)
        name = "Returned copy"
        data = fixtures.sample(name, map_id=300)
        path = self.mcc / "LocalFiles/profile-a/Halo3/Map/return.mvar"
        def archive():
            src = next(s for s in self.library.scan()["sources"] if s["filename"] == path.name)
            return self.library.archive_sources([src["id"]])
        path.write_bytes(data + bytes(8))
        first = archive()["entry_ids"][0]
        def original():
            return Path(next(e for e in self.library.state()["entries"] if e["id"] == first)["originals"][0]["path"])
        pending = original()
        path.write_bytes(data)
        with mock.patch("whfm.importing.remove_checked", return_value=False):
            archive()
        original().unlink()
        pending.unlink()
        self.library.scan()
        page.reload()
        page.click('[data-view="library"][data-kind="map"]')
        self.card(name).locator(".card-open").click()
        page.click("#delete-entry")
        self.assertIn("MCC files stay", page.inner_text("#ask-text"))
        path.unlink()
        pending.write_bytes(data + bytes(8))
        with page.expect_response("**/api/entry/delete") as result:
            page.click("#ask-ok")
        self.assertEqual(result.value.json()["error"], "delete_changed")
        page.wait_for_selector("#detail-dialog .pending-copies")
        self.assertIn("interrupted cleanup", page.inner_text("#detail-dialog .pending-copies"))
        self.assertIn(str(pending), page.text_content("#detail-dialog .pending-copies"))
        self.assertTrue(page.is_visible("#show-file"))
        page.click("#delete-entry")
        warning = page.inner_text("#ask-text")
        self.assertIn("They may be the last ones left.", warning)
        self.assertIn("Returned copy · Halo 3 · Not in MCC", warning)
        self.assertIn("Only the listed cleanup copies are verified in the archive.", warning)
        self.assertNotIn("MCC files stay", warning)
        page.set_viewport_size({"width": 320, "height": 470})
        self.assertTrue(page.eval_on_selector("#ask-dialog", "el => el.scrollWidth <= el.clientWidth"))
        self.assertTrue(page.eval_on_selector("#ask-ok", "el => el.getBoundingClientRect().bottom <= innerHeight"))
        self.assertTrue(page.eval_on_selector("#ask-text", """el => {
            const range = document.createRange(), end = el.firstChild.textContent.indexOf("Not in MCC") + 10;
            range.setStart(el.firstChild, 0);
            range.setEnd(el.firstChild, end);
            return range.getBoundingClientRect().bottom <= el.getBoundingClientRect().bottom + 1;
        }"""))
        page.click("#ask-cancel")
        self.assertEqual(pending.read_bytes(), data + bytes(8))

    def test_batch_warning_identifies_games_and_shows_unprotected_copy_first(self):
        page = self.page
        page.set_default_timeout(6500)
        name = "Doppel"
        data = fixtures.sample_gametype(name)
        for game in ("Halo3", "Halo3ODST"):
            folder = self.mcc / "Temporary/UserContent" / game / "GameType"
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / (game + ".bin")
            def archive():
                source = next(s for s in self.library.scan()["sources"] if s["path"] == str(path))
                self.library.archive_sources([source["id"]])
            path.write_bytes(data + bytes(8))
            archive()
            path.write_bytes(data)
            with mock.patch("whfm.importing.remove_checked", return_value=False):
                archive()
            if game == "Halo3":
                path.unlink()
        self.library.scan()
        page.reload()
        page.click('[data-view="library"][data-kind="gametype"]')
        page.click("#select-all")
        page.click("#delete-selected")
        warning = page.text_content("#ask-text")
        self.assertIn("Doppel · Halo 3 · Not in MCC", warning)
        self.assertIn("Doppel · Halo 3: ODST · In MCC", warning)
        self.assertLess(warning.index("Not in MCC"), warning.index("ODST"))
        self.assertLess(warning.index("last ones left"), warning.index("Not in MCC"))
        page.click("#ask-cancel")

    def test_expired_mcc_source_rejects_deletion_and_refreshes_the_next_question(self):
        page = self.page
        page.set_default_timeout(6500)
        folder = self.mcc / "Temporary/UserContent/Halo3/Map"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "timed.mvar"
        data = fixtures.sample("Timed", map_id=300)
        def archive():
            src = next(s for s in self.library.scan()["sources"] if s["filename"] == path.name)
            return self.library.archive_sources([src["id"]])
        path.write_bytes(data + bytes(8))
        entry = archive()["entry_ids"][0]
        def original():
            return Path(next(e for e in self.library.state()["entries"] if e["id"] == entry)["originals"][0]["path"])
        pending = original()
        path.write_bytes(data)
        with mock.patch("whfm.importing.remove_checked", return_value=False):
            archive()
        original().unlink()
        self.library.scan()
        page.reload()
        page.click('[data-view="library"][data-kind="map"]')
        self.card("Timed").locator(".card-open").click()
        page.click("#delete-entry")
        self.assertIn("Timed · Halo 3 · In MCC", page.text_content("#ask-text"))
        path.unlink()
        with page.expect_response("**/api/entry/delete") as response:
            page.click("#ask-ok")
        self.assertEqual(response.value.json().get("error"), "delete_changed")
        page.wait_for_function("!document.body.classList.contains('busy')")
        page.click("#delete-entry")
        self.assertIn("Timed · Halo 3 · Not in MCC", page.text_content("#ask-text"))
        self.assertNotIn("MCC files stay", page.text_content("#ask-text"))
        self.assertEqual(pending.read_bytes(), data + bytes(8))
        page.evaluate("toast('Another warning', true, 30000)")
        page.click("#ask-ok")
        page.wait_for_function("document.querySelector('#toast').textContent.includes('Deleted from the library.')")
        self.assertNotIn("Nothing was deleted", page.text_content("#toast"))
        self.assertIn("Another warning", page.text_content("#toast"))

    def test_blocked_cleanup_keeps_selection_in_details_and_batch_until_done(self):
        page = self.page
        page.set_default_timeout(6500)
        data = fixtures.sample("Keep selected", map_id=300)
        path = self.mcc / "LocalFiles/profile-a/Halo3/Map/unlink.mvar"
        def archive():
            src = next(s for s in self.library.scan()["sources"] if s["filename"] == path.name)
            return self.library.archive_sources([src["id"]])
        path.write_bytes(data + bytes(18))
        archive()
        path.write_bytes(data)
        with mock.patch("whfm.importing.remove_checked", return_value=False):
            archive()
            page.reload()
            page.click('[data-view="discover"][data-kind="map"]')
            self.card("Keep selected").locator(".card-check").check()
            with page.expect_response("**/api/archive"):
                page.click("#archive-selected")
            page.wait_for_function("!document.body.classList.contains('busy')")
            self.assertTrue(self.card("Keep selected").locator(".card-check").is_checked())
            self.card("Keep selected").locator(".card-open").click()
            with page.expect_response("**/api/archive/cleanup"):
                page.click("#archive-one")
            page.wait_for_function("!document.body.classList.contains('busy')")
            page.keyboard.press("Escape")
            self.assertTrue(self.card("Keep selected").locator(".card-check").is_checked())
            self.assertIn("These other files were not removed", page.text_content("#toast"))
            page.evaluate("toast('Unrelated warning', true, 30000)")
        page.click("#archive-selected")
        page.wait_for_selector("#archive-selected", state="hidden")
        self.assertFalse(self.card("Keep selected").locator(".card-check").is_checked())
        self.assertNotIn("These other files were not removed", page.text_content("#toast"))
        self.assertIn("Unrelated warning", page.text_content("#toast"))

    def test_retry_cleanup_from_library_after_mcc_source_is_gone(self):
        page = self.page
        page.set_default_timeout(6500)
        maps = self.mcc / "LocalFiles/profile-a/Halo3/Map"
        data = fixtures.sample("Clean later", map_id=300)
        path = maps / "pending.mvar"
        path.write_bytes(data + bytes(18))
        def archive():
            source = next(s for s in self.library.scan()["sources"] if s["filename"] == path.name)
            return self.library.archive_sources([source["id"]])
        first = archive()["entry_ids"][0]
        old = Path(next(e for e in self.library.state()["entries"] if e["id"] == first)["originals"][0]["path"])
        path.write_bytes(data)
        with mock.patch("whfm.importing.remove_checked", return_value=False):
            archive()
        path.unlink()
        self.library.scan()
        page.reload()
        page.click('[data-view="library"][data-kind="map"]')
        self.card("Clean later").locator(".card-open").click()
        self.assertEqual(page.inner_text("#archive-one"), "Retry cleanup")
        page.click("#archive-one")
        page.wait_for_selector("#archive-one", state="hidden")
        self.assertFalse(old.exists())
        self.assertTrue(page.is_visible("#detail-dialog"))

    def test_archive_offers_only_what_the_library_lacks_and_a_missing_original_again(self):
        # (a) A padded copy of the archived Alpha in Temporary: other bytes, but the same variant, so nothing is missing.
        temporary = self.mcc / "Temporary/UserContent/Halo3/Map"
        temporary.mkdir(parents=True, exist_ok=True)
        (temporary / "alpha-padded.mvar").write_bytes(fixtures.sample("Alpha", map_id=300) + bytes(8))
        self.library.scan()
        page = self.page
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="discover"][data-kind="map"]')
        page.click("#select-all")
        self.assertEqual(page.locator("#selection-count").inner_text(), "2 selected")
        self.assertFalse(page.locator("#archive-selected").is_visible())
        page.click("#select-all")
        # (b) Beta's archived original is gone from the library folder: archiving writes it again.
        beta = next(entry for entry in self.library.state()["entries"] if entry["metadata"]["name"] == "Beta")
        original = Path(beta["originals"][0]["path"])
        original.unlink()
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="discover"][data-kind="map"]')
        page.click("#select-all")
        self.assertEqual(page.locator("#archive-selected").inner_text(), "Archive 1")
        page.click("#archive-selected")
        page.wait_for_function("!document.body.classList.contains('busy')")
        self.assertTrue(original.is_file())
        page.click("#select-all")
        self.assertFalse(page.locator("#archive-selected").is_visible())

    def seed_reclaimer(self):
        """Reclaimer's folder with a map JSON (2 Halo objects placed), a Gun Game type, a film, a copy of MCC's Alpha and
        the private files at its top level."""
        self.reclaimer = self.root / "Project Reclaimer"
        maps, modes, films = (self.reclaimer / name for name in ("Maps", "Game Modes", "Films"))
        for folder in (maps, modes, films / "Recent"):
            folder.mkdir(parents=True)
        self.castle = fixtures.reclaimer_map("Castle", placed=2, author="Player", password="host-secret")
        (maps / "castle.json").write_bytes(self.castle)
        (maps / "alpha.mvar").write_bytes(fixtures.sample("Alpha", map_id=300))
        (modes / "guns.json").write_bytes(fixtures.reclaimer_gametype("Guns", mode="Gun Game"))
        (films / "Recent" / "match.film").write_bytes(fixtures.sample_film("Reclaimer match", data=b"reclaimer"))
        for name in ("profile.json", "stats-key.json"):
            (self.reclaimer / name).write_bytes(b'{"private_key": "never read"}')
        self.library.save_settings({"reclaimer_root": str(self.reclaimer)})
        self.page.reload()
        self.page.wait_for_selector(".card-open")

    def counts(self, area):
        return {kind: self.page.locator(f'[data-count="{area}-{kind}"]').inner_text() for kind in ("all", "map", "gametype", "film")}

    def test_the_reclaimer_area_shows_its_files_and_archives_them_into_the_library(self):
        page = self.page
        self.assertTrue(page.locator("#reclaimer-nav").is_visible())
        self.assertEqual(self.counts("reclaimer")["all"], "0")
        self.assertTrue(page.locator("#reclaimer-nav .nav-sub").is_hidden())
        mcc = self.counts("discover")
        self.seed_reclaimer()
        self.assertTrue(page.locator("#reclaimer-nav").is_visible())
        self.assertEqual(self.counts("reclaimer"), {"all": "4", "map": "2", "gametype": "1", "film": "1"})
        self.assertEqual(self.counts("discover"), mcc)  # MCC files stay MCC's
        self.assertNotIn("host-secret", page.content())
        page.click('[data-view="reclaimer"][data-kind="map"]')
        self.assertEqual(page.locator("#page-title").inner_text(), "Project Reclaimer")
        self.assertTrue(page.locator("#source-filter").is_hidden())
        page.click("#select-all")
        self.assertEqual(page.locator("#archive-selected").inner_text(), "Archive 1")  # Alpha is archived already
        self.assertEqual(page.locator("#mcc-delete-selected").inner_text(), "Delete 2 from Reclaimer")
        page.click("#archive-selected")
        page.wait_for_function("!document.body.classList.contains('busy')")
        page.click('[data-view="reclaimer"][data-kind="gametype"]')
        self.assertIn("Gun Game", page.locator("#grid .card .card-kind").first.inner_text())
        page.click('[data-view="library"][data-kind="map"]')
        castle = page.locator("#grid .card", has=page.locator("h3", has_text="Castle"))
        self.assertIn("Reclaimer", castle.locator(".card-badges").inner_text())
        self.assertNotIn("Installed", castle.locator(".card-badges").inner_text())
        self.assertIn("Reclaimer", page.locator("#grid .card", has=page.locator("h3", has_text="Alpha")).locator(".card-badges").inner_text())
        self.assertNotIn("Reclaimer", page.locator("#grid .card", has=page.locator("h3", has_text="Beta")).locator(".card-badges").inner_text())
        self.assertTrue(page.locator('#source-filter option[value="reclaimer"]').evaluate("option => !option.hidden"))
        castle.locator(".card-open").click()
        page.wait_for_selector("#detail-dialog[open]")
        details = page.locator("#detail-dialog .metadata").first.inner_text()
        self.assertIn("Creator · Reclaimer\nPlayer", details)
        self.assertIn("Halo objects\n2", details)
        self.assertEqual(page.locator("#detail-dialog #install-button").count(), 0)  # Reclaimer has it
        self.assertEqual(page.locator("#detail-dialog #mcc-delete").count(), 0)
        self.assertEqual(page.locator("#detail-dialog #reclaimer-delete").inner_text(), "Delete from Reclaimer")
        page.locator("#detail-dialog .close-dialog").first.click()
        self.library.save_settings({"hidden_badges": ["reclaimer"]})
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        self.assertNotIn("Reclaimer", page.locator("#grid .card", has=page.locator("h3", has_text="Castle")).locator(".card-badges").inner_text())

    def test_a_reclaimer_entry_installs_only_into_reclaimer_and_deletes_into_the_recycle_bin(self):
        page = self.page
        self.seed_reclaimer()
        castle_file = self.reclaimer / "Maps" / "castle.json"
        self.library.archive_sources([source["id"] for source in self.library.scan()["sources"] if source["path"] == str(castle_file)])
        castle_file.unlink()
        self.library.scan()  # as the refresh button does
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        page.locator("#grid .card", has=page.locator("h3", has_text="Castle")).locator(".card-open").click()
        page.wait_for_selector("#detail-dialog[open]")
        self.assertEqual(page.locator("#install-target").count(), 0)  # one place: a button, no choice
        self.assertEqual(page.locator("#install-button").inner_text(), "Install into Reclaimer")
        page.click("#install-button")
        page.wait_for_function("document.querySelector('#toast').textContent.includes('Project Reclaimer')")
        self.assertEqual(page.locator("#toast").inner_text(), "Installed in Project Reclaimer. In Reclaimer, click Refresh under Host Game.")
        copies = list((self.reclaimer / "Maps").glob("*.json"))
        self.assertEqual([copy.read_bytes() for copy in copies], [self.castle])
        self.assertNotEqual(copies[0].name, "castle.json")  # a new GUID name
        page.locator("#detail-dialog .close-dialog").first.click()
        page.click('[data-view="reclaimer"][data-kind="map"]')
        page.locator("#grid .card", has=page.locator("h3", has_text="Castle")).locator(".card-check").check()
        self.assertEqual(page.locator("#mcc-delete-selected").inner_text(), "Delete 1 from Reclaimer")
        count = len(fixtures.TRASHED)
        page.click("#mcc-delete-selected")
        page.wait_for_selector("#ask-dialog[open]")
        self.assertIn("from Project Reclaimer", page.locator("#ask-text").inner_text())
        page.click("#ask-ok")
        page.wait_for_function("document.querySelector('#toast').textContent.includes('recycle bin')")
        self.assertEqual([Path(entry[0]) for entry in fixtures.TRASHED[count:]], copies, page.locator("#toast").inner_text())
        self.assertTrue(all((self.reclaimer / name).is_file() for name in ("profile.json", "stats-key.json")))

    def test_a_reclaimer_folder_without_films_or_without_game_types_still_shows_the_page(self):
        page = self.page
        self.seed_reclaimer()
        for missing, kind in (("Films", "film"), ("Game Modes", "gametype")):
            for path in sorted((self.reclaimer / missing).rglob("*"), reverse=True):
                path.unlink() if path.is_file() else path.rmdir()
            (self.reclaimer / missing).rmdir()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            self.library.scan()
            page.reload()
            page.wait_for_selector(".card-open")
            self.assertEqual(self.counts("reclaimer")[kind], "0", missing)
            for view_kind in ("all", "map", "gametype", "film"):
                page.click(f'[data-view="reclaimer"][data-kind="{view_kind}"]')
                self.assertEqual(page.locator("#page-title").inner_text(), "Project Reclaimer", (missing, view_kind))
            page.click("#settings-button")
            page.wait_for_selector("#settings-dialog[open]")
            page.keyboard.press("Escape")
            self.assertEqual(errors, [], missing)

    def test_a_reclaimer_playlist_shows_its_games_and_what_was_not_found(self):
        page = self.page
        self.assertTrue(page.locator("#library-playlist-nav").is_hidden())  # no Reclaimer, no playlists
        self.seed_reclaimer()
        playlists = self.reclaimer / "Playlists"
        playlists.mkdir()
        (playlists / "night.playlist.json").write_bytes(fixtures.reclaimer_playlist(
            "Night", [("Castle", "Guns"), ("Cold Storage", "duel"), ("Hugeass Remastered", "Guns")]))
        self.library.scan()
        page.reload()
        page.wait_for_selector(".card-open")
        self.assertTrue(page.locator("#library-playlist-nav").is_visible())
        self.assertEqual(page.locator('[data-count="reclaimer-playlist"]').inner_text(), "1")
        page.click('[data-view="reclaimer"][data-kind="playlist"]')
        card = page.locator("#grid .card", has=page.locator("h3", has_text="Night"))
        self.assertEqual(card.locator("p").inner_text(), "3 games · 20 s vote · 1 not found")
        self.assertEqual(card.locator(".card-date").count(), 1)
        self.assertTrue(page.locator("#map-filter").is_hidden())
        self.assertEqual(page.locator('#sort option[value="map"]').count(), 0)
        card.locator(".card-open").click()
        page.wait_for_selector("#detail-dialog[open]")
        rows = page.locator("#detail-dialog .rotation tbody tr").all_inner_texts()
        self.assertEqual([" | ".join(part.strip() for part in row.split("\t")) for row in rows],
                         ["Castle · Reclaimer | Guns · Reclaimer", "Cold Storage · base map | duel · shipped",
                          "Hugeass Remastered · not found | Guns · Reclaimer"])
        self.assertIn("Vote time\n20 s", page.locator("#detail-dialog .metadata").first.inner_text())
        # No description: the card line would repeat the fields and the games (detail level 5 here, so no placeholder either).
        self.assertEqual(page.locator("#detail-dialog .description").count(), 0)
        self.assertNotIn("Description", page.locator("#detail-dialog").inner_text())
        page.click("#archive-one")
        page.wait_for_function("!document.body.classList.contains('busy')")
        page.locator("#detail-dialog .close-dialog").first.click()
        self.library.save_settings({"language": "de"})
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="playlist"]')
        card = page.locator("#grid .card", has=page.locator("h3", has_text="Night"))
        self.assertEqual(card.locator("p").inner_text(), "3 Spiele · 20 s Abstimmung · 1 nicht gefunden")
        self.assertEqual(card.locator(".card-kind").inner_text(), "HALO 3 • Playlist")

    def test_each_area_shows_its_own_symbol_in_both_themes(self):
        page = self.page
        self.seed_reclaimer()
        icons = Path(fixtures.__file__).resolve().parent.parent / "web" / "icons"
        first = lambda name: re.search(r'<path[^>]* d="([^"]+)"', (icons / f"{name}.svg").read_text(encoding="utf-8")).group(1)
        for theme in ("dark", "light"):
            self.library.save_settings({"theme": theme})
            page.reload()
            page.wait_for_selector(".card-open")
            # The visible symbol of each area, by the first path of its SVG: exactly one each, MCC's only under MCC files.
            shown = page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('.nav-area[data-view]')].map(area => [area.dataset.view,
              [...area.querySelectorAll('.nav-svg > span')].filter(span => getComputedStyle(span).display !== 'none' && span.getBoundingClientRect().width > 0)
                .map(span => span.querySelector('path').getAttribute('d'))]))""")
            self.assertEqual(shown, {"library": [first(f"library-{theme}")], "discover": [first(f"mcc-{theme}")],
                                     "reclaimer": [first(f"reclaimer-{theme}")]}, theme)
            # Packs and the gallery have one drawing for both, each its own.
            drawings = page.locator("#packs-button .nav-svg > svg path, #gallery-nav .nav-svg > svg path").evaluate_all("paths => paths.map(path => path.getAttribute('d'))")
            self.assertEqual((len(drawings), len(set(drawings))), (2, 2), theme)
            box = page.locator("#packs-button .nav-svg").bounding_box()
            self.assertEqual((round(box["width"]), round(box["height"])), (20, 20), theme)
            playlists = page.locator('.nav-kind[data-kind="playlist"]')
            self.assertEqual(playlists.count(), 2, theme)
            for index in range(2):
                symbol = playlists.nth(index).locator(".kind-icon svg")
                self.assertEqual(symbol.locator("path").first.get_attribute("d"), first("playlist"), theme)
                box = symbol.bounding_box()
                self.assertEqual((round(box["width"]), round(box["height"])), (18, 18), theme)

    def test_every_shown_time_follows_the_time_basis(self):
        page = self.page.context.browser.new_page(viewport={"width": 1440, "height": 1000}, timezone_id="Europe/Berlin")
        self.addCleanup(page.close)
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.url) else route.abort())
        self.library.save_settings({"language": "de", "show_seconds": False})
        page.goto(self.url)
        page.wait_for_selector(".card-open")
        offset = page.evaluate("-new Date().getTimezoneOffset()")  # today's offset in Berlin: 60 or 120
        winter, summer = "2025-03-08T03:49:11+00:00", "2024-09-13T16:16:19+00:00"  # the two measured maps
        mcc = lambda hour, minute: f"{(hour * 60 + minute + offset) // 60:02d}:{(hour * 60 + minute + offset) % 60:02d}"
        expected = {"then": ("08.03.2025, 04:49", "13.09.2024, 18:16"), "utc": ("08.03.2025, 03:49", "13.09.2024, 16:16"),
                    "mcc": (f"08.03.2025, {mcc(3, 49)}", f"13.09.2024, {mcc(16, 16)}")}
        labels = {"then": "Ortszeit", "utc": "UTC", "mcc": "wie MCC"}
        page.click("#settings-button")
        page.click('[data-tab="cards"]')
        for basis in ("utc", "mcc", "then"):
            page.select_option('select[name="time_basis"]', basis)
            page.wait_for_function(f"state.settings.time_basis === '{basis}'")
            self.assertEqual(tuple(page.evaluate("values => values.map(value => when(value, 1))", [winter, summer])), expected[basis], basis)
            self.assertTrue(page.evaluate("fieldLabel('variant_date', true)").endswith(labels[basis]), basis)
            page.wait_for_function("Object.keys(pendingDisplay).length === 0")
            self.assertEqual(self.library.config["time_basis"], basis)  # saved at once
        page.keyboard.press("Escape")
        page.locator(".card-open").first.click()
        page.wait_for_selector("#detail-dialog[open]")
        self.assertIn("Ortszeit", page.locator("#detail-dialog .metadata-dates").inner_text())

    BAR = """(() => { const bar = document.querySelector('#selection-bar'), r = bar.getBoundingClientRect(),
      grid = document.querySelector('#grid').getBoundingClientRect(), line = document.querySelector('.results-line').getBoundingClientRect(),
      cards = [...document.querySelectorAll('#grid > .card')].map(card => card.getBoundingClientRect().bottom);
      return {shown: !bar.hidden, top: r.top, bottom: r.bottom, left: r.left, right: r.right, height: r.height,
              gridTop: grid.top + scrollY, gridLeft: grid.left, gridRight: grid.right, line: [line.top + scrollY, line.height],
              lastCard: Math.max(...cards), inner: innerHeight, scrollable: document.documentElement.scrollHeight > innerHeight}; })()"""

    def test_the_selection_actions_float_at_the_bottom_without_moving_anything(self):
        page = self.page
        page.click('[data-view="library"][data-kind="map"]')
        page.set_viewport_size({"width": 1440, "height": 1000})
        before = page.evaluate(self.BAR)
        self.assertFalse(before["shown"])
        page.locator("#grid .card-check").first.check()
        after = page.evaluate(self.BAR)
        self.assertTrue(after["shown"])
        self.assertEqual((after["gridTop"], after["line"]), (before["gridTop"], before["line"]))  # nothing moved
        self.assertAlmostEqual(after["bottom"], after["inner"] - 16, delta=1)  # a short list: at the window's bottom
        self.assertAlmostEqual(after["left"], after["gridLeft"], delta=1)
        self.assertAlmostEqual(after["right"], after["gridRight"], delta=1)
        self.assertLessEqual(after["lastCard"], after["top"])
        self.assertEqual(page.locator("#selection-count").inner_text(), "1 selected")
        # Tab from "Select visible" reaches the bar's actions before the cards.
        page.focus("#select-all")
        page.keyboard.press("Tab")
        self.assertTrue(page.evaluate("document.querySelector('#selection-bar').contains(document.activeElement)"))
        page.evaluate("toast('Message')")  # a message shows above the bar, not on it
        self.assertLessEqual(page.locator("#toast").bounding_box()["y"] + page.locator("#toast").bounding_box()["height"], after["top"])
        self.assertEqual(page.locator("#delete-selected").inner_text(), "Delete 1 from library")
        page.locator("#grid .card-check").first.uncheck()
        self.assertFalse(page.evaluate(self.BAR)["shown"])
        # A long list: scrolled to the end, the last cards stay above the bar.
        self.seed_maps(16)
        page.click('[data-view="library"][data-kind="map"]')
        for width, height in ((1440, 700), (700, 800), (390, 844)):
            page.set_viewport_size({"width": width, "height": height})
            page.evaluate("scrollTo(0, 0)")
            before = page.evaluate(self.BAR)
            page.locator("#grid .card-check").first.check()
            after = page.evaluate(self.BAR)
            self.assertEqual((after["gridTop"], after["line"]), (before["gridTop"], before["line"]), width)
            page.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
            end = page.evaluate(self.BAR)
            self.assertTrue(end["scrollable"], width)
            self.assertLessEqual(end["lastCard"], end["top"], width)
            self.assertAlmostEqual(end["bottom"], end["inner"] - 16, delta=1)
            if width < 1440:
                self.assertLessEqual(end["height"], 2 * 40 + 24 + 10, width)  # at most two rows of buttons
                # Every control in the bar can be reached by scrolling it sideways.
                reachable = page.evaluate("""(() => { const bar = document.querySelector('#selection-bar');
                  return [...bar.querySelectorAll('button, select')].filter(control => control.getClientRects().length).map(control => {
                    control.scrollIntoView({block: 'nearest', inline: 'nearest'});
                    const r = control.getBoundingClientRect(), b = bar.getBoundingClientRect();
                    return [control.id, r.left >= b.left - 1 && r.right <= b.right + 1]; }); })()""")
                self.assertTrue(reachable and all(ok for _, ok in reachable), (width, reachable))
            page.evaluate("scrollTo(0, 0)")
            page.locator("#grid .card-check").first.uncheck()
        # A mixed selection (MCC and Reclaimer) on a narrow screen: the notes stay in the one row.
        self.seed_reclaimer()
        self.library.archive_sources([source["id"] for source in self.library.scan()["sources"] if source["path"].endswith("castle.json")])
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        page.set_viewport_size({"width": 390, "height": 844})
        for name in ("Castle", "Alpha"):
            page.locator("#grid .card", has=page.locator("h3", has_text=name)).first.locator(".card-check").check()
        self.assertTrue(page.locator("#batch-reclaimer-note").is_visible())
        self.assertLessEqual(page.evaluate(self.BAR)["height"], 2 * 40 + 24 + 10)

    def test_the_large_view_shows_an_image_only_once_it_has_loaded(self):
        page = self.page
        entry = next(entry for entry in self.library.state()["entries"] if entry["metadata"]["kind"] == "map")
        for index in range(4):
            self.library.add_screenshot(entry["id"], f"shot-{index}.png", fixtures.picture((40 + index, 30)))
        page.reload()
        page.wait_for_selector(".card-open")
        page.click('[data-view="library"][data-kind="map"]')
        page.locator("#grid .card", has=page.locator("h3", has_text=entry["metadata"]["name"])).first.locator(".card-open").click()
        page.wait_for_selector("#detail-dialog[open]")
        # Loading is in the test's hand: each image waits until the test lets it load or fail.
        page.evaluate("""() => { window.pending = []; const Real = window.Image;
          window.Image = class { set src(value) { this.url = value; if (this.onload) window.pending.push(this); } get src() { return this.url; } }; }""")
        page.locator(".shot-open").first.click()
        page.wait_for_selector("#lightbox[open]")
        shown = lambda: tuple(page.evaluate("""[document.querySelector('#lightbox-counter').textContent, document.querySelector('#lightbox-caption').textContent,
          document.querySelector('#lightbox-image').getAttribute('src') || '', document.querySelector('#lightbox-error').hidden]"""))
        settle = lambda index, how="onload": page.evaluate("([index, how]) => window.pending[index][how]()", [index, how])
        settle(0)
        counter, caption, source, quiet = shown()
        first = source
        self.assertEqual((counter, caption, quiet), ("1 / 4", "shot-0.png", True))
        page.keyboard.press("ArrowRight")
        page.keyboard.press("ArrowRight")
        self.assertEqual(shown()[:3], ("1 / 4", "shot-0.png", first))  # nothing changes before the image is there
        settle(2)  # the last step loads first
        counter, caption, third, _ = shown()
        self.assertEqual((counter, caption), ("3 / 4", "shot-2.png"))
        settle(1)  # the earlier step arrives late and changes nothing
        self.assertEqual(shown()[:3], ("3 / 4", "shot-2.png", third))
        page.keyboard.press("ArrowRight")
        settle(3, "onerror")  # a failed image: the shown one stays, with a note
        counter, caption, source, quiet = shown()
        self.assertEqual((counter, caption, source, quiet), ("3 / 4", "shot-2.png", third, False))
        self.assertEqual(page.locator("#lightbox-error").inner_text(), "Image could not be loaded.")
        self.assertEqual(page.evaluate("lightbox.index"), 2)  # stepping goes on from the image shown
        self.assertEqual(page.locator("#lightbox-counter").get_attribute("role"), "status")
        page.keyboard.press("End")
        settle(4, "onerror")  # the last one fails as well
        self.assertEqual(shown()[:2] + (shown()[3],), ("3 / 4", "shot-2.png", False))
        page.keyboard.press("Home")
        settle(5)
        self.assertEqual(shown()[:2], ("1 / 4", "shot-0.png"))
        self.assertTrue(shown()[3])  # the note about the failed image goes with the next loaded one
        page.keyboard.press("End")
        settle(6)
        self.assertEqual(shown()[:2], ("4 / 4", "shot-3.png"))
