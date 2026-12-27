// Child of the isolated desktop only. Preserve stdio for the app-server relay.
using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Threading.Tasks;
static class Bridge {
    static string Quote(string value) {
        var s=new StringBuilder("\"");
        int slashes=0;
        foreach(char c in value) {
            if(c=='\\'){slashes++;continue;}
            s.Append('\\',c=='"' ? 2*slashes+1 : slashes);
            s.Append(c);
            slashes=0;
        }
        return s.Append('\\',2*slashes).Append('"').ToString();
    }
    static Task Pump(Stream source,Stream target,bool close) {
        return Task.Factory.StartNew(()=>{
            byte[] bytes=new byte[8192];
            try {
                int size;
                while((size=source.Read(bytes,0,bytes.Length))>0) {
                    target.Write(bytes,0,size);
                    target.Flush();
                }
            } catch(IOException) { }
            finally { if(close)target.Close(); }
        },TaskCreationOptions.LongRunning);
    }
    static int Main(string[] args) {
        string dir=AppDomain.CurrentDomain.BaseDirectory;
        string cli=Environment.GetEnvironmentVariable("BEAVER_INSTALLED_CLI");
        string home=Environment.GetEnvironmentVariable("CODEX_HOME");
        if(String.IsNullOrEmpty(home)||!File.Exists(Path.Combine(home,"..","beaver.profile"))||
            !File.Exists(cli)||!Path.GetFullPath(cli).Contains(@"\WindowsApps\OpenAI.Codex_")||
            !cli.EndsWith(@"\app\resources\codex.exe",StringComparison.OrdinalIgnoreCase))return 64;
        var cmd=new StringBuilder("-I -B -X utf8 ").Append(Quote(Path.Combine(dir,"shared","notify.py"))).Append(" ").Append(Quote(cli));
        foreach(string arg in args)cmd.Append(" ").Append(Quote(arg));
        var info=new ProcessStartInfo(Path.Combine(dir,"..","runtime","python.exe"),cmd.ToString()){
            UseShellExecute=false,CreateNoWindow=true,RedirectStandardInput=true,RedirectStandardOutput=true,RedirectStandardError=true};
        using(var p=Process.Start(info)) {
            Pump(Console.OpenStandardInput(),p.StandardInput.BaseStream,true);
            var stdout=Pump(p.StandardOutput.BaseStream,Console.OpenStandardOutput(),false);
            var stderr=Pump(p.StandardError.BaseStream,Console.OpenStandardError(),false);
            p.WaitForExit();
            Task.WaitAll(stdout,stderr);
            return p.ExitCode;
        }
    }
}
