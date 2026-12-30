using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Net;
using System.Runtime.InteropServices;
using System.Runtime.ExceptionServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;

namespace Whfm {
    // All network and file locations come from the launcher. The page can only request
    // opening the confirmation dialog, never supply a download address or a command.
    internal sealed class ProgramUpdate {
        internal const int Limit = 256 * 1024 * 1024;
        const string Repository = "WUSLOMAT/WHFM";
        const string Metadata = "https://api.github.com/repos/" + Repository + "/releases/latest";
        const string Releases = "https://github.com/" + Repository + "/releases/";
        internal readonly string Version, Tag, Digest;
        internal readonly int Size;
        internal string Download => Releases + "download/" + Tag + "/WHFM-" + Version + ".zip";

        ProgramUpdate(string tag, int size, string digest) {
            Tag = tag;
            Version = tag.TrimStart('v');
            Size = size;
            Digest = digest;
        }

        static InvalidDataException Invalid() => new InvalidDataException(Config.Text(
            "The WHFM update could not be verified. Open the release page to check the download.",
            "WHFM konnte das Update nicht prüfen. Prüfe den Download auf der Release-Seite."));

        static string TextValue(Dictionary<string,object> row, string key) {
            object value;
            return row != null && row.TryGetValue(key, out value) ? value as string : null;
        }

        static Dictionary<string,object> Parse(string json) {
            var value = new JavaScriptSerializer {MaxJsonLength=524288, RecursionLimit=30}
                .Deserialize<Dictionary<string,object>>(json);
            if (value == null) throw Invalid();
            return value;
        }

        internal static ProgramUpdate Offer(string snapshot, System.Version current) {
            var status = Parse(snapshot);
            object raw;
            if (!status.TryGetValue("preference", out raw) || !true.Equals(raw) ||
                TextValue(status, "status") != "available" || !status.TryGetValue("release", out raw)) throw Invalid();
            var release = raw as Dictionary<string,object>;
            string version = TextValue(release, "version"), url = TextValue(release, "url");
            if (version == null || !Regex.IsMatch(version, @"\A(0|[1-9][0-9]{0,8})(\.(0|[1-9][0-9]{0,8})){2}\z") ||
                new System.Version(version) <= current || !release.TryGetValue("download_size", out raw) ||
                !(raw is int) || (int)raw < 1 || (int)raw > Limit) throw Invalid();
            string tag = url == Releases + "tag/v" + version ? "v" + version : version;
            if (url != Releases + "tag/" + tag) throw Invalid();
            return new ProgramUpdate(tag, (int)raw, null);
        }

        internal ProgramUpdate VerifyMetadata(string json) {
            var release = Parse(json);
            object raw;
            if (TextValue(release, "tag_name") != Tag || !release.TryGetValue("draft", out raw) || !false.Equals(raw) ||
                !release.TryGetValue("prerelease", out raw) || !false.Equals(raw) ||
                !release.TryGetValue("assets", out raw) || !(raw is System.Collections.IList)) throw Invalid();
            var assets = ((System.Collections.IList)raw).OfType<Dictionary<string,object>>()
                .Where(a => TextValue(a, "name") == "WHFM-" + Version + ".zip").ToList();
            if (assets.Count != 1) throw Invalid();
            var asset = assets[0];
            string digest = TextValue(asset, "digest");
            if (TextValue(asset, "state") != "uploaded" || TextValue(asset, "browser_download_url") != Download ||
                !asset.TryGetValue("size", out raw) || !Size.Equals(raw) || digest == null ||
                !Regex.IsMatch(digest, @"\Asha256:[a-fA-F0-9]{64}\z")) throw Invalid();
            return new ProgramUpdate(Tag, Size, digest.Substring(7));
        }

        static void Read(string url, int limit, Stream output, CancellationToken cancel,
                         Action<int> progress = null, bool asset = false, Action beforeRequest = null) {
            var uri = new Uri(url);
            for (int hop = 0; hop <= 2; hop++) {
                cancel.ThrowIfCancellationRequested();
                beforeRequest?.Invoke();
                var request = (HttpWebRequest)WebRequest.Create(uri);
                request.UserAgent = "WHFM";
                request.AllowAutoRedirect = false;
                request.Timeout = request.ReadWriteTimeout = 15000;
                request.KeepAlive = false;
                if (uri.IsLoopback) request.Proxy = null;
                if (url == Metadata) {
                    request.Accept = "application/vnd.github+json";
                    request.Headers.Add("X-GitHub-Api-Version", "2026-03-10");
                }
                using (cancel.Register(request.Abort))
                using (var response = (HttpWebResponse)request.GetResponse()) {
                    int code = (int)response.StatusCode;
                    if (asset && (code == 301 || code == 302 || code == 303 || code == 307 || code == 308)) {
                        Uri next;
                        if (!Uri.TryCreate(response.Headers["Location"], UriKind.Absolute, out next) ||
                            next.Scheme != "https" || !next.IsDefaultPort || next.UserInfo.Length != 0 ||
                            (next.Host != "release-assets.githubusercontent.com" && next.Host != "objects.githubusercontent.com"))
                            throw Invalid();
                        uri = next;
                        continue;
                    }
                    if (code != 200 || response.ContentLength > limit) throw Invalid();
                    using (var input = response.GetResponseStream()) {
                        var buffer = new byte[65536];
                        int total = 0, count;
                        while ((count = input.Read(buffer, 0, buffer.Length)) > 0) {
                            cancel.ThrowIfCancellationRequested();
                            total += count;
                            if (total > limit) throw Invalid();
                            output.Write(buffer, 0, count);
                            progress?.Invoke(total);
                        }
                        if (asset && total != limit) throw Invalid();
                        return;
                    }
                }
            }
            throw Invalid();
        }

        static string Json(string url, CancellationToken cancel) {
            using (var stream = new MemoryStream()) {
                Read(url, 524288, stream, cancel);
                return new UTF8Encoding(false, true).GetString(stream.ToArray());
            }
        }

        internal static ProgramUpdate FromService(string address, CancellationToken cancel) {
            return Offer(Json(address + "api/updates", cancel), typeof(Config).Assembly.GetName().Version);
        }

        internal void CheckChoice(string address, CancellationToken cancel) {
            var latest = FromService(address, cancel);
            if (latest.Tag != Tag || latest.Size != Size) throw Invalid();
        }

        internal PreparedUpdate Prepare(Config config, string address, Action<int> progress, CancellationToken cancel) {
            Action consent = () => CheckChoice(address, cancel);
            return Transfer(config.Root, consent, () => Json(Metadata, cancel),
                output => Read(Download, Size, output, cancel, progress, true, consent), cancel);
        }

        internal PreparedUpdate Transfer(string root, Action consent, Func<string> metadata, Action<Stream> receive,
                                         CancellationToken cancel) {
            cancel.ThrowIfCancellationRequested();
            consent();
            var verified = VerifyMetadata(metadata());
            string target = Target(root);
            if (Directory.Exists(target) || File.Exists(target)) throw Occupied(target);
            using (var data = new FileStream(Path.Combine(Path.GetTempPath(), "whfm-" + Guid.NewGuid().ToString("N") + ".zip"),
                         FileMode.CreateNew, FileAccess.ReadWrite, FileShare.None, 65536, FileOptions.DeleteOnClose)) {
                consent();
                receive(data);
                cancel.ThrowIfCancellationRequested();
                consent();
                return verified.Install(data, root, cancel);
            }
        }

        internal string Target(string root) {
            var parent = new DirectoryInfo(root).Parent;
            if (parent == null || parent.FullName.StartsWith(@"\\", StringComparison.Ordinal)) throw Invalid();
            return Path.Combine(parent.FullName, "WHFM-" + Version);
        }

        static IOException Occupied(string target) => new IOException(Config.Text(
            "This folder already exists. WHFM will leave it unchanged.", "Dieser Ordner ist schon vorhanden und bleibt unverändert.")
            + Environment.NewLine + target);

        [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
        static extern bool CreateDirectory(string path, IntPtr security);

        static string Hex(byte[] data) => BitConverter.ToString(data).Replace("-", "").ToLowerInvariant();

        internal static string Hash(Stream stream) {
            using (var sha = SHA256.Create()) return Hex(sha.ComputeHash(stream));
        }

        static string CheckedName(string relative, string folder) {
            var segments = relative.Split('/');
            if (segments.Length > 20 || segments.Any(part => part.Length == 0 || part.Length > 150 ||
                part == "." || part.EndsWith(".", StringComparison.Ordinal) || part.EndsWith(" ", StringComparison.Ordinal) ||
                part.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0 ||
                Regex.IsMatch(part, @"\A(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³]) *(?:\.|\z)",
                    RegexOptions.IgnoreCase | RegexOptions.CultureInvariant))) throw Invalid();
            string path = Path.GetFullPath(Path.Combine(folder, relative));
            if (!path.StartsWith(folder + "\\", StringComparison.OrdinalIgnoreCase)) throw Invalid();
            return path;
        }

        // ZIPs are never unpacked over a running application. Move the directory only after
        // all files have closed and the executable and package version have been checked.
        internal PreparedUpdate Install(Stream data, string root, CancellationToken cancel) {
            cancel.ThrowIfCancellationRequested();
            data.Position = 0;
            if (Digest == null || data.Length != Size || !String.Equals(Hash(data), Digest, StringComparison.OrdinalIgnoreCase))
                throw Invalid();
            data.Position = 0;
            string target = Target(root);
            if (Directory.Exists(target) || File.Exists(target)) throw Occupied(target);
            string staging = Path.Combine(Path.GetDirectoryName(target), ".whfm-update-" + Guid.NewGuid().ToString("N"));
            if (!CreateDirectory(staging, IntPtr.Zero)) throw new IOException(Config.Text(
                "Cannot create an update folder next to WHFM. Use the manual download.",
                "Neben WHFM kann kein Updateordner erstellt werden. Nutze den manuellen Download."));
            var files = new Dictionary<string,string>(StringComparer.OrdinalIgnoreCase);
            var created = new List<string>();
            var directories = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            try {
                using (var archive = new ZipArchive(data, ZipArchiveMode.Read, true)) {
                    long remaining = 512L * 1024 * 1024;
                    if (archive.Entries.Count > 8192) throw Invalid();
                    var buffer = new byte[65536];
                    foreach (var entry in archive.Entries) {
                        cancel.ThrowIfCancellationRequested();
                        int type = (entry.ExternalAttributes >> 16) & 0xf000;
                        if ((type != 0 && type != 0x8000) || entry.Length > remaining || files.ContainsKey(entry.FullName))
                            throw Invalid();
                        string path = CheckedName(entry.FullName, staging);
                        remaining -= entry.Length;
                        string directory = Path.GetDirectoryName(path);
                        if (directory != staging) {
                            Directory.CreateDirectory(directory);
                            for (string check = directory; check != staging; check = Path.GetDirectoryName(check)) {
                                if ((File.GetAttributes(check) & FileAttributes.ReparsePoint) != 0) throw Invalid();
                                directories.Add(check);
                            }
                        }
                        using (var input = entry.Open())
                        using (var file = new FileStream(path, FileMode.CreateNew, FileAccess.ReadWrite, FileShare.None)) {
                            created.Add(path);
                            int count;
                            while ((count = input.Read(buffer, 0, buffer.Length)) > 0) {
                                cancel.ThrowIfCancellationRequested();
                                if (file.Length + count > entry.Length) throw Invalid();
                                file.Write(buffer, 0, count);
                            }
                            if (file.Length != entry.Length) throw Invalid();
                            file.Position = 0;
                            files.Add(entry.FullName, Hash(file));
                        }
                    }
                }
                foreach (string required in new[] {"WHFM.exe","WHFM.exe.config","whfm/__main__.py","whfm/__init__.py",
                         "runtime/python.exe","web/index.html","web/app.js","start.cmd"})
                    if (!files.ContainsKey(required)) throw Invalid();
                if (!files.Keys.Any(name => Regex.IsMatch(name, @"\Aruntime/python3[0-9]+[.]_pth\z"))) throw Invalid();
                string exe = Path.Combine(staging, "WHFM.exe");
                if (FileVersionInfo.GetVersionInfo(exe).FileVersion != Version + ".0" ||
                    !File.ReadAllLines(Path.Combine(staging,"whfm","__init__.py")).Contains("__version__ = \"" + Version + "\""))
                    throw Invalid();
                // Keep Windows' normal downloaded-file checks for a user-initiated launch.
                Attachment.Mark(exe, Download);
                var result = new PreparedUpdate(this, target, files);
                // A download scanner can still be examining the new file after Save returns.
                // Only wait for read access. Require the complete verification below in every case.
                WaitForReadAccess(exe, cancel);
                result.CheckFolder(staging, cancel);
                cancel.ThrowIfCancellationRequested();
                Directory.Move(staging, target);
                return result;
            } catch {
                // Remove only files created during this attempt. Never delete an existing target.
                foreach (var path in created) {
                    try { File.Delete(path); } catch (IOException) { } catch (UnauthorizedAccessException) { }
                }
                foreach (string directory in directories.OrderByDescending(s => s.Length).Concat(new[] {staging})) {
                    try { Directory.Delete(directory, false); } catch (IOException) { } catch (UnauthorizedAccessException) { }
                }
                throw;
            }
        }

        static void WaitForReadAccess(string file, CancellationToken cancel) {
            var elapsed = Stopwatch.StartNew();
            while (true) {
                cancel.ThrowIfCancellationRequested();
                try {
                    using (File.Open(file, FileMode.Open, FileAccess.Read, FileShare.Read)) return;
                } catch (Exception ex) when (ex is UnauthorizedAccessException ||
                        (ex is IOException && (ex.HResult & 0xffff) == 32)) {
                    if (elapsed.Elapsed >= TimeSpan.FromSeconds(15))
                        throw new IOException(Config.Text(
                            "Windows has not released the update for verification. Check Windows Security before trying again.",
                            "Windows hat die Datei nicht zur Prüfung freigegeben. Prüfe vor einem neuen Versuch die Windows-Sicherheit."), ex);
                    cancel.WaitHandle.WaitOne(500);
                }
            }
        }
    }

    internal sealed class PreparedUpdate {
        internal readonly string Folder;
        internal readonly ProgramUpdate Release;
        readonly Dictionary<string,string> files;

        internal PreparedUpdate(ProgramUpdate release, string folder, Dictionary<string,string> hashes) {
            Release = release;
            Folder = folder;
            files = hashes;
        }

        internal void CheckFolder(string folder, CancellationToken cancel) {
            var queue = new Stack<string>();
            queue.Push(folder);
            int found = 0;
            while (queue.Count > 0) {
                string current = queue.Pop();
                if ((File.GetAttributes(current) & FileAttributes.ReparsePoint) != 0) throw new InvalidDataException(current);
                foreach (string file in Directory.EnumerateFileSystemEntries(current)) {
                    cancel.ThrowIfCancellationRequested();
                    var attributes = File.GetAttributes(file);
                    if ((attributes & FileAttributes.ReparsePoint) != 0) throw new InvalidDataException(file);
                    if ((attributes & FileAttributes.Directory) != 0) { queue.Push(file); continue; }
                    string name = file.Substring(folder.Length+1).Replace('\\','/');
                    string digest;
                    using (var input = new FileStream(file, FileMode.Open, FileAccess.Read, FileShare.Read))
                        if (!files.TryGetValue(name, out digest) || ProgramUpdate.Hash(input) != digest)
                            throw new InvalidDataException(Config.Text("Update file changed: ", "Geänderte Updatedatei: ") + file);
                    found++;
                }
            }
            if (found != files.Count) throw new InvalidDataException(Config.Text(
                "The installed update is incomplete.", "Die installierte Aktualisierung ist unvollständig."));
        }

        internal ProcessStartInfo Restart(Config config) {
            CheckFolder(Folder, CancellationToken.None);
            return new ProcessStartInfo(Path.Combine(Folder, "WHFM.exe"),
                "--port " + config.Port + " --state-dir " + config.QuotedState) {
                UseShellExecute = true, WorkingDirectory = Folder
            };
        }
    }

    // Only the first nine methods of IAttachmentExecute are used, in Windows SDK order.
    internal static class Attachment {
        [ComImport, Guid("73db1241-1e85-4581-8e4f-a81e1d0f8c57"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        interface IAttachmentExecute {
            void SetClientTitle([MarshalAs(UnmanagedType.LPWStr)] string title);
            void SetClientGuid(ref Guid guid);
            void SetLocalPath([MarshalAs(UnmanagedType.LPWStr)] string path);
            void SetFileName([MarshalAs(UnmanagedType.LPWStr)] string name);
            void SetSource([MarshalAs(UnmanagedType.LPWStr)] string source);
            void SetReferrer([MarshalAs(UnmanagedType.LPWStr)] string referrer);
            void CheckPolicy();
            void Prompt(IntPtr owner, int prompt, out int action);
            void Save();
        }

        internal static void Mark(string path, string source) {
            // Attachment Services needs an STA. Downloads and extraction run on a pool thread.
            if (Thread.CurrentThread.GetApartmentState() == ApartmentState.STA) {
                Save(path, source);
                return;
            }
            ExceptionDispatchInfo failure = null;
            var thread = new Thread(() => {
                try { Save(path, source); }
                catch (Exception ex) { failure = ExceptionDispatchInfo.Capture(ex); }
            }) { IsBackground = true, Name = "WHFM attachment check" };
            thread.SetApartmentState(ApartmentState.STA);
            thread.Start();
            thread.Join();
            failure?.Throw();
        }

        static void Save(string path, string source) {
            var attachment = (IAttachmentExecute)Activator.CreateInstance(
                Type.GetTypeFromCLSID(new Guid("4125dd96-e03a-4103-8f70-e0597d803b9c"), true));
            try {
                attachment.SetLocalPath(path);
                attachment.SetSource(source);
                attachment.Save();
            } finally { Marshal.FinalReleaseComObject(attachment); }
        }
    }
}
