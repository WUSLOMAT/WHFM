"""Making screenshots again in the background, several at a time, while everything else in WHFM goes on.

One screenshot takes about two seconds, hundreds of them many minutes. Every screenshot is finished on its own: stopping it,
also by ending WHFM, leaves the finished ones finished and the others as they were, and the next start goes on with those."""

from collections import deque
from copy import deepcopy
from datetime import datetime, timezone
import os
import threading
import uuid


class Rebuild:
    """One run at a time. The desktop service waits for the current pictures to finish."""

    def __init__(self, workers=None):
        # Measured on 4K pictures: three at a time need 40 % of the time of one after another, a fourth gains little.
        self.workers = workers or max(1, min(3, (os.cpu_count() or 1) // 2))
        self.lock = threading.Lock()  # only for the fields here; never held while make or missing runs
        self.closing = False
        self.threads, self.items, self.active = [], deque(), 0
        self.status = {"id": "", "library": "", "running": False, "done": 0, "total": 0, "rebuilt": 0, "missing": [], "reason": None, "error": "", "finished_at": None}

    def snapshot(self):
        with self.lock:
            return deepcopy(self.status)

    def cancel(self, *, closing=False):
        """The pictures being made are still finished."""
        with self.lock:
            self.closing |= closing
            if self.status["running"] and not self.status["reason"]:
                self.status["reason"] = "cancelled"

    def start(self, library, items, make, missing):
        """make(item) answers "made", "skipped" (gone or unreadable; the run goes on) or "changed" (what the run was started
        for no longer holds; it ends). An exception ends it, too. missing() lists at the end what could not be made."""
        with self.lock:
            if self.closing or self.status["running"]:
                return "busy"
            self.make, self.missing, self.items = make, missing, deque(items)
            self.status = {"id": uuid.uuid4().hex, "library": library, "running": True, "done": 0, "total": len(self.items), "rebuilt": 0, "missing": [],
                           "reason": None, "error": "", "finished_at": None}
            self.active = min(self.workers, len(self.items))
            self.threads = [threading.Thread(target=self.work, daemon=True) for _ in range(self.active)]
        if not self.threads:
            self.finish()
        for number, thread in enumerate(self.threads):
            try:
                thread.start()
            except RuntimeError:  # the system gives no more threads: those that run make them all
                with self.lock:
                    self.active -= len(self.threads) - number
                    last = not self.active
                    if last and self.items and not self.status["reason"]:
                        self.status.update(reason="error", error="operation_failed")
                self.threads = self.threads[:number]
                if last:
                    self.finish()
                break
        return "started"

    def work(self):
        while True:
            with self.lock:
                if self.status["reason"] or not self.items:
                    self.active -= 1
                    last = not self.active
                    break
                item = self.items.popleft()
            error = ""
            try:
                outcome = self.make(item)
            except Exception as problem:  # a full disk, for example: the next ones would fail as well
                outcome, error = "error", getattr(problem, "code", None) or ("file_access" if isinstance(problem, OSError) else "operation_failed")
            with self.lock:
                if outcome in ("made", "skipped"):
                    self.status["done"] += 1
                    self.status["rebuilt"] += outcome == "made"
                elif self.status["reason"] in (None, "cancelled"):
                    self.status.update(reason=outcome, error=error)
        if last:
            self.finish()

    def finish(self):
        try:
            missing = self.missing()
        except Exception:
            missing = []
        with self.lock:
            self.status.update(running=False, missing=missing, reason=self.status["reason"] or "finished", finished_at=datetime.now(timezone.utc).isoformat())
