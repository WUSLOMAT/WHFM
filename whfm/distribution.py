"""Program files shared by the Windows x64 download and the macOS browser preview."""

from .texts import TEXTS

PROGRAM = (
    "start.cmd", "start.command", "requirements.txt", "START.txt", "LICENSE",
    "whfm/__init__.py", "whfm/__main__.py", "whfm/creators.py", "whfm/doubles.py", "whfm/distribution.py", "whfm/films.py", "whfm/games.py", "whfm/hold.py",
    "whfm/importing.py", "whfm/package.py", "whfm/images.py", "whfm/library.py", "whfm/lists.py", "whfm/mapnames.py", "whfm/names.py", "whfm/parser.py",
    "whfm/rebuild.py", "whfm/reclaimer.py", "whfm/rules.py", "whfm/server.py", "whfm/sharing.py", "whfm/texts.py", "whfm/transfer.py",
    "whfm/updates.py", "whfm/program_update.py", "whfm/packs.py", "whfm/gallery.py", "whfm/versions.py", "whfm/winfront.py", "whfm/wintrash.py", "whfm/resources/halo3_rules.json",
    "whfm/resources/mapnames.json", "whfm/resources/shipped_gametypes.json",
    "whfm/gallery_layout.py", "web/index.html", "web/app.js", "web/versions.js", "web/share.js",
    "web/updates.js", "web/program.js", "web/packs.js", "web/gallery.js", "web/styles.css",
    "web/brand/favicon.svg", "web/brand/favicon-mono.svg", *(f"web/locales/{language}.json" for language in TEXTS),
)
