"""The base maps from resources/mapnames.json: which map a map ID or a .map file is. Their names stand in the language files."""

import json
from pathlib import Path

from . import texts

CATALOG = Path(__file__).resolve().parent / "resources" / "mapnames.json"


class MapNames:
    def __init__(self, path=CATALOG):
        self.by_id, self.by_file = {}, {}
        for entry in json.loads(path.read_text(encoding="utf-8"))["entries"]:
            # A key always includes the game: the same .map name can exist in two games.
            found = {"key": f"map.{entry['game']}.{entry['file']}", "file": entry["file"]}
            if entry["map_id"] is not None:
                self.by_id.setdefault((entry["game"], entry["map_id"]), found)
            self.by_file.setdefault((entry["game"], entry["file"]), found)

    def names(self, game):
        """Every name for a game's maps: the .map name and the names in all languages."""
        return [name for (entry_game, _), found in self.by_file.items() if entry_game == game
                for name in (found["file"], *texts.every(found["key"]))]

    def resolve(self, metadata):
        """The map a map variant or film was made on, {"key" of its name, "file"}, or None when it is not known."""
        game = metadata.get("game")
        if metadata.get("kind") not in ("map", "film"):
            return None
        found = self.by_id.get((game, metadata.get("map_id")))
        if metadata.get("kind") == "film" and metadata.get("base_map"):
            # A film names its map twice, as map ID in chdr and as map file in flmh; if they disagree, it stays unknown.
            by_file = self.by_file.get((game, metadata["base_map"]))
            if found is not None and by_file is not None and found != by_file:
                return None
            found = found or by_file
        return found
