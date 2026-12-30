# WHFM desktop launcher

The Windows download contains two ways to open the same local application.

- **WHFM.exe** hosts the web interface in a Windows Forms window using the installed WebView2 Runtime. Without it, a small window keeps the local service open while you use the default browser.
- **start.cmd** opens the default browser directly. It also works in a source checkout with Python 3.12 or newer.

Both use the same local settings and catalog by default. WebView2 keeps its web profile in the `WebView2` subfolder of the WHFM settings directory. Browser-only choices and unsaved session edits do not move between browsers.

The title bar follows the Windows app theme on supported systems. Changing the theme inside WHFM affects the page only. Windows contrast themes take priority.

## Development

For HTML, CSS and JavaScript changes, use the browser workflow in the main README and reload the page. Restart the service after editing Python files. Use private test folders for MCC, Project Reclaimer, the library and settings.

The launcher is C# targeting x64 and .NET Framework 4.8. The build machine needs the .NET SDK, the .NET Framework 4.8 targeting pack and Python. From the repository root, run `py -3.12 build_windows.py`. The build verifies the pinned Microsoft.Web.WebView2 NuGet package, compiles the three C# sources, embeds the WHFM icon and puts the SDK assemblies and native loader in `runtime/desktop`. The SDK license and notices are under `licenses`. The WebView2 Runtime itself is optional and is never installed by the launcher.

Use `WHFM.exe --state-dir "D:\WHFM test\state" --port 5187` with preconfigured test settings to run a separate copy. The `--browser` option starts the browser with a small service window. Use `start.cmd` for direct access to the console, `--no-browser` and maintenance commands. Both Windows start paths resolve relative settings directories from the application folder. Use an absolute path for a different drive. On Windows, give a drive with a rooted path or use a relative path from the application folder. Both Windows launchers reject `C:state`, `\state`, an empty value, a missing path before another option and a leading tilde even after `.\`.

## Service lifetime

The launcher passes `--desktop --no-browser` to the bundled Python interpreter. The first stdout line identifies the local URL and whether this process started a new server. Only a service created by this window receives a close request over the private input pipe. Closing an attached window leaves the original server running. A second launch of the same version in the same mode, with the same settings directory and port, signals the existing window. The launcher checks an attached service periodically. If it disappears, copy unsaved text before restarting.

WebView2 accepts the local WHFM page. User-initiated GitHub links open in the system browser. The desktop window gives the page no native host objects.
