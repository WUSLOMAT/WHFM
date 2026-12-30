"""Creator gamertags from PlayerDB, looked up only when the user asks for it."""

from contextlib import closing
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import math
import os
import sqlite3
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPHandler, HTTPSHandler, Request, build_opener

from . import __version__

# WHFM_PLAYERDB_URL lets tests point the lookup at a local stand-in.
PLAYERDB_URL = os.environ.get("WHFM_PLAYERDB_URL", "https://playerdb.co/api/player/xbox/")
USER_AGENT = f"WHFM/{__version__} (Wuslo's Halo File Manager; local map library)"
# A run (started by the user) continues by itself: after a 429 it waits Retry-After + 1 s
# (DEFAULT_PAUSE + 1 s without one) and asks the same XUID again. A 429 right after such a
# pause doubles the wait up to MAX_PAUSE, never below what PlayerDB asked for. After
# PAUSE_LIMIT pauses in a row without an answer, or after TIME_LIMIT seconds, the run stops.
# A network or server error is asked once more after RETRY_DELAY seconds.
DEFAULT_PAUSE = 30
MAX_PAUSE = 120
PAUSE_LIMIT = 3
RETRY_DELAY = 5
TIME_LIMIT = 600


def now():
    return datetime.now(timezone.utc).isoformat()


def playerdb_url(xuid):
    return PLAYERDB_URL + str(int(xuid, 16))


def playerdb_result(status, body, xuid):
    """Classify one answer as ("found", name), ("not_found", "") or ("error", detail).

    Only an explicit not-found answer counts as confirmed; anything unclear is an error,
    so a passing outage never turns a real player into "unknown". Observed on 2026-09-27:
    found = HTTP 200 "player.found", unknown account = HTTP 400 "xbox.not_found",
    throttled = HTTP 429 "xbox.rate_limited" with Retry-After.
    """
    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        return "error", f"http_{status}_unreadable"
    if not isinstance(data, dict):
        return "error", f"http_{status}_unreadable"
    code = str(data.get("code", ""))
    if status == 200 and data.get("success") is True:
        player = (data.get("data") or {}).get("player") or {}
        name = player.get("username")
        if str(player.get("id", "")) != str(int(xuid, 16)):
            return "error", "id_mismatch"
        if isinstance(name, str) and name.strip():
            return "found", name.strip()
        return "error", "no_username"
    if 400 <= status < 500 and code.rsplit(".", 1)[-1] == "not_found":
        return "not_found", ""
    return "error", f"http_{status}" + (f"_{code}" if code else "")


def retry_after(value):
    if not value:
        return None
    try:
        return max(0, int(value))
    except ValueError:
        try:
            return max(0, round((parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds()))
        except (TypeError, ValueError):
            return None


class LookupCancelled(Exception):
    pass


def urlopen(request, timeout=8, *, dispatch=None):
    """Keep the usual urllib transport, including proxy and TLS handling.

    Check again when writing the request, after connection setup and on any
    redirects. Neither the connection nor the response holds the scan lock.
    """
    class GuardedHandler:
        def do_open(self, connection, req, **options):
            class Connection(connection):
                def send(self, data):
                    if self.sock is None and self.auto_open:
                        self.connect()
                    send = super().send
                    if dispatch is None:
                        return send(data)
                    return dispatch(send, data)

            return super().do_open(Connection, req, **options)

    class HTTP(GuardedHandler, HTTPHandler):
        pass

    class HTTPS(GuardedHandler, HTTPSHandler):
        pass

    return build_opener(HTTP(), HTTPS()).open(request, timeout=timeout)


def query_playerdb(xuid, timeout=8, *, begin=None, dispatch=None):
    """One request. Returns (result, value); result "rate_limited" carries Retry-After seconds or None."""
    request = Request(playerdb_url(xuid), headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        if begin is not None and not begin():
            return "cancelled", None
        with urlopen(request, timeout=timeout, dispatch=dispatch) as response:
            return playerdb_result(response.status, response.read(), xuid)
    except LookupCancelled:
        return "cancelled", None
    except HTTPError as error:
        with error:
            if error.code == 429:
                return "rate_limited", retry_after(error.headers.get("Retry-After"))
            try:
                body = error.read()
            except OSError:
                body = b""
            return playerdb_result(error.code, body, xuid)
    except (URLError, OSError, ValueError) as error:
        return "error", f"network_{type(error).__name__}"


def record(database, xuid, result, value):
    """Store one answer. A known name is only replaced by a found answer, never by a failure."""
    stamp = now()
    with closing(sqlite3.connect(database, timeout=10)) as db, db:
        db.execute("INSERT OR IGNORE INTO creator_names (xuid, status) VALUES (?, 'open')", (xuid,))
        if result == "found":
            db.execute("UPDATE creator_names SET gamertag = ?, source = 'playerdb', status = 'found', found_at = ?, "
                       "tried_at = ?, detail = '' WHERE xuid = ?", (value, stamp, stamp, xuid))
        else:
            db.execute("UPDATE creator_names SET status = ?, tried_at = ?, detail = ? WHERE xuid = ?",
                       (result, stamp, value or "", xuid))


class CreatorScan:
    """At most one lookup at a time, one request after another, in a background thread.

    Started only by the user, it then runs to the end by itself and waits out PlayerDB's
    pauses with a countdown. The run is bound to the database file it started with, so
    switching the library folder meanwhile never writes names into another library. The pause
    PlayerDB asked for belongs to the app, not to a library; a run started within it first
    waits for the rest. clock and wait can be replaced in tests; wait(seconds) returns True
    when the run was canceled meanwhile. allowed() is asked before every single request; once it says no (the user
    switched online lookups off), the run ends with the reason "cancelled".
    """

    def __init__(self, query=query_playerdb, clock=time.monotonic, wait=None, allowed=lambda: True, ended=lambda: None):
        self.query, self.clock, self.allowed, self.ended = query, clock, allowed, ended
        self.cancelled = threading.Event()
        self.generation = 0
        self.privacy_changes = 0
        self.cancelled_operations = set()
        self.operation_epoch = 0
        self.closing = False
        self.wait = wait or self.cancelled.wait
        self.lock = threading.Lock()
        self.thread = None
        self.resume_at = 0.0  # clock() before which PlayerDB must not be asked
        self.pause_until = 0.0
        self.status = {"running": False, "done": 0, "total": 0, "found": 0, "not_found": 0, "error": 0,
                       "phase": None, "pauses": 0, "reason": None, "library": "", "finished_at": None}

    def snapshot(self):
        with self.lock:
            status = self.status.copy()
            status["operation_epoch"] = self.operation_epoch
            until = self.pause_until if status["phase"] in ("pause", "retry") else self.resume_at
        return {**status, "open": status["total"] - status["done"], "wait_seconds": max(0, math.ceil(until - self.clock()))}

    def prepare(self):
        """Remember a request before it waits for the library lock or reads the catalog."""
        with self.lock:
            return -1 if self.privacy_changes else self.generation

    def cancel(self, *, closing=False, hold_privacy=False, operation_id=None):
        with self.lock:
            if hold_privacy:
                # This setting applies to every tab, including starts which have not
                # reached the service yet. Re-enabling lookups cannot revive them.
                self.operation_epoch += 1
                self.cancelled_operations.clear()
                self.privacy_changes += 1
            elif operation_id:
                # The browser can cancel before the original POST reaches this service.
                # Retire the entire epoch rather than forgetting its earliest cancellation.
                self.cancelled_operations.add(operation_id)
                if len(self.cancelled_operations) >= 1024:
                    self.operation_epoch += 1
                    self.cancelled_operations.clear()
                # A late cancellation of an earlier operation must not affect
                # a newer lookup, even if it is still preparing its catalog.
                if not closing and self.status.get("operation_id") != operation_id:
                    return
            if not operation_id or closing or hold_privacy:
                self.generation += 1
            self.closing |= closing
            self.cancelled.set()

    def finish_privacy_change(self):
        with self.lock:
            self.privacy_changes -= 1

    def begin_request(self):
        # Check again under the same lock as cancel, after slow preparation but before
        # handing an ID to the client. Never hold the lock while waiting for the reply.
        allowed = self.allowed()
        with self.lock:
            if not allowed or self.cancelled.is_set() or self.closing:
                return False
            self.status["phase"] = "query"
            return True

    def dispatch(self, send, data):
        # A cancellation must not be acknowledged between the check and the write.
        with self.lock:
            if self.cancelled.is_set() or self.closing or self.privacy_changes:
                raise LookupCancelled
            return send(data)

    def start(self, database, xuids, *, generation=None, operation_id=None, operation_epoch=0):
        """A cancellation during preparation must survive a delayed start."""
        with self.lock:
            if (self.privacy_changes or (generation is not None and generation != self.generation)
                    or (operation_id and (operation_id in self.cancelled_operations or operation_epoch != self.operation_epoch))):
                return "cancelled"
            if self.closing or self.status["running"]:
                return "busy"
            self.cancelled.clear()
            self.status = {"operation_id": operation_id, "running": bool(xuids), "done": 0, "total": len(xuids), "found": 0, "not_found": 0,
                           "error": 0, "phase": None, "pauses": 0, "reason": None if xuids else "finished",
                           "library": str(database.parent), "finished_at": None if xuids else now()}
            if xuids:
                self.thread = threading.Thread(target=self.run, args=(database, list(xuids)), daemon=True)
                try:
                    self.thread.start()
                except BaseException:  # the system gives no more threads: nothing runs, and the next try can
                    self.status.update(running=False, reason="cancelled", finished_at=now())
                    raise
            return "started"

    def pause(self, seconds, phase):
        """Wait with a countdown; True if the run was canceled meanwhile."""
        with self.lock:
            self.pause_until = self.clock() + seconds
            self.status["phase"] = phase
        cancelled = self.wait(seconds) or self.cancelled.is_set()
        with self.lock:
            self.status["phase"] = "query"
        return cancelled

    def run(self, database, xuids):
        started, reason = self.clock(), "finished"

        def limited_pause(seconds):
            """Wait, cut to the time left before TIME_LIMIT; returns why the run has to end, or None."""
            left = max(0, TIME_LIMIT - (self.clock() - started))
            if self.pause(min(seconds, left), "pause"):
                return "cancelled"
            return "stopped_time" if seconds > left else None

        try:
            with self.lock:
                remaining = self.resume_at - self.clock()
            if remaining > 0:
                stop = limited_pause(remaining)
                if stop:
                    reason = stop
                    return
            index, streak, last_wait, retried = 0, 0, 0, False
            while index < len(xuids):
                if self.cancelled.is_set() or not self.allowed():
                    reason = "cancelled"
                    return
                if self.clock() - started >= TIME_LIMIT:
                    reason = "stopped_time"
                    return
                xuid = xuids[index]
                try:
                    if self.query is query_playerdb:
                        result, value = self.query(xuid, begin=self.begin_request, dispatch=self.dispatch)
                    elif self.begin_request():
                        result, value = self.query(xuid)
                    else:
                        result, value = "cancelled", None
                    if result == "cancelled":
                        reason = "cancelled"
                        return
                except Exception as error:  # a broken answer is an error for this XUID, not the end of the run
                    result, value = "error", f"internal_{type(error).__name__}"
                if result == "rate_limited":
                    base = (DEFAULT_PAUSE if value is None else value) + 1
                    if streak >= PAUSE_LIMIT:
                        with self.lock:
                            self.resume_at = self.clock() + base  # the next click still waits for this pause
                        reason = "stopped_pauses"
                        return
                    last_wait = base if not streak else max(base, min(MAX_PAUSE, last_wait * 2))
                    streak += 1
                    with self.lock:
                        self.status["pauses"] += 1
                        self.resume_at = self.clock() + last_wait  # kept in full even if the run ends earlier
                    stop = limited_pause(last_wait)
                    if stop:
                        reason = stop
                        return
                    continue  # the same XUID again
                if result == "error" and not retried:
                    retried = True
                    if self.pause(RETRY_DELAY, "retry"):
                        reason = "cancelled"
                        return
                    continue
                if result in ("found", "not_found"):
                    streak, last_wait = 0, 0
                try:
                    record(database, xuid, result, value)
                except sqlite3.Error:
                    result = "error"
                with self.lock:
                    self.status[result] += 1
                    self.status["done"] += 1
                index, retried = index + 1, False
        finally:
            with self.lock:
                if self.cancelled.is_set():
                    reason = "cancelled"
                self.status.update(phase=None, reason=reason, finished_at=now(), running=False)
            self.ended()
