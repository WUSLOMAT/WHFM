"""Check the official WHFM program releases when the user has opted in."""

from contextvars import ContextVar
import json
from http.client import HTTPException
import re
import threading
import time
from time import time as wall_time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import __version__


# Set to None in a build without program update checks. The gallery has its own source.
RELEASE_REPOSITORY = "WUSLOMAT/WHFM"
CHECK_INTERVAL = 24 * 60 * 60
RETRY_INTERVAL = 60 * 60
TAB_INTERVAL = 10 * 60
MANUAL_INTERVAL = 5
MAX_RESPONSE = 512 * 1024
MAX_DOWNLOAD = 256 * 1024 ** 2
VERSION_TAG = re.compile(r"v?(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})")

# A worker may lose consent between preparing the request and a connection or redirect.
request_allowed = ContextVar("request_allowed", default=lambda: None)


class NoRedirects(HTTPRedirectHandler):
    def https_request(self, req):
        request_allowed.get()()
        return req

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def version_parts(tag):
    match = VERSION_TAG.fullmatch(tag) if isinstance(tag, str) else None
    return tuple(map(int, match.groups())) if match else None


def program_zip_size(repository, tag, assets):
    """Offer the size only. The desktop launcher rechecks the release before downloading."""
    if not isinstance(assets, list):
        return None
    name = f"WHFM-{tag.removeprefix('v')}.zip"
    matches = [item for item in assets if isinstance(item, dict) and item.get("name") == name]
    if len(matches) != 1:
        return None
    asset = matches[0]
    url = f"https://github.com/{repository}/releases/download/{tag}/{name}"
    size, digest = asset.get("size"), asset.get("digest")
    if (asset.get("state") != "uploaded" or asset.get("browser_download_url") != url
            or type(size) is not int or not 0 < size <= MAX_DOWNLOAD
            or not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest)):
        return None
    return size


def latest_release(repository):
    request = Request(f"https://api.github.com/repos/{repository}/releases/latest", headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "WHFM",
        "X-GitHub-Api-Version": "2026-03-10",
    })
    try:
        opener = build_opener(NoRedirects)
        request_allowed.get()()
        with opener.open(request, timeout=8) as response:
            data = response.read(MAX_RESPONSE + 1)
    except HTTPError as error:
        error.close()
        raise
    release = json.loads(data) if len(data) <= MAX_RESPONSE else None
    if not isinstance(release, dict) or release.get("draft") is not False or release.get("prerelease") is not False:
        raise ValueError("Invalid stable release response")
    tag = release.get("tag_name")
    version = version_parts(tag)
    if version is None:
        raise ValueError("Invalid release version")
    if version <= version_parts(__version__):
        return None
    result = {"version": tag.removeprefix("v"), "url": f"https://github.com/{repository}/releases/tag/{tag}"}
    size = program_zip_size(repository, tag, release.get("assets"))
    if size is not None:
        result["download_size"] = size
    return result


class UpdateCheck:
    def __init__(self, repository, preference, fetch=None):
        self.repository = repository
        self.fetch = fetch or latest_release
        self.lock = threading.Lock()
        self.preference = preference
        self.generation = 0
        self.started = self.completed = 0
        self.disabling = 0
        self.running = False
        self.next_check = 0
        self.next_wall = 0
        self.checked_at = self.attempted_at = self.attempted_tick = None
        self.failed = False
        self.manual_after = 0
        self.status = "waiting"
        self.release = None

    def configure(self, preference):
        with self.lock:
            if preference != self.preference:
                self.preference = preference
                self.generation += 1
                self.next_check = self.next_wall = 0
                self.checked_at = self.attempted_at = self.attempted_tick = None
                self.failed = False
                self.status = "waiting"
                self.release = None

    def pause_for_disable(self):
        """Stop the worker before saving, keeping the confirmed preference and its schedule until the write succeeds."""
        with self.lock:
            self.disabling += 1
            self.generation += 1
            tick, now = time.monotonic(), wall_time()
            if self.preference is True and (self.next_check <= tick or self.next_wall <= now):
                self.next_check = tick + RETRY_INTERVAL
                self.next_wall = now + RETRY_INTERVAL

    def finish_disable(self):
        with self.lock:
            self.disabling -= 1
            if not self.disabling and self.preference is True and self.status == "waiting":
                self.status = "unavailable"

    def can_enable(self, epoch):
        with self.lock:
            return not self.disabling and type(epoch) is int and epoch == self.generation

    def snapshot(self):
        with self.lock:
            status = self.status if self.preference is True else "offline"
            result = {"configured": self.repository is not None, "preference": self.preference,
                      "status": status, "release": self.release, "epoch": self.generation}
            if self.preference is True:
                result.update(checked_at=self.checked_at, running=self.running, failed=self.failed,
                              retry_after=max(0, self.manual_after - time.monotonic()))
            return result

    def begin_manual_check(self):
        """Share an explicit gallery visit only with the current opt-in."""
        with self.lock:
            if self.preference is True and not self.disabling:
                self.started += 1
                return self.generation, self.started

    def finish_check(self, ticket, release, *, failed=False):
        """Ignore obsolete results. Reject a visit only if it contradicts a newer catalog."""
        with self.lock:
            generation, order = ticket
            if generation != self.generation:
                return True  # An explicit visit is still allowed, but cannot update the comparison.
            if order <= self.completed:
                return self.release == release
            if not failed:
                self.completed = order
                self.release = release
                self.status = "available" if release else "current"
            self.schedule(failed)
            return True

    def schedule(self, failed):
        # A monotonic clock can stop during sleep. Wall time alone can jump backwards.
        self.attempted_tick, self.attempted_at = time.monotonic(), wall_time()
        self.failed = failed
        if not failed:
            self.checked_at = self.attempted_at
        elif not self.release:
            self.status = "unavailable"
        interval = RETRY_INTERVAL if failed else CHECK_INTERVAL
        self.next_check = self.attempted_tick + interval
        self.next_wall = self.attempted_at + interval

    def start_if_due(self, trigger="timer"):
        with self.lock:
            if not self.repository or self.preference is not True or self.disabling or self.running:
                return
            tick, now = time.monotonic(), wall_time()
            if trigger in ("manual", "open"):
                if tick < self.manual_after:
                    return
                if trigger == "open" and self.attempted_at is not None:
                    age = max(tick - self.attempted_tick, now - self.attempted_at)
                    if age <= TAB_INTERVAL:
                        return
                self.manual_after = tick + MANUAL_INTERVAL
            elif tick < self.next_check and now < self.next_wall:
                return
            self.started += 1
            worker = threading.Thread(target=self.check, args=(self.generation, self.started), daemon=True, name="whfm-update")
            self.running = True
            try:
                worker.start()
            except RuntimeError:
                self.running = False
                self.schedule(failed=True)

    def check(self, generation, order):
        def verify_consent():
            with self.lock:
                if generation != self.generation or order <= self.completed or self.preference is not True:
                    raise OSError("Update check cancelled")

        context = request_allowed.set(verify_consent)
        try:
            with self.lock:
                if generation != self.generation or order <= self.completed:
                    return
            try:
                release = self.fetch(self.repository)
            except (OSError, HTTPException, ValueError, RecursionError):
                self.finish_check((generation, order), None, failed=True)
            else:
                self.finish_check((generation, order), release)
        finally:
            request_allowed.reset(context)
            with self.lock:
                self.running = False
