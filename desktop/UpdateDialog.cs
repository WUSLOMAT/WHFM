using System;
using System.Drawing;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace Whfm {
    // This confirmation belongs to the native window and cannot be accepted by page script.
    internal sealed class UpdateDialog : Form {
        readonly CancellationTokenSource cancel = new CancellationTokenSource();
        readonly Label heading, detail;
        readonly Button primary, secondary;
        readonly ProgressBar bar;
        readonly Config config;
        readonly string address;
        ProgramUpdate offer;
        bool busy, userCancelled;
        internal PreparedUpdate Installed { get; private set; }

        internal UpdateDialog(Config config, string address, PreparedUpdate installed) {
            this.config = config;
            this.address = address;
            Installed = installed;
            Text = Config.Text("WHFM update", "WHFM-Update");
            Font = new Font("Segoe UI", 10);
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = MinimizeBox = ShowInTaskbar = false;
            StartPosition = FormStartPosition.CenterParent;
            AutoScaleMode = AutoScaleMode.Dpi;
            ClientSize = new Size(540, 300);
            var layout = new TableLayoutPanel {Dock=DockStyle.Fill, Padding=new Padding(20), ColumnCount=1, RowCount=4};
            layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent,100));
            layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            layout.RowStyles.Add(new RowStyle(SizeType.Percent,100));
            layout.RowStyles.Add(new RowStyle(SizeType.Absolute,30));
            layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            heading = new Label {Text=Text, AutoSize=true, Font=new Font(Font.FontFamily,15,FontStyle.Bold)};
            detail = new Label {Dock=DockStyle.Fill, Padding=new Padding(0,10,0,4), AutoEllipsis=true};
            bar = new ProgressBar {Dock=DockStyle.Fill, Maximum=100, Visible=false};
            var actions = new FlowLayoutPanel {Dock=DockStyle.Fill, AutoSize=true, FlowDirection=FlowDirection.RightToLeft};
            secondary = new Button {Text=Config.Text("Cancel","Abbrechen"), AutoSize=true, Padding=new Padding(10,4,10,4)};
            primary = new Button {Text=Config.Text("Download and install","Laden und installieren"),
                                  AutoSize=true, Padding=new Padding(10,4,10,4), Visible=false};
            primary.Click += (s,e) => { if (!busy) { if (Installed != null) DialogResult = DialogResult.OK; else StartDownload(); } };
            secondary.Click += (s,e) => Close();
            actions.Controls.Add(secondary);
            actions.Controls.Add(primary);
            layout.Controls.Add(heading);
            layout.Controls.Add(detail);
            layout.Controls.Add(bar);
            layout.Controls.Add(actions);
            Controls.Add(layout);
            Shown += (s,e) => ReadOffer();
            KeyPreview = true;
            KeyDown += (s,e) => { if (e.KeyCode == Keys.Escape) { e.SuppressKeyPress = true; Close(); } };
            FormClosing += (s,e) => {
                if (!busy) return;
                e.Cancel = true;
                userCancelled = true;
                cancel.Cancel();
                secondary.Enabled = false;
                detail.Text = Config.Text("Cancelling…","Abbruch läuft…");
            };
        }

        protected override void Dispose(bool disposing) {
            if (disposing) cancel.Dispose();
            base.Dispose(disposing);
        }

        async void ReadOffer() {
            busy = true;
            detail.Text = Config.Text("Checking the update…","Update wird geprüft…");
            try {
                offer = await Task.Run(() => ProgramUpdate.FromService(address, cancel.Token));
                if (cancel.IsCancellationRequested) return;
                if (Installed != null && Installed.Release.Tag == offer.Tag && Installed.Release.Size == offer.Size) {
                    if (System.IO.Directory.Exists(Installed.Folder)) { Ready(); return; }
                }
                Installed = null;
                string target = offer.Target(config.Root);
                heading.Text = OfferTitle(offer);
                if (Directory.Exists(target) || File.Exists(target)) {
                    // Across sessions we no longer have the file hashes from the verified ZIP.
                    detail.Text = ExistingFolder(offer.Version, target);
                    secondary.Text = Config.Text("Close","Schließen");
                    return;
                }
                detail.Text = Config.Text(
                    "Download the portable app from github.com/WUSLOMAT/WHFM and install it in a new folder? Keep your current version and back up your library first.",
                    "Die portable App von github.com/WUSLOMAT/WHFM laden und in einem neuen Ordner installieren? Die bisherige Version bleibt erhalten. Sichere vorher deine Bibliothek.")
                    + Environment.NewLine + Environment.NewLine + target;
                primary.Visible = true;
            } catch (Exception ex) { Failed(ex); }
            finally { EndWork(); }
        }

        async void StartDownload() {
            busy = true;
            primary.Visible = false;
            bar.Visible = true;
            bar.Value = 0;
            detail.Text = Config.Text("Downloading…","Download läuft…");
            var progress = new Progress<int>(value => {
                if (IsDisposed || !busy || cancel.IsCancellationRequested) return;
                bar.Value = Math.Min(100,(int)((long)value * 100 / offer.Size));
                detail.Text = bar.Value < 100
                    ? Config.Text("Downloading… ","Download läuft… ") + bar.Value + "%"
                    : Config.Text("Checking and installing…","Prüfung und Installation laufen…");
            });
            try {
                // A slow line may take as long as it needs. ProgramUpdate.Read gives up when nothing arrives any more.
                Installed = await Task.Run(() => offer.Prepare(config, address, ((IProgress<int>)progress).Report, cancel.Token));
                Ready();
            } catch (Exception ex) { Failed(ex); }
            finally { EndWork(); }
        }

        void EndWork() {
            busy = false;
            if (userCancelled) Close();
        }

        void Ready() {
            heading.Text = "WHFM " + Installed.Release.Version + Config.Text(" installed"," installiert");
            detail.Text = Config.Text("Restart WHFM now? You can also start the new copy later from this folder.",
                "WHFM jetzt neu starten? Du kannst die neue Version auch später aus diesem Ordner starten.")
                + Environment.NewLine + Environment.NewLine + Installed.Folder;
            bar.Visible = false;
            primary.Text = Config.Text("Restart now","Jetzt neu starten");
            primary.Visible = true;
            secondary.Enabled = true;
            secondary.Text = Config.Text("Later","Später");
            secondary.Focus();
        }

        static string OfferTitle(ProgramUpdate release) =>
            "WHFM " + release.Version + "   ·   " + (release.Size / 1048576.0).ToString("0.0") + " MB";

        static string ExistingFolder(string version, string target) {
            string message = Config.Text("This location is already in use. WHFM will leave it unchanged.",
                "Dieses Ziel ist schon belegt. WHFM lässt es unverändert.");
            if (File.Exists(Path.Combine(target, "WHFM.exe")))
                message += Config.Text(" If you already installed WHFM " + version + " here, open WHFM.exe in this folder.",
                    " Falls du WHFM " + version + " hier schon installiert hast, öffne WHFM.exe in diesem Ordner.");
            return message + Environment.NewLine + Environment.NewLine + target;
        }

        static string FailureMessage(Exception error) {
            for (Exception cause = error; cause != null; cause = cause.InnerException) {
                if (cause is TimeoutException || cause is SocketException ||
                    cause is WebException web && (web.Status == WebExceptionStatus.Timeout ||
                        web.Status == WebExceptionStatus.ConnectionClosed || web.Status == WebExceptionStatus.ReceiveFailure ||
                        web.Status == WebExceptionStatus.ConnectFailure || web.Status == WebExceptionStatus.KeepAliveFailure))
                    return Config.Text("The connection was interrupted. Check your internet connection and try again.",
                        "Die Verbindung wurde unterbrochen. Prüfe deine Internetverbindung und versuche es erneut.");
            }
            return error.Message;
        }

        void Failed(Exception error) {
            heading.Text = Config.Text("Update not installed", "Update nicht installiert");
            detail.Text = Config.Text("Your current version is unchanged. You can also open the release on GitHub.",
                "Deine bisherige Version bleibt erhalten. Du kannst den Release auch auf GitHub öffnen.")
                + Environment.NewLine + Environment.NewLine + FailureMessage(error);
            bar.Visible = primary.Visible = false;
            secondary.Text = Config.Text("Close","Schließen");
        }
    }
}
