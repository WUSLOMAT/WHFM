"""Run with python -m whfm; user data never belongs to the checkout."""

import sys

if sys.version_info < (3, 12):  # before the other modules, which use 3.12
    raise SystemExit(f"WHFM needs Python 3.12 or newer; this is Python {sys.version_info[0]}.{sys.version_info[1]}. Install Python 3.12, "
                     "delete the .venv folder in the WHFM folder if there is one, and start start.cmd again.")

import argparse
from contextlib import suppress
import os
import signal
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
import sqlite3
import threading
import webbrowser

from . import __version__

try:
    from . import program_update
    from .library import Library, LibraryError, StartupCancelled, default_state_dir
    from .server import DesktopServer, Server
except ImportError as error:
    if error.name != "PIL":
        raise
    raise SystemExit("WHFM needs Pillow for screenshots. Start it with start.cmd, which prepares .venv, "
                     "or run .venv\\Scripts\\python -m pip install -r requirements.txt first.")


def existing_service(port, state_dir):
    """Check only the occupied loopback port, without proxies or redirects."""
    connection = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request("GET", "/api/health")
        response = connection.getresponse()
        if response.status != 200:
            return False
        data = response.read(65537)
        if len(data) > 65536:
            return False
        info = json.loads(data)
        if (not isinstance(info, dict) or info.get("app") != "WHFM" or not isinstance(info.get("state_dir"), str)
                or not info["state_dir"]):
            return False
        if Path(info["state_dir"]) != state_dir:
            raise SystemExit(f"WHFM is already running on port {port} with a different settings folder. "
                             "Use its settings folder or choose another port with --port.")
        version = info.get("version")
        if version != __version__:
            if (not isinstance(version, str) or len(version) > 32 or not version.isascii()
                    or not all(part.isdigit() for part in version.split("."))):
                version = "unknown"
            raise SystemExit(f"WHFM {version} is already running on port {port}. "
                             f"Close it before starting WHFM {__version__}.")
        return True
    except TimeoutError:
        raise SystemExit(f"Port {port} is not responding. WHFM may still be starting. Wait and try again.") from None
    except (OSError, HTTPException, ValueError, RecursionError, RuntimeError):
        return False
    finally:
        connection.close()


def bind_service(server_type, port, state_dir):
    try:
        return server_type(("127.0.0.1", port))
    except OSError as error:
        if port and existing_service(port, state_dir):
            return None
        raise SystemExit(f"Cannot start WHFM on port {port}. Choose another port with --port. {error}") from None


def desktop_reply(status, url):
    print(json.dumps({"status": status, "url": url}), flush=True)


def watch_launcher(server):
    """Watch even during open/scan. A startup failure must not leave a reader holding stdin's buffer lock."""
    try:
        if sys.stdin is not None:
            with open(sys.stdin.fileno(), "rb", buffering=0, closefd=False) as commands:
                for line in commands:
                    if line.decode("utf-8-sig", errors="replace").strip() == "close":
                        break
    except (OSError, ValueError):
        pass
    finally:
        server.begin_shutdown()


def stop_now(number, frame):
    with suppress(OSError):
        os.write(1, b"Stopped. WHFM checks unfinished files at the next start.\n")
    os._exit(130)  # waits for no request and no copy


class Ending:
    """How start.command on macOS ends: the first Ctrl+C and a closed Terminal window let accepted work finish. A second Ctrl+C
    counts at any moment, also while the end already waits for a copy."""
    hang_up = getattr(signal, "SIGHUP", None)

    def __init__(self):
        self.server = None
        signal.signal(signal.SIGINT, self.first)
        if self.hang_up and signal.getsignal(self.hang_up) is not signal.SIG_IGN:  # nohup
            signal.signal(self.hang_up, self.first)

    def first(self, number, frame):
        signal.signal(signal.SIGINT, stop_now)
        if self.hang_up and signal.getsignal(self.hang_up) is not signal.SIG_IGN:
            signal.signal(self.hang_up, self.silence)
        if number == self.hang_up:
            self.silence()
        if self.server is not None and self.server.stopping.is_set():
            self.server.program.restart = None  # the end after "Restart now" already waits; no new version follows
            return
        raise KeyboardInterrupt

    def silence(self, *_):
        """Nobody reads Terminal any more, and writing there would fail."""
        nowhere = os.open(os.devnull, os.O_WRONLY)
        for stream in (1, 2):
            os.dup2(nowhere, stream)
        os.close(nowhere)


def serve(server):
    """Until the window, the page or Ctrl+C ends this service."""
    server.timeout = 0.1
    while not server.stopping.is_set():
        server.handle_request()
        if not server.stopping.is_set():
            server.service_actions()


def run_desktop(state_dir, port):
    """The launcher owns only the process that sent ready. Closing its input pipe is also a stop request."""
    server = bind_service(DesktopServer, port, state_dir)
    if server is None:
        desktop_reply("existing", f"http://127.0.0.1:{port}")
        return
    library = None
    try:
        with server:
            threading.Thread(target=watch_launcher, args=(server,), daemon=True, name="whfm-launcher").start()
            if server.stopping.is_set():
                return
            library = open_library(state_dir)
            server.attach(library)
            if server.stopping.is_set():
                return
            library.startup_stop = server.stopping
            try:
                library.scan()
            except StartupCancelled:
                return
            finally:
                library.startup_stop = None
            if server.stopping.is_set():
                return
            try:
                desktop_reply("ready", f"http://127.0.0.1:{server.server_port}")
                serve(server)
            except (BrokenPipeError, ConnectionResetError, KeyboardInterrupt):
                pass
    finally:
        if library is not None:
            library.close()
    if server.close_error:
        raise SystemExit(server.close_error)


def open_library(state_dir):
    """The library from the settings. One that cannot be opened ends the start with a clear message; WHFM does not switch to
    another library by itself, which would look as if everything were gone."""
    try:
        return Library(state_dir)
    except (OSError, sqlite3.Error, LibraryError) as error:
        settings = state_dir / "settings.json"
        if getattr(error, "code", "") == "settings_unreadable":
            raise SystemExit(f"WHFM cannot read its settings in {settings}\nAnother program may be using the file. Start WHFM again in a moment.") from None
        if getattr(error, "code", "") == "library_in_use":
            raise SystemExit(f"This library is already open in another WHFM: {error.values['path']}\nClose that WHFM first, then start this one again.") from None
        try:
            folder = Path(json.loads(settings.read_text(encoding="utf-8"))["archive_root"]).expanduser().resolve()
        except FileNotFoundError:
            folder = state_dir / "Library"
        except (OSError, ValueError, KeyError, TypeError):
            raise error from None
        reason = ("It must not lie inside the MCC folder or the WHFM folder." if getattr(error, "code", "") == "archive_location"
                  else f"Connect its drive or make it accessible, then start WHFM again. ({error})")
        raise SystemExit(f"WHFM cannot open the library folder {folder}\n{reason}\n"
                         f"To use another folder, change \"archive_root\" in {settings}") from None


def settings_path(value):
    path = Path(value)
    if os.name == "nt" and (not value.strip() or str(path).startswith("~") or value.startswith("-")
                            or bool(path.drive) != bool(path.root)):
        raise argparse.ArgumentTypeError("Use an absolute settings path or a path relative to the WHFM folder.")
    return path


def main():
    parser = argparse.ArgumentParser(description="Wuslo's Halo File Manager")
    parser.add_argument("--port", type=int, default=5179)
    parser.add_argument("--state-dir", type=settings_path, default=default_state_dir())
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--desktop", action="store_true", help="report the service URL as JSON and stop on close or EOF from the launcher")
    parser.add_argument("--migrate-images", action="store_true",
                        help="create 0.3 display variants for older screenshots, then exit; stop the service first")
    parser.add_argument("--cleanup-legacy-images", action="store_true",
                        help="delete the files --migrate-images moved to legacy-images, then exit")
    parser.add_argument("--this-version", action="store_true",
                        help="macOS: open this copy even if an update installed a newer one next to it")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    if args.desktop:
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
        if args.migrate_images or args.cleanup_legacy_images:
            parser.error("--desktop cannot be combined with image maintenance commands")
        try:
            return run_desktop(args.state_dir.expanduser().resolve(), args.port)
        except (OSError, sqlite3.Error, ValueError, RuntimeError) as error:
            raise SystemExit(f"WHFM cannot run on port {args.port} with settings in {args.state_dir}. {error}") from None
    state_dir = args.state_dir.expanduser().resolve()
    if args.migrate_images:
        report = open_library(state_dir).migrate_images()
        print(f"Converted {report['converted']}, already converted {report['already']}, failed {len(report['failed'])}.")
        for path in report["failed"]:
            print(f"  not converted, kept unchanged: {path}")
        for path in report.get("retained", ()):
            print(f"  file still present or inaccessible, check manually: {path}")
        if report["converted"]:
            print("Backups were saved to legacy-images in the library folder.")
        return
    if args.cleanup_legacy_images:
        report = open_library(state_dir).cleanup_legacy_images()
        print(f"Deleted {report['deleted']} moved files from legacy-images, kept {len(report['kept'])}.")
        for path, reason in report["kept"]:
            print(f"  kept ({reason}): {path}")
        return
    # start.command on macOS: WHFM can hand over to a new version, so it finishes accepted work at its end, as the Windows app does.
    replaceable = program_update.available()
    ending = Ending() if replaceable else None
    try:
        if replaceable and not args.this_version:
            program_update.open_newest(sys.argv[1:])
        server = bind_service(DesktopServer if replaceable else Server, args.port, state_dir)
    except KeyboardInterrupt:
        if not replaceable:
            raise
        return
    if server is None:
        url = f"http://127.0.0.1:{args.port}"
        print(f"WHFM is already running: {url}")
        if not args.no_browser:
            try:
                webbrowser.open(url)
            except KeyboardInterrupt:
                pass
        return
    library = None
    try:
        with server:
            try:
                library = open_library(state_dir)
                server.attach(library)
                try:
                    library.scan()
                except Exception:
                    pass  # the page opens all the same and says what is wrong
                url = f"http://127.0.0.1:{server.server_port}"
                print(f"WHFM {__version__}: {url}\nData: {state_dir}\nPress Ctrl+C to stop.", flush=True)
                if replaceable:
                    server.program = program_update.ProgramUpdate(server.updates)
                    ending.server = server
                    program_update.note_previous()
                if not args.no_browser:
                    webbrowser.open(url)
                if replaceable:
                    serve(server)
                else:
                    server.serve_forever()
            except KeyboardInterrupt:
                pass
            if replaceable and server.library is not None and any(worker.is_alive() for worker in server.workers()):
                print("Finishing file operations. Press Ctrl+C again to stop at once.", flush=True)
    except KeyboardInterrupt:
        if not replaceable:
            raise
        stop_now(None, None)
    if not replaceable:
        return
    if library is not None:
        library.close()
    prepared = server.program and server.program.restart
    if prepared:
        ending.server = None
        with suppress(KeyboardInterrupt):
            program_update.hand_over(prepared, server.server_port, state_dir, server.close_error)
    elif server.close_error:
        raise SystemExit(server.close_error)


if __name__ == "__main__":
    main()
