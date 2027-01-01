// Offline probe for the updater in a built WHFM.exe. No installer process is started.
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Net;
using System.Reflection;
using System.Security.Cryptography;
using System.Threading;
using System.Web.Script.Serialization;

internal static class UpdateProbe {
    const BindingFlags Internal = BindingFlags.Instance | BindingFlags.NonPublic;
    static readonly JavaScriptSerializer json = new JavaScriptSerializer();
    static byte[] bytes;
    static string version, tag, digest;
    static Type update;
    static object Call(object self, string method, params object[] args) {
        return self.GetType().GetMethod(method, Internal).Invoke(self, args);
    }
    static void Check(bool success, string label) {
        if (!success) throw new Exception(label);
        Console.WriteLine(label + " OK");
    }
    static void Refuses(Action call, string label) {
        try { call(); }
        catch (TargetInvocationException e) when (e.InnerException is InvalidDataException ||
            e.InnerException is OperationCanceledException || e.InnerException is IOException) {
            Console.WriteLine(label + " refused");
            return;
        }
        throw new Exception("Expected refusal: " + label);
    }
    static object Offer(bool preference=true, int? size=null, Version old=null) {
        var release = new {version, url="https://github.com/WUSLOMAT/WHFM/releases/tag/"+tag, download_size=size??bytes.Length};
        var status = json.Serialize(new {preference, status="available", release});
        return update.GetMethod("Offer", BindingFlags.Static | BindingFlags.NonPublic)
            .Invoke(null, new object[]{status, old??new Version(0,0,1)});
    }
    static string Metadata(bool draft=false, bool duplicate=false, string hash=null, int? size=null) {
        var asset = new {name="WHFM-"+version+".zip", state="uploaded", size=size??bytes.Length,
            digest="sha256:"+(hash??digest), browser_download_url="https://github.com/WUSLOMAT/WHFM/releases/download/"+tag+"/WHFM-"+version+".zip"};
        var data = new {draft, prerelease=false, tag_name=tag, assets=duplicate?new[]{asset,asset}:new[]{asset}};
        return json.Serialize(data);
    }
    static object Verified(object offer, bool draft=false, bool duplicate=false, string hash=null, int? size=null) {
        return Call(offer,"VerifyMetadata",Metadata(draft,duplicate,hash,size));
    }
    static object Install(object offer, string root, bool cancel=false) {
        using (var stream = new MemoryStream(bytes, false))
            return Call(offer,"Install",stream,root,new CancellationToken(cancel));
    }
    [MTAThread]  // The actual updater runs on a worker thread.
    static int Main(string[] args) {
        try {
            Console.OutputEncoding = new System.Text.UTF8Encoding(false);
            string root=AppDomain.CurrentDomain.BaseDirectory;
            var app=Assembly.LoadFrom(Path.Combine(root,"WHFM.exe"));
            update=app.GetType("Whfm.ProgramUpdate",true);
            version=app.GetName().Version.ToString(3);
            tag="v"+version;
            bytes=File.ReadAllBytes(args[0]);
            using(var sha=SHA256.Create()) digest=BitConverter.ToString(sha.ComputeHash(bytes)).Replace("-","").ToLowerInvariant();
            string target=Path.Combine(Directory.GetParent(root.TrimEnd('\\')).FullName,"WHFM-"+version);
            if (Directory.Exists(target)) return 4;
            Refuses(()=>Offer(false),"Missing consent");
            Refuses(()=>Offer(true,old:app.GetName().Version),"Same version");
            Refuses(()=>Offer(true,size:268435457),"Excessive size");
            object offer=Offer();
            var dialog=app.GetType("Whfm.UpdateDialog",true);
            const BindingFlags local=BindingFlags.Static|BindingFlags.NonPublic;
            string title=(string)dialog.GetMethod("OfferTitle",local).Invoke(null,new[]{offer});
            Check(title.Contains(version) && title.EndsWith(" MB"),"Windows and web use MB");
            var failure=dialog.GetMethod("FailureMessage",local);
            var timeout=new WebException("raw timeout",WebExceptionStatus.Timeout);
            var streamError=new IOException("raw stream error",timeout);
            foreach(var error in new Exception[]{timeout,streamError,new WebException("raw disconnect",WebExceptionStatus.ConnectionClosed)}) {
                string message=(string)failure.Invoke(null,new object[]{error});
                Check(message.Contains("try again") || message.Contains("erneut"),"Readable connection error");
            }
            Check((string)failure.Invoke(null,new object[]{new IOException("disk full")})=="disk full","Keep unrelated file errors");
            Refuses(()=>Verified(offer,true),"Unpublished release");
            Refuses(()=>Verified(offer,duplicate:true),"Ambiguous ZIP");
            Refuses(()=>Verified(offer,size:bytes.Length-1),"Unexpected size");
            Refuses(()=>Install(Verified(offer,hash:new string('0',64)),root),"Wrong SHA-256");
            object verified=Verified(offer);
            Refuses(()=>Install(verified,root,true),"Cancelled update");
            Check(!Directory.Exists(target),"No partial update published");
            int checks=0, reads=0;
            Action consent=()=>{ if (++checks==3) throw new OperationCanceledException(); };
            Func<string> manifest=()=>Metadata();
            Action<Stream> download=stream=>{ ++reads; stream.Write(bytes,0,bytes.Length); };
            Refuses(()=>Call(offer,"Transfer",root,consent,manifest,download,CancellationToken.None),"Consent withdrawn after download");
            Check(reads==1 && checks==3 && !Directory.Exists(target),"No folder after withdrawal");
            var interrupted=new CancellationTokenSource();
            Action<Stream> partial=stream=>{ stream.Write(bytes,0,1024); interrupted.Cancel(); };
            Refuses(()=>Call(offer,"Transfer",root,consent,manifest,partial,interrupted.Token),"Interrupted transfer");
            Check(!Directory.Exists(target),"No folder after interruption");
            object next=Call(offer,"Transfer",root,consent,manifest,download,CancellationToken.None);
            Check((string)next.GetType().GetField("Folder",Internal).GetValue(next)==target,"Side by side installation");
            var arguments=new[]{"--port","5288","--state-dir",Path.Combine(root,"Settings ü")+"\\","--browser"};
            object config=Activator.CreateInstance(app.GetType("Whfm.Config"),Internal|BindingFlags.Public,null,new object[]{arguments},null);
            var start=(System.Diagnostics.ProcessStartInfo)Call(next,"Restart",config);
            Check(start.FileName==Path.Combine(target,"WHFM.exe") && start.WorkingDirectory==target &&
                  start.UseShellExecute && start.Arguments=="--port 5288 --state-dir \""+arguments[3]+"\\\"",
                  "Checked restart target and quoted settings directory");
            Refuses(()=>Install(verified,root),"Existing version directory");
            var existing=dialog.GetMethod("ExistingFolder",local);
            string later=(string)existing.Invoke(null,new object[]{version,target});
            Check(later.Contains("WHFM.exe") && later.Contains(version) && later.Contains(target),"Later explains the manual start");
            string empty=Directory.CreateDirectory(Path.Combine(root,"Empty")).FullName;
            string occupied=(string)existing.Invoke(null,new object[]{version,empty});
            Check(!occupied.Contains("WHFM.exe") && occupied.Contains(empty),"No launcher suggested for an empty folder");
            string changed=Path.Combine(target,"web","app.js");
            File.AppendAllText(changed,"\n");
            Refuses(()=>Call(next,"Restart",config),"Changed file before restart");
            return 0;
        } catch(Exception e) {Console.Error.WriteLine(e);return 1;}
    }
}
