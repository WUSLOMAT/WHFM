// Optional Windows ZIP test. Exercise the shipped launcher without displaying a window.
using System;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Reflection;
using System.Runtime.InteropServices;
using Microsoft.Win32;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using System.Web.Script.Serialization;
using Microsoft.Web.WebView2.WinForms;

internal static class DesktopProbe {
    [DllImport("dwmapi.dll")]
    static extern int DwmGetWindowAttribute(IntPtr handle, int attribute, out int value, int size);
    [DllImport("dwmapi.dll")]
    static extern int DwmSetWindowAttribute(IntPtr handle, int attribute, ref int value, int size);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    static extern IntPtr SendMessage(IntPtr handle, int message, IntPtr w, IntPtr l);
    const BindingFlags Internal = BindingFlags.Instance | BindingFlags.NonPublic;
    static int result = 1;
    static string folder;
    static int port;
    static Assembly app;

    [STAThread]
    static int Main(string[] args) {
        if (args.Length != 2 || !int.TryParse(args[1], out port) || port < 1024 || port == 5179) return 2;
        folder = Path.GetFullPath(args[0]);
        if (!File.Exists(Path.Combine(folder, "settings.json"))) return 2;
        app = Assembly.LoadFrom(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "WHFM.exe"));
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        var timer = new System.Windows.Forms.Timer {Interval = 90000};
        timer.Tick += (s,e) => { Console.Error.WriteLine("Timeout"); Application.ExitThread(); };
        timer.Start();
        Application.Idle += Run;
        Application.Run();
        return result;
    }

    static object Make(string type, params object[] args) {
        return Activator.CreateInstance(app.GetType("Whfm." + type, true), Internal | BindingFlags.Public, null, args, null);
    }

    static object Call(object self, string method, params object[] args) {
        return self.GetType().GetMethod(method, Internal).Invoke(self, args);
    }

    static void Check(bool success, string message) {
        if (!success) throw new InvalidOperationException(message);
        Console.WriteLine(message + " OK");
    }

    static async void Run(object sender, EventArgs args) {
        Application.Idle -= Run;
        try {
            string url = "http://127.0.0.1:" + port + "/";
            string[] argv = {"--state-dir", folder, "--port", port.ToString()};
            object config = Make("Config", (object)argv);
            foreach (string value in new[] {"", " ", "~box", @".\~box", "././~state", @"\prefs", "/prefs", "C:", "C:box", "--browser"}) {
                bool refused = false;
                try { Make("Config", (object)new[] {"--state-dir", value}); }
                catch (TargetInvocationException e) when (e.InnerException is ArgumentException) { refused = true; }
                Check(refused, "Reject ambiguous settings argument " + value);
            }
            Make("Config", (object)new[] {"--state-dir", @".\local\~prefs"});
            object service = Make("Backend", config);
            var mode = app.GetType("Whfm.MainWindow").GetMethod("DarkCaption", BindingFlags.Static | BindingFlags.NonPublic);
            Check((bool)mode.Invoke(null, new object[]{0, false}) &&
                  !(bool)mode.Invoke(null, new object[]{1, false}) &&
                  !(bool)mode.Invoke(null, new object[]{0, true}) &&
                  !(bool)mode.Invoke(null, new object[]{null, false}), "Windows theme and contrast choices");
            using ((IDisposable)service)
            using (var form = (Form)Make("MainWindow", config, service)) {
                form.ShowInTaskbar = false;
                var handle = form.Handle;
                var light = Registry.GetValue(@"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
                    "AppsUseLightTheme", 1);
                bool expected = (bool)mode.Invoke(null, new object[]{light, SystemInformation.HighContrast});
                int value;
                int status = DwmGetWindowAttribute(handle, 20, out value, sizeof(int));
                if (status == 0) {
                    Check((value != 0) == expected, "Native title bar dark=" + (value != 0));
                    foreach (var message in new[] {0x001A, 0x031A}) {
                        int opposite = expected ? 0 : 1;
                        Check(DwmSetWindowAttribute(handle, 20, ref opposite, sizeof(int)) == 0, "Test window override");
                        SendMessage(handle, message, IntPtr.Zero, IntPtr.Zero);
                        Check(DwmGetWindowAttribute(handle, 20, out value, sizeof(int)) == 0 &&
                              (value != 0) == expected, "Title bar after change " + message);
                    }
                }
                else Console.WriteLine("DWM readback unavailable on this build. Code " + status);
                await (Task)Call(service, "Start", CancellationToken.None);
                try {
                    var owns = service.GetType().GetProperty("Owned", Internal);
                    Check((bool)owns.GetValue(service), "Started private server");
                    var second = Make("Backend", config);
                    using ((IDisposable)second) {
                        await (Task)Call(second, "Start", CancellationToken.None);
                        Check(!(bool)owns.GetValue(second), "Second launch attaches");
                        await (Task)Call(second, "Stop");
                    }
                    var browser = Make("BrowserView");
                    int updateClicks = 0;
                    Action capture = () => updateClicks++;
                    browser.GetType().GetEvent("UpdateRequested", Internal).GetAddMethod(true)
                        .Invoke(browser, new object[]{capture});
                    string failure = null;
                    Action<string> problem = message => failure = message;
                    await (Task)Call(browser, "Load", form, url, folder, problem, CancellationToken.None);
                    var view = (WebView2)browser.GetType().GetField("view", Internal).GetValue(browser);
                    var core = view.CoreWebView2;
                    bool ready = false;
                    for (int i=0; i<120 && !ready; ++i) {
                        if (failure != null) throw new InvalidOperationException(failure);
                        await Task.Delay(250);
                        ready = await core.ExecuteScriptAsync("typeof state !== 'undefined' && !!state?.entries && state.sources.length === 2") == "true";
                    }
                    Check(ready && !form.Visible && core.Source == url, "Local WebView2 with two synthetic maps");
                    Check(!core.Settings.AreHostObjectsAllowed && !core.Settings.IsWebMessageEnabled, "Host access disabled");
                    Check(await core.ExecuteScriptAsync("window.whfmDesktop === true") == "true", "Native download tracking enabled");
                    Check(await core.ExecuteScriptAsync("window.whfmCanUpdate === true") == "true", "Update capability");
                    await core.ExecuteScriptAsync("updateState = {configured:true,preference:true,status:'available'," +
                        "release:{version:'0.40.1',download_size:21900000,url:'https://github.com/WUSLOMAT/WHFM/releases/tag/v0.40.1'}};renderUpdates()");
                    string point = await core.ExecuteScriptAsync("(() => {const a=document.querySelector('#update-install');" +
                        "a.scrollIntoView({block:'center'});const r=a.getBoundingClientRect();return [r.left+r.width/2,r.top+r.height/2,r.width,r.height]})()");
                    var coordinates = new JavaScriptSerializer().Deserialize<double[]>(point);
                    Check(coordinates[2]>0 && coordinates[3]>0, "Program update action is visible");
                    // A hidden surface has no physical mouse. Dispatch one user gesture in this test only.
                    await core.CallDevToolsProtocolMethodAsync("Runtime.evaluate",
                        "{\"expression\":\"document.querySelector('#update-install').click()\",\"userGesture\":true}");
                    for (int i=0; i<40 && updateClicks==0; ++i) await Task.Delay(50);
                    Check(updateClicks==1 && core.Source==url && !form.Visible, "One update click, no navigation");
                    await core.ExecuteScriptAsync("updateState = {configured:true,preference:false,status:'offline'};renderUpdates()");
                    Check(await core.ExecuteScriptAsync("document.querySelector('#update-install').hidden")=="true", "Hidden after opt-out");
                    Check(!await (Task<bool>)Call(browser, "NeedsConfirmation"), "Idle close");
                    await core.ExecuteScriptAsync("uploads.queue.push({})");
                    Check(await (Task<string>)Call(browser, "Status") == "pending", "Pending screen capture");
                    await core.ExecuteScriptAsync("uploads.queue.pop(); versionDrafts.set('test', {})");
                    Check(await (Task<string>)Call(browser, "Status") == "draft", "Version draft");
                    await core.ExecuteScriptAsync("versionDrafts.clear()");
                    await core.ExecuteScriptAsync("startingDownloads.add('test')");
                    Check(await (Task<string>)Call(browser, "Status") == "draft", "Download waiting for headers");
                    await core.ExecuteScriptAsync("window.expiredLink = new URL('/api/export/download/expired', location.href).href;" +
                        "startingDownloads.add(expiredLink); fetch(expiredLink).catch(() => {})");
                    bool expired = false;
                    for (int i = 0; i < 50 && !expired; ++i) {
                        await Task.Delay(100);
                        expired = await core.ExecuteScriptAsync("!startingDownloads.has(expiredLink) && startingDownloads.has('test')") == "true";
                    }
                    Check(expired, "Expired export releases only its own close guard");
                    await core.ExecuteScriptAsync("startingDownloads.clear(); pendingTransfers.push({id:'recent'})");
                    Check(await (Task<string>)Call(browser, "Status") == "pending", "Transfer awaiting final result");
                    await core.ExecuteScriptAsync("pendingTransfers.pop(); detailDrafts.set('a',{values:{notes:'Alpha text'}}); detailDrafts.set('b',{values:{notes:'Beta text'}})");
                    string drafts = await (Task<string>)Call(browser, "Drafts");
                    Check(drafts.Contains("Alpha text") && drafts.Contains("Beta text"), "Both local drafts are accessible");
                    await core.ExecuteScriptAsync("detailDrafts.clear()");
                    await core.ExecuteScriptAsync("document.body.setAttribute('aria-busy','true')");
                    Check(await (Task<bool>)Call(browser, "NeedsConfirmation"), "Busy close prompt");
                    view.Dispose();
                } finally {
                    await (Task)Call(service, "Stop");
                }
                bool stopped = false;
                using (var client = new WebClient {Proxy = null}) {
                    try { client.DownloadString(url + "api/health"); }
                    catch (WebException e) { stopped = e.Status == WebExceptionStatus.ConnectFailure; }
                }
                Check(stopped, "Owned service closed");
                result = 0;
            }
        } catch (Exception ex) { Console.Error.WriteLine(ex); }
        finally { Application.ExitThread(); }
    }
}
