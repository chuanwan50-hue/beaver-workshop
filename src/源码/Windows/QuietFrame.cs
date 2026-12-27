using System;
using System.Drawing;
using System.Runtime.InteropServices;
using System.Windows.Forms;
using Microsoft.Web.WebView2.WinForms;

// Keep a real, resizable top-level HWND, but lay out the WebView in the caption area.
internal class QuietFrame : Form
{
    [DllImport("dwmapi.dll")] static extern int DwmSetWindowAttribute(IntPtr h,int attr,ref int value,int size);
    WebView2? client;
    bool enabled;
    FormWindowState last;
    protected void UseCaption(WebView2 web,Color paper)
    {
        client=web; BackColor=paper; enabled=true;
        SetEdges(); last=WindowState;
        if(IsHandleCreated) RecreateHandle();
    }
    void SetEdges()
    {
        int n=Math.Max(4,LogicalToDeviceUnits(4));
        var pad=new Padding(n);
        if(WindowState==FormWindowState.Maximized && IsHandleCreated){
            var a=Screen.FromHandle(Handle).WorkingArea;
            var c=RectangleToScreen(ClientRectangle);
            pad=new Padding(Math.Max(0,a.Left-c.Left),Math.Max(0,a.Top-c.Top),
                Math.Max(0,c.Right-a.Right),Math.Max(0,c.Bottom-a.Bottom));
        }
        if(Padding!=pad)Padding=pad;
    }
    protected override void OnLocationChanged(EventArgs e){
        base.OnLocationChanged(e);
        if(enabled && WindowState==FormWindowState.Maximized) SetEdges();
    }
    protected override void OnHandleCreated(EventArgs e)
    {
        base.OnHandleCreated(e);
        if(enabled) { int border=-2,round=2;DwmSetWindowAttribute(Handle,34,ref border,4);DwmSetWindowAttribute(Handle,33,ref round,4); }
    }
    protected override void OnResize(EventArgs e)
    {
        base.OnResize(e);
        if(!enabled||WindowState==FormWindowState.Minimized)return;
        SetEdges();
        if(IsHandleCreated&&WindowState==FormWindowState.Maximized)BeginInvoke((Action)SetEdges);
        if(last!=WindowState){last=WindowState;CaptionStatus();}
    }
    protected void CaptionStatus()
    {
        if(client?.CoreWebView2!=null&&!client.IsDisposed)
            _=client.ExecuteScriptAsync("window.beaverZoomState?.("+(WindowState==FormWindowState.Maximized?"true":"false")+")");
    }
    protected void CaptionAction(string? action)
    {
        if(action=="frame-min") WindowState=FormWindowState.Minimized;
        if(action=="frame-max") WindowState=WindowState==FormWindowState.Maximized?FormWindowState.Normal:FormWindowState.Maximized;
        if(action=="frame-close") BeginInvoke((Action)Close);
    }
    protected override void WndProc(ref Message m)
    {
        if(enabled&&m.Msg==0x83){m.Result=IntPtr.Zero;return;}
        if(enabled&&m.Msg==0x84&&WindowState==FormWindowState.Normal) {
            var p=PointToClient(new Point(unchecked((short)m.LParam.ToInt64()),unchecked((short)(m.LParam.ToInt64()>>16))));
            int n=Padding.Left;bool l=p.X<n,r=p.X>=ClientSize.Width-n,t=p.Y<n,b=p.Y>=ClientSize.Height-n;
            if(l||r||t||b){m.Result=(IntPtr)(t?(l?13:r?14:12):b?(l?16:r?17:15):l?10:11);return;}
            m.Result=(IntPtr)1;return;
        }
        base.WndProc(ref m);
    }
}

