"""Run with the test environment on Windows and pass the built ZIP as the only argument."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktop import build
from test_workflow import sample


def verify(zip_path):
    with tempfile.TemporaryDirectory(prefix="whfm-app-") as directory:
        root = Path(directory)
        program = root / "WHFM"
        with ZipFile(zip_path) as bundle:
            if not build.OUTPUTS.issubset(bundle.namelist()) or bundle.testzip():
                raise ValueError("Incomplete desktop ZIP")
            bundle.extractall(program)
            hashes = {name:sha256(bundle.read(name)).digest() for name in bundle.namelist()}
        state = root / "Test ü"
        state.mkdir()
        settings = {name:str(root / name) for name in ("mcc_root", "reclaimer_root", "archive_root")}
        for path in settings.values():
            Path(path).mkdir()
        settings.update(never_lookup=True, check_updates=False, check_pack_updates=False)
        (state / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
        maps = Path(settings["mcc_root"]) / "LocalFiles" / "example" / "Halo3" / "Map"
        maps.mkdir(parents=True)
        for name, number in (("Alpha", 300), ("Beta", 470)):
            (maps / (name + ".mvar")).write_bytes(sample(name, map_id=number))

        with socket.socket() as test:
            test.bind(("127.0.0.1", 0))
            port = test.getsockname()[1]
        if port == 5179:
            raise RuntimeError("The test needs a separate port")
        refs = Path(os.environ["ProgramFiles(x86)"]) / "Reference Assemblies/Microsoft/Framework/.NETFramework/v4.8"
        shutil.copyfile(program / "WHFM.exe.config", program / "DesktopProbe.exe.config")
        subprocess.run([*build.compiler(), "/noconfig", "/nologo", "/nostdlib+", "/target:exe", "/platform:x64",
                        *[f"/r:{refs / name}.dll" for name in build.REFERENCES],
                        *[f"/r:runtime/desktop/{name}" for name in build.MANAGED],
                        "/out:DesktopProbe.exe", str(ROOT / "tests/DesktopProbe.cs")], cwd=program, check=True)
        env = dict(os.environ, TEMP=directory, TMP=directory, LOCALAPPDATA=directory,
                   WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS="--disable-background-networking --disable-component-update --disable-sync --no-first-run")
        try:
            subprocess.run([str(program / "DesktopProbe.exe"), str(state), str(port)], cwd=program, env=env,
                           check=True, timeout=110, creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS)
        finally:
            # Disposing the last WebView releases the browser profile asynchronously.
            time.sleep(2)
        for name, expected in hashes.items():
            if sha256((program / name).read_bytes()).digest() != expected:
                raise ValueError(f"Program file changed: {name}")
        print(f"{len(hashes)} verified program files")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", type=Path)
    verify(parser.parse_args().zip)
