"""Local gamertags for XUIDs (profile folders and map creators) from the Xbox app cache or MCC carnage reports."""

from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import xml.etree.ElementTree as ElementTree

XUID = re.compile(r"^[0-9a-f]{16}$")


def xbox_app_cache():
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return None
    return Path(local) / "Packages" / "Microsoft.GamingApp_8wekyb3d8bbwe" / "LocalState" / "AsyncCache.db"


def stamp(path):
    try:
        info = path.stat()
        return str(path), info.st_mtime_ns, info.st_size
    except (OSError, AttributeError):
        return None


class LocalNames:
    """Names are shown next to an XUID; the XUID stays the value everywhere.

    Both sources are undocumented and optional. Only these two files are read, only the
    gamertag is taken, and nothing is written or looked up online.
    """

    def __init__(self, cache_path=None):
        self.cache_path = cache_path
        self.memo = (None, {})

    def lookup(self, mcc_root, xuids):
        """Return {xuid: (gamertag, source)} with source "xbox_app" or "carnage"."""
        ids = tuple(sorted({xuid for xuid in xuids if xuid and XUID.match(xuid)}))
        if not ids:
            return {}
        cache = self.cache_path or xbox_app_cache()
        reports = sorted(Path(mcc_root).glob("Temporary/*carnagereport*.xml"),
                         key=lambda path: stamp(path) and stamp(path)[1] or 0, reverse=True)
        signature = (ids, stamp(cache) if cache else None, tuple(stamp(report) for report in reports))
        if self.memo[0] != signature:
            names = {xuid: (name, "xbox_app") for xuid, name in (self.from_xbox_app(cache, ids) if cache else {}).items()}
            for xuid, name in self.from_carnage_reports(reports, ids).items():
                names.setdefault(xuid, (name, "carnage"))
            self.memo = (signature, names)
        return dict(self.memo[1])

    @staticmethod
    def from_xbox_app(cache, ids):
        names = {}
        if not cache.is_file():
            return names
        try:
            with closing(sqlite3.connect(cache.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
                for xuid in ids:
                    decimal = str(int(xuid, 16))
                    row = db.execute("SELECT value FROM AsyncCache WHERE scope = 'user_profile' AND key = ?", (decimal,)).fetchone()
                    if not row:
                        continue
                    value = json.loads(row[0])
                    tag = value.get("gamertag") if value.get("xuid") == decimal else None
                    if isinstance(tag, dict):
                        name = tag.get("uniqueGamertag") or tag.get("base") or tag.get("legacyGamertag")
                        if isinstance(name, str) and name.strip():
                            names[xuid] = name.strip()
        except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError):
            pass
        return names

    @staticmethod
    def from_carnage_reports(reports, ids):
        names = {}
        for report in reports:  # newest first, so the latest gamertag wins
            try:
                root = ElementTree.fromstring(report.read_bytes())
            except Exception:  # a cut report, or one in an encoding Python does not know
                continue
            for element in root.iter():
                xuid, tag = element.get("mXboxUserId", ""), element.get("mGamertagText", "")
                found = xuid[2:].lower() if xuid[:2].lower() == "0x" else ""
                if found in ids and found not in names and tag.strip():
                    names[found] = tag.strip()
        return names
