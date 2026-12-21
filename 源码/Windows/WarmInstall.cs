using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Windows.Forms;

namespace Beaver;

internal static partial class Install
{
    private static Color WarmInk => Color.FromArgb(63, 42, 24);
    private static Color WarmPaper => Color.FromArgb(255, 254, 250);

    private sealed class InstallBanner : Control
    {
        private readonly Bitmap animal;
        private readonly Font headline;
        private readonly Font caption;
        private string note = "";
        internal InstallBanner(Font font)
        {
            Dock = DockStyle.Fill;
            MinimumSize = new Size(0, 134);
            Size = new Size(100, 134);
            TabStop = false;
            AccessibleRole = AccessibleRole.StaticText;
            DoubleBuffered = true;
            SetStyle(ControlStyles.ResizeRedraw, true);
            using var data = typeof(Install).Assembly.GetManifestResourceStream("Beaver.WarmArrow.png")
                ?? throw new InvalidDataException("缺少安装界面资源。");
            using var original = Image.FromStream(data);
            animal = new Bitmap(original);
            headline = new Font(font.FontFamily, 17, FontStyle.Bold);
            caption = new Font(font.FontFamily, 9.5f);
        }
        internal void Explain(string text)
        {
            note = text;
            AccessibleDescription = text;
            Invalidate();
        }
        protected override void OnTextChanged(EventArgs args)
        {
            base.OnTextChanged(args);
            AccessibleName = Text;
            Invalidate();
        }
        protected override void Dispose(bool disposing)
        {
            if (disposing) { animal.Dispose(); headline.Dispose(); caption.Dispose(); }
            base.Dispose(disposing);
        }
        protected override void OnPaint(PaintEventArgs e)
        {
            if (Width < 4 || Height < 4) return;
            var g=e.Graphics;
            float k=DeviceDpi/96f;
            int U(int n)=>(int)Math.Round(n*k);
            bool high=SystemInformation.HighContrast;
            var ink=high?SystemColors.WindowText:WarmInk;
            var box=ClientRectangle;
            if (high) g.Clear(SystemColors.Window);
            else {
                using var fill=new LinearGradientBrush(box, Color.FromArgb(255,244,216), Color.FromArgb(255,219,136),11f);
                g.FillRectangle(fill,box);
                g.SmoothingMode=SmoothingMode.AntiAlias;
                using var circle=new SolidBrush(Color.FromArgb(155,255,245,203));
                using var line=new Pen(Color.FromArgb(222,255,252,232),Math.Max(1,k));
                int center=Width-U(103);
                g.FillEllipse(circle,center-U(79),U(6),U(158),U(158));
                g.DrawEllipse(line,center-U(90),-U(5),U(180),U(180));
                line.DashStyle=DashStyle.Dash;
                g.DrawEllipse(line,center-U(98),-U(13),U(196),U(196));
                using var ground=new SolidBrush(Color.FromArgb(255,203,101));
                g.FillEllipse(ground,-U(40),Height-U(7),Width+U(80),U(25));
                g.FillEllipse(ground,Width-U(225),Height-U(15),U(360),U(34));
            }
            int size=Math.Min(Height-U(10),U(126));
            g.InterpolationMode=InterpolationMode.HighQualityBicubic;
            if (size>0) g.DrawImage(animal,new Rectangle(Width-U(103)-size/2,Height-size-U(5),size,size));
            int space=Math.Max(1,Width-U(214));
            const TextFormatFlags flags=TextFormatFlags.NoPadding|TextFormatFlags.NoPrefix|TextFormatFlags.VerticalCenter|TextFormatFlags.EndEllipsis|TextFormatFlags.SingleLine;
            string heading=Text;
            if (heading.StartsWith("安装河狸工坊  ",StringComparison.Ordinal)) heading="安装河狸工坊";
            if (heading.StartsWith("已安装河狸工坊  ",StringComparison.Ordinal)) heading="已安装这个版本";
            if (heading.StartsWith("发现多处程序",StringComparison.Ordinal)) heading="选择要核对的版本";
            if (heading=="发现旧版河狸工坊") heading="升级河狸工坊";
            TextRenderer.DrawText(g,heading,headline,new Rectangle(U(25),U(26),space,U(45)),ink,flags);
            TextRenderer.DrawText(g,note,caption,new Rectangle(U(26),U(73),space,U(32)),high?ink:Color.FromArgb(109,72,34),flags);
        }
    }

    private static void WarmButton(Button b,bool primary)
    {
        if(SystemInformation.HighContrast) return;
        b.FlatStyle=FlatStyle.Flat;
        b.FlatAppearance.BorderSize=1;
        b.FlatAppearance.BorderColor=primary?WarmInk:Color.FromArgb(229,219,201);
        b.FlatAppearance.MouseOverBackColor=primary?Color.FromArgb(91,58,31):Color.FromArgb(255,240,207);
        b.FlatAppearance.MouseDownBackColor=primary?Color.FromArgb(102,65,32):Color.FromArgb(255,229,171);
        b.UseVisualStyleBackColor=false;
        b.BackColor=primary?WarmInk:Color.White;
        b.ForeColor=primary?Color.White:WarmInk;
    }
}
