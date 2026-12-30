using System;
using System.Diagnostics;
using System.Drawing;
using System.Runtime.InteropServices;
using Microsoft.Win32;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace Whfm {
    internal sealed class MainWindow : Form {
        const int ImmersiveDarkMode = 20;
        const int SettingChange = 0x001A, ThemeChanged = 0x031A;

        [DllImport("dwmapi.dll")]
        static extern int DwmSetWindowAttribute(IntPtr handle, int attribute, ref int value, int size);

        internal static bool DarkCaption(object lightTheme, bool highContrast) {
            return !highContrast && lightTheme is int && (int)lightTheme == 0;
        }

        void ApplyCaption() {
            // The Windows app theme controls the native frame independently of the page theme.
            int dark = 0;
            try {
                var light = Registry.GetValue(@"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
                                              "AppsUseLightTheme", 1);
                dark = DarkCaption(light, SystemInformation.HighContrast) ? 1 : 0;
            } catch (System.Security.SecurityException) { }
            catch (UnauthorizedAccessException) { }
            catch (System.IO.IOException) { }
            DwmSetWindowAttribute(Handle, ImmersiveDarkMode, ref dark, sizeof(int));
        }

        protected override void OnHandleCreated(EventArgs e) {
            base.OnHandleCreated(e);
            ApplyCaption();
        }

        protected override void WndProc(ref Message m) {
            base.WndProc(ref m);
            if ((m.Msg == SettingChange || m.Msg == ThemeChanged) && IsHandleCreated && !IsDisposed)
                ApplyCaption();
        }

        readonly Config config;
        readonly Backend service;
        readonly Label message;
        readonly Button open, exit;
        readonly TableLayoutPanel panel;
        BrowserView browser;
        Task startup;
        readonly CancellationTokenSource cancel = new CancellationTokenSource();
        bool stopping, canExit, checking, cancelClose;
        UpdateDialog updateDialog;
        PreparedUpdate installed;
        bool restartRequested;
        internal event Action<bool> ClosingChanged;
        internal int ExitCode { get; private set; }

        internal MainWindow(Config config, Backend service) {
            this.config = config;
            this.service = service;
            Text = "WHFM";
            Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            AutoScaleMode = AutoScaleMode.Dpi;
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = Color.FromArgb(16, 22, 19);
            ForeColor = Color.FromArgb(234, 241, 232);
            Font = new Font("Segoe UI", 10.5f);
            MinimumSize = new Size(380, 250);
            var area = Screen.FromControl(this).WorkingArea;
            Size = new Size(Math.Min(1300, area.Width * 9 / 10), Math.Min(860, area.Height * 9 / 10));
            panel = new TableLayoutPanel {
                Dock = DockStyle.Fill, ColumnCount = 1, RowCount = 3, Padding = new Padding(30, 20, 30, 20)
            };
            panel.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
            panel.RowStyles.Add(new RowStyle(SizeType.Percent, 44));
            panel.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            panel.RowStyles.Add(new RowStyle(SizeType.Percent, 56));
            panel.Controls.Add(new Label {
                Text = "WHFM", ForeColor = Color.FromArgb(181, 237, 133),
                Font = new Font("Segoe UI", 19, FontStyle.Bold), AutoSize = true, Anchor = AnchorStyles.Bottom
            });
            message = new Label { Anchor = AnchorStyles.None, AutoSize = true,
                TextAlign = ContentAlignment.MiddleCenter, Margin = new Padding(0, 10, 0, 20),
                Text = Config.Text("Opening the library…", "Bibliothek wird geöffnet…") };
            panel.Controls.Add(message);
            var buttons = new FlowLayoutPanel {AutoSize = true, Anchor = AnchorStyles.Top};
            open = MakeButton(Config.Text("Open in browser", "Im Browser öffnen"), OpenBrowser);
            exit = MakeButton(Config.Text("Exit", "Beenden"), Close);
            buttons.Controls.Add(open);
            buttons.Controls.Add(exit);
            panel.Controls.Add(buttons);
            Controls.Add(panel);
            Resize += (s, e) => message.MaximumSize = new Size(Math.Max(280, ClientSize.Width - 70), 0);
            service.Exited += ServiceExited;
            Shown += (s, e) => startup = StartAsync();
            FormClosing += ClosingWindow;
        }

        static Button MakeButton(string caption, Action click) {
            var button = new Button {Text = caption, AutoSize = true, Visible = false, FlatStyle = FlatStyle.Flat,
                Padding = new Padding(10, 3, 10, 3), BackColor = Color.FromArgb(181, 237, 133),
                ForeColor = Color.FromArgb(16, 22, 19)};
            button.FlatAppearance.BorderSize = 0;
            button.Click += (s, e) => click();
            return button;
        }

        void Post(Action callback) {
            try { if (IsHandleCreated && !IsDisposed) BeginInvoke(callback); }
            catch (InvalidOperationException) { }
        }

        internal void BringBack() {
            Post(() => {
                if (stopping) return;
                if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
                Show();
                Activate();
            });
        }

        async Task StartAsync() {
            try {
                await service.Start(cancel.Token);
                if (stopping || ExitCode != 0) return;
                if (!config.Browser) {
                    try {
                        browser = new BrowserView();
                        if (service.Owned) browser.UpdateRequested += OfferUpdate;
                        var load = browser.Load(this, service.Address, config.State, WebError, cancel.Token);
                        if (await Task.WhenAny(load, Task.Delay(30000, cancel.Token)) != load) {
                            cancel.Cancel();
                            _ = load.ContinueWith(t => { var ignored = t.Exception; }, TaskContinuationOptions.OnlyOnFaulted);
                            throw new TimeoutException(Config.Text("WebView2 took too long to start.", "WebView2 braucht zu lange zum Starten."));
                        }
                        await load;
                        if (!stopping && ExitCode == 0) {
                            panel.Visible = false;
                            browser.Show();
                        }
                        return;
                    } catch (Exception ex) {
                        if (stopping || ExitCode != 0) return;
                        BrowserMode(Config.Text("The app window is unavailable.", "Das App-Fenster ist nicht verfügbar.") +
                                    Environment.NewLine + ex.Message);
                        return;
                    }
                }
                BrowserMode("");
            } catch (Exception ex) {
                if (!stopping) {
                    ExitCode = 1;
                    ShowMessage(ex.Message, false);
                }
            }
        }

        void ServiceExited() {
            Post(() => {
                if (stopping) return;
                ExitCode = 1;
                updateDialog?.Close();
                if (browser?.Loaded == true && !panel.Visible) {
                    _ = browser.Disconnected();
                    var banner = new Label {Dock = DockStyle.Top, AutoSize = false, Height = 62,
                        TextAlign = ContentAlignment.MiddleCenter, BackColor = Color.FromArgb(86, 45, 28),
                        ForeColor = Color.White, Text = Config.Text(
                        "WHFM lost its connection. Copy unsaved text before restarting the app.",
                        "Verbindung zu WHFM verloren. Kopiere offene Texte, bevor du die App neu startest.")};
                    Controls.Add(banner);
                    banner.BringToFront();
                    var drafts = MakeButton(Config.Text("Unsaved text", "Offene Texte"), ShowDrafts);
                    drafts.Visible = true;
                    drafts.Dock = DockStyle.Bottom;
                    Controls.Add(drafts);
                    drafts.BringToFront();
                    return;
                }
                ShowMessage(Config.Text("The WHFM service stopped. Close the window and restart WHFM.",
                    "Der WHFM-Dienst wurde beendet. Schließe das Fenster und starte WHFM erneut."), false);
            });
        }

        async void ShowDrafts() {
            try {
                string text = await browser.Drafts();
                if (IsDisposed || stopping) return;
                using (var dialog = new Form {Text = Config.Text("Unsaved text", "Offene Texte"), Width = 660, Height = 480,
                        StartPosition = FormStartPosition.CenterParent, ShowInTaskbar = false, Icon = Icon}) {
                    dialog.Controls.Add(new TextBox {Multiline = true, Dock = DockStyle.Fill, ReadOnly = true,
                        ScrollBars = ScrollBars.Vertical, Font = Font, Text = String.IsNullOrEmpty(text)
                            ? Config.Text("No draft text available.", "Keine offenen Texte verfügbar.")
                            : text.Replace("\r\n", "\n").Replace("\n", Environment.NewLine)});
                    dialog.ShowDialog(this);
                }
            } catch (Exception ex) { if (!IsDisposed) MessageBox.Show(this, ex.Message, "WHFM"); }
        }

        void ShowMessage(string text, bool fallback) {
            browser?.Hide();
            panel.Visible = true;
            panel.BringToFront();
            message.Text = text;
            open.Visible = fallback;
            exit.Visible = !stopping;
        }

        void WebError(string reason) {
            if (!stopping && ExitCode == 0) BrowserMode(reason, false);
        }

        void BrowserMode(string reason, bool openNow = true) {
            Size = new Size(600, 370);
            CenterToScreen();
            string hint = service.Owned
                ? Config.Text("Leave this window open while using WHFM in the browser.",
                              "Lass dieses Fenster offen, solange du WHFM im Browser verwendest.")
                : Config.Text("WHFM is already running. You can close this window.",
                              "WHFM läuft bereits. Du kannst dieses Fenster schließen.");
            ShowMessage((reason + Environment.NewLine + hint + Environment.NewLine + service.Address).Trim(), true);
            if (openNow) OpenBrowser();
        }

        void OpenBrowser() {
            try { OpenUrl(service.Address); }
            catch (Exception) { message.Text = Config.Text("Open this address in your browser", "Öffne diese Adresse im Browser")
                + Environment.NewLine + service.Address; }
        }

        internal static void OpenUrl(string uri) {
            Process.Start(new ProcessStartInfo(uri) {UseShellExecute = true})?.Dispose();
        }

        void OfferUpdate() {
            if (IsDisposed || checking || stopping || ExitCode != 0 || !service.Owned ||
                updateDialog != null || browser?.Loaded != true || panel.Visible) return;
            bool restart;
            try {
                using (var dialog = new UpdateDialog(config, service.Address, installed)) {
                    updateDialog = dialog;
                    restart = dialog.ShowDialog(this) == DialogResult.OK;
                    installed = dialog.Installed;
                }
            } finally { updateDialog = null; }
            if (restart && installed != null && !stopping && !checking && ExitCode == 0) {
                restartRequested = true;
                Close();
            }
        }

        async void ClosingWindow(object sender, FormClosingEventArgs e) {
            if (canExit) return;
            e.Cancel = true;
            if (stopping) return;
            if (updateDialog != null) { updateDialog.Close(); return; }
            if (checking) {
                cancelClose = true;
                return;
            }
            var next = restartRequested ? installed : null;
            restartRequested = false;  // A cancelled or failed close must never restart on a later close.
            if (next != null && (!service.Owned || ExitCode != 0 || browser?.Loaded != true)) return;
            cancelClose = false;
            checking = true;
            try {
                if (next != null) {
                    try {
                        await Task.Run(() => {
                            next.Release.CheckChoice(service.Address, cancel.Token);
                            next.CheckFolder(next.Folder, cancel.Token);
                        });
                    } catch (Exception ex) {
                        if (!cancelClose) MessageBox.Show(this, Config.Text(
                            "WHFM will stay open. Check the update folder before restarting.",
                            "WHFM bleibt geöffnet. Prüfe den Updateordner vor dem Neustart.")
                            + Environment.NewLine + next.Folder + Environment.NewLine + ex.Message,
                            "WHFM", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                        return;
                    }
                    if (cancelClose || ExitCode != 0) return;
                }
                if (browser?.Loaded == true) {
                    string status = await browser.Status();
                    if (status == "pending" && ExitCode == 0) {
                        Text = Config.Text("WHFM – Finishing pending work…", "WHFM – Laufende Vorgänge werden abgeschlossen…");
                        try {
                            while (status == "pending" && ExitCode == 0 && !cancelClose) {
                                await Task.Delay(250);
                                status = await browser.Status();
                            }
                        } finally { Text = "WHFM"; }
                    }
                    if (cancelClose) return;
                    if (status == "failure") {
                        string warning;
                        try { warning = await browser.SaveWarning(); } catch { warning = null; }
                        MessageBox.Show(this, warning ?? Config.Text("Unable to confirm the last save.",
                            "Die letzte Speicherung konnte nicht bestätigt werden."), "WHFM",
                            MessageBoxButtons.OK, MessageBoxIcon.Warning);
                        return;
                    }
                    if (next != null && status != "ready") {
                        MessageBox.Show(this, Config.Text(
                            "Save open edits and finish your downloads before restarting. The new copy is ready in ",
                            "Speichere offene Änderungen und warte auf die Downloads. Die neue Version liegt in ")
                            + next.Folder, "WHFM", MessageBoxButtons.OK, MessageBoxIcon.Information);
                        return;
                    }
                    if (status != "ready" && MessageBox.Show(this, Config.Text(
                        "Some changes or downloads may be unfinished. Close and discard any unsaved changes?",
                        "Änderungen oder Downloads sind möglicherweise noch offen. Schließen und ungespeicherte Änderungen verwerfen?"),
                        "WHFM", MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) != DialogResult.Yes) return;
                    if (cancelClose) return;
                }
                if (next != null && (ExitCode != 0 || !service.Owned || cancelClose)) return;
                stopping = true;
                ClosingChanged?.Invoke(true);
                cancel.Cancel();
                ShowMessage(Config.Text("Finishing file operations…", "Dateivorgänge werden abgeschlossen…"), false);
                await Task.Yield();
                if (startup != null) await startup;
                await service.Stop();
                if (next != null && ExitCode == 0 && service.Owned) {
                    try {
                        var start = await Task.Run(() => next.Restart(config));
                        using (var child = Process.Start(start)) {
                            if (child == null) throw new InvalidOperationException();
                        }
                    } catch (Exception ex) {
                        ExitCode = 1;
                        MessageBox.Show(this, Config.Text(
                            "The new version could not start. Your previous version remains available.",
                            "Die neue Version konnte nicht starten. Deine bisherige Version bleibt verfügbar.")
                            + Environment.NewLine + next.Folder + Environment.NewLine + ex.Message,
                            "WHFM", MessageBoxButtons.OK, MessageBoxIcon.Error);
                    }
                }
                canExit = true;
                Close();
            } catch (Exception ex) {
                stopping = false;
                ClosingChanged?.Invoke(false);
                ExitCode = 1;
                browser = null;
                ShowMessage(ex.Message, false);
            } finally { checking = false; }
        }
    }
}
