# WHFM desktop launcher

The Windows download contains two ways to open the same local application.

- **WHFM.exe** hosts the web interface in a Windows Forms window using the installed WebView2 Runtime. Without it, a small window keeps the local service open while you use the default browser.
- **start.cmd** opens the default browser directly. It also works in a source checkout with Python 3.12 or newer.

Both use the same local settings and catalog by default. WebView2 keeps its web profile in the `WebView2` subfolder of the WHFM settings directory. Browser-only choices and unsaved session edits do not move between browsers.

The title bar follows the Windows app theme on supported systems. Changing the theme inside WHFM affects the page only. Windows contrast themes take priority.

## Updating the portable Windows app

WHFM.exe is unsigned. Windows may ask whether to run software from an unknown publisher. Windows can also scan or temporarily block a downloaded executable. Check Windows Security if verification fails. Closing a Windows launch prompt can leave the old service stopped. Both folders remain available. Start the previous copy again if you cancel and want to continue working.

When the window started its own service and a newer release has a verified download entry, choose **Download and install update**. The Windows dialog shows the size and destination. Confirm to download from the WHFM repository. The installer checks the release, length and SHA-256, extracts the files into a separate folder and checks the executable and package version. It leaves the running copy in place. The archive digest comes from GitHub and does not provide an independent publisher signature.

Save changes and wait for downloads to finish before choosing **Restart now**. **Later** keeps the current session open. Start the new **WHFM.exe** from the displayed folder when ready. Existing shortcuts will still point to the old folder. If you close WHFM and run the update again from the older copy, the installer can no longer verify the existing destination against the files it checked during the previous session. It shows the path and leaves that folder in place. If you already finished installing there, open `WHFM.exe` from that folder. If you launch WHFM with a custom `--state-dir` or `--port`, pass the same options when you start the new copy yourself. If you use an attached window or the Windows browser interface, follow the release link to update manually. For the Mac browser preview, see [updating on macOS](../docs/macos.md#update).

The native update path does not accept a file path or a download URL from a browser. The desktop window intercepts a user action for its own update dialog. No host objects or web messages are enabled. The native launcher uses the local consent status, rechecks the latest release at GitHub and passes the downloaded executable through Windows Attachment Services. The new instance receives the original absolute settings directory and port only after the owned service has stopped successfully.

On Windows, run `python tests/check_update_zip.py PATH_TO_ZIP` for the offline installation probe and `python tests/check_desktop_zip.py PATH_TO_ZIP` for the hidden WebView2 probe. These checks use temporary profiles or folders and never launch the installed copy.

For a version change, run `python tests/check_desktop_restart.py PATH_TO_ZIP` with a local build from the same checkout. This builds a temporary next version, verifies its installation on a worker thread and checks the old service has released the test port. The update source is simulated. Windows Attachment Services still applies the machine's download policies, including any file scanning and sample submission configured by the user or administrator.

Add `--interactive` only for an attended test. This starts the new window through the Windows shell. Review any Windows prompts yourself. The probe checks the version, settings, test library and port, then requests a normal close of the test window. It retains the printed temporary directory for inspection. Keep it separate from real settings and libraries.

## Development

For HTML, CSS and JavaScript changes, use the browser workflow in the main README and reload the page. Restart the service after editing Python files. Use private test folders for MCC, Project Reclaimer, the library and settings.

The launcher is C# targeting x64 and .NET Framework 4.8. The build machine needs the .NET SDK, the .NET Framework 4.8 targeting pack and Python. From the repository root, run `py -3.12 build_windows.py`. The build verifies the pinned Microsoft.Web.WebView2 NuGet package, compiles the C# sources, embeds the WHFM icon and puts the SDK assemblies and native loader in `runtime/desktop`. The SDK license and notices are under `licenses`. The WebView2 Runtime itself is optional and is never installed by the launcher.

Use `WHFM.exe --state-dir "D:\WHFM test\state" --port 5187` with preconfigured test settings to run a separate copy. The `--browser` option starts the browser with a small service window. Use `start.cmd` for direct access to the console, `--no-browser` and maintenance commands. Both Windows start paths resolve relative settings directories from the application folder. Use an absolute path for a different drive. On Windows, give a drive with a rooted path or use a relative path from the application folder. Both Windows launchers reject `C:state`, `\state`, an empty value, a missing path before another option and a leading tilde even after `.\`.

## Service lifetime

The launcher passes `--desktop --no-browser` to the bundled Python interpreter. The first stdout line identifies the local URL and whether this process started a new server. Only a service created by this window receives a close request over the private input pipe. Closing an attached window leaves the original server running. A second launch of the same version in the same mode, with the same settings directory and port, signals the existing window. The launcher checks an attached service periodically. If it disappears, copy unsaved text before restarting.

WebView2 accepts the local WHFM page. User-initiated GitHub links open in the system browser. The desktop window gives the page no native host objects.
