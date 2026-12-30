"""Offline desktop handoff. Test only local builds produced from this checkout."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktop import build
from test_workflow import sample, PNG
from whfm import __version__


def prepare(root, old, target):
    """Build the next test ZIP from the same sources and the already bundled runtime."""
    app = root / "Old build"
    with ZipFile(old) as z:
        assert not z.testzip() and build.OUTPUTS.issubset(z.namelist())
        z.extractall(app)
        hashes = {n: sha256(z.read(n)).digest() for n in z.namelist()}
    refs = Path(os.environ["ProgramFiles(x86)"]) / "Reference Assemblies/Microsoft/Framework/.NETFramework/v4.8"
    flags = [*build.compiler(), "/noconfig", "/nologo", "/nostdlib+", "/platform:x64", "/langversion:7.3",
             "/codepage:65001", *[f"/r:{refs / name}.dll" for name in build.REFERENCES],
             *[f"/r:runtime/desktop/{name}" for name in build.MANAGED]]
    version = root / "Version.cs"
    version.write_text('using System.Reflection;\n[assembly: AssemblyTitle("WHFM")]\n[assembly: AssemblyProduct("WHFM")]\n'
                       f'[assembly: AssemblyVersion("{target}.0")]\n[assembly: AssemblyFileVersion("{target}.0")]\n', encoding="utf-8")
    newexe = root / "WHFM.exe"
    subprocess.run([*flags, "/target:winexe", "/deterministic+", "/optimize+",
                    f"/win32manifest:{build.HERE / 'WHFM.manifest'}", f"/win32icon:{build.HERE / 'WHFM.ico'}",
                    f"/out:{newexe}", str(version), *[str(p) for p in sorted(build.HERE.glob("*.cs"))]],
                   cwd=app, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
    with ZipFile(old) as base, ZipFile(root / "next.zip", "w") as new:
        for member in base.infolist():
            data = base.read(member)
            if member.filename == "WHFM.exe":
                data = newexe.read_bytes()
            elif member.filename in ("whfm/__init__.py", "web/index.html"):
                assert __version__.encode() in data
                data = data.replace(__version__.encode(), target.encode())
            new.writestr(member, data)
    (root / "old.txt").write_text(__version__, encoding="utf-8")
    (root / "next.txt").write_text(target, encoding="utf-8")
    shutil.copyfile(app / "WHFM.exe.config", app / "RestartProbe.exe.config")
    subprocess.run([*flags, "/target:exe", "/out:RestartProbe.exe", str(ROOT / "tests/RestartProbe.cs")],
                   cwd=app, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
    return app, hashes


def verify(old, interactive=False):
    major, minor, patch = map(int, __version__.split("."))
    target = f"{major}.{minor}.{patch+1}"
    # Retain interactive test files if a Windows dialog is still open.
    with tempfile.TemporaryDirectory(prefix="whfm-restart-", delete=not interactive) as directory:
        root = Path(directory).resolve()
        print("Private test directory",root,flush=True)
        app, hashes = prepare(root, old, target)
        state = root / "Update test ü"
        state.mkdir()
        settings = {key: str(root / key) for key in ("mcc_root", "reclaimer_root", "archive_root")}
        for value in settings.values():
            Path(value).mkdir()
        settings.update(never_lookup=True, check_updates=False, check_pack_updates=False, detail=4, show_ratings=True)
        (state / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
        maps = Path(settings["mcc_root"]) / "LocalFiles" / "example" / "Halo3" / "Map"
        maps.mkdir(parents=True)
        for name, number in (("Alpha", 300), ("Beta", 470)):
            (maps / (name + ".mvar")).write_bytes(sample(name, map_id=number))
        (root / "test.png").write_bytes(PNG)
        with socket.socket() as test:
            test.bind(("127.0.0.1", 0))
            port = test.getsockname()[1]
        assert port != 5179
        env = dict(os.environ, TEMP=directory, TMP=directory, LOCALAPPDATA=directory,
                   WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS="--disable-background-networking --disable-component-update --disable-sync --no-first-run")
        seed = """
from whfm.library import Library
from pathlib import Path
import sys
state=Path(sys.argv[1])
lib=Library(state)
try:
    assert len(lib.scan()["sources"])==2
    lib.archive_sources(list(lib.sources))
    entry=lib.state()["entries"][0]
    lib.edit_entry(entry["id"],{"notes":"restart-note"})
    lib.rate_entry(entry["id"],8)
    lib.add_screenshot(entry["id"],"sample.png",(state.parent/"test.png").read_bytes())
finally:
    lib.close()
"""
        seeded = subprocess.run([str(app/"runtime/python.exe"), "-B", "-c", seed, str(state)], capture_output=True,
                                cwd=app, env=env, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
        if seeded.returncode:
            raise RuntimeError(seeded.stderr.decode(errors="replace"))
        library = Path(settings["archive_root"])

        def contents():
            return {p.relative_to(library):sha256(p.read_bytes()).digest() for p in library.rglob("*")
                    if p.is_file() and not p.name.startswith("catalog.") and "lock" not in p.name}

        before = contents()
        assert len(before) >= 3
        try:
            command = [str(app/"RestartProbe.exe"), "--port", str(port), "--state-dir", str(state)+"\\"]
            if interactive:
                command.append("--interactive")
            run = subprocess.run(command,
                                 cwd=app, env=env, timeout=240, capture_output=True,
                                 creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
            print(run.stdout.decode("utf-8", errors="replace").replace("\r\n", "\n"), end="")
            if run.returncode:
                raise RuntimeError(run.stderr.decode("utf-8", errors="replace").replace("\r\n","\n") or str(run.returncode))
        finally:
            time.sleep(2)  # WebView2 releases the test profile asynchronously.
        assert contents() == before
        with sqlite3.connect(library/"catalog.sqlite3") as db:
            assert db.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
        db.close()
        assert all(sha256((app/n).read_bytes()).digest()==v for n,v in hashes.items())
        new = root / ("WHFM-"+target)
        with ZipFile(root/"next.zip") as z:
            assert all((new/n).read_bytes()==z.read(n) for n in z.namelist())
        stage = "restart" if interactive else "installation only"
        print(f"{__version__} -> {target} {stage} verified, {len(hashes)} old and new program files intact, SQLite OK.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", type=Path)
    parser.add_argument("--interactive", action="store_true", help="Start and close a visible test copy with Windows shell checks.")
    args = parser.parse_args()
    verify(args.zip.resolve(strict=True), args.interactive)
