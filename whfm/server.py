"""Local HTTP interface for the library and static browser application."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import tempfile
import threading
import time
import uuid
from urllib.parse import parse_qs, quote, urlsplit
from zipfile import ZipFile, ZipInfo

from . import __version__, gallery, importing, package, sharing, updates
from .library import MAP_NAMES, LibraryError

WEB_ROOT = Path(__file__).resolve().parent.parent / "web"
MAX_IMAGE = 64 * 1024 * 1024
MAX_JSON = 4 * 1024 * 1024
PREVIEW_SECONDS = 15 * 60
MAX_EARLY_CANCELLATIONS = 1024
# A table of its own: Python takes some types from the Windows registry, which other programs change, and 3.12 has none for
# WebP. Screenshots from 0.2 are still in the format they were received in.
TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".json": "application/json", ".svg": "image/svg+xml",
         ".webp": "image/webp", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
         ".avif": "image/avif", ".bmp": "image/bmp", ".tif": "image/tiff", ".tiff": "image/tiff"}


# What a page of another library is told, where a window has its own message for it.
OTHER_LIBRARY = {"/api/install/batch": "batch_location_changed", "/api/install/batch/check": "batch_location_changed",
                 "/api/versions": "version_changed", "/api/folder/edit": "cover_library_changed"}


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows this option would let a second WHFM take a port in use, while the first one keeps answering; elsewhere it
    # only allows a restart right after stopping.
    allow_reuse_address = os.name != "nt"
    request_queue_size = 128  # Python lets 5 connections wait and Windows refuses more: a page with many pictures stayed empty

    def __init__(self, address, library=None):
        # Bind before opening (and possibly recovering or migrating) a library.
        self.library = None
        self.program = None  # set where this copy can install a new version itself
        super().__init__(address, Handler)
        if library is not None:
            try:
                self.attach(library)
            except BaseException:
                self.server_close()
                raise

    def attach(self, library):
        self.library_lock = library.lock
        self.archive_generation = 0
        self.updates = updates.UpdateCheck(updates.RELEASE_REPOSITORY, library.config["check_updates"])
        self.gallery = gallery.Gallery(gallery.GALLERY_REPOSITORY, on_open=library.config["gallery_on_open"])
        self.pack_updates = updates.UpdateCheck(self.gallery.repository, library.config["check_pack_updates"], gallery.fetch_catalog)
        self.update_checks = {"check_updates": self.updates, "check_pack_updates": self.pack_updates}
        # Screenshots being converted outside the lock; switching the library folder waits for them, so that a screenshot
        # started for one library is stored there (as when the conversion still held the lock).
        self.converting = 0
        self.conversions = threading.Condition()
        self.import_lock = threading.Lock()
        self.import_progress = None
        self.pending_import = None
        self.import_checks = {}
        self.preview_number = 0
        self.upload_ticket = None
        self.accepted_preview = 0
        self.cancelled_imports = {}
        self.check_lock = threading.Lock()
        self.export_lock = threading.Lock()
        self.export_cache = {}
        self.export_session = None
        self.export_progress = None
        self.export_until = 0
        self.export = None
        self.downloads = {}
        self.library = library

    def service_actions(self):
        # serve_forever calls this even without requests. A closed browser cannot always send discard.
        self.updates.start_if_due()
        self.pack_updates.start_if_due()
        if self.export_lock.acquire(blocking=False):
            try:
                if (self.export or self.export_cache) and self.export_until <= time.monotonic():
                    self.clear_export()
                self.expire_downloads()
            finally:
                self.export_lock.release()
        if self.import_lock.acquire(blocking=False):
            try:
                if self.pending_import and (self.import_until <= time.monotonic()
                                            or self.pending_import[1].archive != str(self.library.archive)):
                    self.clear_import()
            finally:
                self.import_lock.release()

    def clear_import(self):
        if self.pending_import:
            self.pending_import[1].close()
            self.pending_import = None

    def cancel_imports(self, archive, session=None):
        with self.check_lock:
            if self.upload_ticket and self.upload_ticket[0] == archive and (session is None or self.upload_ticket[1] == session):
                self.upload_ticket = None
            if session is None:
                self.preview_number += 1
                self.accepted_preview = self.preview_number
            now = time.monotonic()
            if session:
                # Only a short race between the preview request and its cancellation needs a marker.
                while self.cancelled_imports:
                    oldest = next(iter(self.cancelled_imports))
                    if self.cancelled_imports[oldest] > now and len(self.cancelled_imports) < MAX_EARLY_CANCELLATIONS:
                        break
                    del self.cancelled_imports[oldest]
                self.cancelled_imports.pop((archive, session), None)
                self.cancelled_imports[archive, session] = now + PREVIEW_SECONDS
            for key, signal in self.import_checks.items():
                if key[0] == archive and (session is None or key[1] == session):
                    signal.set()
        # A running import can already own this lock and be waiting for the library lock.
        if self.import_lock.acquire(blocking=False):
            try:
                if self.pending_import:
                    plan = self.pending_import[1]
                    if plan.archive == archive and (session is None or plan.session == session):
                        self.clear_import()
            finally:
                self.import_lock.release()

    def expire_downloads(self, closing=False):
        for key, (_, package, until) in list(self.downloads.items()):
            if closing or until <= time.monotonic():
                del self.downloads[key]
                package.close()

    def clear_export(self, keep_images=False):
        if not keep_images:
            self.export_cache.clear()
            self.export_session = None
        if self.export:
            self.export[2].close()
            self.export = None

    def server_close(self):
        if self.library is None:  # bind or library open failed
            return super().server_close()
        self.gallery.reset()
        self.updates.configure(False)
        self.pack_updates.configure(False)
        super().server_close()
        with self.import_lock:
            self.clear_import()
        with self.export_lock:
            self.clear_export()
            self.expire_downloads(closing=True)


class DesktopConnection(socket.socket):
    """Allow long transfers, but recheck shutdown even on a stalled Windows socket."""
    idle_seconds = 120

    def __init__(self, client, stopping):
        super().__init__(fileno=client.detach())
        self.stopping = stopping
        self.settimeout(1)

    def recv_into(self, *args):
        deadline = time.monotonic() + self.idle_seconds
        while not self.stopping.is_set():
            try:
                return super().recv_into(*args)
            except TimeoutError:
                if time.monotonic() >= deadline:
                    raise
        return 0

    def sendall(self, data, flags=0):
        # sendall cannot say how many bytes were sent before a timeout. Retry only the unsent tail.
        view = memoryview(data)
        deadline = time.monotonic() + self.idle_seconds
        while view:
            try:
                sent = self.send(view, flags)
            except TimeoutError:
                if self.stopping.is_set() or time.monotonic() >= deadline:
                    raise
                continue
            if not sent:
                raise BrokenPipeError()
            view = view[sent:]
            deadline = time.monotonic() + self.idle_seconds


class DesktopServer(Server):
    """On a window close, drain accepted requests, then finish the jobs those requests started."""
    daemon_threads = False
    block_on_close = True

    def __init__(self, address, library=None):
        self.stopping = threading.Event()
        self.close_lock = threading.Lock()
        self.close_error = ""
        self.acknowledged = set()
        super().__init__(address, library)

    def get_request(self):
        client, address = super().get_request()
        return DesktopConnection(client, self.stopping), address

    def verify_request(self, request, client_address):
        return not self.stopping.is_set()

    def begin_shutdown(self):
        # Stop requesting more IDs and taking more images before waiting for a slow HTTP handler.
        with self.close_lock:
            if self.stopping.is_set():
                return
            if self.library is not None:
                self.library.creator_scan.cancel(closing=True)
                self.library.rebuild.cancel(closing=True)
                if self.program is not None:
                    self.program.cancel()
            self.stopping.set()

    def shutdown(self):
        self.begin_shutdown()
        super().shutdown()

    def workers(self):
        library = self.library
        return [worker for worker in (library.transfer.thread, *library.rebuild.threads, library.creator_scan.thread)
                if worker is not None and worker.ident is not None]

    def server_close(self):
        self.begin_shutdown()
        library = self.library
        if library is None:
            return super().server_close()
        try:
            super().server_close()  # ThreadingHTTPServer waits for our non-daemon handlers.
        finally:
            if self.program is not None:
                self.program.stop()
            for worker in self.workers():
                worker.join()
            # A second accepted request may finish after a failed first job. Report
            # every recent failure that no page has acknowledged displaying.
            transfer = library.transfer
            with transfer.lock:
                jobs = [*transfer.completed.values(), transfer.status]
            failures = []
            for job in jobs:
                if not job["id"] or job["id"] in self.acknowledged:
                    continue
                failed = [item for item in job["results"] if item["status"] in ("rejected", "unconfirmed")
                          or item["reason"] == "batch_rollback"]
                if job["error"] or failed:
                    if job["error"]:
                        failures.append(f"WHFM could not finish copying {job['file']} ({job['error']}).")
                    present = sum(item["status"] == "present" for item in job["results"])
                    failures.append(f"Copied {len(job['entry_ids'])} of {job['files_total']}. Already present: {present}. "
                                    "Check the destination before continuing.")
                    details = job["error_values"]
                    paths = dict.fromkeys(str(path) for source in (details, job)
                                          for field in ("unchecked", "kept", "repair_backups")
                                          for path in source.get(field, ()))
                    for path in paths:
                        failures.append(f"Check retained file or folder: {path}")
                    if details.get("path") and str(details["path"]) not in paths:
                        failures.append(f"Requested destination: {details['path']}")
                    if details.get("catalog_error"):
                        failures.append("The installation record could not be corrected. Check the library.")
                    for item in failed:
                        if item["status"] == "unconfirmed" or item["reason"] in ("batch_check", "batch_rollback"):
                            path = item["values"].get("path") or item["name"]
                            failures.append(f"Check {path} ({item['reason']}).")
                        else:
                            failures.append(f"Rejected {item['name']} ({item['reason']}).")
                        if item["values"].get("catalog_error"):
                            failures.append(f"Check the catalog for {item['values'].get('path') or item['name']}.")
            self.close_error = "\n".join(failures)


class GalleryCover(sharing.Package):
    """Local publication files. Recheck the target after conversion and at download."""

    def __init__(self, server, archive, kind, identifier):
        self.server = server
        self.kind, self.identifier = kind, identifier
        with server.library_lock:
            self.generation = server.archive_generation
            self.target = self.current_target(server.library, archive)
        super().__init__()
        self.filename = f"WHFM-Gallery-{identifier}.zip"

    def current_target(self, library, archive):
        if archive != str(library.archive) or self.generation != self.server.archive_generation:
            raise LibraryError("cover_library_changed")
        with library.db() as db:
            row = db.execute("""SELECT p.id, p.owned, MAX(v.version) AS version FROM packs p
                                LEFT JOIN pack_versions v ON p.id = v.pack_id
                                WHERE p.source_id = ? GROUP BY p.id""", (self.identifier,)).fetchone()
        if self.kind == "pack":
            if not row or not row["owned"] or row["version"] is None:
                raise LibraryError("pack_changed")
            return row["id"], row["version"]
        with self.server.gallery.lock:
            if row or self.identifier in self.server.gallery.items:
                raise LibraryError("invalid_request")
        if any(item["id"] == self.identifier for item in self.server.pack_updates.snapshot()["release"] or ()):
            raise LibraryError("invalid_request")

    def check_pictures(self, library, archive):
        with library.lock:
            if self.current_target(library, archive) != self.target:
                raise LibraryError("pack_changed")

    def prepare(self, data):
        try:
            picture = sharing.thumbnail(data)
            package.picture(picture)
        except (OSError, ValueError) as error:
            raise LibraryError("invalid_image") from error
        if len(picture) > gallery.MAX_THUMBNAIL:
            raise LibraryError("image_too_large")
        digest = sharing.digest(picture)
        manifest = {"format": 1, "kind": self.kind, "id": self.identifier, "thumbnail": digest}
        with sharing.storage_errors(), ZipFile(self.file, "w") as archive:
            archive.writestr(ZipInfo(self.identifier + ".webp"), picture)
            archive.writestr(ZipInfo("cover.json"), json.dumps(manifest).encode())
        self.preview["data_size"] = self.file.tell()
        return digest


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def end_headers(self):
        # No other page shows WHFM in a frame, where a click meant for that page would land on a button of WHFM.
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.send_header("X-Frame-Options", "DENY")
        super().end_headers()

    def respond(self, value, status=200):
        data = json.dumps(value).encode("ascii")  # with escapes, which also carry a half character from a foreign file
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
        except ConnectionError:
            self.close_connection = True
            if status < 400:
                raise

    def file(self, path, data):
        if data is None:
            return self.respond({"error": "not_found"}, 404)
        self.send_response(200)
        self.send_header("Content-Type", TYPES.get(path.suffix.lower(), "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def own_address(self):
        """Whether the request names this service's own address. A foreign page whose name was pointed at 127.0.0.1 (DNS
        rebinding) sends its own name as Host."""
        port = self.server.server_port
        hosts = [f"{name}{suffix}" for name in ("127.0.0.1", "localhost") for suffix in ((f":{port}", "") if port == 80 else (f":{port}",))]
        return self.headers.get("Host", "").lower() in hosts

    def check_upload(self, archive, length):
        if archive != str(self.server.library.archive):
            raise LibraryError("import_expired")
        if type(length) is not int or not 0 < length <= sharing.MAX_LARGE_PACKAGE:
            raise LibraryError("share_size")
        sharing.check_space(tempfile.gettempdir(), length)

    def preview_import(self, query, length, *, stream=None, gallery_item=None, gallery_session=None):
        archive = query["archive"][0]
        session = query.get("session", [None])[0]
        ticket = query.get("ticket", [None])[0]
        if not 0 < length <= sharing.MAX_LARGE_PACKAGE:
            raise LibraryError("share_size")
        key = archive, session
        cancelled = threading.Event()
        with self.server.check_lock:
            if archive != str(self.server.library.archive):
                raise LibraryError("import_expired")
            selection = None
            if ticket is not None:
                issued = self.server.upload_ticket
                if not issued or (archive, session, ticket, length) != issued[:4]:
                    raise LibraryError("import_expired")
                selection = issued[4]
            if session:
                if key in self.server.import_checks or self.server.cancelled_imports.get(key, 0) > time.monotonic():
                    raise LibraryError("import_expired")
                self.server.import_checks[key] = cancelled
            if ticket is not None or gallery_item is not None:
                self.server.upload_ticket = None
            self.server.preview_number += 1
            number = self.server.preview_number

        def check():
            if cancelled.is_set() or archive != str(self.server.library.archive) or number < self.server.accepted_preview:
                raise LibraryError("import_expired")
            if gallery_item is not None:
                if gallery_session is not None and gallery_session != self.server.gallery.session:
                    raise LibraryError("gallery_changed")

        try:
            if gallery_item is not None:
                check()
                stream = self.server.gallery.download(gallery_item, check)
                try:
                    return self.receive_import(query, length, check, number, stream=stream, gallery_item=gallery_item)
                except BaseException:
                    stream.close()
                    raise
            return self.receive_import(query, length, check, number, stream=stream, selection=selection)
        finally:
            with self.server.check_lock:
                self.server.import_checks.pop(key, None)

    def receive_import(self, query, length, check, number, *, stream=None, gallery_item=None, selection=None):
        source = self.rfile if stream is None else stream
        archive = query["archive"][0]
        session = query.get("session", [None])[0]
        if not 0 < length <= sharing.MAX_LARGE_PACKAGE:
            return self.refuse("share_size", 400)
        server = self.server

        def progress(count, total):
            server.import_progress = session, count, total

        with server.import_lock, sharing.storage_errors():
            check()
            if gallery_item is None:
                self.check_upload(archive, length)
            elif archive != str(server.library.archive):
                raise LibraryError("import_expired")
            check()
            # The OS removes this file when the last handle closes, even if the process is killed.
            raw = stream if gallery_item is not None else tempfile.TemporaryFile(prefix="whfm-import-")
            try:
                remaining = 0 if gallery_item is not None else length
                progress(0, length * 2)

                def read(size):
                    nonlocal remaining
                    check()
                    block = source.read(size)
                    if not block:
                        self.upload_remaining = 0
                        raise LibraryError("import_invalid")
                    remaining -= len(block)
                    if stream is None:
                        self.upload_remaining = remaining
                    progress(length - remaining, length * 2)
                    return block

                downloads = None
                if selection:
                    variants, downloads = package.pack_variants(raw, selection, read, check)
                    check()
                    if variants["choices"] or not variants["indices"]:
                        raw.close()
                        return self.respond({"variants": variants})
                else:
                    while remaining:
                        raw.write(read(min(remaining, sharing.CHUNK)))
                raw.flush()
                def checked(count, total):
                    progress(total + count, 2 * total)

                plan = importing.Import(server.library, archive, raw, checked, check=check, downloads=downloads,
                                        gallery_label=gallery_item.get("gallery_label") if gallery_item else None)
                if gallery_item is not None:
                    try:
                        check()
                        gallery.check_contents(gallery_item, plan.manifest)
                    except BaseException:
                        plan.close()
                        raise
                plan.session = session
                plan.progress = progress  # on confirmation start afresh with just the remaining writes
            except BaseException:
                raw.close()
                raise
            finally:
                server.import_progress = None
            key = uuid.uuid4().hex
            # Keep the last usable preview until the replacement response has been sent.
            try:
                check()
                if selection:
                    variants["entries"] = []
                    for entry in plan.manifest["entries"]:
                        meta = entry["metadata"]
                        variants["entries"].append({"digest": meta["digest"], "map": MAP_NAMES.resolve(meta), "map_id": meta["map_id"]})
                    plan.preview["variants"] = variants
                self.respond({"id": key, "changes": plan.changes, **plan.preview})
                with server.check_lock:
                    try:
                        check()
                    except LibraryError:
                        plan.close()
                        return  # The response was already sent when cancellation arrived.
                    server.clear_import()
                    server.accepted_preview = number
                    server.pending_import = (key, plan)
                    server.import_until = time.monotonic() + PREVIEW_SECONDS
            except BaseException:
                plan.close()
                raise

    def finish_import(self, route, body):
        with self.server.import_lock:
            pending = self.server.pending_import
            if (not pending or pending[0] != body.get("id") or pending[1].archive != body.get("archive")
                    or pending[1].archive != str(self.server.library.archive)):
                if route == "/api/import/apply" and body.get("operation_id") and body.get("copy_pack") is True:
                    from . import packs
                    return self.respond(packs.completed_copy(self.server.library, body))
                raise LibraryError("import_expired")
            try:
                if route == "/api/import/discard":
                    result = {}
                else:
                    if self.server.import_until <= time.monotonic():
                        raise LibraryError("import_expired")
                    choice = {key: body[key] for key in ("confirm_pack", "copy_pack", "restore_pack") if key in body}
                    if "operation_id" in body:
                        choice.update(operation_id=body["operation_id"], preview_id=pending[0])
                    result = pending[1].apply(**choice)
            finally:
                self.server.clear_import()
                self.server.import_progress = None
        self.respond(result)

    def share_export(self, route, body):
        """Keep one finished preview. The download is exactly those bytes, never a new export."""
        if route == "/api/export/progress":
            progress = self.server.export_progress
            if progress and progress[0] == body.get("session"):
                return self.respond({"count": progress[1], "total": progress[2]})
            return self.respond({})
        with self.server.export_lock:
            result = self.prepare_export(route, body)
        self.send_export(result)

    def send_export(self, result):
        try:
            self.respond(result)
        except BaseException:
            with self.server.export_lock:
                if self.server.export and self.server.export[0] == result.get("id"):
                    self.server.clear_export()
                if "url" in result:
                    pending = self.server.downloads.pop(result["url"].rsplit("/", 1)[1], None)
                    if pending:
                        pending[1].close()
            raise

    def prepare_export(self, route, body):
        library = self.server.library
        if route == "/api/export/status":
            from . import packs
            return packs.export_status(library, body)
        if route == "/api/export/preview":
            archive = body["archive"]
            if archive != str(library.archive):
                raise LibraryError("export_expired")
            session = body.get("session")
            self.server.clear_export(keep_images=bool(session) and (session, archive) == self.server.export_session)
            self.server.export_session = session, archive

            def progress(count, total):
                self.server.export_progress = session, count, total
            try:
                package = sharing.prepare(library, body.get("types"), archive, options=body.get("options"),
                                          selection=body.get("selection"), pack=body.get("pack"), operation_id=body.get("operation_id"),
                                          cache=self.server.export_cache, progress=progress)
            except BaseException:
                self.server.clear_export()
                raise
            finally:
                self.server.export_progress = None
            key = uuid.uuid4().hex
            self.server.export = (key, archive, package)
            self.server.export_until = time.monotonic() + PREVIEW_SECONDS
            operation = {"operation_id": body["operation_id"]} if package.project and package.project.operation else {}
            return {"id": key, **operation, **package.preview}
        pending = self.server.export
        if route == "/api/export/discard" and body.get("id") and body.get("archive") == str(library.archive):
            for key, (archive, package, _) in list(self.server.downloads.items()):
                if (archive == body["archive"] and getattr(package, "link_preview", None) == body["id"]
                        and getattr(package, "link_request", None) == body.get("link_request")):
                    del self.server.downloads[key]
                    package.close()
                    return {}
        if route == "/api/export/link" and body.get("operation_id") and (not pending or pending[0] != body.get("id")):
            return self.retry_pack_link(body)
        if (not pending or pending[0] != body.get("id") or pending[1] != str(library.archive)
                or body.get("archive") != pending[1]):
            raise LibraryError("export_expired")
        if route == "/api/export/discard":
            self.server.clear_export(keep_images=body.get("keepImages") is True)
            return {}
        package = pending[2]
        self.server.expire_downloads()
        if (route != "/api/export/link" or self.server.export_until <= time.monotonic()
                or not package.preview["items"] or body.get("without", 0) != len(package.preview["skipped"])
                or len(self.server.downloads) >= 4):
            raise LibraryError("export_expired")
        package.check_pictures(library, pending[1])
        if package.project:
            from . import packs
            if package.project.operation != packs.operation(body.get("operation_id")):
                raise LibraryError("pack_changed")
            package.project.commit(library, pending[1], pending[0])
            if package.project.operation:
                # A new preview may be confirming a previous, still unclaimed release.
                for key, (archive, held, _) in list(self.server.downloads.items()):
                    if archive == pending[1] and held.project and held.project.operation == package.project.operation:
                        del self.server.downloads[key]
                        held.close()
        self.server.export = None
        self.server.clear_export()
        package.link_preview = pending[0]
        package.link_request = body.get("link_request")
        return self.link(package, pending[1])

    def retry_pack_link(self, body):
        """A missing response can leave the link unclaimed, expired, or already consumed."""
        from . import packs
        server = self.server
        server.expire_downloads()
        saved, selection, info = packs.retry_download(server.library, body)
        for key, (archive, held, _) in list(server.downloads.items()):
            if (archive == body["archive"] and held.project and held.project.operation == saved["operation"]
                    and held.project.manifest == saved["manifest"]):
                if body.get("without", 0) != len(held.preview["skipped"]):
                    raise LibraryError("export_expired")
                # A late failure of the previous response may revoke only its old URL.
                held.check_pictures(server.library, archive)
                del server.downloads[key]
                held.link_preview = body["id"]
                held.link_request = body.get("link_request")
                return self.link(held, archive)
        if len(server.downloads) >= 4:
            raise LibraryError("export_expired")
        package = sharing.prepare(server.library, archive=body["archive"], pack=info, selection=selection,
                                  options=json.loads(saved["options"]))
        try:
            if (package.project.manifest != saved["manifest"] or body.get("without", 0) != len(package.preview["skipped"])):
                raise LibraryError("export_expired")
            package.project.operation = saved["operation"]
            package.link_preview = body["id"]
            package.link_request = body.get("link_request")
            packs.retry_download(server.library, body)  # may have changed during a long film export
            return self.link(package, body["archive"])
        except BaseException:
            package.close()
            raise

    def link(self, package, archive):
        result = {}
        if package.project:
            result.update(pack_id=package.project.local, filename=package.filename, version=package.preview["pack"]["version"])
        key = uuid.uuid4().hex
        self.server.downloads[key] = (archive, package, time.monotonic() + 60)
        return {"url": "/api/export/download/" + key, **result}

    def download_export(self, key):
        with self.server.export_lock:
            self.server.expire_downloads()
            pending = self.server.downloads.get(key)
            if not pending or pending[0] != str(self.server.library.archive):
                raise LibraryError("export_expired")
            archive, package, _ = self.server.downloads.pop(key)
        try:
            package.check_pictures(self.server.library, archive)
            package.file.seek(0)
            self.send_zip(package.file, package.filename, package.preview["data_size"])
        finally:
            package.close()

    def send_zip(self, stream, filename, size):
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        name = f'filename="{filename}"' if filename.isascii() else f"filename=\"WHFM.zip\"; filename*=UTF-8''{quote(filename)}"
        self.send_header("Content-Disposition", "attachment; " + name)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            shutil.copyfileobj(stream, self.wfile, length=sharing.CHUNK)
        except OSError:
            self.close_connection = True  # a cancelled download cannot receive a second HTTP response

    def export_image(self, path):
        with self.server.export_lock:
            key, _, name = path.removeprefix("/api/export/image/").partition("/")
            pending = self.server.export
            if not pending or key != pending[0] or pending[1] != str(self.server.library.archive):
                raise LibraryError("export_expired")
            pending[2].check_pictures(self.server.library, pending[1])
            data = pending[2].image(name)
            if data:
                self.server.export_until = time.monotonic() + PREVIEW_SECONDS
        if not data:
            raise LibraryError("image_missing")
        self.send_response(200)
        self.send_header("Content-Type", "image/webp")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self.own_address():
            return self.respond({"error": "origin"}, 403)
        url = urlsplit(self.path)
        try:
            if url.path.startswith("/api/export/download/"):
                return self.download_export(url.path.removeprefix("/api/export/download/"))
            if url.path.startswith("/api/export/image/"):
                return self.export_image(url.path)
            library = self.server.library
            if url.path == "/api/health":
                return self.respond({"app": "WHFM", "version": __version__, "state_dir": str(library.state_dir)})
            if url.path == "/api/updates":
                return self.respond({**self.server.updates.snapshot(), "service": library.service})
            if url.path == "/api/program":
                program = self.server.program
                return self.respond(program.snapshot() if program else {"phase": "off"})
            if url.path == "/api/gallery/status":
                status = self.server.pack_updates.snapshot()
                items = status.pop("release") or []
                return self.respond({**status, "service": library.service, "items": items, "gallery_on_open": self.server.gallery.on_open})
            if url.path.startswith("/api/gallery/image/"):
                query = parse_qs(url.query)
                identifier = url.path.rsplit("/", 1)[1]
                data = self.server.gallery.thumbnail(identifier, query.get("revision", [""])[0], query.get("session", [""])[0])
                return self.file(Path("thumbnail.webp"), data)
            if url.path == "/api/creators/status":
                return self.respond(library.creator_scan.snapshot())
            if url.path == "/api/screenshots/status":
                return self.respond(library.rebuild.snapshot())
            if url.path == "/api/transfer/status":
                job = parse_qs(url.query).get("id", [None])[0]
                status = library.transfer.snapshot(job)
                if status is None:
                    return self.respond({"error": "operation_failed"}, 404)
                return self.respond(status)
            if url.path in ("/api/state", "/api/rules"):
                with self.server.library_lock:
                    if url.path == "/api/state":
                        result = library.state()
                    else:
                        query = parse_qs(url.query)
                        result = {"rules": library.rules(*(query.get(name, [None])[0] for name in ("entry", "source")))}
                return self.respond(result)
            if url.path.startswith(("/api/image/", "/api/folder-image/")):
                key = url.path.rsplit("/", 1)[1]
                with self.server.library_lock:
                    if url.path.startswith("/api/folder-image/"):
                        path = library.folder_image_path(key)
                    else:
                        query = parse_qs(url.query)
                        size = "480" if query.get("thumbnail") == ["1"] else query.get("size", ["gr"])[0]
                        if size not in ("gr", "960", "480"):
                            raise LibraryError("image_missing")
                        path = library.screenshot_path(key, size)
                    data = path.read_bytes() if path.is_file() else None
                return self.file(path, data)
            path = (WEB_ROOT / (url.path.lstrip("/") or "index.html")).resolve()
            self.file(path, path.read_bytes() if path.is_relative_to(WEB_ROOT) and path.is_file() else None)
        except ConnectionError:
            self.close_connection = True
        except LibraryError as error:
            self.respond({"error": error.code, "values": error.values}, 400)
        except OSError:
            self.respond({"error": "file_access"}, 400)
        except Exception:  # a locked or damaged database, for example
            self.respond({"error": "operation_failed"}, 500)

    def refuse(self, error, status):
        """Read what was sent, up to MAX_JSON, and answer; Windows cuts a connection with unread data before the answer arrives."""
        try:
            self.rfile.read(max(0, min(int(self.headers.get("Content-Length", "0")), MAX_JSON)))
        except ValueError:
            pass
        self.respond({"error": error}, status)

    def program_update(self, action, body):
        """The page says that an update is wanted and in which language to ask, nothing else. See program_update.py."""
        program = self.server.program
        if program is None or action not in ("start", "cancel", "restart"):
            return self.respond({"error": "not_found"}, 404)
        if action == "restart":
            answer = program.accept_restart()
            try:
                return self.respond(answer)
            finally:
                self.server.begin_shutdown()
        if action == "start":
            program.start(body.get("language"))
        else:
            program.cancel()
        self.respond(program.snapshot())

    def gallery_cover(self, query, data):
        values = parse_qs(query, keep_blank_values=True)
        if set(values) != {"archive", "kind", "id"} or any(len(parts) != 1 for parts in values.values()):
            raise LibraryError("invalid_request")
        archive, kind, identifier = values["archive"][0], values["kind"][0], values["id"][0]
        if kind not in ("collection", "pack") or not gallery.ITEM_ID.fullmatch(identifier):
            raise LibraryError("invalid_request")
        cover = GalleryCover(self.server, archive, kind, identifier)
        try:
            digest = cover.prepare(data)
            with self.server.export_lock:
                self.server.expire_downloads()
                if len(self.server.downloads) >= 4:
                    raise LibraryError("export_expired")
                cover.check_pictures(self.server.library, archive)
                result = self.link(cover, archive)
        except BaseException:
            cover.close()
            raise
        self.send_export({**result, "filename": cover.filename, "sha256": digest})

    def save_cover(self, values, data=None):
        """Decode outside the library lock. A switch of library or a deleted folder cancels the edit."""
        if not isinstance(values, dict):
            raise LibraryError("invalid_request")
        library = self.server.library
        folder_id, name = values["folder_id"], values["name"]
        shot_id = values["shot_id"] if data is None else None
        with self.server.library_lock:
            if values["archive"] != str(library.archive):
                raise LibraryError("cover_library_changed")
            if data is None:
                data = library.folder_screenshot(folder_id, shot_id)
        cover = library.convert_folder_cover(data)
        with self.server.library_lock:
            if values["archive"] != str(library.archive):
                raise LibraryError("cover_library_changed")
            library.check_folder(folder_id, values["previous"])
            result = library.edit_folder(folder_id, name, values.get("description", ""), values.get("color", ""),
                                         cover=cover, shot_id=shot_id, games=values.get("games"))
        self.respond(result)

    def do_POST(self):
        # Same-origin JSON keeps unrelated browser pages from issuing file actions.
        origin = self.headers.get("Origin")
        if not self.own_address() or origin and origin != "http://" + self.headers.get("Host", ""):
            return self.refuse("origin", 403)
        # Images and import packages come as their own bytes, everything else as JSON; another page can send neither without
        # the browser asking this service first, which it does not answer.
        url = urlsplit(self.path)
        folder_upload = url.path == "/api/folder/upload"
        gallery_upload = url.path == "/api/gallery/cover"
        importing_data = url.path == "/api/import/preview"
        upload = folder_upload or gallery_upload or url.path == "/api/screenshot/upload" or importing_data
        if self.headers.get_content_type() != ("application/octet-stream" if upload else "application/json"):
            return self.refuse("invalid_request", 400)
        privacy_hold = None
        paused_checks = []
        if url.path == "/api/creators/scan":
            generation = self.server.library.creator_scan.prepare()
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if importing_data:
                self.upload_remaining = max(0, length)
                try:
                    return self.preview_import(parse_qs(url.query), length)
                except LibraryError:
                    # A rejected ticket can leave the entire body unread. Windows can reset the
                    # connection before the error arrives. Never read a second time after validation.
                    if self.upload_remaining:
                        self.rfile.read(min(self.upload_remaining, MAX_JSON))
                    raise
            if length < 0 or length > (MAX_IMAGE if upload else MAX_JSON):
                raise LibraryError("image_too_large" if upload else "invalid_request")
            data = self.rfile.read(length)
            if len(data) != length:
                raise LibraryError("invalid_request")
            if gallery_upload:
                return self.gallery_cover(url.query, data)
            if folder_upload:
                # The image goes as bytes and the short edit form as one JSON field in the query.
                values = json.loads(parse_qs(url.query)["edit"][0])
                return self.save_cover(values, data)
            if upload:
                query = parse_qs(url.query)
                library, entry_id, filename = self.server.library, query["entry_id"][0], query.get("filename", [""])[0]

                def same_library():
                    if query.get("archive", [None])[0] != str(library.archive):
                        raise LibraryError("upload_library_changed")
                conversions = self.server.conversions
                with self.server.library_lock:
                    same_library()
                    archived_at = query["archived_at"][0]
                    large_size = library.screenshot_upload(entry_id, archived_at)
                    with conversions:
                        self.server.converting += 1
                try:
                    # Decoding and encoding a large photo takes seconds; meanwhile the rest of WHFM keeps answering.
                    converted = library.convert_screenshot(data, large_size)
                    with self.server.library_lock:
                        same_library()
                        result = library.store_screenshot(entry_id, filename, data, converted, large_size, archived_at)
                finally:
                    with conversions:
                        self.server.converting -= 1
                        conversions.notify_all()
                return self.respond(result)
            body = json.loads(data)
            if not isinstance(body, dict):
                raise LibraryError("invalid_request")
            if url.path == "/api/transfer/ack":
                server = self.server
                if body.get("archive") != str(server.library.archive) or not isinstance(body.get("id"), str):
                    raise LibraryError("invalid_request")
                if isinstance(server, DesktopServer):
                    transfer = server.library.transfer
                    with transfer.lock:
                        job = transfer.status if body["id"] == transfer.status["id"] else transfer.completed.get(body["id"])
                        if job and not job["running"]:
                            server.acknowledged.intersection_update(transfer.completed.keys() | {transfer.status["id"]})
                            server.acknowledged.add(job["id"])
                return self.respond({})
            if url.path.startswith("/api/program/"):
                return self.program_update(url.path.removeprefix("/api/program/"), body)
            operation = None
            if url.path in ("/api/creators/scan", "/api/creators/cancel", "/api/settings"):
                operation = body.get("operation_id")
                if operation is not None and (not isinstance(operation, str) or not 1 <= len(operation) <= 64):
                    raise LibraryError("invalid_request")
            if url.path in ("/api/creators/scan", "/api/creators/cancel"):
                if body.get("archive") != str(self.server.library.archive):
                    raise LibraryError("library_changed")
                if not operation or not operation.strip() or operation != operation.strip():
                    raise LibraryError("invalid_request")
                if url.path == "/api/creators/scan":
                    epoch = body.get("operation_epoch")
                    if type(epoch) is not int or epoch < 0:
                        raise LibraryError("invalid_request")
            if body.get("archive") == str(self.server.library.archive):
                if url.path == "/api/settings":
                    # A queued disable must stop requests even while a file operation owns the library.
                    for key, checker in self.server.update_checks.items():
                        if body.get(key) is False:
                            checker.pause_for_disable()
                            paused_checks.append(checker)
                if url.path == "/api/settings" and body.get("never_lookup") is True:
                    # Block even a newly queued scan until the saved setting is known.
                    privacy_hold = self.server.library.creator_scan
                    privacy_hold.cancel(hold_privacy=True, operation_id=operation)
                elif url.path == "/api/creators/cancel":
                    self.server.library.creator_scan.cancel(operation_id=operation)
            if url.path in ("/api/gallery/list", "/api/gallery/preview", "/api/gallery/detail"):
                if body.get("archive") != str(self.server.library.archive):
                    raise LibraryError("library_changed")
                if url.path == "/api/gallery/detail":
                    result = self.server.gallery.detail(body["id"], body["sha256"], body.get("gallery_session"))
                    if body["archive"] != str(self.server.library.archive):
                        raise LibraryError("library_changed")
                    return self.respond(result)
                if url.path == "/api/gallery/list":
                    automatic = body.get("automatic", False)
                    connect = body.get("connect", False)
                    if type(automatic) is not bool or type(connect) is not bool or automatic == connect:
                        raise LibraryError("invalid_request")
                    with self.server.library_lock:
                        if body["archive"] != str(self.server.library.archive):
                            raise LibraryError("library_changed")
                        generation = self.server.gallery.generation
                    return self.respond(self.server.gallery.visit(generation, automatic=automatic, pack_updates=self.server.pack_updates))
                if not isinstance(body.get("session"), str) or not body["session"]:
                    raise LibraryError("invalid_request")
                updates_list = self.server.pack_updates.snapshot()["release"]
                item = self.server.gallery.item(body["id"], body["sha256"], body.get("gallery_session"), updates_list)
                query = {"archive": [body["archive"]], "session": [body["session"]]}
                return self.preview_import(query, item["size"], gallery_item=item, gallery_session=body.get("gallery_session"))
            if url.path == "/api/import/check":
                session = body.get("session")
                if isinstance(session, str) and session:
                    key = body.get("archive"), session
                    with self.server.check_lock:
                        if key[0] != str(self.server.library.archive) or self.server.cancelled_imports.get(key, 0) > time.monotonic():
                            raise LibraryError("import_expired")
                        self.server.preview_number += 1
                        number = self.server.preview_number
                    self.check_upload(key[0], body.get("size"))
                    selection = package.variant_selection(body["variants"], body["size"]) if "variants" in body else None
                    with self.server.check_lock:
                        if (number != self.server.preview_number or key[0] != str(self.server.library.archive)
                                or self.server.cancelled_imports.get(key, 0) > time.monotonic()):
                            raise LibraryError("import_expired")
                        ticket = uuid.uuid4().hex
                        self.server.upload_ticket = body["archive"], session, ticket, body["size"], selection
                    return self.respond({"ticket":ticket})
                self.check_upload(body.get("archive"), body.get("size"))
                return self.respond({})
            if url.path == "/api/import/copy-status":
                from . import packs
                return self.respond(packs.copy_status(self.server.library, body))
            if url.path == "/api/import/cancel":
                key = body.get("archive"), body.get("session")
                if not all(isinstance(part, str) and part for part in key):
                    raise LibraryError("import_expired")
                self.server.cancel_imports(*key)
                return self.respond({})
            if url.path == "/api/import/progress":
                progress = self.server.import_progress
                percent = round(100 * progress[1] / progress[2]) if progress and progress[2] and progress[0] == body.get("session") else None
                return self.respond({"percent": percent})
            if url.path in ("/api/import/apply", "/api/import/discard"):
                return self.finish_import(url.path, body)
            if url.path.startswith("/api/export/"):
                return self.share_export(url.path, body)
            if url.path == "/api/folder/edit" and "shot_id" in body:
                if not isinstance(body["shot_id"], str) or "remove_cover" in body:
                    raise LibraryError("invalid_request")
                return self.save_cover(body)
            if url.path == "/api/settings" and "archive_root" in body and self.server.library.switches_archive(body["archive_root"]):
                with self.server.conversions:  # outside the lock: the screenshots being converted finish first
                    self.server.conversions.wait_for(lambda: self.server.converting == 0, timeout=120)
            with self.server.library_lock:
                library = self.server.library
                route = url.path
                status = 200
                # Every request names the library its page shows. After a switch in another window an old page changes nothing;
                # its IDs can exist here too, because a copied library has the same ones.
                if body.get("archive") != str(library.archive):
                    raise LibraryError(OTHER_LIBRARY.get(route, "library_changed"))
                if route == "/api/scan":
                    result = library.scan()
                elif route == "/api/updates/check":
                    target, trigger = body.get("target"), body.get("trigger")
                    if target not in ("program", "packs") or trigger not in ("manual", "open"):
                        raise LibraryError("invalid_request")
                    checker = self.server.pack_updates if target == "packs" else self.server.updates
                    checker.start_if_due(trigger)
                    result = {}
                elif route == "/api/settings":
                    if body.get("never_lookup") is False:
                        # A delayed permission from another tab must not undo a newer block.
                        scan = library.creator_scan.snapshot()
                        if (body.get("service") != library.service or type(body.get("operation_epoch")) is not int
                                or body["operation_epoch"] != scan["operation_epoch"]):
                            raise LibraryError("creator_cancelled")
                    checks = self.server.update_checks
                    for key, checker in checks.items():
                        if body.get(key) is True and (body.get("service") != library.service or
                                                      not checker.can_enable(body.get(key + "_epoch"))):
                            raise LibraryError("update_changed", service=library.service, epoch=checker.snapshot()["epoch"])
                    if body.get("gallery_on_open") is False:
                        self.server.gallery.configure(False)
                    try:
                        result = library.save_settings(body)
                    finally:
                        if "gallery_on_open" in body:
                            self.server.gallery.configure(library.config["gallery_on_open"])
                        for key, checker in checks.items():
                            if key in body:
                                checker.configure(library.config[key])
                                if body[key] is True and library.config[key] is True:
                                    checker.start_if_due()
                    for key, checker in checks.items():
                        if key in body:
                            result[key + "_epoch"] = checker.snapshot()["epoch"]
                    if body["archive"] != str(library.archive):
                        self.server.archive_generation += 1
                        self.server.gallery.reset()
                        self.server.cancel_imports(body["archive"])
                elif route == "/api/pack/remove":
                    from . import packs
                    result = packs.remove(library, body.get("id"), body.get("version"))
                elif route == "/api/archive":
                    result = library.archive_sources(body["source_ids"])
                elif route == "/api/archive/cleanup":
                    result = library.retry_padding(body["entry_id"], body["plain"])
                elif route == "/api/entry/rating":
                    if not isinstance(body.get("archived_at"), str):
                        raise LibraryError("invalid_request")
                    result = library.rate_entry(body["entry_id"], body["rating"], body["archived_at"])
                elif route == "/api/entry":
                    if not isinstance(body.get("archived_at"), str) or set(body["values"]) - set(body["previous"]):
                        raise LibraryError("invalid_request")
                    result = library.edit_entry(body["entry_id"], body["values"], body["previous"], body["archived_at"])
                elif route == "/api/install":
                    result = library.install(body["entry_id"], body.get("target"), body.get("over_limit") is True, body)
                elif route in ("/api/install/batch", "/api/install/batch/check"):
                    if route.endswith("/check"):
                        result = library.preview_install_batch(body["entry_ids"], body.get("target"), body)
                    else:
                        result = library.install_batch(body["entry_ids"], body.get("target"), body.get("over_limit", []), body)
                elif route == "/api/mcc/delete/check":
                    result = library.unarchived(body["source_ids"])
                elif route == "/api/mcc/delete-empty":
                    result = library.delete_empty_files(body["files"])
                elif route == "/api/mcc/delete-archived":
                    result = library.delete_archived_files(body["source_ids"])
                elif route == "/api/mcc/delete":
                    library.check_confirmed(body["source_ids"], body["unarchived"])
                    result = library.delete_mcc_files(body["source_ids"], saved=set(body["source_ids"]) - set(body["unarchived"]))
                elif route == "/api/screenshots/rebuild":
                    result = library.start_rebuild()
                elif route == "/api/screenshots/cancel":
                    result = library.cancel_rebuild()
                elif route == "/api/screenshot/order":
                    result = library.order_screenshots(body["entry_id"], body["shot_ids"])
                elif route == "/api/screenshot/remove":
                    result = library.remove_screenshot(body["entry_id"], body["shot_id"])
                elif route == "/api/creators/scan":
                    if body.get("service") != library.service:
                        raise LibraryError("creator_cancelled")
                    result = library.start_creator_scan(body.get("all") is True, generation=generation,
                                                        operation_id=operation, operation_epoch=body["operation_epoch"])
                elif route == "/api/creators/cancel":
                    # The cancellation already ran before waiting for the library lock.
                    result = library.state()
                elif route == "/api/folder/create":
                    result = library.create_folder(body["kind"], body["name"], body.get("description", ""), body.get("color", ""), games=body.get("games"))
                elif route == "/api/folder/edit":
                    if "remove_cover" in body and type(body["remove_cover"]) is not bool:
                        raise LibraryError("invalid_request")
                    change = {"cover": None} if body.get("remove_cover") else {}
                    library.check_folder(body["folder_id"], body["previous"])
                    result = library.edit_folder(body["folder_id"], body["name"], body.get("description", ""), body.get("color", ""), games=body.get("games"), **change)
                elif route == "/api/folder/delete":
                    library.check_same("folders", {body["folder_id"]: body["revision"]})
                    result = library.delete_folder(body["folder_id"])
                elif route == "/api/folder/move":
                    result = library.move_to_folder(body["entry_ids"], body.get("folder_id"))
                elif route == "/api/label/edit":
                    if "revision" in body:
                        library.check_same("labels", {body["label_id"]: body["revision"]}, "edit_changed")
                    if "name" in body:
                        library.check_label(body["label_id"], body["previous"])
                    result = library.edit_label(body["label_id"], body.get("name"), as_list=body.get("as_list"))
                elif route == "/api/label/delete":
                    library.check_same("labels", {body["label_id"]: body["revision"]})
                    result = library.delete_label(body["label_id"])
                elif route == "/api/versions":
                    if body["operation"] == "dissolve":
                        library.check_same("version_groups", {body["group_id"]: body["revision"]}, "version_changed")
                    elif body["operation"] == "remove":
                        library.check_same("members", {body["entry_id"]: body["revision"]}, "version_changed")
                    elif body["operation"] == "assign" and body.get("previous"):  # leaving a group loses the same as being removed
                        library.check_same("members", {key: body["revisions"][key] for key in body["previous"]}, "version_changed")
                    result = library.change_versions(**body)
                elif route == "/api/label/assign":
                    result = library.label_entries(body["entry_ids"], body.get("add", []), body.get("remove", []), body.get("name", ""), as_list=body.get("as_list", False))
                elif route == "/api/list/plan":
                    library.check_roots(body, "mcc")
                    result = library.plan_list(body["label_id"], body["profile"], body.get("from_id"))
                elif route == "/api/list/apply":
                    library.check_roots(body, "mcc")
                    result = library.apply_list(body["label_id"], body["profile"], body.get("from_id"), body["token"])
                elif route == "/api/entry/delete":
                    try:
                        confirmed = library.check_shown(body["entry_ids"], body["revisions"])
                        result = library.delete_entries(body["entry_ids"], confirmed=confirmed)
                    except LibraryError as error:
                        if error.code == "delete_changed":
                            library.refresh_delete_question(body["entry_ids"])
                        raise
                elif route == "/api/reveal":
                    if "entry_id" in body:
                        result = library.reveal_entry(body["entry_id"])
                    else:
                        result = library.reveal(body["path"])
                else:
                    result, status = {"error": "not_found"}, 404
            while paused_checks:
                paused_checks.pop().finish_disable()
            if privacy_hold is not None:
                privacy_hold.finish_privacy_change()
                privacy_hold = None
            self.respond(result, status)
        except ConnectionError:
            self.close_connection = True
        except LibraryError as error:
            self.respond({"error": error.code, "values": error.values}, 400)
        except (KeyError, ValueError, TypeError):
            self.respond({"error": "invalid_request"}, 400)
        except OSError:
            self.respond({"error": "file_access"}, 400)
        except Exception:
            self.respond({"error": "operation_failed"}, 500)
        finally:
            for checker in paused_checks:
                checker.finish_disable()
            if privacy_hold is not None:
                privacy_hold.finish_privacy_change()
