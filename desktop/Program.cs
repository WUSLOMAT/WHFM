using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;

namespace Whfm {
    internal sealed class Config {
        internal readonly string Root = AppDomain.CurrentDomain.BaseDirectory;
        internal string State = Path.Combine(Environment.GetEnvironmentVariable("LOCALAPPDATA") ??
                                            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "WHFM");
        internal int Port = 5179;
        internal bool Browser;
        internal string QuotedState {
            get {
                string path = State.TrimEnd('\\');
                return "\"" + path + new string('\\', 2 * (State.Length - path.Length)) + "\"";
            }
        }
        internal static bool German => CultureInfo.CurrentUICulture.TwoLetterISOLanguageName == "de";
        internal static string Text(string en, string de) => German ? de : en;

        internal Config(string[] args) {
            for (int i = 0; i < args.Length; ++i) {
                if (args[i] == "--browser") Browser = true;
                else if (args[i] == "--state-dir" && i + 1 < args.Length) {
                    string value = args[++i];
                    string path = value.Replace('/', '\\');
                    string first = path;
                    while (first.StartsWith(@".\", StringComparison.Ordinal)) first = first.Substring(2).TrimStart('\\');
                    if (String.IsNullOrWhiteSpace(value) || value.StartsWith("-", StringComparison.Ordinal) ||
                        first.StartsWith("~", StringComparison.Ordinal) ||
                        (path.StartsWith(@"\", StringComparison.Ordinal) && !path.StartsWith(@"\\", StringComparison.Ordinal)) ||
                        (path.Length >= 2 && path[1] == ':' && (path.Length == 2 || path[2] != '\\')))
                        throw new ArgumentException(Config.Text("Use an absolute settings path, or a path relative to WHFM.",
                            "Verwende einen vollständigen Pfad oder einen Pfad relativ zum WHFM-Ordner."));
                    State = Path.GetFullPath(Path.Combine(Root, value));
                }
                else if (args[i] == "--port" && i + 1 < args.Length) {
                    if (!int.TryParse(args[++i], out Port) || Port < 1 || Port > 65535)
                        throw new ArgumentException(Config.Text("Invalid port.", "Ungültiger Port."));
                }
                else throw new ArgumentException("WHFM.exe [--browser] [--state-dir DIR] [--port 1..65535]");
            }
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern SafeFileHandle CreateFile(string path, uint access, uint share, IntPtr security,
                                                uint disposition, uint flags, IntPtr template);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern uint GetFinalPathNameByHandle(SafeFileHandle handle, StringBuilder path, uint size, uint flags);

        internal static string Canonical(string folder) {
            string path = Path.GetFullPath(folder);
            using (var handle = CreateFile(path, 0, 7, IntPtr.Zero, 3, 0x02000000, IntPtr.Zero)) {
                if (!handle.IsInvalid) {
                    var buffer = new StringBuilder(32768);
                    uint n = GetFinalPathNameByHandle(handle, buffer, (uint)buffer.Capacity, 0);
                    if (n > 0 && n < buffer.Capacity) {
                        path = buffer.ToString();
                        if (path.StartsWith(@"\\?\UNC\", StringComparison.OrdinalIgnoreCase)) path = @"\\" + path.Substring(8);
                        else if (path.StartsWith(@"\\?\")) path = path.Substring(4);
                    }
                }
            }
            return path.TrimEnd('\\').ToUpperInvariant();
        }

        internal string Instance {
            get {
                string path = Canonical(State);
                using (var hash = SHA256.Create())
                    return @"Local\WHFM-" + BitConverter.ToString(hash.ComputeHash(Encoding.UTF8.GetBytes(
                        path + "|" + Port + "|" + typeof(Config).Assembly.GetName().Version + "|" + Browser)));
            }
        }
    }

    internal sealed class Backend : IDisposable {
        readonly Config config;
        Process child;
        Task<string> errors;
        bool reported;
        readonly CancellationTokenSource monitor = new CancellationTokenSource();
        internal bool Owned { get; private set; }
        internal string Address { get; private set; }
        internal event Action Exited;

        internal Backend(Config config) { this.config = config; }

        internal async Task Start(CancellationToken cancel) {
            var python = Path.Combine(config.Root, "runtime", "python.exe");
            if (!File.Exists(python) || !File.Exists(Path.Combine(config.Root, "whfm", "__main__.py")))
                throw new FileNotFoundException(Config.Text("Extract the entire WHFM ZIP before starting.",
                                                          "Entpacke das gesamte WHFM-ZIP vor dem Start."));
            var start = new ProcessStartInfo(python,
                "-B -m whfm --desktop --no-browser --port " + config.Port + " --state-dir " + config.QuotedState) {
                WorkingDirectory = config.Root, UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true,
                StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8
            };
            start.EnvironmentVariables["PYTHONUTF8"] = "1";
            child = Process.Start(start);
            errors = child.StandardError.ReadToEndAsync();
            var first = child.StandardOutput.ReadLineAsync();
            if (await Task.WhenAny(first, Task.Delay(TimeSpan.FromMinutes(3), cancel)) != first) {
                child.StandardInput.Close();
                cancel.ThrowIfCancellationRequested();
                throw new TimeoutException(Config.Text("Starting WHFM took too long. Check that the library drive is available.",
                    "Der Start dauert zu lange. Prüfe, ob das Laufwerk der Bibliothek erreichbar ist."));
            }
            cancel.ThrowIfCancellationRequested();
            string line = await first;
            if (String.IsNullOrEmpty(line)) {
                string reason = await Task.WhenAny(errors, Task.Delay(2000, cancel)) == errors ? (await errors).Trim() : "";
                throw new InvalidOperationException(reason.Length == 0 ? Config.Text("WHFM could not start.",
                    "WHFM konnte nicht starten.") : reason);
            }
            var reply = new JavaScriptSerializer().Deserialize<Dictionary<string,string>>(line);
            if (reply == null || !reply.ContainsKey("url") || !reply.ContainsKey("status") ||
                reply["url"].TrimEnd('/') != "http://127.0.0.1:" + config.Port ||
                (reply["status"] != "ready" && reply["status"] != "existing"))
                throw new InvalidDataException(Config.Text("Unexpected WHFM startup response.",
                                                          "Unerwartete Antwort beim Start von WHFM."));
            Address = reply["url"].TrimEnd('/') + "/";
            Owned = reply["status"] == "ready";
            if (Owned) {
                child.Exited += (s, e) => Exited?.Invoke();
                child.EnableRaisingEvents = true;
                _ = child.StandardOutput.ReadToEndAsync();
            } else _ = WatchAttached(monitor.Token);
        }

        async Task WatchAttached(CancellationToken cancel) {
            string expectedState = Config.Canonical(config.State);
            int failures = 0;
            while (!cancel.IsCancellationRequested) {
                try {
                    await Task.Delay(5000, cancel);
                    var request = (HttpWebRequest)WebRequest.Create(Address + "api/health");
                    request.AllowAutoRedirect = false;
                    request.Proxy = null;
                    request.KeepAlive = false;
                    request.ReadWriteTimeout = request.Timeout = 4000;
                    using (var deadline = CancellationTokenSource.CreateLinkedTokenSource(cancel)) {
                        deadline.CancelAfter(4000);
                        using (deadline.Token.Register(request.Abort))
                        using (var response = (HttpWebResponse)await request.GetResponseAsync())
                        using (var reader = new StreamReader(response.GetResponseStream())) {
                            if (response.StatusCode != HttpStatusCode.OK || response.ContentLength > 65536)
                                throw new InvalidDataException();
                            var info = new JavaScriptSerializer {MaxJsonLength=65536}
                                .Deserialize<Dictionary<string,string>>(await reader.ReadToEndAsync());
                            if (info["app"] != "WHFM" || !String.Equals(info["state_dir"].TrimEnd('\\'), expectedState, StringComparison.OrdinalIgnoreCase) ||
                                info["version"] != typeof(Config).Assembly.GetName().Version.ToString(3))
                                throw new InvalidDataException();
                        }
                    }
                    failures = 0;
                } catch (Exception) {
                    if (cancel.IsCancellationRequested) return;
                    if (++failures >= 2) { Exited?.Invoke(); return; }
                }
            }
        }

        internal async Task Stop() {
            monitor.Cancel();
            if (child == null) return;
            if (!child.HasExited) {
                try {
                    if (Owned) child.StandardInput.WriteLine("close");
                    child.StandardInput.Close();
                } catch (IOException) { }
                catch (ObjectDisposedException) { }
                await Task.Run(() => child.WaitForExit());
            }
            if (Owned && child.ExitCode != 0 && !reported) {
                reported = true;
                string reason = (await errors).Trim();
                throw new InvalidOperationException(reason.Length > 0 ? reason : Config.Text(
                    "WHFM could not finish all operations. Check the library before continuing.",
                    "WHFM konnte nicht alle Vorgänge abschließen. Prüfe die Bibliothek, bevor du fortfährst."));
            }
        }

        public void Dispose() {
            monitor.Cancel();
            monitor.Dispose();
            child?.Dispose();
        }
    }

    internal static class Program {
        [STAThread]
        static int Main(string[] args) {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            try {
                var config = new Config(args);
                bool first;
                using (var activate = new EventWaitHandle(false, EventResetMode.AutoReset, config.Instance, out first))
                using (var closing = new EventWaitHandle(false, EventResetMode.ManualReset, config.Instance + "-closing")) {
                    if (!first) {
                        if (closing.WaitOne(0)) {
                            MessageBox.Show(Config.Text("WHFM is closing. Start it again when the window closes.",
                                "WHFM wird beendet. Starte es erneut, sobald sich das Fenster geschlossen hat."), "WHFM");
                            return 1;
                        }
                        activate.Set();
                        return 0;
                    }
                    using (var service = new Backend(config))
                    using (var window = new MainWindow(config, service)) {
                        window.ClosingChanged += value => { if (value) closing.Set(); else closing.Reset(); };
                        IntPtr handle = window.Handle;
                        var wait = ThreadPool.RegisterWaitForSingleObject(activate,
                            (unused, timedOut) => window.BringBack(), null, Timeout.Infinite, false);
                        try { Application.Run(window); }
                        finally { wait.Unregister(null); }
                        return window.ExitCode;
                    }
                }
            } catch (Exception ex) {
                MessageBox.Show(ex.Message, "WHFM", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }
        }
    }
}
