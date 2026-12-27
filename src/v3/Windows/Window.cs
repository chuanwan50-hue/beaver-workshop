// Launched only by the holder of the isolated instance lock and original process handle.
using System;
using System.Diagnostics;
using System.Linq;
using System.Runtime.InteropServices;
using System.Threading;
using System.Windows.Automation;
class WindowControl {
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr hwnd,out int pid);
    static int pid;
    static IntPtr hwnd;
    static Process app;
    static bool Owns() {
        int id;
        return !app.HasExited && GetWindowThreadProcessId(hwnd,out id)!=0 && id==pid;
    }
    static AutomationElement Find(params string[] labels) {
        if (!Owns()) return null;
        var el=AutomationElement.FromHandle(hwnd);
        var hits=el.FindAll(TreeScope.Descendants,Condition.TrueCondition)
            .Cast<AutomationElement>().Where(a=>a.Current.ControlType==ControlType.MenuItem &&
                labels.Contains(a.Current.Name.Trim())).ToArray();
        return hits.Length==1 ? hits[0] : null;
    }
    [STAThread] static int Main(string[] args) {
        try {
            pid=int.Parse(args[0]);hwnd=new IntPtr(long.Parse(args[1]));
            app=Process.GetProcessById(pid);
            if(app.ProcessName!="ChatGPT" || app.SessionId!=Process.GetCurrentProcess().SessionId ||
               !String.Equals(app.MainModule.FileName,args[2],StringComparison.OrdinalIgnoreCase) || !Owns())return 4;
            var file=Find("File","文件","文件(F)");
            object expand;
            if(file==null || !file.TryGetCurrentPattern(ExpandCollapsePattern.Pattern,out expand) || !Owns())return 5;
            var menu=(ExpandCollapsePattern)expand;
            if(menu.Current.ExpandCollapseState!=ExpandCollapseState.Expanded)menu.Expand();
            for(int i=0;i<30 && Owns();i++){
                Thread.Sleep(80);
                var quit=Find("退出 ChatGPT Ctrl+Q","退出 Codex Ctrl+Q","Quit ChatGPT Ctrl+Q","Quit Codex Ctrl+Q","Exit ChatGPT Ctrl+Q","Exit Codex Ctrl+Q");
                object action;
                if(quit==null || !quit.TryGetCurrentPattern(InvokePattern.Pattern,out action))continue;
                if(!Owns())return 6;
                ((InvokePattern)action).Invoke();
                return 0;
            }
            return 7;
        }catch(Exception){return 8;}
    }
}
