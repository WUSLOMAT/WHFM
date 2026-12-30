using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace Whfm {
    internal sealed class BrowserView {
        WebView2 view;
        internal event Action UpdateRequested;
        readonly HashSet<CoreWebView2DownloadOperation> downloads = new HashSet<CoreWebView2DownloadOperation>();

        internal async Task Load(Form owner, string address, string state, Action<string> failure, CancellationToken cancel) {
            var origin = new Uri(address);
            CoreWebView2Environment.SetLoaderDllFolderPath(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "runtime", "desktop"));
            var environment = await CoreWebView2Environment.CreateAsync(null, Path.Combine(state, "WebView2"));
            cancel.ThrowIfCancellationRequested();
            view = new WebView2 {Dock = DockStyle.Fill, DefaultBackgroundColor = Color.FromArgb(16, 22, 19)};
            owner.Controls.Add(view);
            view.SendToBack();
            await view.EnsureCoreWebView2Async(environment);
            cancel.ThrowIfCancellationRequested();
            var core = view.CoreWebView2;
            core.Settings.AreHostObjectsAllowed = false;
            core.Settings.IsWebMessageEnabled = false;
            core.Settings.IsPasswordAutosaveEnabled = false;
            core.Settings.IsGeneralAutofillEnabled = false;
            core.Settings.AreDevToolsEnabled = false;
            await core.AddScriptToExecuteOnDocumentCreatedAsync("window.whfmDesktop = true");
            if (UpdateRequested != null)
                await core.AddScriptToExecuteOnDocumentCreatedAsync("window.whfmCanUpdate = true");
            cancel.ThrowIfCancellationRequested();
            core.PermissionRequested += (s, e) => e.State = CoreWebView2PermissionState.Deny;
            core.WindowCloseRequested += (s, e) => owner.Close();
            core.NavigationStarting += (s, e) => {
                if (e.Uri == address + "desktop/update") {
                    e.Cancel = true;
                    if (e.IsUserInitiated && Local(core.Source, origin) && UpdateRequested != null)
                        owner.BeginInvoke(new Action(() => UpdateRequested?.Invoke()));
                    return;
                }
                if (Local(e.Uri, origin)) return;
                e.Cancel = true;
                if (e.IsUserInitiated) External(e.Uri);
            };
            core.FrameNavigationStarting += (s, e) => e.Cancel = true;
            core.NewWindowRequested += (s, e) => {
                e.Handled = true;
                if (e.IsUserInitiated) External(e.Uri);
            };
            core.WebResourceResponseReceived += (s, e) => {
                string uri = e.Request.Uri;
                if (!Local(uri, origin) || !new Uri(uri).AbsolutePath.StartsWith("/api/export/download/", StringComparison.Ordinal))
                    return;
                // Expired links return an HTTP error and never reach DownloadStarting.
                // A slow but accepted export stays tracked until its native handoff.
                if (e.Response.StatusCode >= 400 || e.Response.StatusCode == 0) {
                    var encoded = new System.Web.Script.Serialization.JavaScriptSerializer().Serialize(uri);
                    _ = core.ExecuteScriptAsync("desktopDownloadFailed(" + encoded + ")");
                }
            };
            core.DownloadStarting += (s, e) => {
                var operation = e.DownloadOperation;
                if (!Local(operation.Uri, origin) || !new Uri(operation.Uri).AbsolutePath.StartsWith("/api/export/download/", StringComparison.Ordinal)) {
                    e.Cancel = true;
                    return;
                }
                downloads.Add(operation);
                var encoded = new System.Web.Script.Serialization.JavaScriptSerializer().Serialize(operation.Uri);
                _ = core.ExecuteScriptAsync("startingDownloads.delete(" + encoded + ")");
                operation.StateChanged += (sender, unused) => {
                    if (operation.State != CoreWebView2DownloadState.InProgress) downloads.Remove(operation);
                };
            };
            core.NavigationCompleted += (s, e) => {
                if (!e.IsSuccess && e.WebErrorStatus != CoreWebView2WebErrorStatus.OperationCanceled)
                    failure(Config.Text("WHFM could not load its local page.", "WHFM konnte die lokale Seite nicht laden."));
            };
            core.ProcessFailed += (s, e) => {
                if (e.ProcessFailedKind == CoreWebView2ProcessFailedKind.BrowserProcessExited ||
                    e.ProcessFailedKind == CoreWebView2ProcessFailedKind.RenderProcessExited)
                    failure(Config.Text("The app window stopped responding.", "Das App-Fenster reagiert nicht mehr."));
            };
            Loaded = true;
            core.Navigate(address);
        }

        static bool Local(string value, Uri origin) {
            Uri uri;
            return Uri.TryCreate(value, UriKind.Absolute, out uri) && uri.Scheme == "http" &&
                uri.Host == "127.0.0.1" && uri.Port == origin.Port && uri.UserInfo.Length == 0;
        }

        static void External(string value) {
            Uri uri;
            if (!Uri.TryCreate(value, UriKind.Absolute, out uri) || uri.Scheme != "https" ||
                uri.Host != "github.com" || !uri.IsDefaultPort || uri.UserInfo.Length != 0) return;
            try { MainWindow.OpenUrl(uri.AbsoluteUri); }
            catch (Exception ex) { MessageBox.Show(ex.Message, "WHFM"); }
        }

        internal bool Loaded { get; private set; }

        internal async Task<string> Status() {
            if (!Loaded) return "ready";
            try {
                var result = view.CoreWebView2.ExecuteScriptAsync("desktopCloseState()");
                if (await Task.WhenAny(result, Task.Delay(2500)) != result) return "unknown";
                string state = (await result).Trim('"');
                return state == "ready" && downloads.Count > 0 ? "draft" : state;
            } catch (Exception) { return "unknown"; }
        }

        internal async Task<bool> NeedsConfirmation() { return await Status() != "ready"; }

        internal async Task<string> SaveWarning() {
            var answer = await view.CoreWebView2.ExecuteScriptAsync("desktopSaveWarning()");
            return new System.Web.Script.Serialization.JavaScriptSerializer().Deserialize<string>(answer);
        }

        internal async Task Disconnected() {
            try { await view.CoreWebView2.ExecuteScriptAsync("desktopDisconnected()"); }
            catch (Exception) { /* The native banner stays available when the renderer is gone. */ }
        }

        internal async Task<string> Drafts() {
            string data = await view.CoreWebView2.ExecuteScriptAsync("desktopDraftText()");
            return new System.Web.Script.Serialization.JavaScriptSerializer().Deserialize<string>(data);
        }

        internal void Show() { view.BringToFront(); view.Focus(); }
        internal void Hide() { if (view != null) view.Visible = false; }
    }
}
