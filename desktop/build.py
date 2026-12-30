"""Build the portable desktop launcher from source. Only build machines need the .NET SDK."""

from io import BytesIO
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
SDK = ("https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/1.0.4443.33/"
       "microsoft.web.webview2.1.0.4443.33.nupkg",
       "a570cb0767db31c525040c4f889aa32cedbd71ff92d5fc2e0e98b85f9530d44b")
MANAGED = ("Microsoft.Web.WebView2.WinForms.dll", "Microsoft.Web.WebView2.Core.dll")
REFERENCES = ("mscorlib", "System", "System.Core", "System.Drawing", "System.Windows.Forms",
              "System.Web.Extensions", "System.IO.Compression")
OUTPUTS = {"WHFM.exe", "WHFM.exe.config", "licenses/WebView2-LICENSE.txt", "licenses/WebView2-NOTICE.txt",
           *("runtime/desktop/" + name for name in (*MANAGED, "WebView2Loader.dll"))}


def compiler():
    dotnet = shutil.which("dotnet")
    if not dotnet:
        raise RuntimeError("Building WHFM.exe requires the .NET SDK.")
    sdks = subprocess.check_output([dotnet, "--list-sdks"], text=True).splitlines()
    for line in reversed(sdks):
        version, _, folder = line.partition(" [")
        path = Path(folder.rstrip("]")) / version / "Roslyn" / "bincore" / "csc.dll"
        if path.is_file():
            return dotnet, str(path)
    raise RuntimeError("Install the .NET SDK with the Roslyn C# compiler.")


def build(download, version):
    refs = Path(os.environ["ProgramFiles(x86)"]) / "Reference Assemblies/Microsoft/Framework/.NETFramework/v4.8"
    if not (refs / "mscorlib.dll").is_file():
        raise RuntimeError("Install the .NET Framework 4.8 targeting pack to build WHFM.exe.")
    files = {"WHFM.exe.config": (HERE / "WHFM.exe.config").read_bytes()}
    with ZipFile(BytesIO(download(*SDK))) as archive:
        for name in MANAGED:
            files["runtime/desktop/" + name] = archive.read("lib/net462/" + name)
        files["runtime/desktop/WebView2Loader.dll"] = archive.read("runtimes/win-x64/native/WebView2Loader.dll")
        for name in ("LICENSE.txt", "NOTICE.txt"):
            files["licenses/WebView2-" + name] = archive.read(name)
    with tempfile.TemporaryDirectory(prefix="whfm-desktop-") as temp:
        folder = Path(temp)
        for name in MANAGED:
            (folder / name).write_bytes(files["runtime/desktop/" + name])
        (folder / "Version.cs").write_text(
            'using System.Reflection;\n[assembly: AssemblyTitle("WHFM")]\n[assembly: AssemblyProduct("WHFM")]\n'
            f'[assembly: AssemblyVersion("{version}.0")]\n[assembly: AssemblyFileVersion("{version}.0")]\n',
            encoding="utf-8")
        subprocess.run([*compiler(), "/nologo", "/noconfig", "/nostdlib+", "/target:winexe", "/platform:x64",
                        "/langversion:7.3", "/deterministic+", "/optimize+", "/codepage:65001",
                        f"/win32manifest:{HERE / 'WHFM.manifest'}", f"/win32icon:{HERE / 'WHFM.ico'}", "/out:WHFM.exe",
                        *[f"/r:{refs / name}.dll" for name in REFERENCES], *[f"/r:{name}" for name in MANAGED],
                        "Version.cs", *[str(HERE / name) for name in (
                            "Program.cs", "MainWindow.cs", "BrowserView.cs", "ProgramUpdate.cs", "UpdateDialog.cs")]],
                       cwd=folder, check=True)
        files["WHFM.exe"] = (folder / "WHFM.exe").read_bytes()
    if set(files) != OUTPUTS or not all(files.values()):
        raise ValueError("Incomplete desktop build")
    return files
