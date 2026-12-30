"""Verify the assembled Windows update locally without launching the new executable."""
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktop import build
from whfm import __version__


def verify(package):
    with tempfile.TemporaryDirectory(prefix="whfm-update-test-") as temp:
        folder = Path(temp)
        app = folder / "WHFM alt ü"
        target = folder / f"WHFM-{__version__}"
        with ZipFile(package) as download:
            assert not download.testzip()
            download.extractall(app)
            before = {name: sha256(download.read(name)).digest() for name in download.namelist()}
        refs = Path(os.environ["ProgramFiles(x86)"]) / "Reference Assemblies/Microsoft/Framework/.NETFramework/v4.8"
        shutil.copyfile(app / "WHFM.exe.config", app / "UpdateProbe.exe.config")
        subprocess.run([*build.compiler(), "/noconfig", "/nologo", "/nostdlib+", "/target:exe", "/platform:x64",
                        "/codepage:65001", *[f"/r:{refs / name}.dll" for name in build.REFERENCES],
                        "/out:UpdateProbe.exe", str(ROOT / "tests/UpdateProbe.cs")],
                       cwd=app, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        run = subprocess.run([str(app / "UpdateProbe.exe"), str(package)], cwd=app, timeout=90, capture_output=True,
                             creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
        print(run.stdout.decode(errors="replace"), end="")
        if run.returncode:
            raise RuntimeError(run.stderr.decode(errors="replace"))
        for name, old in before.items():
            assert sha256((app / name).read_bytes()).digest() == old
            if name != "web/app.js":  # Deliberately changed in the new folder by the final check.
                assert sha256((target / name).read_bytes()).digest() == old
        assert not list(folder.glob(".whfm-update-*"))
        print(len(before), "original program files unchanged. No staged directory left.")


if __name__ == "__main__":
    verify(Path(sys.argv[1]).resolve(strict=True))
