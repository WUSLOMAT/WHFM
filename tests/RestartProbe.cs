// Offline transfer from a hidden first window. Launch the installed copy via the
// normal Windows shell only when the tester explicitly chose the interactive test.
using System;
using System.IO;
using System.Linq;
using System.Collections.Generic;
using System.Net;
using System.Reflection;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using System.Diagnostics;
using System.Security.Cryptography;
using System.Web.Script.Serialization;
using Microsoft.Web.WebView2.WinForms;

internal static class RestartProbe {
    const BindingFlags Internal = BindingFlags.Instance | BindingFlags.NonPublic;
    static readonly JavaScriptSerializer json = new JavaScriptSerializer();
    static string[] argv;
    static int result=1;
    static Assembly app;
    static string root, state, address, package;
    static bool interactive;

    static object Make(string type,params object[] args) =>
        Activator.CreateInstance(app.GetType("Whfm."+type,true),Internal|BindingFlags.Public,null,args,null);
    static object Call(object self,string method,params object[] args) =>
        self.GetType().GetMethod(method,Internal).Invoke(self,args);
    static object Field(object self,string name) => self.GetType().GetField(name,Internal).GetValue(self);
    static void Check(bool success,string label) {
        if (!success) throw new InvalidOperationException(label);
        Console.WriteLine(label+" OK");
    }
    static string Health() {
        using (var client=new WebClient {Proxy=null})
            return client.DownloadString(address+"api/health");
    }
    static void Offline() {
        bool stopped=false;
        try { Health(); } catch(WebException e) { stopped=e.Status==WebExceptionStatus.ConnectFailure; }
        Check(stopped,"Original port released");
    }

    [STAThread]
    static int Main(string[] args) {
        Console.OutputEncoding=new System.Text.UTF8Encoding(false);
        if ((args.Length != 4 && args.Length != 5) || args[0]!="--port" || args[2]!="--state-dir" ||
            !int.TryParse(args[1],out int port) || port<1024 || port==5179) return 2;
        interactive=args.Length==5 && args[4]=="--interactive";
        if (args.Length==5 && !interactive) return 2;
        argv=args.Take(4).ToArray();
        root=AppDomain.CurrentDomain.BaseDirectory;
        string folder=new DirectoryInfo(root).Parent.FullName;
        state=Path.GetFullPath(args[3]).TrimEnd('\\');
        if (state!=Path.Combine(folder,"Update test ü") || !File.Exists(Path.Combine(state,"settings.json"))) return 3;
        address="http://127.0.0.1:"+port+"/";
        package=Path.Combine(folder,"next.zip");
        if (new DirectoryInfo(root).Name!="Old build") return 3;
        app=Assembly.LoadFrom(Path.Combine(root,"WHFM.exe"));
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        var timer=new System.Windows.Forms.Timer {Interval=210000};
        timer.Tick+=(s,e)=>{Console.Error.WriteLine("Timeout");Application.ExitThread();};
        timer.Start();
        Application.Idle+=Run;
        Application.Run();
        return result;
    }

    static object Prepare() {
        byte[] bytes=File.ReadAllBytes(package);
        string digest;
        using (var sha=SHA256.Create()) digest=BitConverter.ToString(sha.ComputeHash(bytes)).Replace("-","").ToLowerInvariant();
        string version=File.ReadAllText(Path.Combine(Path.GetDirectoryName(package),"next.txt")).Trim();
        if (new Version(version)<=app.GetName().Version) throw new Exception("Test target must be newer.");
        var tag="v"+version;
        var source="https://github.com/WUSLOMAT/WHFM/releases/";
        var release=new {version,url=source+"tag/"+tag,download_size=bytes.Length};
        var status=json.Serialize(new {preference=true,status="available",release});
        var offer=app.GetType("Whfm.ProgramUpdate",true).GetMethod("Offer",BindingFlags.Static|BindingFlags.NonPublic)
            .Invoke(null,new object[]{status,app.GetName().Version});
        string name="WHFM-"+version+".zip";
        var zip=new {name,state="uploaded",size=bytes.Length,digest="sha256:"+digest,browser_download_url=source+"download/"+tag+"/"+name};
        Func<string> metadata=()=>json.Serialize(new {draft=false,prerelease=false,tag_name=tag,assets=new[]{zip}});
        int calls=0;
        Action consent=()=>calls++;
        Action<Stream> receive=stream=>stream.Write(bytes,0,bytes.Length);
        var next=Call(offer,"Transfer",root,consent,metadata,receive,CancellationToken.None);
        Check(calls>=3,"Local release, transfer and installation confirmed");
        return next;
    }

    static async Task RunChild(ProcessStartInfo start) {
        string target=Path.GetDirectoryName(start.FileName);
        Check(Path.GetFileName(start.FileName)=="WHFM.exe" && target==start.WorkingDirectory &&
              Path.GetDirectoryName(target)==Path.GetDirectoryName(package) && start.UseShellExecute,
              "Restart targets the checked application");
        Check(File.Exists(start.FileName) && start.Arguments=="--port "+argv[1]+" --state-dir \""+argv[3]+"\\\"",
              "Same port and quoted absolute settings folder");
        if (!interactive) {
            Console.WriteLine("Prepared only. Use --interactive to test the Windows launch.");
            return;
        }
        using (var child=Process.Start(start)) {
            Check(child!=null,"Shell accepted new application");
            try {
                string expected=File.ReadAllText(Path.Combine(Path.GetDirectoryName(package),"next.txt")).Trim();
                bool running=false;
                for (int i=0;i<200 && !child.HasExited && !running;i++) {
                    await Task.Delay(200);
                    try {
                        var health=json.Deserialize<Dictionary<string,string>>(Health());
                        Check(health["version"]==expected &&
                              String.Equals(health["state_dir"].TrimEnd('\\'),state,StringComparison.OrdinalIgnoreCase),
                              "New service "+expected+" with original profile");
                        running=true;
                    } catch (WebException) { }
                }
                Check(running,"Updated service reached on the same port");
                using (var client = new WebClient {Proxy=null}) {
                    string body=client.DownloadString(address+"api/state");
                    var result=json.Deserialize<Dictionary<string,object>>(body);
                    var entries=((System.Collections.IList)result["entries"]).Cast<Dictionary<string,object>>().ToList();
                    Check(entries.Count==2 && entries.Any(e=>(string)e["notes"]=="restart-note" && (int)e["rating"]==8) &&
                        entries.Sum(e=>((System.Collections.IList)e["screenshots"]).Count)==1 &&
                        entries.All(e=>((System.Collections.IList)e["originals"]).Cast<Dictionary<string,object>>()
                            .Count(o=>true.Equals(o["present"]))==1),
                        "New session opened the same maps, note, rating, screenshot and originals");
                }
                await Task.Delay(5000);
                child.Refresh();
                Check(!child.HasExited && child.MainWindowHandle!=IntPtr.Zero,"Updated desktop window running");
            } finally {
                if (!child.HasExited) {
                    child.Refresh();
                    if (child.MainWindowHandle!=IntPtr.Zero) child.CloseMainWindow();
                    if (!await Task.Run(()=>child.WaitForExit(30000)))
                        throw new Exception("Test window still running. Close it before removing test data.");
                }
            }
            Check(child.ExitCode==0,"Updated window closed cleanly");
        }
    }

    static async void Run(object sender,EventArgs args) {
        Application.Idle-=Run;
        try {
            var config=Make("Config",(object)argv);
            using (var service=(IDisposable)Make("Backend",config))
            using (var form=(Form)Make("MainWindow",config,service)) {
                form.ShowInTaskbar=false;
                IntPtr handle=form.Handle;
                await (Task)Call(form,"StartAsync");
                object next=null;
                try {
                    Check((bool)service.GetType().GetProperty("Owned",Internal).GetValue(service),"Own local service");
                    var health=json.Deserialize<System.Collections.Generic.Dictionary<string,string>>(Health());
                    string expected=File.ReadAllText(Path.Combine(Path.GetDirectoryName(package),"old.txt")).Trim();
                    Check(health["version"]==expected && app.GetName().Version.ToString(3)==expected &&
                          String.Equals(health["state_dir"].TrimEnd('\\'),state,StringComparison.OrdinalIgnoreCase),
                          "Launcher and backend "+expected+" with original profile");
                    var browser=Field(form,"browser");
                    var view=(WebView2)Field(browser,"view");
                    bool ready=false;
                    for (int i=0;i<100&&!ready;i++) {
                        await Task.Delay(150);
                        ready=await view.CoreWebView2.ExecuteScriptAsync("typeof state!=='undefined' && state?.entries?.length===2 && state.sources.length===2")=="true";
                    }
                    Check(ready && !form.Visible,"Hidden WebView2 with two archived test maps");
                    Check(await view.CoreWebView2.ExecuteScriptAsync(
                        "state.entries.some(e=>e.notes==='restart-note' && e.rating===8) && " +
                        "state.entries.every(e=>e.originals.length===1 && e.originals[0].present) && " +
                        "state.entries.flatMap(e=>e.screenshots).length===1 && window.whfmCanUpdate===true")=="true",
                        "Saved note, rating, screenshot, verified originals and update capability");
                    Check(await (Task<string>)Call(browser,"Status")=="ready","Clean close state");
                    next=await Task.Run(()=>Prepare());
                    view.Dispose();
                } finally {
                    await (Task)Call(service,"Stop");
                }
                Offline();
                var start=(ProcessStartInfo)Call(next,"Restart",config);
                await RunChild(start);
                Offline();
            }
            result=0;
        } catch(Exception ex) {Console.Error.WriteLine(ex);}
        finally {Application.ExitThread();}
    }
}
