using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Channels;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;
using Microsoft.Win32;

namespace Beaver;

internal static class Program
{
    // vhkv-v3-win01 / 0.2.0-dev.9
    internal static bool Checking { get; private set; }
    internal static bool CheckChat { get; private set; }
    internal static string DataDirectory { get; private set; } = null!;
    private const string Marker = ".beaver-v3-preview";
    private const string Identity = "BeaverWorkshop.V3Preview/v1/vhkv-v3-win01\n";

    [STAThread]
    private static int Main(string[] args)
    {
        CheckChat = args.Length == 2 && args[0] == "--v3-check-chat";
        Checking = CheckChat || args.Length == 2 && args[0] == "--v3-check";
        if (args.Length != 0 && !Checking) return 64;

        try
        {
            using var mutex = new Mutex(false,
                Checking ? @"Local\BeaverWorkshop.V3Preview.Check"
                         : @"Local\BeaverWorkshop.V3Preview",
                out bool first);
            if (!first)
            {
                if (!Checking) MessageBox.Show("候选版已在运行。", "河狸工坊");
                return 73;
            }

            DataDirectory = PrepareDirectory(Checking ? args[1] : null);
            if (Checking) WindowsProbe.Arm(DataDirectory);

            // 只影响本候选进程及其子进程。
            Environment.SetEnvironmentVariable("WEBVIEW2_USER_DATA_FOLDER", Child("WebView"));
            foreach (string key in new[] {
                "WEBVIEW2_BROWSER_EXECUTABLE_FOLDER",
                "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS",
                "WEBVIEW2_PIPE_FOR_SCRIPT_DEBUGGER"
            })
                Environment.SetEnvironmentVariable(key, null);

            Application.SetHighDpiMode(HighDpiMode.PerMonitorV2);
            if (Checking)
                Application.SetUnhandledExceptionMode(UnhandledExceptionMode.ThrowException);
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);

            if (Checking) return WindowsProbe.Run();
            Application.Run(new MainForm());
            return 0;
        }
        catch (Exception ex)
        {
            if (Checking) return WindowsProbe.Finish(1, ex.ToString());
            MessageBox.Show("无法启动隔离候选版。\n" + ex.Message, "河狸工坊",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode,
        ExactSpelling = true, SetLastError = true)]
    private static extern bool CreateDirectoryW(string path, IntPtr security);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode,
        ExactSpelling = true, SetLastError = true)]
    private static extern Microsoft.Win32.SafeHandles.SafeFileHandle CreateFileW(
        string path, uint access, uint share, IntPtr security,
        uint creation, uint flags, IntPtr template);

    [StructLayout(LayoutKind.Explicit, Size = 52)]
    private struct FileInformation
    {
        [FieldOffset(0)] public uint Attributes;
        [FieldOffset(40)] public uint LinkCount;
    }

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetFileInformationByHandle(
        Microsoft.Win32.SafeHandles.SafeFileHandle handle, out FileInformation info);

    private static void PlainDirectory(string path)
    {
        var a = File.GetAttributes(path);
        if ((a & (FileAttributes.Directory | FileAttributes.ReparsePoint))
            != FileAttributes.Directory)
            throw new IOException("拒绝链接或非目录：" + path);
    }

    private static void PlainFile(string path)
    {
        // OPEN_EXISTING、OPEN_REPARSE_POINT，只查询文件元数据。
        using var h = CreateFileW(path, 0, 7, IntPtr.Zero, 3, 0x00200000, IntPtr.Zero);
        if (h.IsInvalid || !GetFileInformationByHandle(h, out var info)
            || info.LinkCount != 1
            || (info.Attributes & (uint)(FileAttributes.Directory |
                FileAttributes.ReparsePoint)) != 0)
            throw new IOException("拒绝链接或无法验证的文件：" + path);
    }

    private static void ValidateTree(string root)
    {
        var pending = new Stack<string>();
        pending.Push(root);
        while (pending.Count != 0)
        {
            string dir = pending.Pop();
            PlainDirectory(dir);
            foreach (string item in Directory.EnumerateFileSystemEntries(dir))
            {
                var a = File.GetAttributes(item);
                if ((a & FileAttributes.ReparsePoint) != 0)
                    throw new IOException("候选目录中存在链接：" + item);
                if ((a & FileAttributes.Directory) != 0) pending.Push(item);
                else PlainFile(item);
            }
        }
    }

    private static string PrepareDirectory(string? requested)
    {
        string local = Environment.GetFolderPath(
            Environment.SpecialFolder.LocalApplicationData,
            Environment.SpecialFolderOption.DoNotVerify);
        string normal = Path.Combine(local, "BeaverWorkshop.V3Preview");
        var package = new DirectoryInfo(AppContext.BaseDirectory).Parent;
        if (package?.Name == "程序" && package.Parent is DirectoryInfo isolated &&
            File.Exists(Path.Combine(isolated.FullName,".beaver-isolated")))
        {
            string tag = Path.Combine(isolated.FullName,".beaver-isolated");
            PlainFile(tag);
            if (File.ReadAllText(tag) != "BeaverWorkshop-isolated-v1")
                throw new IOException("隔离安装标记无法核对");
            normal = Path.Combine(isolated.FullName,"资料");
        }
        string raw = (requested ?? normal).Replace('/', '\\');

        if (!Path.IsPathFullyQualified(raw)
            || !System.Text.RegularExpressions.Regex.IsMatch(raw, @"\A[A-Za-z]:\\")
            || raw.IndexOf(':', 2) >= 0)
            throw new IOException("候选目录必须是本机盘符绝对路径。");

        raw = raw.TrimEnd('\\');
        if (raw.Length < 4) throw new IOException("不能使用驱动器根目录。");
        foreach (string part in raw[3..].Split('\\'))
            if (part.Length == 0 || part is "." or ".."
                || part.EndsWith('.') || part.EndsWith(' ')
                || part.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0)
                throw new IOException("候选目录包含不安全路径段。");

        string dir = Path.GetFullPath(raw);
        if (new DriveInfo(dir[..3]).DriveType is not
            (DriveType.Fixed or DriveType.Removable or DriveType.Ram))
            throw new IOException("拒绝网络盘及非本机数据盘。");

        if (requested is not null && Path.IsPathFullyQualified(normal))
        {
            string fixedDir = Path.GetFullPath(normal);
            if (dir.Equals(fixedDir, StringComparison.OrdinalIgnoreCase)
                || dir.StartsWith(fixedDir + "\\", StringComparison.OrdinalIgnoreCase))
                throw new IOException("验收目录必须与正常候选数据分离。");
        }

        // 父目录必须已存在。逐级验证，避免穿越目录联接或符号链接。
        var parents = new Stack<string>();
        for (var p = Directory.GetParent(dir); p is not null; p = p.Parent)
            parents.Push(p.FullName);
        while (parents.Count != 0) PlainDirectory(parents.Pop());

        bool created = CreateDirectoryW(dir, IntPtr.Zero);
        int error = created ? 0 : Marshal.GetLastWin32Error();
        if (!created && (requested is not null || error != 183))
            throw new IOException("验收目录须全新，或候选目录无法创建。",
                new System.ComponentModel.Win32Exception(error));

        PlainDirectory(dir);
        string marker = Path.Combine(dir, Marker);
        bool empty;
        using (var entries = Directory.EnumerateFileSystemEntries(dir).GetEnumerator())
            empty = !entries.MoveNext();

        if (empty)
        {
            byte[] bytes = Encoding.UTF8.GetBytes(
                requested is null ? Identity : Identity + "check\n");
            using var f = new FileStream(marker, FileMode.CreateNew,
                FileAccess.Write, FileShare.None);
            f.Write(bytes);
            f.Flush(true);
        }
        else
        {
            if (requested is not null)
                throw new IOException("验收目录创建后出现意外内容。");
            if (!File.Exists(marker))
                throw new IOException("非空目录缺少候选版标记，已拒绝使用。");
            PlainFile(marker);
            byte[] expected = Encoding.UTF8.GetBytes(Identity);
            if (new FileInfo(marker).Length != expected.Length
                || !File.ReadAllBytes(marker).AsSpan().SequenceEqual(expected))
                throw new IOException("候选版目录标记不匹配。");
            ValidateTree(dir);
        }
        return dir;
    }

    internal static string Child(params string[] parts)
    {
        string dir = DataDirectory;
        PlainDirectory(dir);
        foreach (string part in parts)
        {
            if (part.Length == 0 || part is "." or ".."
                || part.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0)
                throw new IOException("非法候选子目录。");
            dir = Path.Combine(dir, part);
            if (!CreateDirectoryW(dir, IntPtr.Zero))
            {
                int error = Marshal.GetLastWin32Error();
                if (error != 183)
                    throw new System.ComponentModel.Win32Exception(error);
            }
            PlainDirectory(dir);
        }
        return dir;
    }

    internal static void RestrictWeb(WebView2 view)
    {
        view.CoreWebView2InitializationCompleted += (_, e) =>
        {
            if (!e.IsSuccess) return;
            var core = view.CoreWebView2;
            foreach (string pattern in new[] { "http://*", "https://*", "ws://*", "wss://*" })
                core.AddWebResourceRequestedFilter(pattern, CoreWebView2WebResourceContext.All);
            core.WebResourceRequested += (_, request) =>
            {
                if (Uri.TryCreate(request.Request.Uri, UriKind.Absolute, out var uri)
                    && uri.Scheme is "http" or "https" or "ws" or "wss")
                    request.Response = core.Environment.CreateWebResourceResponse(
                        null, 403, "Offline", "Content-Length: 0\r\n");
            };
        };
    }
}

// NavigateToString raises a data URI at start, then exposes about:blank to the page.
internal sealed class BundledPage
{
    private string? expected;
    private ulong? loading;
    internal void Start(CoreWebView2 web, string html)
    {
        expected = "data:text/html;charset=utf-8;base64," + Convert.ToBase64String(Encoding.UTF8.GetBytes(html));
        loading = null;
        web.NavigateToString(html);
    }

    internal void Check(CoreWebView2NavigationStartingEventArgs e)
    {
        string? once = expected;
        expected = null;
        if (once is null || e.IsUserInitiated || e.IsRedirected || !string.Equals(e.Uri, once, StringComparison.Ordinal))
        {
            e.Cancel = true;
            return;
        }
        loading = e.NavigationId;
    }

    internal bool Matches(CoreWebView2NavigationCompletedEventArgs e) => loading == e.NavigationId;
}

internal sealed partial class MainForm : QuietFrame
{
    private static readonly TimeSpan PythonTimeout = TimeSpan.FromSeconds(120);
    private static readonly TimeSpan DrainTimeout = TimeSpan.FromSeconds(1);
    private static readonly UTF8Encoding Utf8NoBom = new(false);

    private readonly string _baseDir;
    private readonly string _dataDir;
    private readonly string _webViewDir;
    private readonly string _panelHtmlPath;
    private readonly string _botQuickHtmlPath;
    private readonly string _pythonPath;
    private readonly string _panelPyPath;

    private readonly Icon _appIcon;
    private readonly BundledPage _page = new();
    private readonly WebView2 _webView;
    private readonly ContextMenuStrip _trayMenu;
    private readonly ToolStripMenuItem _miTempFront;
    private readonly ToolStripMenuItem _miBar;
    private readonly ToolStripMenuItem _miCompact;
    private readonly ToolStripMenuItem _miLayerTop;
    private readonly ToolStripMenuItem _miLayerDesktop;
    private readonly ToolStripMenuItem _miPause;
    private readonly NotifyIcon _tray;
    private readonly FloatingBarForm _bar;

    private readonly Channel<(long Id, string Op, string RawJson)> _queue =
        Channel.CreateUnbounded<(long, string, string)>(new UnboundedChannelOptions { SingleReader = true });
    private readonly CancellationTokenSource _cts = new();
    private readonly object _procLock = new();
    private Process? _activeProc;
    private Task? _workerTask;

    private volatile bool _exiting;
    private bool _exitPending;
    private long _lastQuitPauseTick;
    private bool _webReady;
    private bool _navReady;
    private bool _webFailed;
    private bool _paused;
    private int _count;
    private int _running;
    private string? _pendingAction;
    private WorkshopSnapshot _snapshot = new();
    private Task<CoreWebView2Environment>? _webViewEnvTask;
    private BotQuickForm? _botQuick;
    private readonly List<string> _pendingBotCommands = [];
    private bool _pendingBotSync;
    private string? _lastBotStateJson;

    public MainForm()
    {
        _baseDir = Path.GetFullPath(AppContext.BaseDirectory);
        _dataDir = Program.DataDirectory;
        _webViewDir = Program.Child("WebView");
        _panelHtmlPath = Path.Combine(_baseDir, "panel.html");
        _botQuickHtmlPath = Path.Combine(_baseDir, "bot-quick.html");
        _pythonPath = Path.GetFullPath(Path.Combine(_baseDir, "runtime", "python.exe"));
        _panelPyPath = Path.GetFullPath(Path.Combine(_baseDir, "core", "panel.py"));

        _appIcon = LoadAppIcon(Path.Combine(_baseDir, "AppIcon.ico"));

        Text = "河狸工坊";
        Icon = _appIcon;
        Size = new Size(1000, 750);
        MinimumSize = new Size(800, 560);
        StartPosition = FormStartPosition.CenterScreen;
        BackColor = Color.FromArgb(245, 246, 248);

        _webView = new WebView2 { Dock = DockStyle.Fill };
        Program.RestrictWeb(_webView);
        UseCaption(_webView,Color.FromArgb(255,253,247));
        Controls.Add(_webView);

        _miTempFront = new ToolStripMenuItem("临时前置", null, (_, _) => ToggleTempFront());
        _miBar = new ToolStripMenuItem("隐藏侧栏", null, (_, _) => ToggleBar());
        _miCompact = new ToolStripMenuItem("展开侧栏", null, (_, _) => ToggleCompact());
        _miLayerTop = new ToolStripMenuItem("侧栏置顶", null, (_, _) => SetBarAlwaysOnTop(true)) { Checked = true };
        _miLayerDesktop = new ToolStripMenuItem("贴在桌面", null, (_, _) => SetBarAlwaysOnTop(false));
        _miPause = new ToolStripMenuItem("暂停", null, (_, _) => DispatchAction("pause", false));
        _trayMenu = new ContextMenuStrip();
        _trayMenu.Opening += (_, _) => UpdateTrayMenu();
        _trayMenu.Items.AddRange(
        [
            new ToolStripMenuItem("打开河狸工坊", null, (_, _) => ShowMain()),
            new ToolStripSeparator(),
            _miTempFront,
            _miBar,
            _miCompact,
            _miLayerTop,
            _miLayerDesktop,
            new ToolStripSeparator(),
            new ToolStripMenuItem("设置 Gemini 会员到期日", null, (_, _) => DispatchAction("expiry", true)),
            new ToolStripMenuItem("立即刷新", null, (_, _) => DispatchAction("refresh", false)),
            _miPause,
            new ToolStripSeparator(),
            new ToolStripMenuItem("退出", null, (_, _) => RequestQuit()),
        ]);

        _tray = new NotifyIcon
        {
            Icon = _appIcon,
            ContextMenuStrip = _trayMenu,
            Visible = true,
        };
        _tray.DoubleClick += (_, _) => ShowMain();

        // 独立悬浮条不设 Owner，避免收起主窗时被连带隐藏
        _bar = new FloatingBarForm(
            _baseDir,
            (action, showMain) =>
            {
                if (action == "quit") RequestQuit();
                else DispatchAction(action, showMain);
            },
            () =>
            {
                if (!_exiting && !IsDisposed) UpdateTrayMenu();
            });
        _bar.VisibleChanged += (_, _) =>
        {
            if (!_exiting && !IsDisposed) UpdateTrayMenu();
        };
        _bar.ConfigureBotQuick(() =>
        {
            if (_botQuick is null || _botQuick.IsDisposed)
            {
                _botQuick = new BotQuickForm(
                    _bar,
                    _botQuickHtmlPath,
                    GetWebViewEnvironmentAsync,
                    HandleBotQuickCommand,
                    RequestBotSync);
                if (_lastBotStateJson is string cached)
                    _botQuick.CacheBotState(cached);
            }
            return _botQuick;
        });

        UpdateStatusUi();
    }

    protected override bool ProcessCmdKey(ref Message msg, Keys keyData)
    {
        if (keyData == Keys.Escape && !_bar.IsDisposed && _bar.HandleEscape())
            return true;
        return base.ProcessCmdKey(ref msg, keyData);
    }

    protected override void OnLoad(EventArgs e)
    {
        base.OnLoad(e);
        _bar.PlaceInitial();
        _bar.Show();
        _workerTask = RunWorkerAsync(_cts.Token);
        _ = InitWebViewAsync();
    }

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        if (!_exiting && e.CloseReason is not (CloseReason.WindowsShutDown or CloseReason.TaskManagerClosing or CloseReason.ApplicationExitCall))
        {
            e.Cancel = true;
            HideMain();
            return;
        }
        if (!_exiting && !_exitPending && !IsPauseConfirmedOnExit())
        {
            TryPauseSync(2500);
        }
        ForceExit(fromClosing: true);
        base.OnFormClosing(e);
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            _exiting = true;
            _queue.Writer.TryComplete();
            try { _cts.Cancel(); } catch { }
            KillActiveProcess();
            if (_botQuick is { IsDisposed: false }) _botQuick.Dispose();
            if (!_bar.IsDisposed) _bar.Dispose();
            try { _tray.Visible = false; _tray.Dispose(); } catch { }
            _trayMenu.Dispose();
            _webView.Dispose();
            _appIcon.Dispose();
            _cts.Dispose();
        }
        base.Dispose(disposing);
    }

    private Task<CoreWebView2Environment> GetWebViewEnvironmentAsync()
    {
        if (_webViewEnvTask is null || _webViewEnvTask.IsFaulted || _webViewEnvTask.IsCanceled)
        {
            Directory.CreateDirectory(_dataDir);
            if ((File.GetAttributes(_dataDir) & FileAttributes.ReparsePoint) != 0)
                throw new IOException("工坊数据目录为链接，请检查原始目录。");
            Program.Child("WebView");
            _webViewEnvTask = CoreWebView2Environment.CreateAsync(null, _webViewDir,
                new CoreWebView2EnvironmentOptions
                {
                    AdditionalBrowserArguments =
                        "--disable-background-networking --disable-component-update --disable-sync"
                });
        }
        return _webViewEnvTask;
    }

    private void PageError(string reason)
    {
        if (IsDisposed || _exiting || _webFailed) return;
        if (Program.Checking) { WindowsProbe.Fatal(reason); return; }
        _webFailed = true;
        _webReady = _navReady = false;
        BeginInvoke(() => {
            if (IsDisposed || _exiting) return;
            var result = MessageBox.Show(this, reason + "\n重试将重新加载本地页面，取消将退出。",
                "河狸工坊", MessageBoxButtons.RetryCancel, MessageBoxIcon.Warning);
            if (result != DialogResult.Retry) { BeginPauseAndExit(); return; }
            if (!File.Exists(_panelHtmlPath)) { _webFailed = false; PageError("仍缺少主页文件。"); return; }
            try {
                string html = File.ReadAllText(_panelHtmlPath, Encoding.UTF8);
                _webFailed = false;
                _page.Start(_webView.CoreWebView2, html);
                _ = WatchPageAsync();
            }
            catch { _webFailed = false; PageError("无法重新读取主页，请修复程序。"); }
        });
    }

    private async Task WatchPageAsync()
    {
        try { await Task.Delay(30000, _cts.Token); } catch (OperationCanceledException) { return; }
        if (!_webReady || !_navReady) PageError("主页或后台未在 30 秒内就绪。");
    }

    private async Task InitWebViewAsync()
    {
        try
        {
            var env = await GetWebViewEnvironmentAsync();
            if (_exiting || IsDisposed || _webView.IsDisposed) return;

            await _webView.EnsureCoreWebView2Async(env);
            if (_exiting || IsDisposed || _webView.IsDisposed || _webView.CoreWebView2 is null) return;

            var core = _webView.CoreWebView2;
            var s = core.Settings;
            s.IsNonClientRegionSupportEnabled = true;
            s.IsScriptEnabled = true;
            s.IsWebMessageEnabled = true;
            s.AreHostObjectsAllowed = false;
            s.AreDevToolsEnabled = false;
            s.AreBrowserAcceleratorKeysEnabled = false;
            s.IsStatusBarEnabled = false;
            s.IsZoomControlEnabled = false;
            s.IsBuiltInErrorPageEnabled = false;

            core.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All);
            core.WebResourceRequested += (_, e) =>
            {
                if (!IsAllowedResourceUri(e.Request.Uri))
                    e.Response = env.CreateWebResourceResponse(null, 403, "Blocked", "Content-Type: text/plain");
            };
            core.NavigationStarting += (_, e) => _page.Check(e);
            core.FrameNavigationStarting += (_, e) => e.Cancel = true;
            core.DownloadStarting += (_, e) => { e.Cancel = true; e.Handled = true; };
            core.NewWindowRequested += (_, e) => e.Handled = true;
            core.NavigationCompleted += (_, e) =>
            {
                if (!_page.Matches(e)) return;
                if (e.IsSuccess && !_webFailed)
                {
                    _navReady = true;
                    if (!_webReady && _pendingBotSync)
                        _ = ExecuteBotCommandScriptAsync(BotProtocol.SerializeCommand(new BotQuickCommand("sync", null)));
                }
                else if (!_navReady) PageError("主页加载被取消或失败。请修复安装文件后重试。");
            };
            core.ProcessFailed += (_, e) =>
            {
                if (e.ProcessFailedKind is CoreWebView2ProcessFailedKind.BrowserProcessExited
                    or CoreWebView2ProcessFailedKind.RenderProcessExited
                    or CoreWebView2ProcessFailedKind.RenderProcessUnresponsive)
                {
                    PageError("网页组件停止响应，请修复 WebView2 后重试。");
                }
            };
            core.WebMessageReceived += OnWebMessageReceived;

            if (!File.Exists(_panelHtmlPath))
            {
                PageError("找不到 panel.html，请修复安装文件。");
                return;
            }

            string html = await File.ReadAllTextAsync(_panelHtmlPath, Encoding.UTF8, _cts.Token);
            if (_exiting || IsDisposed || _webView.IsDisposed) return;
            _page.Start(core, html);
            _ = WatchPageAsync();
        }
        catch (OperationCanceledException) { }
        catch (Exception ex)
        {
            _webFailed = true;
            if (Program.Checking) { WindowsProbe.Fatal(ex.ToString()); return; }
            if (!_exiting && !IsDisposed)
                MessageBox.Show(ex is UnauthorizedAccessException or IOException
                    ? $"无法读写工坊数据，请保留原文件并检查目录权限。\n{_dataDir}\n{ex.Message}"
                    : $"界面初始化失败，请检查 WebView2 和安装文件。\n{ex.Message}", Text, MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }

    private void OnWebMessageReceived(object? sender, CoreWebView2WebMessageReceivedEventArgs e)
    {
        if (_exiting || !IsAllowedNavUri(e.Source)) return;

        // 仅接受 postMessage(JSON 字符串)，非字符串直接忽略
        string raw;
        try { raw = e.TryGetWebMessageAsString(); }
        catch (ArgumentException) { return; }

        if (string.IsNullOrWhiteSpace(raw)) return;

        try
        {
            using var doc = JsonDocument.Parse(raw);
            var root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object) return;

            string? op = root.TryGetProperty("op", out var opEl) && opEl.ValueKind == JsonValueKind.String
                ? opEl.GetString()
                : null;

            if (string.Equals(op, "native", StringComparison.Ordinal))
            {
                HandleNativeMessage(root);
                return;
            }

            if (!root.TryGetProperty("id", out var idEl) || idEl.ValueKind != JsonValueKind.Number || !idEl.TryGetInt64(out long id))
                return;

            if (string.IsNullOrEmpty(op))
            {
                PostReply(BuildError(id, "missing op"));
                return;
            }

            if (!_queue.Writer.TryWrite((id, op, raw)))
                PostReply(BuildError(id, "bridge closed"));
        }
        catch (JsonException) { }
    }

    private void HandleNativeMessage(JsonElement root)
    {
        string? action = root.TryGetProperty("action", out var actEl) && actEl.ValueKind == JsonValueKind.String
            ? actEl.GetString()
            : null;

        switch (action)
        {
            case "frame-min": case "frame-max": case "frame-close": CaptionAction(action); break;
            case "hide":
                HideMain();
                break;
            case "quit":
                BeginPauseAndExit();
                break;
            case "ready":
                CaptionStatus();
                _webReady = true;
                _snapshot.Loaded = true;
                UpdateStatusFromJson(root);
                if (_pendingAction is string pending)
                {
                    _pendingAction = null;
                    DispatchAction(pending, false);
                }
                FlushPendingBotCommands();
                break;
            case "status":
                _snapshot.Loaded = true;
                UpdateStatusFromJson(root);
                break;
            case "botState":
                if (BotProtocol.TryExtractBotStateJson(root, out string? stateJson, out bool? botEnabled) && stateJson is not null)
                {
                    _lastBotStateJson = stateJson;
                    if (!_bar.IsDisposed) _bar.SetBotEnabled(botEnabled);
                    _botQuick?.DeliverBotState(stateJson);
                }
                break;
            case "v3terminal":
            case "v3chat":
                if (Program.CheckChat) OpenV3Chat(action == "v3terminal");
                break;
            case "botQuick":
                if (!_exiting && !IsDisposed && !_bar.IsDisposed)
                    _bar.OpenBotQuick(room: root.TryGetProperty("room", out var originRoom) && originRoom.ValueKind == JsonValueKind.String
                        ? originRoom.GetString() ?? "" : "");
                break;
        }
    }

    private void UpdateStatusFromJson(JsonElement root)
    {
        if (root.TryGetProperty("paused", out var p) && (p.ValueKind == JsonValueKind.True || p.ValueKind == JsonValueKind.False))
        {
            _paused = p.GetBoolean();
            if (!_paused) MarkQuitPauseConfirmed(false);
        }
        if (root.TryGetProperty("count", out var c) && c.ValueKind == JsonValueKind.Number && c.TryGetInt32(out int cnt))
        {
            _count = Math.Max(0, cnt);
            _snapshot.PendingCount = _count;
        }
        if (root.TryGetProperty("running", out var rn) && rn.ValueKind == JsonValueKind.Number && rn.TryGetInt32(out int run))
        {
            _running = Math.Max(0, run);
            _snapshot.RunningCount = _running;
        }
        _snapshot.Paused = _paused;
        _snapshot.BadgeCount = _running;
        UpdateStatusUi();
    }

    private void UpdateTrayMenu()
    {
        _miPause.Text = _paused ? "恢复" : "暂停";
        if (!_bar.IsDisposed)
        {
            _miBar.Text = _bar.Visible ? "隐藏侧栏" : "显示侧栏";
            _miCompact.Text = _bar.CompactMode ? "展开侧栏" : "收起侧栏";
            _miLayerTop.Checked = _bar.AlwaysOnTop;
            _miLayerDesktop.Checked = !_bar.AlwaysOnTop;
            bool inDesktop = !_bar.AlwaysOnTop;
            bool tempFront = inDesktop && _bar.TemporarilyFront;
            _miTempFront.Enabled = inDesktop;
            _miTempFront.Checked = tempFront;
            _miTempFront.Text = tempFront ? "回桌面层" : "临时前置";
        }
    }

    private void UpdateStatusUi()
    {
        _snapshot.Paused = _paused;
        _snapshot.BadgeCount = _running;
        UpdateTrayMenu();
        string state = !_snapshot.Loaded ? "读取中" : (_paused ? "已暂停" : "运行中");
        string detail = (_running > 0, _count > 0) switch
        {
            (true, true) => $" (运行{_running}/待{_count})",
            (true, false) => $" (运行{_running})",
            (false, true) => $" (待处理{_count})",
            _ => "",
        };
        string tip = $"河狸工坊 · {state}{detail}";
        _tray.Text = tip.Length > 63 ? tip[..63] : tip;
        if (!_bar.IsDisposed) _bar.SetSnapshot(_snapshot.Clone());
    }

    private void ShowMain()
    {
        if (_exiting || IsDisposed) return;
        if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
        if (!Visible) Show();
        Activate();
        BringToFront();
    }

    private void HideMain()
    {
        if (!IsDisposed && Visible) Hide();
    }

    private void ToggleBar()
    {
        if (_exiting || _bar.IsDisposed) return;
        if (_bar.Visible) _bar.Hide();
        else _bar.Show();
    }

    private void ToggleCompact()
    {
        if (_exiting || _bar.IsDisposed) return;
        _bar.SetCompactMode(!_bar.CompactMode);
    }

    private void ToggleTempFront()
    {
        if (_exiting || _bar.IsDisposed || _bar.AlwaysOnTop) return;
        _bar.SetTemporarilyFront(!_bar.TemporarilyFront);
        if (!_bar.Visible) _bar.Show();
    }

    private void SetBarAlwaysOnTop(bool enabled)
    {
        if (_exiting || _bar.IsDisposed) return;
        _bar.SetAlwaysOnTop(enabled);
    }

    private void RequestQuit()
    {
        if (!_bar.IsDisposed)
        {
            _bar.DismissPeek();
            _bar.DismissBotQuick();
        }
        DispatchAction("quit", showMain: true);
    }

    private void HandleBotQuickCommand(BotQuickCommand cmd)
    {
        if (_exiting || IsDisposed) return;

        switch (cmd.Action)
        {
            case "pin":
                if (cmd.Value == "1") _botQuick?.SetPinned(true);
                else if (cmd.Value == "0") _botQuick?.SetPinned(false);
                return;
            case "close":
                if (!_bar.IsDisposed) _bar.DismissBotQuick();
                return;
            case "panel":
                if (!_bar.IsDisposed) _bar.DismissBotQuick();
                DispatchAction("bot", showMain: true);
                return;
            case "sync":
                RequestBotSync();
                return;
            case "chat":
            case "toggle":
            case "mode":
            case "target":
            case "effort":
            case "person":
                if (Program.Checking) WindowsProbe.Track(cmd);
                DispatchBotCommand(cmd);
                return;
            case "save":
            case "off":
                _botQuick?.V3KeepOpen();
                if (Program.Checking) WindowsProbe.Track(cmd);
                DispatchBotCommand(cmd);
                return;
        }
    }

    private void RequestBotSync()
    {
        if (_exiting || IsDisposed) return;
        if (!_webReady)
            _pendingBotSync = true;
        if ((_webReady || _navReady) && !_webFailed && !_webView.IsDisposed && _webView.CoreWebView2 is not null)
            _ = ExecuteBotCommandScriptAsync(BotProtocol.SerializeCommand(new BotQuickCommand("sync", null)));
    }

    private void DispatchBotCommand(BotQuickCommand cmd) => _ = DispatchBotCommandAsync(cmd);

    private async Task DispatchBotCommandAsync(BotQuickCommand cmd)
    {
        if (_exiting || IsDisposed || _webFailed) return;
        string cmdJson = BotProtocol.SerializeCommand(cmd);

        if ((!_webReady && !_navReady) || _webView.IsDisposed || _webView.CoreWebView2 is null)
        {
            EnqueuePendingBotCommand(cmdJson);
            return;
        }

        bool ran = await ExecuteBotCommandScriptAsync(cmdJson);
        if (!ran && !_webReady)
            EnqueuePendingBotCommand(cmdJson);
    }

    private void EnqueuePendingBotCommand(string cmdJson)
    {
        if (_pendingBotCommands.Count >= 32)
            _pendingBotCommands.RemoveAt(0);
        _pendingBotCommands.Add(cmdJson);
    }

    private void FlushPendingBotCommands() => _ = FlushPendingBotCommandsAsync();

    private async Task FlushPendingBotCommandsAsync()
    {
        if (_exiting || IsDisposed || _webFailed || _webView.IsDisposed || _webView.CoreWebView2 is null) return;

        if (_pendingBotCommands.Count > 0)
        {
            string[] queued = _pendingBotCommands.ToArray();
            _pendingBotCommands.Clear();
            foreach (string cmdJson in queued)
            {
                if (_exiting || IsDisposed) return;
                await ExecuteBotCommandScriptAsync(cmdJson);
            }
        }

        if (_pendingBotSync || (_botQuick is { IsDisposed: false, Visible: true }))
        {
            _pendingBotSync = false;
            await ExecuteBotCommandScriptAsync(BotProtocol.SerializeCommand(new BotQuickCommand("sync", null)));
        }
    }

    private async Task<bool> ExecuteBotCommandScriptAsync(string commandJson)
    {
        if (_exiting || IsDisposed || _webFailed || _webView.IsDisposed || _webView.CoreWebView2 is null)
            return false;
        try
        {
            string script = BotProtocol.BuildBotCommandScript(commandJson);
            string res = await _webView.CoreWebView2.ExecuteScriptAsync(script);
            return res == "true";
        }
        catch
        {
            return false;
        }
    }

    private void DispatchAction(string action, bool showMain) => _ = DispatchActionAsync(action, showMain);

    private async Task DispatchActionAsync(string action, bool showMain)
    {
        if (_exiting || IsDisposed) return;
        if (showMain) ShowMain();

        if (_webFailed || _webView.IsDisposed || _webView.CoreWebView2 is null)
        {
            if (action == "quit") BeginPauseAndExit();
            return;
        }

        if (!_webReady && !_navReady)
        {
            if (action == "quit") BeginPauseAndExit();
            else _pendingAction = action;
            return;
        }

        try
        {
            string arg = JsonSerializer.Serialize(action);
            string script = $"typeof window.nativeAction==='function'?(window.nativeAction({arg}),true):false";
            string res = await _webView.CoreWebView2.ExecuteScriptAsync(script);
            if (action == "quit" && res != "true") BeginPauseAndExit();
        }
        catch
        {
            if (action == "quit") BeginPauseAndExit();
        }
    }

    private bool IsPauseConfirmedOnExit()
    {
        lock (_procLock) return _lastQuitPauseTick > 0 && (Environment.TickCount64 - _lastQuitPauseTick) < 10_000;
    }

    private void MarkQuitPauseConfirmed(bool confirmed)
    {
        lock (_procLock) _lastQuitPauseTick = confirmed ? Environment.TickCount64 : 0;
    }

    private void BeginPauseAndExit()
    {
        if (!IsDisposed && IsHandleCreated && InvokeRequired)
        {
            try { BeginInvoke(() => BeginPauseAndExit()); } catch { }
            return;
        }
        if (_exiting || _exitPending) return;
        _exitPending = true;
        if (!_bar.IsDisposed)
        {
            _bar.DismissPeek();
            _bar.DismissBotQuick();
        }

        if (IsPauseConfirmedOnExit())
        {
            ForceExit();
            return;
        }
        if (MessageBox.Show(this, "页面不可用。未保存的修改会丢失，在途任务可能继续。暂停新单并退出工坊？",
            "退出工坊", MessageBoxButtons.OKCancel, MessageBoxIcon.Warning) == DialogResult.OK)
        {
            TryPauseSync(5000);
            if (IsPauseConfirmedOnExit()) { ForceExit(); return; }
            MessageBox.Show(this, "未能确认新单已暂停，工坊仍在运行。请核对数据目录和运行环境后重试退出。");
        }
        _exitPending = false;
    }

    private void TryPauseSync(int timeoutMs)
    {
        if (!File.Exists(_pythonPath) || !File.Exists(_panelPyPath)) return;
        try
        {
            Directory.CreateDirectory(_dataDir);
            using var proc = new Process { StartInfo = CreatePythonStartInfo() };
            if (!proc.Start()) return;
            var outTask = Task.Run(() => { try { return proc.StandardOutput.ReadToEnd(); } catch { return ""; } });
            var errTask = Task.Run(() => { try { return proc.StandardError.ReadToEnd(); } catch { return ""; } });
            try
            {
                proc.StandardInput.Write("{\"id\":900000099,\"op\":\"quit\"}");
                proc.StandardInput.Flush();
            }
            catch { }
            finally
            {
                try { proc.StandardInput.Close(); } catch { }
            }
            if (!proc.WaitForExit(timeoutMs))
            {
                KillProcess(proc);
                return;
            }
            string stdout = outTask.Wait(500) ? outTask.Result.Trim() : "";
            _ = errTask.Wait(200);
            ObservePythonReply("quit", NormalizeReply(900_000_099, proc.ExitCode, stdout, ""));
        }
        catch { }
    }

    private void ForceExit(bool fromClosing = false)
    {
        if (!IsDisposed && IsHandleCreated && InvokeRequired)
        {
            try { BeginInvoke(() => ForceExit(false)); } catch { }
            return;
        }
        if (_exiting) return;
        _exiting = true;

        _queue.Writer.TryComplete();
        try { _cts.Cancel(); } catch { }
        KillActiveProcess();
        _bar.AllowExitAndClose();
        try { _tray.Visible = false; } catch { }

        if (!fromClosing && !IsDisposed)
        {
            if (IsHandleCreated) Close();
            else Application.Exit();
        }
    }

    private async Task RunWorkerAsync(CancellationToken ct)
    {
        try
        {
            await foreach (var (id, op, raw) in _queue.Reader.ReadAllAsync(ct).ConfigureAwait(false))
            {
                string? reply;
                try
                {
                    reply = await RunPythonAsync(id, op, raw, ct).ConfigureAwait(false);
                }
                catch (OperationCanceledException) when (ct.IsCancellationRequested)
                {
                    break;
                }
                catch (Exception ex)
                {
                    reply = BuildError(id, ex.Message);
                }
                if (reply is not null) PostReply(reply);
            }
        }
        catch (OperationCanceledException) { }
    }

    private void ApplyV3Environment(ProcessStartInfo psi)
    {
        string profile = Program.Child("profile");
        string windows = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
        string system = Environment.SystemDirectory;
        string temp = Program.Child("profile", "Temp");
        var env = psi.Environment;
        env.Clear();
        env["SystemRoot"] = windows;
        env["WINDIR"] = windows;
        env["SystemDrive"] = Path.GetPathRoot(windows)!.TrimEnd('\\');
        env["ComSpec"] = Path.Combine(system, "cmd.exe");
        env["PATH"] = Path.GetDirectoryName(_pythonPath) + ";" + system + ";" + windows;
        env["PATHEXT"] = ".COM;.EXE;.BAT;.CMD";
        env["HOME"] = env["USERPROFILE"] = profile;
        env["HOMEDRIVE"] = profile[..2];
        env["HOMEPATH"] = profile[2..];
        env["APPDATA"] = Program.Child("profile", "AppData", "Roaming");
        env["LOCALAPPDATA"] = Program.Child("profile", "AppData", "Local");
        env["TEMP"] = env["TMP"] = temp;
        env["BEAVER_OC_CONFIG"] = Program.Child("profile", ".config", "opencode");
        env["BEAVER_DATA"] = _dataDir;
        env["BEAVER_V3"] = "1";
        env["PYTHONUTF8"] = "1";
        env["PYTHONIOENCODING"] = "utf-8";
    }

    private void OpenV3Chat(bool terminal = false)
    {
        if (_exiting || IsDisposed) return;
        try
        {
            string script = Path.Combine(_baseDir, "v3", "chat.py");
            if (!File.Exists(_pythonPath) || !File.Exists(script))
                throw new FileNotFoundException("缺少候选版 Python 或原聊天脚本。");

            var psi = new ProcessStartInfo(_pythonPath)
            {
                WorkingDirectory = _dataDir,
                UseShellExecute = false,
                CreateNoWindow = !terminal,
                ArgumentList = { "-I", "-B", "-X", "utf8", script, Path.Combine(_dataDir,"工坊数据","协作") }
            };
            if (terminal) psi.ArgumentList.Add("--terminal");
            ApplyV3Environment(psi);
            foreach (string key in new[] { "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS", "ProgramFiles", "ProgramFiles(x86)", "ProgramData", "PSModulePath" })
                if (Environment.GetEnvironmentVariable(key) is string val) psi.Environment[key] = val;
            if (Program.CheckChat) {
                psi.Environment["BEAVER_UI_CHECK"]="1";
                psi.RedirectStandardError=true;
            }
            var process = Process.Start(psi)
                ?? throw new InvalidOperationException("原聊天启动失败。");
            if (Program.CheckChat) {
                _ = Task.Run(async () => {
                    string error = await process.StandardError.ReadToEndAsync();
                    if (!string.IsNullOrEmpty(error)) File.WriteAllText(WindowsProbe.FilePath("launch-error.txt"),error);
                    process.Dispose();
                });
            } else process.Dispose();
        }
        catch (Exception ex)
        {
            if (Program.Checking) { WindowsProbe.Fatal(ex.ToString()); return; }
            MessageBox.Show(this, ex.Message, "原聊天",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }

    private ProcessStartInfo CreatePythonStartInfo()
    {
        var psi = new ProcessStartInfo
        {
            FileName = _pythonPath,
            WorkingDirectory = _dataDir,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardInputEncoding = Utf8NoBom,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8,
        };
        psi.ArgumentList.Add("-I");
        psi.ArgumentList.Add("-B");
        psi.ArgumentList.Add("-Xutf8");
        psi.ArgumentList.Add(_panelPyPath);

        ApplyV3Environment(psi);
        return psi;
    }

    private void ObservePythonReply(string op, string replyJson)
    {
        try
        {
            using var doc = JsonDocument.Parse(replyJson);
            var root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object) return;
            if (!root.TryGetProperty("ok", out var okEl) || okEl.ValueKind != JsonValueKind.True) return;
            if (!root.TryGetProperty("data", out var data) || data.ValueKind != JsonValueKind.Object) return;

            bool hasPaused = data.TryGetProperty("paused", out var pEl)
                && (pEl.ValueKind == JsonValueKind.True || pEl.ValueKind == JsonValueKind.False);
            if (hasPaused)
            {
                bool paused = pEl.GetBoolean();
                if (op == "quit" && paused) MarkQuitPauseConfirmed(true);
                else if (!paused) MarkQuitPauseConfirmed(false);
            }

            var parsed = new WorkshopSnapshot();
            bool hasActive = data.TryGetProperty("active", out _);
            bool hasJobs = data.TryGetProperty("jobs", out var jobsCheck) && jobsCheck.ValueKind == JsonValueKind.Array;
            parsed.ApplyPythonData(data);

            if (!_exiting && !IsDisposed && IsHandleCreated)
            {
                BeginInvoke(() =>
                {
                    if (_exiting || IsDisposed) return;
                    _snapshot.Loaded = true;
                    if (hasPaused)
                    {
                        _snapshot.Paused = parsed.Paused;
                        _paused = parsed.Paused;
                    }
                    if (parsed.Updated is not null) _snapshot.Updated = parsed.Updated;
                    if (parsed.QuotaStatus is not null) {
                        _snapshot.QuotaStatus = parsed.QuotaStatus;
                        _snapshot.Five = parsed.Five; _snapshot.Week = parsed.Week;
                    }
                    if (hasJobs)
                    {
                        _snapshot.RunningCount = parsed.RunningCount;
                        _snapshot.PendingCount = parsed.PendingCount;
                        _snapshot.TotalJobs = parsed.TotalJobs;
                        _running = parsed.RunningCount ?? 0;
                        _count = parsed.PendingCount ?? 0;
                        _snapshot.BadgeCount = _running;
                    }
                    if (hasActive)
                    {
                        _snapshot.RoleNames = parsed.RoleNames;
                        _snapshot.RoleTags = parsed.RoleTags;
                        _snapshot.WorkHasPriority = parsed.WorkHasPriority;
                    }
                    UpdateStatusUi();
                });
            }
        }
        catch (JsonException) { }
        catch { }
    }

    private async Task<string?> RunPythonAsync(long id, string op, string rawJson, CancellationToken ct, bool ignoreExiting = false)
    {
        if (ct.IsCancellationRequested) return null;
        if (!File.Exists(_pythonPath)) return BuildError(id, $"找不到 Python: {_pythonPath}");
        if (!File.Exists(_panelPyPath)) return BuildError(id, $"找不到脚本: {_panelPyPath}");

        Directory.CreateDirectory(_dataDir);
        var psi = CreatePythonStartInfo();
        using var reqCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        reqCts.CancelAfter(PythonTimeout);
        var reqCt = reqCts.Token;

        using var proc = new Process { StartInfo = psi };
        if (!proc.Start()) return BuildError(id, "无法启动 Python 进程");

        lock (_procLock)
        {
            if ((!ignoreExiting && _exiting) || reqCt.IsCancellationRequested)
            {
                KillProcess(proc);
                throw new OperationCanceledException(reqCt);
            }
            _activeProc = proc;
        }

        try
        {
            var outBuf = new StringBuilder();
            var errBuf = new StringBuilder();
            // 并发读写管道，避免 stdin/stdout/stderr 缓冲区写满互锁
            var outTask = DrainAsync(proc.StandardOutput, outBuf);
            var errTask = DrainAsync(proc.StandardError, errBuf);
            var writeTask = WriteStdinAsync(proc.StandardInput, rawJson);

            await writeTask.WaitAsync(reqCt).ConfigureAwait(false);
            await proc.WaitForExitAsync(reqCt).ConfigureAwait(false);

            // 退出后限时排空，防止孙进程继承管道句柄导致永久卡死
            try
            {
                await Task.WhenAll(outTask, errTask).WaitAsync(DrainTimeout, reqCt).ConfigureAwait(false);
            }
            catch (TimeoutException) { }

            string stdout, stderr;
            lock (outBuf) stdout = outBuf.ToString().Trim();
            lock (errBuf) stderr = errBuf.ToString().Trim();

            string normalized = NormalizeReply(id, proc.ExitCode, stdout, stderr);
            ObservePythonReply(op, normalized);
            return normalized;
        }
        catch (OperationCanceledException)
        {
            lock (_procLock) KillProcess(proc);
            if (ct.IsCancellationRequested || _exiting) return null;
            return BuildError(id, "Python 执行超时");
        }
        finally
        {
            lock (_procLock)
            {
                if (ReferenceEquals(_activeProc, proc)) _activeProc = null;
            }
        }
    }

    private static async Task WriteStdinAsync(StreamWriter stdin, string content)
    {
        try
        {
            await stdin.WriteAsync(content).ConfigureAwait(false);
            await stdin.FlushAsync().ConfigureAwait(false);
        }
        catch (IOException) { }
        catch (ObjectDisposedException) { }
        finally
        {
            try { stdin.Close(); } catch { }
        }
    }

    private static async Task DrainAsync(StreamReader reader, StringBuilder sb)
    {
        var buf = new char[4096];
        try
        {
            while (true)
            {
                int n = await reader.ReadAsync(buf, 0, buf.Length).ConfigureAwait(false);
                if (n <= 0) break;
                lock (sb) sb.Append(buf, 0, n);
            }
        }
        catch (IOException) { }
        catch (ObjectDisposedException) { }
    }

    private static string NormalizeReply(long id, int exitCode, string stdout, string stderr)
    {
        if (!string.IsNullOrEmpty(stdout))
        {
            try
            {
                using var doc = JsonDocument.Parse(stdout);
                var root = doc.RootElement;
                if (root.ValueKind == JsonValueKind.Object &&
                    root.TryGetProperty("ok", out var okEl) &&
                    (okEl.ValueKind == JsonValueKind.True || okEl.ValueKind == JsonValueKind.False) &&
                    (exitCode == 0 || okEl.ValueKind == JsonValueKind.False))
                {
                    if (root.TryGetProperty("id", out var rid) && rid.ValueKind == JsonValueKind.Number &&
                        rid.TryGetInt64(out long rv) && rv == id)
                        return stdout;

                    return BuildError(id, "本地回执无法对应本次操作，请先核对记录，勿重复提交。");
                }
            }
            catch (JsonException) { }
        }

        string detail = !string.IsNullOrEmpty(stderr) ? stderr : stdout;
        if (detail.Length > 500) detail = detail[..500];
        return BuildError(id, string.IsNullOrEmpty(detail) ? $"Python 异常退出 ({exitCode})" : $"Python 异常退出 ({exitCode}): {detail}");
    }

    private void PostReply(string json)
    {
        if (_exiting || IsDisposed || !IsHandleCreated) return;
        try
        {
            BeginInvoke(() =>
            {
                if (_exiting || _webView.IsDisposed || _webView.CoreWebView2 is null) return;
                try { _webView.CoreWebView2.PostWebMessageAsJson(json); } catch { }
            });
        }
        catch { }
    }

    private void KillActiveProcess()
    {
        lock (_procLock) KillProcess(_activeProc);
    }

    private static void KillProcess(Process? p)
    {
        if (p is null) return;
        try
        {
            if (!p.HasExited) p.Kill(entireProcessTree: true);
        }
        catch { }
    }

    private static string BuildError(long id, string error) =>
        JsonSerializer.Serialize(new { id, ok = false, data = (object?)null, error });

    internal static bool IsAllowedNavUri(string? uri) =>
        string.Equals(uri, "about:blank", StringComparison.OrdinalIgnoreCase) ||
        string.Equals(uri, "about:srcdoc", StringComparison.OrdinalIgnoreCase) ||
        (uri is not null && (
            uri.StartsWith("about:blank#", StringComparison.OrdinalIgnoreCase) ||
            uri.StartsWith("about:blank?", StringComparison.OrdinalIgnoreCase)));

    internal static bool IsAllowedResourceUri(string? uri) =>
        uri is not null && (
            uri.StartsWith("about:", StringComparison.OrdinalIgnoreCase) ||
            uri.StartsWith("data:", StringComparison.OrdinalIgnoreCase) ||
            uri.StartsWith("blob:", StringComparison.OrdinalIgnoreCase));

    private static Icon LoadAppIcon(string path)
    {
        if (File.Exists(path))
        {
            try
            {
                using var ms = new MemoryStream(File.ReadAllBytes(path));
                return new Icon(ms);
            }
            catch { }
        }
        string? exe = Environment.ProcessPath;
        if (!string.IsNullOrEmpty(exe))
        {
            try
            {
                var extracted = Icon.ExtractAssociatedIcon(exe);
                if (extracted is not null) return extracted;
            }
            catch { }
        }
        return (Icon)SystemIcons.Application.Clone();
    }
}

internal enum DockEdge { Left, Right, Top, Bottom }

internal enum PeekSlot { Lead, Work, Review, Tasks, Quota, Settings }

internal readonly record struct BarUiState(
    DockEdge Edge,
    bool CompactMode,
    bool AlwaysOnTop,
    bool TemporarilyFront,
    bool DimWhenIdle,
    bool ReduceMotion);

internal static class NativeMethods
{
    internal static readonly IntPtr HwndTop = IntPtr.Zero;
    internal static readonly IntPtr HwndBottom = new(1);
    internal static readonly IntPtr HwndTopMost = new(-1);

    internal const uint SwpNoSize = 0x0001;
    internal const uint SwpNoMove = 0x0002;
    internal const uint SwpNoZOrder = 0x0004;
    internal const uint SwpNoActivate = 0x0010;
    internal const int WmMouseActivate = 0x0021;
    internal const int MaNoActivate = 3;
    internal const int WmWindowPosChanging = 0x0046;
    internal const uint GwOwner = 4;

    [DllImport("user32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    internal static extern bool SetWindowPos(
        IntPtr hWnd,
        IntPtr hWndInsertAfter,
        int x,
        int y,
        int cx,
        int cy,
        uint uFlags);

    [DllImport("user32.dll")]
    internal static extern IntPtr GetForegroundWindow();

    [DllImport("user32.dll")]
    internal static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);

    [DllImport("user32.dll")]
    internal static extern IntPtr GetWindow(IntPtr hWnd, uint uCmd);

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    internal static extern bool IsChild(IntPtr hWndParent, IntPtr hWnd);

    // WINDOWPOS: hwnd, hwndInsertAfter (各 IntPtr.Size), x, y, cx, cy (各 4B), flags (4B)
    internal static void ForceWindowPosBottom(IntPtr lParam)
    {
        int flagsOffset = IntPtr.Size * 2 + 16;
        uint flags = unchecked((uint)Marshal.ReadInt32(lParam, flagsOffset));
        if ((flags & SwpNoZOrder) == 0)
        {
            Marshal.WriteIntPtr(lParam, IntPtr.Size, HwndBottom);
        }
    }
}

internal static class Palette
{
    public static readonly Color RailTop = Color.FromArgb(0x49, 0x39, 0x2D);
    public static readonly Color RailBottom = Color.FromArgb(0x30, 0x26, 0x21);
    public static readonly Color RailBorder = Color.FromArgb(44, 255, 255, 255);
    public static readonly Color Cream = Color.FromArgb(236, 0xFF, 0xF5, 0xE3);
    public static readonly Color CreamMuted = Color.FromArgb(140, 0xFF, 0xF5, 0xE3);
    public static readonly Color CoinBorder = Color.FromArgb(110, 255, 255, 255);
    public static readonly Color CoinLitBorder = Color.FromArgb(0xFC, 0xE0, 0xAC);
    public static readonly Color FallbackCircle = Color.FromArgb(0x62, 0x4D, 0x3D);
    public static readonly Color Gold = Color.FromArgb(0xFF, 0xDA, 0x82);
    public static readonly Color GoldInk = Color.FromArgb(0x3C, 0x28, 0x1D);
    public static readonly Color UtilHover = Color.FromArgb(34, 255, 255, 255);
    public static readonly Color ChipSoft = Color.FromArgb(18, 255, 255, 255);
    public static readonly Color DotRunning = Color.FromArgb(0x4F, 0xA9, 0x7A);
    public static readonly Color DotPaused = Color.FromArgb(0xF0, 0xB1, 0x4B);

    public static readonly Color Paper = Color.FromArgb(0xFF, 0xFA, 0xF0);
    public static readonly Color PaperBorder = Color.FromArgb(0xBC, 0xA0, 0x7A);
    public static readonly Color SoftCard = Color.FromArgb(0xF2, 0xEB, 0xDC);
    public static readonly Color Divider = Color.FromArgb(0xDF, 0xCD, 0xB5);
    public static readonly Color Ink = Color.FromArgb(0x30, 0x2A, 0x23);
    public static readonly Color Muted = Color.FromArgb(0x70, 0x64, 0x55);
    public static readonly Color Body = Color.FromArgb(0x6A, 0x59, 0x49);
    public static readonly Color BrownBtn = Color.FromArgb(0x39, 0x2C, 0x21);
    public static readonly Color BrownBtnHover = Color.FromArgb(0x58, 0x40, 0x2E);
    public static readonly Color NeutralBtn = Color.FromArgb(0xFF, 0xFD, 0xF8);
    public static readonly Color NeutralBtnHover = Color.FromArgb(0xFF, 0xEF, 0xCC);
    public static readonly Color NeutralBorder = Color.FromArgb(0xD6, 0xB9, 0x92);
    public static readonly Color PinBg = Color.FromArgb(0xFF, 0xE1, 0xA4);
    public static readonly Color PinInk = Color.FromArgb(0x8A, 0x43, 0x1B);
    public static readonly Color RedExit = Color.FromArgb(0xB6, 0x35, 0x29);
    public static readonly Color RedExitHover = Color.FromArgb(0x94, 0x29, 0x1F);
    public static readonly Color RedExitBorder = Color.FromArgb(0xA8, 0x2E, 0x22);
    public static readonly Color FootBg = Color.FromArgb(0xF5, 0xED, 0xDE);
    public static readonly Color FootHover = Color.FromArgb(0xEF, 0xE1, 0xC9);
    public static readonly Color FootInk = Color.FromArgb(0x78, 0x40, 0x21);
}

internal sealed class WorkshopSnapshot
{
    private static readonly Dictionary<string, string> KindLabels = new(StringComparer.Ordinal)
    {
        ["codex"] = "Codex",
        ["agy"] = "Gemini",
        ["claude"] = "Claude",
        ["codebuddy"] = "CodeBuddy",
    };
    private static readonly string[] DefaultKinds = ["codex", "agy", "claude", "codebuddy"];
    private static readonly HashSet<string> PendingKinds = new(StringComparer.Ordinal) { "wait", "lost", "sent", "stop" };

    public bool Loaded;
    public bool Paused;
    public int BadgeCount;
    public int? RunningCount;
    public int? PendingCount;
    public int? TotalJobs;
    public string? Updated;
    public string? QuotaStatus;
    public double? Five, Week;
    public string[] RoleNames = ["待配置", "待配置", "待配置"];
    public string[] RoleTags = ["未配置", "未配置", "未配置"];
    public bool WorkHasPriority;

    public WorkshopSnapshot Clone() => new()
    {
        Loaded = Loaded,
        Paused = Paused,
        BadgeCount = BadgeCount,
        RunningCount = RunningCount,
        PendingCount = PendingCount,
        TotalJobs = TotalJobs,
        Updated = Updated, QuotaStatus = QuotaStatus, Five = Five, Week = Week,
        RoleNames = (string[])RoleNames.Clone(),
        RoleTags = (string[])RoleTags.Clone(),
        WorkHasPriority = WorkHasPriority,
    };

    public void ApplyPythonData(JsonElement data)
    {
        Loaded = true;
        if (data.TryGetProperty("paused", out var p) && (p.ValueKind == JsonValueKind.True || p.ValueKind == JsonValueKind.False))
            Paused = p.GetBoolean();
        if (data.TryGetProperty("quota", out var q) && q.ValueKind == JsonValueKind.Object)
        {
            QuotaStatus = q.GetProperty("status").GetString();
            Five = q.TryGetProperty("five", out var f) ? f.GetDouble()/100 : null;
            Week = q.TryGetProperty("week", out var w) ? w.GetDouble()/100 : null;
        }
        if (data.TryGetProperty("updated", out var u) && u.ValueKind == JsonValueKind.String)
        {
            string? val = u.GetString();
            if (!string.IsNullOrEmpty(val)) Updated = val;
        }
        if (data.TryGetProperty("jobs", out var jobsEl) && jobsEl.ValueKind == JsonValueKind.Array)
        {
            int running = 0, pending = 0, total = 0;
            foreach (var job in jobsEl.EnumerateArray())
            {
                total++;
                string kind = job.ValueKind == JsonValueKind.Object && job.TryGetProperty("kind", out var kEl) && kEl.ValueKind == JsonValueKind.String
                    ? (kEl.GetString() ?? "")
                    : "";
                if (kind == "running") running++;
                else if (PendingKinds.Contains(kind)) pending++;
            }
            RunningCount = running;
            PendingCount = pending;
            TotalJobs = total;
            BadgeCount = running;
        }
        if (data.TryGetProperty("active", out var actEl))
        {
            if (actEl.ValueKind == JsonValueKind.Object)
            {
                string[] kinds = ReadStringArray(actEl, "kinds") ?? DefaultKinds;
                int[] r = ReadIntArray(actEl, "r");
                int[] order = ReadIntArray(actEl, "order");
                int review = ReadInt(actEl, "review", -1);
                int oldMode = ReadInt(actEl, "old", 0);

                string LabelAt(int idx)
                {
                    if (idx < 0 || idx >= kinds.Length) return "待配置";
                    return KindLabels.TryGetValue(kinds[idx], out var lbl) ? lbl : kinds[idx];
                }

                int r0 = r.Length > 0 ? r[0] : -1;
                int r1 = r.Length > 1 ? r[1] : -1;
                int r2 = r.Length > 2 ? r[2] : -1;
                bool extWork = oldMode is 1 or 3;

                string leadName = r0 >= 0 ? LabelAt(r0) : "待配置";
                string leadTag = r0 >= 0 ? "当前主导" : "未配置";

                string workName, workTag;
                if (extWork) { workName = "原工具负责"; workTag = "沿用原工具"; }
                else if (r1 < 0) { workName = "主导独做"; workTag = "暂不派帮手"; }
                else if (order.Length > 0) { workName = $"优先 {LabelAt(r1)}"; workTag = "优先顺序"; }
                else { workName = "智能分配"; workTag = "自动匹配"; }

                string reviewName, reviewTag;
                if (oldMode == 3) { reviewName = "原工具负责"; reviewTag = "沿用原工具"; }
                else if (r2 < 0) { reviewName = "暂无评审"; reviewTag = "可留空"; }
                else if (review < 0) { reviewName = "独立评审"; reviewTag = "动态选派"; }
                else { reviewName = LabelAt(review); reviewTag = "指定评审"; }

                RoleNames = [leadName, workName, reviewName];
                RoleTags = [leadTag, workTag, reviewTag];
                WorkHasPriority = !extWork && r1 >= 0 && order.Length > 0;
            }
            else
            {
                RoleNames = ["待配置", "待配置", "待配置"];
                RoleTags = ["未配置", "未配置", "未配置"];
                WorkHasPriority = false;
            }
        }
    }

    private static int ReadInt(JsonElement obj, string name, int fallback) =>
        obj.TryGetProperty(name, out var el) && el.ValueKind == JsonValueKind.Number && el.TryGetInt32(out int v) ? v : fallback;

    private static int[] ReadIntArray(JsonElement obj, string name)
    {
        if (!obj.TryGetProperty(name, out var el) || el.ValueKind != JsonValueKind.Array) return [];
        var list = new List<int>();
        foreach (var item in el.EnumerateArray())
            if (item.ValueKind == JsonValueKind.Number && item.TryGetInt32(out int v)) list.Add(v);
        return list.ToArray();
    }

    private static string[]? ReadStringArray(JsonElement obj, string name)
    {
        if (!obj.TryGetProperty(name, out var el) || el.ValueKind != JsonValueKind.Array) return null;
        var list = new List<string>();
        foreach (var item in el.EnumerateArray())
            if (item.ValueKind == JsonValueKind.String && item.GetString() is string s) list.Add(s);
        return list.Count > 0 ? list.ToArray() : null;
    }
}

internal sealed partial class FloatingBarForm : Form
{
    private const int SlotCount = 7; // 0:Brand 1:Lead 2:Work 3:Review 4:Tasks 5:Quota 6:Settings
    private const int GripIndex = -2;
    private const int BotIndex = -3;
    private const double IdleOpacity = 0.52;

    private readonly Action<string, bool> _onAction;
    private readonly Action _onLayerChanged;
    private readonly Bitmap? _imgBrand;
    private readonly Bitmap? _imgLead;
    private readonly Bitmap? _imgWork;
    private readonly Bitmap? _imgReview;
    private readonly Bitmap? _imgBot;
    private readonly ToolTip _tip;
    private readonly Rectangle[] _slots = new Rectangle[SlotCount];
    private readonly PeekForm _peek;
    private readonly System.Windows.Forms.Timer _fadeTimer;
    private readonly System.Windows.Forms.Timer _animTimer;
    private readonly System.Windows.Forms.Timer _closeTimer;

    private Font _fontBarBold;
    private Font _fontBarSmall;
    private Font _fontBarBadge;
    private int _barFontDpi;

    private Rectangle _gripRect;
    private Rectangle _botRect;
    private Rectangle _sepRect;
    private int _cornerRadius = 27;
    private double _targetOpacity = 1.0;
    private bool _suppressBottomGuard;
    private bool _allowExit;
    private int _hoverIndex = -1;
    private bool _mouseInside;

    private bool _mouseDown;
    private bool _dragging;
    private int _downIndex = -1;
    private Point _downScreen;
    private Point _downLocation;

    private PeekSlot? _activeSlot;
    private PeekSlot? _pinnedSlot;
    private WorkshopSnapshot _snapshot = new();
    private Func<BotQuickForm>? _botQuickFactory;
    private BotQuickForm? _botQuick;
    private bool? _botEnabled;

    public DockEdge CurrentEdge { get; private set; } = DockEdge.Right;
    public bool CompactMode { get; private set; } = true;
    public bool AlwaysOnTop { get; private set; } = true;
    public bool TemporarilyFront { get; private set; }
    public bool DimWhenIdle { get; private set; } = true;
    public bool ReduceMotion { get; private set; }
    private bool IsHorizontal => CurrentEdge is DockEdge.Top or DockEdge.Bottom;
    private bool IsDesktopPinned => !AlwaysOnTop && !TemporarilyFront;
    private bool EffectiveTopMost => AlwaysOnTop || TemporarilyFront;
    private bool IsBotQuickVisible => _botQuick is { IsDisposed: false, Visible: true };
    private bool IsBotQuickPinned => _botQuick is { IsDisposed: false, IsPinned: true };

    public FloatingBarForm(string baseDir, Action<string, bool> onAction, Action onLayerChanged)
    {
        _onAction = onAction;
        _onLayerChanged = onLayerChanged;
        _imgBrand = LoadBitmap(Path.Combine(baseDir, "Brand.png"));
        _imgLead = LoadBitmap(Path.Combine(baseDir, "Lead.png"));
        _imgWork = LoadBitmap(Path.Combine(baseDir, "Work.png"));
        _imgReview = LoadBitmap(Path.Combine(baseDir, "Review.png"));
        _imgBot = LoadBitmap(Path.Combine(baseDir, "Bot.png"));

        Text = "河狸工坊";
        FormBorderStyle = FormBorderStyle.None;
        ShowInTaskbar = false;
        TopMost = true;
        StartPosition = FormStartPosition.Manual;
        AutoScaleMode = AutoScaleMode.None;
        DoubleBuffered = true;
        KeyPreview = true;

        _barFontDpi = DeviceDpi;
        _fontBarBold = MakeBarFont(12, FontStyle.Bold);
        _fontBarSmall = MakeBarFont(10, FontStyle.Regular);
        _fontBarBadge = new Font("Segoe UI", Math.Max(7f, S(9)), FontStyle.Bold, GraphicsUnit.Pixel);

        _tip = new ToolTip { InitialDelay = 250, ReshowDelay = 100 };
        _peek = new PeekForm(this, _imgLead, _imgWork, _imgReview, HandlePeekAction);

        _fadeTimer = new System.Windows.Forms.Timer { Interval = 3000 };
        _fadeTimer.Tick += (_, _) =>
        {
            _fadeTimer.Stop();
            if (DimWhenIdle && Visible && !_dragging && !_mouseInside && _hoverIndex == -1
                && _activeSlot is null && _pinnedSlot is null && !_peek.Visible && !IsBotQuickVisible)
            {
                AnimateOpacityTo(IdleOpacity);
            }
        };

        _animTimer = new System.Windows.Forms.Timer { Interval = 20 };
        _animTimer.Tick += (_, _) =>
        {
            if (IsDisposed || !Visible || ReduceMotion)
            {
                _animTimer.Stop();
                if (!IsDisposed && Visible && Math.Abs(Opacity - _targetOpacity) >= 0.005)
                    Opacity = _targetOpacity;
                return;
            }
            const double step = 0.05;
            double diff = _targetOpacity - Opacity;
            if (Math.Abs(diff) <= step)
            {
                Opacity = _targetOpacity;
                _animTimer.Stop();
            }
            else
            {
                Opacity += Math.Sign(diff) * step;
            }
        };

        _closeTimer = new System.Windows.Forms.Timer { Interval = 300 };
        _closeTimer.Tick += (_, _) =>
        {
            _closeTimer.Stop();
            if (_pinnedSlot is null && _activeSlot is not null && !ContainsScreenPoint(Cursor.Position))
            {
                DismissPeek();
            }
        };

        SystemEvents.DisplaySettingsChanged += OnDisplaySettingsChanged;
    }

    protected override bool ShowWithoutActivation => true;

    protected override CreateParams CreateParams
    {
        get
        {
            var cp = base.CreateParams;
            cp.ExStyle |= 0x00000080; // WS_EX_TOOLWINDOW，不出现在 Alt+Tab
            return cp;
        }
    }

    protected override void OnHandleCreated(EventArgs e)
    {
        base.OnHandleCreated(e);
        if (IsDesktopPinned)
        {
            NativeMethods.SetWindowPos(Handle, NativeMethods.HwndBottom, 0, 0, 0, 0,
                NativeMethods.SwpNoMove | NativeMethods.SwpNoSize | NativeMethods.SwpNoActivate);
        }
    }

    protected override void WndProc(ref Message m)
    {
        if (IsDesktopPinned)
        {
            if (m.Msg == NativeMethods.WmMouseActivate)
            {
                m.Result = new IntPtr(NativeMethods.MaNoActivate);
                return;
            }
            if (m.Msg == NativeMethods.WmWindowPosChanging && !_suppressBottomGuard && m.LParam != IntPtr.Zero)
            {
                NativeMethods.ForceWindowPosBottom(m.LParam);
            }
        }
        base.WndProc(ref m);
    }

    protected override bool ProcessCmdKey(ref Message msg, Keys keyData)
    {
        if (keyData == Keys.Escape && HandleEscape()) return true;
        return base.ProcessCmdKey(ref msg, keyData);
    }

    public void PlaceInitial()
    {
        CurrentEdge = DockEdge.Right;
        ApplyLayout();
        var area = (Screen.PrimaryScreen ?? Screen.AllScreens[0]).WorkingArea;
        int m = S(10);
        Location = new Point(
            area.Right - Width - m,
            Clamp(area.Top + (area.Height - Height) / 2, area.Top + m, area.Bottom - Height - m));
    }

    public void SetSnapshot(WorkshopSnapshot next)
    {
        bool changed = _snapshot.Paused != next.Paused
            || _snapshot.RunningCount != next.RunningCount
            || _snapshot.PendingCount != next.PendingCount;
        _snapshot = next;
        if (IsInteractiveIndex(_hoverIndex)) _tip.SetToolTip(this, GetSlotLabel(_hoverIndex));
        if (_activeSlot is PeekSlot slot && _peek.Visible)
        {
            OpenPeek(slot, _pinnedSlot == slot, activateIfPinned: false);
        }
        Invalidate();
        if (changed && Visible)
        {
            RestoreOpacity();
            ScheduleFadeIfIdle();
        }
    }

    protected override void SetBoundsCore(
        int x, int y, int width, int height, BoundsSpecified specified)
    {
        if (_peek is not null && !IsHorizontal && width > 0
            && (specified & BoundsSpecified.Width) != 0)
        {
            int target = S(CompactMode ? 54 : 142);
            if (CurrentEdge == DockEdge.Right && (specified & BoundsSpecified.X) != 0)
                x += width - target;
            width = target;
        }
        base.SetBoundsCore(x, y, width, height, specified);
    }

    public void SetCompactMode(bool compact)
    {
        if (CompactMode == compact) return;
        CompactMode = compact;
        DockTo(CurrentEdge);
        if (_hoverIndex == GripIndex) _tip.SetToolTip(this, GetSlotLabel(GripIndex));
        _onLayerChanged();
    }

    public void SetAlwaysOnTop(bool enabled)
    {
        if (AlwaysOnTop == enabled && !TemporarilyFront) return;
        AlwaysOnTop = enabled;
        TemporarilyFront = false;
        ApplyWindowLayer();
        _onLayerChanged();
        Invalidate();
        if (_activeSlot is PeekSlot slot && _peek.Visible)
            OpenPeek(slot, _pinnedSlot == slot, activateIfPinned: false);
    }

    public void SetTemporarilyFront(bool enabled)
    {
        if (AlwaysOnTop || TemporarilyFront == enabled) return;
        TemporarilyFront = enabled;
        if (enabled) RestoreOpacity();
        ApplyWindowLayer();
        _onLayerChanged();
        Invalidate();
        if (_activeSlot is PeekSlot slot && _peek.Visible)
            OpenPeek(slot, _pinnedSlot == slot, activateIfPinned: false);
        if (!enabled) ScheduleFadeIfIdle();
    }

    public void SetDimWhenIdle(bool enabled)
    {
        if (DimWhenIdle == enabled) return;
        DimWhenIdle = enabled;
        if (!enabled) RestoreOpacity();
        else ScheduleFadeIfIdle();
        if (_activeSlot is PeekSlot slot && _peek.Visible)
            OpenPeek(slot, _pinnedSlot == slot, activateIfPinned: false);
    }

    public void SetReduceMotion(bool enabled)
    {
        if (ReduceMotion == enabled) return;
        ReduceMotion = enabled;
        if (enabled && _animTimer.Enabled)
        {
            _animTimer.Stop();
            if (Visible && Math.Abs(Opacity - _targetOpacity) >= 0.005)
                Opacity = _targetOpacity;
        }
        if (_activeSlot is PeekSlot slot && _peek.Visible)
            OpenPeek(slot, _pinnedSlot == slot, activateIfPinned: false);
    }

    private void ApplyWindowLayer()
    {
        if (IsDisposed) return;
        bool top = EffectiveTopMost;
        _suppressBottomGuard = true;
        try
        {
            if (TopMost != top) TopMost = top;
        }
        finally
        {
            _suppressBottomGuard = false;
        }

        if (IsHandleCreated && Visible)
        {
            NativeMethods.SetWindowPos(
                Handle,
                top ? NativeMethods.HwndTopMost : NativeMethods.HwndBottom,
                0, 0, 0, 0,
                NativeMethods.SwpNoMove | NativeMethods.SwpNoSize | NativeMethods.SwpNoActivate);
        }
        if (!_peek.IsDisposed) _peek.TopMost = top;
        RepositionBotQuick();
    }

    public void DockTo(DockEdge edge)
    {
        var area = GetCurrentWorkingArea();
        int cx = Left + Width / 2;
        int cy = Top + Height / 2;
        CurrentEdge = edge;
        ApplyLayout();

        int m = S(10);
        int x = edge == DockEdge.Left ? area.Left + m
              : edge == DockEdge.Right ? area.Right - Width - m
              : Clamp(cx - Width / 2, area.Left + m, area.Right - Width - m);
        int y = edge == DockEdge.Top ? area.Top + m
              : edge == DockEdge.Bottom ? area.Bottom - Height - m
              : Clamp(cy - Height / 2, area.Top + m, area.Bottom - Height - m);
        Location = new Point(x, y);

        if (_activeSlot is PeekSlot slot && _peek.Visible)
            OpenPeek(slot, _pinnedSlot == slot, activateIfPinned: false);
        RepositionBotQuick();
    }

    public bool ContainsScreenPoint(Point pt) =>
        (Visible && Bounds.Contains(pt)) || (!_peek.IsDisposed && _peek.Visible && _peek.Bounds.Contains(pt));

    public void NotifyPeekHover(bool inside)
    {
        if (inside)
        {
            _closeTimer.Stop();
            RestoreOpacity();
        }
        else
        {
            SchedulePeekClose();
            ScheduleFadeIfIdle();
        }
    }

    public void TogglePinCurrent()
    {
        if (_activeSlot is not PeekSlot slot) return;
        if (_pinnedSlot == slot)
        {
            _pinnedSlot = null;
            OpenPeek(slot, pinned: false, activateIfPinned: false);
            SchedulePeekClose();
        }
        else
        {
            _pinnedSlot = slot;
            _closeTimer.Stop();
            OpenPeek(slot, pinned: true, activateIfPinned: true);
        }
        Invalidate();
    }

    public void DismissPeek()
    {
        _closeTimer.Stop();
        _activeSlot = null;
        _pinnedSlot = null;
        if (!_peek.IsDisposed && _peek.Visible) _peek.Hide();
        Invalidate();
        ScheduleFadeIfIdle();
    }

    public void ConfigureBotQuick(Func<BotQuickForm> factory) => _botQuickFactory = factory;

    public void SetBotEnabled(bool? enabled)
    {
        if (enabled is null || _botEnabled == enabled) return;
        _botEnabled = enabled;
        if (_hoverIndex == BotIndex) _tip.SetToolTip(this, GetSlotLabel(BotIndex));
        Invalidate();
    }

    public void OpenBotQuick(bool pinned = true, string room = "")
    {
        if (IsDisposed || _allowExit || _botQuickFactory is null) return;
        DismissPeek();
        RestoreOpacity();
        if (_botQuick is null || _botQuick.IsDisposed)
            _botQuick = _botQuickFactory();
        if (_botQuick.IsDisposed) return;

        _botQuick.RequestedRoom = room;
        _botQuick.SetPinned(pinned);
        _botQuick.ShowPopover(CurrentEdge, EffectiveTopMost, GetBotAnchorScreen(), Bounds, GetCurrentWorkingArea(), DeviceDpi);
        Invalidate();
    }

    public void ToggleBotQuick()
    {
        if (IsBotQuickVisible && IsBotQuickPinned) DismissBotQuick();
        else OpenBotQuick();
    }

    public void DismissBotQuick()
    {
        if (_botQuick is { IsDisposed: false, Visible: true })
            _botQuick.HidePopover();
        else OnBotQuickHidden();
    }

    internal void OnBotQuickHidden()
    {
        if (IsDisposed) return;
        Invalidate();
        ScheduleFadeIfIdle();
    }

    internal bool IsPointOnBot(Point screenPt) =>
        Visible && IsHandleCreated && _botRect.Contains(PointToClient(screenPt));

    private Rectangle GetBotAnchorScreen()
    {
        if (Visible && IsHandleCreated && !_botRect.IsEmpty)
            return RectangleToScreen(_botRect);
        if (!_botRect.IsEmpty)
            return new Rectangle(Left + _botRect.X, Top + _botRect.Y, _botRect.Width, _botRect.Height);
        return Bounds;
    }

    internal void RepositionBotQuick()
    {
        if (!IsBotQuickVisible || _botQuick is null || IsDisposed) return;
        _botQuick.UpdatePlacement(CurrentEdge, EffectiveTopMost, GetBotAnchorScreen(), Bounds, GetCurrentWorkingArea(), DeviceDpi);
    }

    public bool HandleEscape()
    {
        bool handled = false;
        if (_activeSlot is not null || _pinnedSlot is not null || _peek.Visible)
        {
            DismissPeek();
            handled = true;
        }
        if (IsBotQuickVisible)
        {
            DismissBotQuick();
            handled = true;
        }
        return handled;
    }

    public void AllowExitAndClose()
    {
        _allowExit = true;
        DismissPeek();
        if (_botQuick is { IsDisposed: false })
            _botQuick.AllowExitAndClose();
        _botQuick = null;
        if (IsDisposed) return;
        if (IsHandleCreated) Close();
        else Dispose();
    }

    protected override void OnVisibleChanged(EventArgs e)
    {
        base.OnVisibleChanged(e);
        if (!Visible)
        {
            _fadeTimer.Stop();
            _animTimer.Stop();
            _mouseInside = false;
            SetHover(-1);
            DismissPeek();
            DismissBotQuick();
            if (TemporarilyFront && !AlwaysOnTop)
            {
                TemporarilyFront = false;
                _onLayerChanged();
            }
        }
        else
        {
            ApplyWindowLayer();
            RestoreOpacity();
            ScheduleFadeIfIdle();
        }
    }

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        if (!_allowExit && e.CloseReason is not (CloseReason.WindowsShutDown or CloseReason.TaskManagerClosing or CloseReason.ApplicationExitCall))
        {
            e.Cancel = true;
            Hide();
            return;
        }
        base.OnFormClosing(e);
    }

    protected override void OnDpiChanged(DpiChangedEventArgs e)
    {
        base.OnDpiChanged(e);
        if (!_dragging) DockTo(CurrentEdge);
    }

    private void OnDisplaySettingsChanged(object? sender, EventArgs e)
    {
        if (IsDisposed || !IsHandleCreated) return;
        try
        {
            BeginInvoke(() =>
            {
                if (!IsDisposed && Visible && !_dragging) DockTo(CurrentEdge);
            });
        }
        catch { }
    }

    protected override void OnMouseEnter(EventArgs e)
    {
        base.OnMouseEnter(e);
        _mouseInside = true;
        _closeTimer.Stop();
        RestoreOpacity();
    }

    protected override void OnMouseDown(MouseEventArgs e)
    {
        base.OnMouseDown(e);
        if (e.Button != MouseButtons.Left) return;
        RestoreOpacity();
        _mouseDown = true;
        _dragging = false;
        _downScreen = Cursor.Position;
        _downLocation = Location;
        _downIndex = HitTest(e.Location);
        Capture = true;
    }

    protected override void OnMouseMove(MouseEventArgs e)
    {
        base.OnMouseMove(e);
        _mouseInside = true;
        RestoreOpacity();
        if (_mouseDown)
        {
            var cur = Cursor.Position;
            int dx = cur.X - _downScreen.X;
            int dy = cur.Y - _downScreen.Y;
            if (!_dragging && (Math.Abs(dx) >= 5 || Math.Abs(dy) >= 5))
            {
                _dragging = true;
                SetHover(-1);
                DismissPeek();
                if (IsBotQuickVisible && !IsBotQuickPinned) DismissBotQuick();
            }
            if (_dragging)
            {
                Location = new Point(_downLocation.X + dx, _downLocation.Y + dy);
                RepositionBotQuick();
                return;
            }
        }
        SetHover(HitTest(e.Location));
    }

    protected override void OnMouseUp(MouseEventArgs e)
    {
        base.OnMouseUp(e);
        if (e.Button != MouseButtons.Left || !_mouseDown) return;
        bool wasDragging = _dragging;
        int downIdx = _downIndex;
        _mouseDown = false;
        _dragging = false;
        _downIndex = -1;
        Capture = false;

        if (wasDragging) SnapToNearestEdge();
        else if (downIdx == GripIndex && HitTest(e.Location) == GripIndex)
        {
            if (IsBotQuickVisible && !IsBotQuickPinned) DismissBotQuick();
            SetCompactMode(!CompactMode);
        }
        else if (downIdx == BotIndex && HitTest(e.Location) == BotIndex) ToggleBotQuick();
        else if (downIdx >= 0 && downIdx == HitTest(e.Location)) ActivateSlot(downIdx);
        else if (IsBotQuickVisible && !IsBotQuickPinned) DismissBotQuick();
        ScheduleFadeIfIdle();
    }

    protected override void OnMouseCaptureChanged(EventArgs e)
    {
        base.OnMouseCaptureChanged(e);
        if (!_mouseDown) return;
        bool wasDragging = _dragging;
        _mouseDown = false;
        _dragging = false;
        _downIndex = -1;
        if (wasDragging) SnapToNearestEdge();
        else if (IsBotQuickVisible && !IsBotQuickPinned) DismissBotQuick();
        ScheduleFadeIfIdle();
    }

    protected override void OnMouseLeave(EventArgs e)
    {
        base.OnMouseLeave(e);
        _mouseInside = false;
        SetHover(-1);
        SchedulePeekClose();
        ScheduleFadeIfIdle();
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        if (Width <= 0 || Height <= 0) return;
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.InterpolationMode = InterpolationMode.HighQualityBicubic;
        g.PixelOffsetMode = PixelOffsetMode.HighQuality;

        var full = new RectangleF(0, 0, Width, Height);
        using (var bg = new LinearGradientBrush(
            full,
            Palette.RailTop,
            Palette.RailBottom,
            IsHorizontal ? LinearGradientMode.Horizontal : LinearGradientMode.Vertical))
        {
            bg.WrapMode = WrapMode.TileFlipXY;
            g.FillRectangle(bg, full);
        }

        EnsureBarFonts();
        float radius = _cornerRadius;
        using (var bp = RoundRect(new RectangleF(0.5f, 0.5f, Width - 1f, Height - 1f), radius))
        using (var pen = new Pen(Palette.RailBorder, 1f))
            g.DrawPath(pen, bp);

        bool expandedVert = !CompactMode && !IsHorizontal;
        int runCount = _snapshot.RunningCount ?? 0;
        int pendCount = _snapshot.PendingCount ?? 0;

        // Grip / fold zone
        if (_hoverIndex == GripIndex)
            FillRounded(g, _gripRect, S(6), Palette.UtilHover);

        int dot = Math.Max(2, S(3));
        int dotGap = S(3);
        int statusSize = Math.Max(5, S(6));
        DockEdge chevronDir = CompactMode ? OppositeEdge(CurrentEdge) : CurrentEdge;
        float chevSz = Math.Max(2.5f, S(3));
        Color gripFg = _hoverIndex == GripIndex ? Palette.Cream : Palette.CreamMuted;

        if (expandedVert)
        {
            using (var gb = new SolidBrush(gripFg))
            {
                float gy = _gripRect.Y + (_gripRect.Height - dot) / 2f;
                for (int k = 0; k < 3; k++)
                    g.FillEllipse(gb, _gripRect.X + S(4) + k * (dot + dotGap), gy, dot, dot);
            }
            float sx = _gripRect.X + S(23);
            using (var sb = new SolidBrush(_snapshot.Paused ? Palette.DotPaused : Palette.DotRunning))
                g.FillEllipse(sb, sx, _gripRect.Y + (_gripRect.Height - statusSize) / 2f, statusSize, statusSize);

            string stateText = !_snapshot.Loaded ? "读取中" : (_snapshot.Paused ? "已暂停" : "运行中");
            using var sfGrip = new StringFormat { Alignment = StringAlignment.Near, LineAlignment = StringAlignment.Center, Trimming = StringTrimming.EllipsisCharacter, FormatFlags = StringFormatFlags.NoWrap };
            using (var tb = new SolidBrush(_snapshot.Paused ? Palette.DotPaused : Palette.CreamMuted))
                g.DrawString(stateText, _fontBarSmall, tb, new RectangleF(sx + statusSize + S(6), _gripRect.Y, Math.Max(S(24), _gripRect.Width - S(72)), _gripRect.Height), sfGrip);

            sfGrip.Alignment = StringAlignment.Far;
            using (var cb = new SolidBrush(gripFg))
                g.DrawString("收起", _fontBarSmall, cb, new RectangleF(_gripRect.Right - S(40), _gripRect.Y, S(28), _gripRect.Height), sfGrip);
            DrawChevron(g, _gripRect.Right - S(7), _gripRect.Y + _gripRect.Height / 2f, chevSz, chevronDir, gripFg);
        }
        else
        {
            using var gb = new SolidBrush(gripFg);
            for (int k = 0; k < 4; k++)
            {
                float delta = (k - 1.5f) * (dot + dotGap);
                g.FillEllipse(gb, _gripRect.X + (_gripRect.Width - dot) / 2f + (IsHorizontal ? 0 : delta),
                    _gripRect.Y + (_gripRect.Height - dot) / 2f + (IsHorizontal ? delta : 0), dot, dot);
            }
        }

        // Divider
        using (var sepBrush = new SolidBrush(Palette.RailBorder))
            g.FillRectangle(sepBrush, _sepRect);

        using var sfNear = new StringFormat { Alignment = StringAlignment.Near, LineAlignment = StringAlignment.Center, Trimming = StringTrimming.EllipsisCharacter, FormatFlags = StringFormatFlags.NoWrap };
        using var sfFar = new StringFormat { Alignment = StringAlignment.Far, LineAlignment = StringAlignment.Center, Trimming = StringTrimming.EllipsisCharacter, FormatFlags = StringFormatFlags.NoWrap };

        // Slots
        for (int i = 0; i < SlotCount; i++)
        {
            var r = _slots[i];
            bool hovered = i == _hoverIndex;
            var slotKind = SlotToPeek(i);
            bool lit = slotKind is not null && slotKind == _activeSlot;

            if (i == 0)
            {
                if (hovered) FillRounded(g, r, expandedVert ? S(10) : S(14), Palette.UtilHover);
                if (expandedVert)
                {
                    int bSz = Math.Min(S(26), r.Height - S(4));
                    var bRect = new Rectangle(r.X + S(4), r.Y + (r.Height - bSz) / 2, bSz, bSz);
                    DrawCircularAvatar(g, _imgBrand, bRect, "狸", borderColor: null, borderWidth: 0);
                    using var tb = new SolidBrush(Palette.Cream);
                    using var ab = new SolidBrush(hovered ? Palette.Gold : Palette.CreamMuted);
                    g.DrawString("河狸工坊", _fontBarBold, tb, new RectangleF(bRect.Right + S(8), r.Y, Math.Max(S(40), r.Right - bRect.Right - S(26)), r.Height), sfNear);
                    g.DrawString("→", _fontBarSmall, ab, new RectangleF(r.Right - S(20), r.Y, S(14), r.Height), sfFar);
                }
                else
                {
                    DrawCircularAvatar(g, _imgBrand, Deflate(r, S(2)), "狸", borderColor: null, borderWidth: 0);
                }
            }
            else if (i is 1 or 2 or 3)
            {
                int idx = i - 1;
                Bitmap? img = i == 1 ? _imgLead : i == 2 ? _imgWork : _imgReview;
                string fb = i == 1 ? "L" : i == 2 ? "W" : "R";
                Color bc = lit ? Palette.CoinLitBorder : Palette.CoinBorder;
                float bw = lit ? 2.4f : 1f;
                string roleTitle = idx == 0 ? "主导" : idx == 1 ? "执行" : "评审";
                string tag = _snapshot.Loaded ? _snapshot.RoleTags[idx] : "读取中";
                string who = _snapshot.Loaded ? _snapshot.RoleNames[idx] : "待读取";
                DrawCoinSlot(g, r, img, fb, $"{roleTitle} · {tag}", who, hovered, lit, bc, bw, sfNear);
            }
            else
            {
                if (hovered || lit) FillRounded(g, r, S(8), Palette.UtilHover);
                Color fg = (hovered || lit) ? Palette.Gold : Palette.Cream;

                if (expandedVert)
                {
                    int iconSz = Math.Min(S(26), r.Height - S(2));
                    var iconRect = new Rectangle(r.X + S(4), r.Y + (r.Height - iconSz) / 2, iconSz, iconSz);
                    DrawUtilGlyph(g, i, iconRect, fg);
                    string label = i == 4 ? "任务" : i == 5 ? "额度" : "设置";
                    using var lb = new SolidBrush(fg);
                    g.DrawString(label, _fontBarBold, lb, new RectangleF(iconRect.Right + S(7), r.Y, S(48), r.Height), sfNear);

                    if (i == 4)
                    {
                        float rightEdge = r.Right - S(6);
                        if (runCount > 0)
                        {
                            string bt = runCount > 99 ? "99+" : runCount.ToString();
                            int bh = S(15);
                            int bw = MeasureBadgeWidth(bt, bh);
                            DrawBadgeAt(g, rightEdge - bw, r.Y + (r.Height - bh) / 2f, bw, bh, bt);
                            rightEdge -= bw + S(5);
                        }
                        if (pendCount > 0)
                        {
                            using var pb = new SolidBrush(Palette.CreamMuted);
                            float avail = Math.Max(S(20), rightEdge - (iconRect.Right + S(50)));
                            g.DrawString($"待 {pendCount}", _fontBarSmall, pb, new RectangleF(rightEdge - avail, r.Y, avail, r.Height), sfFar);
                        }
                    }
                    else if (i == 5)
                    {
                        using var qb = new SolidBrush(Palette.CreamMuted);
                        g.DrawString("—", _fontBarSmall, qb, new RectangleF(r.Right - S(46), r.Y, S(40), r.Height), sfFar);
                    }
                    else
                    {
                        string layerText = AlwaysOnTop ? "置顶" : (TemporarilyFront ? "前置" : "桌面");
                        using var sb = new SolidBrush(Palette.CreamMuted);
                        g.DrawString(layerText, _fontBarSmall, sb, new RectangleF(r.Right - S(56), r.Y, S(50), r.Height), sfFar);
                    }
                }
                else
                {
                    DrawUtilGlyph(g, i, r, fg);
                    if (i == 4 && runCount > 0)
                        DrawBadge(g, r, runCount > 99 ? "99+" : runCount.ToString());
                }
            }
        }

        if (!_botRect.IsEmpty)
        {
            bool botLit = IsBotQuickVisible;
            bool botHovered = _hoverIndex == BotIndex;
            bool botOn = _botEnabled == true;
            Color botBc = botLit ? Palette.CoinLitBorder : (botOn ? Palette.DotRunning : Palette.CoinBorder);
            float botBw = botLit ? 2.4f : (botOn ? 1.8f : 1f);
            string botTop = expandedVert ? "Bot 模式" : "Bot";
            string botBottom = _botEnabled is true ? "已开启" : _botEnabled is false ? "已关闭" : "快捷开关";
            DrawCoinSlot(g, _botRect, _imgBot, "B", botTop, botBottom, botHovered, botLit, botBc, botBw, sfNear);
        }
    }

    private void DrawCoinSlot(Graphics g, Rectangle r, Bitmap? img, string fallback, string topText, string bottomText, bool hovered, bool lit, Color borderColor, float borderWidth, StringFormat sfNear)
    {
        if (CompactMode)
        {
            DrawCircularAvatar(g, img, r, fallback, borderColor, borderWidth);
            return;
        }

        FillRounded(g, r, S(12), (hovered || lit) ? Palette.UtilHover : Palette.ChipSoft);
        if (lit)
        {
            using var rp = RoundRect(new RectangleF(r.X + 0.5f, r.Y + 0.5f, r.Width - 1f, r.Height - 1f), S(12));
            using var pen = new Pen(Color.FromArgb(140, Palette.CoinLitBorder), 1f);
            g.DrawPath(pen, rp);
        }
        int coin = Math.Min(S(32), r.Height - S(6));
        var cRect = new Rectangle(r.X + S(4), r.Y + (r.Height - coin) / 2, coin, coin);
        DrawCircularAvatar(g, img, cRect, fallback, borderColor, borderWidth);

        int tx = cRect.Right + S(7);
        float tw = Math.Max(S(16), r.Right - tx - S(6));
        float innerH = Math.Max(S(20), r.Height - S(6));
        using var mb = new SolidBrush(Palette.CreamMuted);
        using var cb = new SolidBrush(Palette.Cream);
        g.DrawString(topText, _fontBarSmall, mb, new RectangleF(tx, r.Y + S(3), tw, innerH * 0.45f), sfNear);
        g.DrawString(bottomText, _fontBarBold, cb, new RectangleF(tx, r.Y + S(3) + innerH * 0.43f, tw, innerH * 0.57f), sfNear);
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            SystemEvents.DisplaySettingsChanged -= OnDisplaySettingsChanged;
            _fadeTimer.Dispose();
            _animTimer.Dispose();
            _closeTimer.Dispose();
            if (_botQuick is { IsDisposed: false }) _botQuick.AllowExitAndClose();
            if (!_peek.IsDisposed) _peek.Dispose();
            _tip.Dispose();
            _fontBarBold.Dispose();
            _fontBarSmall.Dispose();
            _fontBarBadge.Dispose();
            _imgBrand?.Dispose();
            _imgLead?.Dispose();
            _imgWork?.Dispose();
            _imgReview?.Dispose();
            _imgBot?.Dispose();
        }
        base.Dispose(disposing);
    }

    private void ApplyLayout()
    {
        if (CompactMode)
        {
            int thickness = S(54);
            int grip = S(17), brand = S(28), coin = S(34), sep = Math.Max(1, S(1)), util = S(30), gap = S(6), sepGap = S(7);
            int content = grip + gap + brand + gap + 4 * coin + 3 * gap + sepGap + sep + sepGap + 3 * util + 2 * gap;
            int main = Math.Max(S(350), content + S(8));
            ClientSize = IsHorizontal ? new Size(main, thickness) : new Size(thickness, main);
            _cornerRadius = S(27);

            int cursor = Math.Max(S(4), (main - content) / 2);
            Rectangle Place(int along, int across, int after)
            {
                int cOff = (thickness - across) / 2;
                var rect = IsHorizontal ? new Rectangle(cursor, cOff, along, across) : new Rectangle(cOff, cursor, across, along);
                cursor += along + after;
                return rect;
            }

            _gripRect = Place(grip, S(38), gap);
            _slots[0] = Place(brand, brand, gap);
            _slots[1] = Place(coin, coin, gap);
            _slots[2] = Place(coin, coin, gap);
            _slots[3] = Place(coin, coin, gap);
            _botRect = Place(coin, coin, sepGap);
            _sepRect = Place(sep, S(22), sepGap);
            _slots[4] = Place(util, util, gap);
            _slots[5] = Place(util, util, gap);
            _slots[6] = Place(util, util, 0);
        }
        else if (!IsHorizontal)
        {
            var area = GetCurrentWorkingArea();
            int width = Math.Min(S(142), Math.Max(S(142), area.Width - S(20)));
            int padX = S(13), padY = S(9), innerW = width - padX * 2;
            int gripH = S(17), brandH = S(30), roleH = S(36), sepH = Math.Max(1, S(1)), utilH = S(30);
            int gap = S(5), brandGap = S(7), sepGap = S(7), utilGap = S(4);
            int maxH = Math.Max(S(240), area.Height - S(20));
            int CalcH() => padY * 2 + gripH + gap + brandH + brandGap + 4 * roleH + 3 * gap + sepGap * 2 + sepH + 3 * utilH + 2 * utilGap;
            int totalH = Math.Max(S(350), CalcH());
            if (totalH > maxH)
            {
                int excess = totalH - maxH;
                int shrinkRole = Math.Min(S(8), (excess + 6) / 7);
                roleH -= shrinkRole;
                excess -= shrinkRole * 4;
                if (excess > 0) utilH -= Math.Min(S(6), (excess + 2) / 3);
                totalH = CalcH();
            }

            ClientSize = new Size(width, totalH);
            _cornerRadius = S(20);

            int y = padY;
            _gripRect = new Rectangle(padX, y, innerW, gripH); y += gripH + gap;
            _slots[0] = new Rectangle(padX, y, innerW, brandH); y += brandH + brandGap;
            _slots[1] = new Rectangle(padX, y, innerW, roleH); y += roleH + gap;
            _slots[2] = new Rectangle(padX, y, innerW, roleH); y += roleH + gap;
            _slots[3] = new Rectangle(padX, y, innerW, roleH); y += roleH + gap;
            _botRect = new Rectangle(padX, y, innerW, roleH); y += roleH + sepGap;
            _sepRect = new Rectangle(padX + S(2), y, innerW - S(4), sepH); y += sepH + sepGap;
            _slots[4] = new Rectangle(padX, y, innerW, utilH); y += utilH + utilGap;
            _slots[5] = new Rectangle(padX, y, innerW, utilH); y += utilH + utilGap;
            _slots[6] = new Rectangle(padX, y, innerW, utilH);
        }
        else
        {
            var area = GetCurrentWorkingArea();
            int height = S(54);
            int padX = S(12), padY = S(8), innerH = height - padY * 2;
            int gripW = S(22), brandW = S(32), sepW = Math.Max(1, S(1)), utilW = S(34), gap = S(6), sepGap = S(8);
            int fixedW = padX * 2 + gripW + gap + brandW + S(8) + 3 * gap + sepGap * 2 + sepW + 3 * utilW + 2 * gap;
            int minTotalW = fixedW + 4 * S(56);
            int maxTotalW = Math.Min(S(552), Math.Max(minTotalW, area.Width - S(20)));
            int roleW = Clamp((maxTotalW - fixedW) / 4, S(56), S(90));
            ClientSize = new Size(fixedW + 4 * roleW, height);
            _cornerRadius = S(20);

            int x = padX;
            _gripRect = new Rectangle(x, padY, gripW, innerH); x += gripW + gap;
            _slots[0] = new Rectangle(x, (height - brandW) / 2, brandW, brandW); x += brandW + S(8);
            _slots[1] = new Rectangle(x, padY, roleW, innerH); x += roleW + gap;
            _slots[2] = new Rectangle(x, padY, roleW, innerH); x += roleW + gap;
            _slots[3] = new Rectangle(x, padY, roleW, innerH); x += roleW + gap;
            _botRect = new Rectangle(x, padY, roleW, innerH); x += roleW + sepGap;
            _sepRect = new Rectangle(x, padY + S(6), sepW, innerH - S(12)); x += sepW + sepGap;
            int utilH = S(34);
            _slots[4] = new Rectangle(x, (height - utilH) / 2, utilW, utilH); x += utilW + gap;
            _slots[5] = new Rectangle(x, (height - utilH) / 2, utilW, utilH); x += utilW + gap;
            _slots[6] = new Rectangle(x, (height - utilH) / 2, utilW, utilH);
        }

        if (Width > 0 && Height > 0)
        {
            var old = Region;
            using var path = RoundRect(new RectangleF(0, 0, Width, Height), _cornerRadius);
            Region = new Region(path);
            old?.Dispose();
        }
        Invalidate();
    }

    private void SnapToNearestEdge()
    {
        var area = GetCurrentWorkingArea();
        int cx = Left + Width / 2;
        int cy = Top + Height / 2;
        int dL = Math.Abs(cx - area.Left);
        int dR = Math.Abs(area.Right - cx);
        int dT = Math.Abs(cy - area.Top);
        int dB = Math.Abs(area.Bottom - cy);
        int min = Math.Min(Math.Min(dL, dR), Math.Min(dT, dB));
        DockEdge edge = min == dL ? DockEdge.Left
                      : min == dR ? DockEdge.Right
                      : min == dT ? DockEdge.Top
                      : DockEdge.Bottom;
        DockTo(edge);
    }

    private static bool IsInteractiveIndex(int idx) => idx == GripIndex || idx == BotIndex || idx >= 0;

    private int HitTest(Point pt)
    {
        if (_gripRect.Contains(pt)) return GripIndex;
        if (!_botRect.IsEmpty && _botRect.Contains(pt)) return BotIndex;
        for (int i = 0; i < SlotCount; i++)
            if (_slots[i].Contains(pt)) return i;
        return -1;
    }

    private static PeekSlot? SlotToPeek(int idx) => idx switch
    {
        1 => PeekSlot.Lead,
        2 => PeekSlot.Work,
        3 => PeekSlot.Review,
        4 => PeekSlot.Tasks,
        5 => PeekSlot.Quota,
        6 => PeekSlot.Settings,
        _ => null,
    };

    private static int PeekToSlot(PeekSlot slot) => slot switch
    {
        PeekSlot.Lead => 1,
        PeekSlot.Work => 2,
        PeekSlot.Review => 3,
        PeekSlot.Tasks => 4,
        PeekSlot.Quota => 5,
        PeekSlot.Settings => 6,
        _ => 6,
    };

    private void SetHover(int idx)
    {
        if (_hoverIndex == idx) return;
        _hoverIndex = idx;
        bool interactive = IsInteractiveIndex(idx);
        _tip.SetToolTip(this, interactive ? GetSlotLabel(idx) : "");
        Cursor = interactive ? Cursors.Hand : Cursors.SizeAll;
        Invalidate();

        if (!_dragging && Visible)
        {
            if (idx == BotIndex && _pinnedSlot is null && !IsBotQuickVisible)
                OpenBotQuick(pinned: false);
            else if (SlotToPeek(idx) is PeekSlot slot) HoverSlot(slot);
            else if (interactive) SchedulePeekClose();
        }
    }

    private void HoverSlot(PeekSlot slot)
    {
        if (_dragging || !Visible || IsBotQuickPinned) return;
        if (IsBotQuickVisible) DismissBotQuick();
        _closeTimer.Stop();
        RestoreOpacity();
        if (_pinnedSlot is not null && _pinnedSlot != slot) return;
        if (_activeSlot == slot && _peek.Visible) return;
        OpenPeek(slot, pinned: _pinnedSlot == slot, activateIfPinned: false);
    }

    private void ClickSlot(PeekSlot slot)
    {
        if (!Visible) return;
        _closeTimer.Stop();
        RestoreOpacity();
        DismissBotQuick();
        if (_pinnedSlot == slot)
        {
            DismissPeek();
            return;
        }
        _pinnedSlot = slot;
        OpenPeek(slot, pinned: true, activateIfPinned: true);
    }

    private void OpenPeek(PeekSlot slot, bool pinned, bool activateIfPinned)
    {
        _activeSlot = slot;
        Invalidate();
        var anchor = RectangleToScreen(_slots[PeekToSlot(slot)]);
        var area = GetCurrentWorkingArea();
        var ui = new BarUiState(CurrentEdge, CompactMode, AlwaysOnTop, TemporarilyFront, DimWhenIdle, ReduceMotion);
        _peek.ShowPopover(slot, _snapshot, ui, pinned, anchor, Bounds, area, DeviceDpi, activateIfPinned);
    }

    private void SchedulePeekClose()
    {
        _closeTimer.Stop();
        if (_pinnedSlot is null && _activeSlot is not null) _closeTimer.Start();
    }

    private void RestoreOpacity()
    {
        _fadeTimer.Stop();
        _animTimer.Stop();
        _targetOpacity = 1.0;
        if (Opacity < 0.99) Opacity = 1.0;
    }

    private void AnimateOpacityTo(double target)
    {
        _targetOpacity = target;
        if (ReduceMotion || !Visible || Math.Abs(Opacity - target) < 0.02)
        {
            _animTimer.Stop();
            if (Visible && Math.Abs(Opacity - target) >= 0.005) Opacity = target;
            return;
        }
        _animTimer.Start();
    }

    private void ScheduleFadeIfIdle()
    {
        _fadeTimer.Stop();
        if (DimWhenIdle && Visible && !_dragging && !_mouseInside && _hoverIndex == -1
            && _activeSlot is null && _pinnedSlot is null && !IsBotQuickVisible)
        {
            _fadeTimer.Start();
        }
    }

    private string GetSlotLabel(int idx) => idx switch
    {
        GripIndex => CompactMode ? "拖动换边 · 点击展开侧栏" : "拖动换边 · 点击收起侧栏",
        BotIndex => _botEnabled is true ? "Bot 模式 · 已开启" : _botEnabled is false ? "Bot 模式 · 已关闭" : "Bot 模式",
        0 => "打开河狸工坊",
        1 => "主导详情",
        2 => "执行详情",
        3 => "评审详情",
        4 => FormatTasksTooltip(),
        5 => "额度概览",
        6 => "侧栏设置",
        _ => "",
    };

    private string FormatTasksTooltip()
    {
        int run = _snapshot.RunningCount ?? 0;
        int pend = _snapshot.PendingCount ?? 0;
        if (run > 0 && pend > 0) return $"任务 · {run} 运行中 · {pend} 待处理";
        if (run > 0) return $"任务 · {run} 运行中";
        if (pend > 0) return $"任务 · {pend} 待处理";
        return "任务";
    }

    private void ActivateSlot(int index)
    {
        if (index == 0)
        {
            DismissPeek();
            if (IsBotQuickVisible && !IsBotQuickPinned) DismissBotQuick();
            _onAction("home", true);
            return;
        }
        if (SlotToPeek(index) is PeekSlot slot)
        {
            ClickSlot(slot);
        }
    }

    private void HandlePeekAction(string action)
    {
        if (action == "quit")
        {
            DismissPeek();
            _onAction("quit", false);
        }
        else if (action is "pause" or "refresh")
        {
            _onAction(action, false);
        }
        else
        {
            DismissPeek();
            _onAction(action, true);
        }
    }

    internal static void DrawCircularAvatar(Graphics g, Image? img, Rectangle rect, string fallback, Color? borderColor, float borderWidth)
    {
        var rf = new RectangleF(rect.X, rect.Y, rect.Width, rect.Height);
        var state = g.Save();
        using (var clip = new GraphicsPath())
        {
            clip.AddEllipse(rf);
            g.SetClip(clip, CombineMode.Intersect);
            if (img is not null && img.Width > 0 && img.Height > 0)
            {
                float scale = Math.Max(rf.Width / img.Width, rf.Height / img.Height);
                float w = img.Width * scale;
                float h = img.Height * scale;
                g.DrawImage(img, rf.X + (rf.Width - w) / 2f, rf.Y + (rf.Height - h) / 2f, w, h);
            }
            else
            {
                using var fb = new SolidBrush(Palette.FallbackCircle);
                g.FillEllipse(fb, rf);
                using var font = new Font("Microsoft YaHei UI", Math.Max(7f, rf.Height * 0.34f), FontStyle.Bold, GraphicsUnit.Pixel);
                using var fg = new SolidBrush(Palette.Cream);
                using var sf = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center };
                g.DrawString(fallback, font, fg, rf, sf);
            }
        }
        g.Restore(state);

        if (borderColor is Color bc && borderWidth > 0)
        {
            float half = borderWidth / 2f;
            using var pen = new Pen(bc, borderWidth);
            g.DrawEllipse(pen, rf.X + half, rf.Y + half, rf.Width - borderWidth, rf.Height - borderWidth);
        }
    }

    private void DrawUtilGlyph(Graphics g, int index, Rectangle r, Color fg)
    {
        float cx = r.X + r.Width / 2f;
        float cy = r.Y + r.Height / 2f;
        float u = Math.Min(r.Width, r.Height) / 20f;
        using var pen = new Pen(fg, Math.Max(1.5f, 1.25f * u)) { StartCap = LineCap.Round, EndCap = LineCap.Round, LineJoin = LineJoin.Round };

        switch (index)
        {
            case 4: // Tray / tasks
                g.DrawPolygon(pen,
                [
                    new PointF(cx - 5.2f * u, cy + 0.5f * u),
                    new PointF(cx - 3.6f * u, cy - 4.4f * u),
                    new PointF(cx + 3.6f * u, cy - 4.4f * u),
                    new PointF(cx + 5.2f * u, cy + 0.5f * u),
                    new PointF(cx + 5.2f * u, cy + 4.4f * u),
                    new PointF(cx - 5.2f * u, cy + 4.4f * u),
                ]);
                g.DrawLines(pen,
                [
                    new PointF(cx - 5.2f * u, cy + 0.5f * u),
                    new PointF(cx - 2.2f * u, cy + 0.5f * u),
                    new PointF(cx - 1.2f * u, cy + 2.2f * u),
                    new PointF(cx + 1.2f * u, cy + 2.2f * u),
                    new PointF(cx + 2.2f * u, cy + 0.5f * u),
                    new PointF(cx + 5.2f * u, cy + 0.5f * u),
                ]);
                break;
            case 5: // Quota / pie chart
                using (var slice = new SolidBrush(Color.FromArgb(140, fg)))
                    g.FillPie(slice, cx - 4.8f * u, cy - 4.8f * u, 9.6f * u, 9.6f * u, -90f, 90f);
                g.DrawEllipse(pen, cx - 4.8f * u, cy - 4.8f * u, 9.6f * u, 9.6f * u);
                g.DrawLine(pen, cx, cy, cx, cy - 4.8f * u);
                g.DrawLine(pen, cx, cy, cx + 4.8f * u, cy);
                break;
            case 6: // Gear
                g.DrawEllipse(pen, cx - 2.2f * u, cy - 2.2f * u, 4.4f * u, 4.4f * u);
                for (int k = 0; k < 8; k++)
                {
                    double ang = k * Math.PI / 4.0;
                    float cos = (float)Math.Cos(ang), sin = (float)Math.Sin(ang);
                    g.DrawLine(pen, cx + cos * 3.7f * u, cy + sin * 3.7f * u, cx + cos * 5.2f * u, cy + sin * 5.2f * u);
                }
                g.DrawEllipse(pen, cx - 4.0f * u, cy - 4.0f * u, 8.0f * u, 8.0f * u);
                break;
        }
    }

    private void DrawBadge(Graphics g, Rectangle slot, string text)
    {
        int h = S(13);
        int w = MeasureBadgeWidth(text, h);
        DrawBadgeAt(g, slot.Right - w, slot.Top, w, h, text);
    }

    private int MeasureBadgeWidth(string text, int h) =>
        Math.Max(h, h + (text.Length - 1) * S(4) + (text.Length > 1 ? S(2) : 0));

    private void DrawBadgeAt(Graphics g, float x, float y, int w, int h, string text)
    {
        var rect = new RectangleF(x, y, w, h);
        using var path = RoundRect(rect, h / 2f);
        using var bg = new SolidBrush(Palette.Gold);
        using var fg = new SolidBrush(Palette.GoldInk);
        using var sf = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center };
        g.FillPath(bg, path);
        g.DrawString(text, _fontBarBadge, fg, rect, sf);
    }

    private static void DrawChevron(Graphics g, float cx, float cy, float size, DockEdge dir, Color color)
    {
        PointF[] pts = dir switch
        {
            DockEdge.Left => [new(cx + size * 0.45f, cy - size), new(cx - size * 0.55f, cy), new(cx + size * 0.45f, cy + size)],
            DockEdge.Right => [new(cx - size * 0.45f, cy - size), new(cx + size * 0.55f, cy), new(cx - size * 0.45f, cy + size)],
            DockEdge.Top => [new(cx - size, cy + size * 0.45f), new(cx, cy - size * 0.55f), new(cx + size, cy + size * 0.45f)],
            _ => [new(cx - size, cy - size * 0.45f), new(cx, cy + size * 0.55f), new(cx + size, cy - size * 0.45f)],
        };
        using var pen = new Pen(color, Math.Max(1.3f, size * 0.48f)) { StartCap = LineCap.Round, EndCap = LineCap.Round, LineJoin = LineJoin.Round };
        g.DrawLines(pen, pts);
    }

    private static DockEdge OppositeEdge(DockEdge edge) => edge switch
    {
        DockEdge.Left => DockEdge.Right,
        DockEdge.Right => DockEdge.Left,
        DockEdge.Top => DockEdge.Bottom,
        _ => DockEdge.Top,
    };

    private Rectangle GetCurrentWorkingArea() =>
        (IsHandleCreated ? Screen.FromControl(this) : (Screen.PrimaryScreen ?? Screen.AllScreens[0])).WorkingArea;

    private void EnsureBarFonts()
    {
        if (_barFontDpi == DeviceDpi) return;
        _barFontDpi = DeviceDpi;
        _fontBarBold.Dispose();
        _fontBarSmall.Dispose();
        _fontBarBadge.Dispose();
        _fontBarBold = MakeBarFont(12, FontStyle.Bold);
        _fontBarSmall = MakeBarFont(10, FontStyle.Regular);
        _fontBarBadge = new Font("Segoe UI", Math.Max(7f, S(9)), FontStyle.Bold, GraphicsUnit.Pixel);
    }

    private Font MakeBarFont(int px, FontStyle style) =>
        new("Microsoft YaHei UI", Math.Max(8f, S(px)), style, GraphicsUnit.Pixel);

    private static void FillRounded(Graphics g, Rectangle r, float radius, Color color)
    {
        using var p = RoundRect(r, radius);
        using var b = new SolidBrush(color);
        g.FillPath(b, p);
    }

    private static Rectangle Deflate(Rectangle r, int inset) =>
        new(r.X + inset, r.Y + inset, Math.Max(4, r.Width - inset * 2), Math.Max(4, r.Height - inset * 2));

    private int S(int px) => (int)Math.Round(px * DeviceDpi / 96.0);

    internal static int Clamp(int value, int min, int max) =>
        max <= min ? min : Math.Clamp(value, min, max);

    internal static GraphicsPath RoundRect(RectangleF r, float radius)
    {
        var p = new GraphicsPath();
        float d = Math.Min(radius * 2f, Math.Min(r.Width, r.Height));
        if (d <= 0)
        {
            p.AddRectangle(r);
            return p;
        }
        p.AddArc(r.X, r.Y, d, d, 180, 90);
        p.AddArc(r.Right - d, r.Y, d, d, 270, 90);
        p.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
        p.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
        p.CloseFigure();
        return p;
    }

    private static Bitmap? LoadBitmap(string path)
    {
        if (!File.Exists(path)) return null;
        try
        {
            using var fs = File.OpenRead(path);
            using var img = Image.FromStream(fs);
            return new Bitmap(img);
        }
        catch { return null; }
    }
}

internal sealed class PeekForm : Form
{
    private readonly FloatingBarForm _ownerBar;
    private readonly Bitmap? _imgLead;
    private readonly Bitmap? _imgWork;
    private readonly Bitmap? _imgReview;
    private readonly Action<string> _onAction;

    private Font _fontTitle;
    private Font _fontStat;
    private Font _fontBold;
    private Font _fontBody;
    private Font _fontSmall;
    private int _targetDpi;
    private int _fontDpi;
    private bool _rebuilding;
    private PeekSlot? _displayedSlot;
    private Panel? _scrollBody;

    public PeekForm(FloatingBarForm ownerBar, Bitmap? imgLead, Bitmap? imgWork, Bitmap? imgReview, Action<string> onAction)
    {
        _ownerBar = ownerBar;
        _imgLead = imgLead;
        _imgWork = imgWork;
        _imgReview = imgReview;
        _onAction = onAction;

        FormBorderStyle = FormBorderStyle.None;
        ShowInTaskbar = false;
        TopMost = true;
        StartPosition = FormStartPosition.Manual;
        AutoScaleMode = AutoScaleMode.None;
        DoubleBuffered = true;
        KeyPreview = true;
        BackColor = Palette.Paper;

        _targetDpi = Math.Max(96, DeviceDpi);
        _fontDpi = _targetDpi;
        _fontTitle = MakeFont(15, FontStyle.Bold);
        _fontStat = MakeFont(18, FontStyle.Bold);
        _fontBold = MakeFont(12, FontStyle.Bold);
        _fontBody = MakeFont(12, FontStyle.Regular);
        _fontSmall = MakeFont(11, FontStyle.Regular);

        WireHover(this);
    }

    protected override bool ShowWithoutActivation => true;

    protected override CreateParams CreateParams
    {
        get
        {
            var cp = base.CreateParams;
            cp.ExStyle |= 0x00000080; // WS_EX_TOOLWINDOW
            cp.ClassStyle |= 0x00020000; // CS_DROPSHADOW
            return cp;
        }
    }

    protected override bool ProcessCmdKey(ref Message msg, Keys keyData)
    {
        if (keyData == Keys.Escape && _ownerBar.HandleEscape()) return true;
        return base.ProcessCmdKey(ref msg, keyData);
    }

    protected override void OnDeactivate(EventArgs e)
    {
        base.OnDeactivate(e);
        if (Visible && !_ownerBar.ContainsScreenPoint(Cursor.Position))
        {
            _ownerBar.DismissPeek();
        }
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        if (Width <= 0 || Height <= 0) return;
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.Clear(Palette.Paper);
        using var path = FloatingBarForm.RoundRect(new RectangleF(0.5f, 0.5f, Width - 1f, Height - 1f), S(16));
        using var pen = new Pen(Palette.PaperBorder, 1f);
        g.DrawPath(pen, path);
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            ClearControls();
            _fontTitle.Dispose();
            _fontStat.Dispose();
            _fontBold.Dispose();
            _fontBody.Dispose();
            _fontSmall.Dispose();
        }
        base.Dispose(disposing);
    }

    public void ShowPopover(
        PeekSlot slot,
        WorkshopSnapshot snapshot,
        BarUiState ui,
        bool pinned,
        Rectangle anchorScreen,
        Rectangle railScreen,
        Rectangle area,
        int targetDpi,
        bool activateIfPinned)
    {
        _targetDpi = Math.Max(96, targetDpi);
        EnsureFonts();
        bool effectiveTopMost = ui.AlwaysOnTop || ui.TemporarilyFront;
        if (TopMost != effectiveTopMost) TopMost = effectiveTopMost;

        int pad = S(14);
        int maxW = Math.Max(S(210), area.Width - S(16));
        int width = Math.Min(maxW, S(slot == PeekSlot.Settings ? 300 : 284));
        int maxH = Math.Max(S(140), area.Height - S(16));
        int headerH = pad + S(48);
        int maxBodyH = Math.Max(S(60), maxH - headerH - pad);

        int offset = Visible && _displayedSlot == slot && _scrollBody is { IsDisposed: false }
            ? -_scrollBody.AutoScrollPosition.Y : 0;
        _displayedSlot = slot;
        int bodyContentH = BuildPopover(slot, snapshot, ui, pinned, pad, width, headerH, maxBodyH, allowScroll: false);
        if (bodyContentH > maxBodyH)
        {
            bodyContentH = BuildPopover(slot, snapshot, ui, pinned, pad, width, headerH, maxBodyH, allowScroll: true);
        }
        int height = Math.Min(maxH, Math.Max(S(110), headerH + bodyContentH + pad));

        int gap = S(10);
        int margin = S(8);
        bool horiz = ui.Edge is DockEdge.Top or DockEdge.Bottom;
        int x, y;
        if (horiz)
        {
            x = FloatingBarForm.Clamp(anchorScreen.Left + anchorScreen.Width / 2 - width / 2, area.Left + margin, area.Right - margin - width);
            y = ui.Edge == DockEdge.Top
                ? FloatingBarForm.Clamp(railScreen.Bottom + gap, area.Top + margin, area.Bottom - margin - height)
                : FloatingBarForm.Clamp(railScreen.Top - gap - height, area.Top + margin, area.Bottom - margin - height);
        }
        else
        {
            x = ui.Edge == DockEdge.Left
                ? FloatingBarForm.Clamp(railScreen.Right + gap, area.Left + margin, area.Right - margin - width)
                : FloatingBarForm.Clamp(railScreen.Left - gap - width, area.Left + margin, area.Right - margin - width);
            y = FloatingBarForm.Clamp(anchorScreen.Top + anchorScreen.Height / 2 - height / 2, area.Top + margin, area.Bottom - margin - height);
        }

        Bounds = new Rectangle(x, y, width, height);
        if (_scrollBody is { AutoScroll: true } && offset > 0)
            _scrollBody.AutoScrollPosition = new Point(0, Math.Min(offset, Math.Max(0, bodyContentH - maxBodyH)));
        if (Width > 0 && Height > 0)
        {
            var old = Region;
            using var rp = FloatingBarForm.RoundRect(new RectangleF(0, 0, Width, Height), S(16));
            Region = new Region(rp);
            old?.Dispose();
        }

        if (!Visible) Show();
        if (!effectiveTopMost && IsHandleCreated)
        {
            NativeMethods.SetWindowPos(Handle, NativeMethods.HwndTop, 0, 0, 0, 0,
                NativeMethods.SwpNoMove | NativeMethods.SwpNoSize | NativeMethods.SwpNoActivate);
        }
        if (pinned && activateIfPinned) Activate();
        Invalidate();
    }

    private int BuildPopover(PeekSlot slot, WorkshopSnapshot snapshot, BarUiState ui, bool pinned, int pad, int width, int headerH, int maxBodyH, bool allowScroll)
    {
        _rebuilding = true;
        SuspendLayout();
        try
        {
            ClearControls();

            int headerInner = Math.Max(S(100), width - pad * 2);
            string title = slot switch
            {
                PeekSlot.Lead => "主导",
                PeekSlot.Work => "执行",
                PeekSlot.Review => "评审",
                PeekSlot.Tasks => "任务记录",
                PeekSlot.Quota => "额度概览",
                _ => "侧栏设置",
            };
            string subtitle = slot switch
            {
                PeekSlot.Lead => snapshot.Loaded ? snapshot.RoleTags[0] : "等待读取状态",
                PeekSlot.Work => snapshot.Loaded ? snapshot.RoleTags[1] : "等待读取状态",
                PeekSlot.Review => snapshot.Loaded ? snapshot.RoleTags[2] : "等待读取状态",
                PeekSlot.Tasks => !snapshot.Loaded
                    ? "等待读取状态"
                    : $"{(snapshot.RunningCount is int r ? r.ToString() : "—")} 运行中 · {(snapshot.PendingCount is int p ? p.ToString() : "—")} 待处理",
                PeekSlot.Quota => snapshot.Updated is not null ? $"读取于 {snapshot.Updated}" : "以成员页明细为准",
                _ => $"停靠{EdgeLabel(ui.Edge)} · {LayerLabel(ui)} · 仅本轮",
            };

            int btnSz = S(24);
            int textW = Math.Max(S(60), headerInner - btnSz * 2 - S(10));

            var lblTitle = AddLabel(title, _fontTitle, Palette.Ink, pad, pad, textW, S(22), ellipsis: true);
            AddLabel(subtitle, _fontSmall, Palette.Muted, pad, lblTitle.Bottom + S(1), textW, S(18), ellipsis: true);

            var pinBtn = MakeFlatButton("", pinned ? Palette.PinBg : Palette.Paper, Palette.PinBg, pinned ? Palette.PinInk : Palette.Muted, Palette.Paper, 0);
            pinBtn.Bounds = new Rectangle(pad + headerInner - btnSz * 2 - S(4), pad, btnSz, btnSz);
            pinBtn.AccessibleName = pinned ? "取消固定" : "固定面板";
            pinBtn.Paint += (s, pe) => DrawPinGlyph(pe.Graphics, ((Control)s!).ClientRectangle, pinned ? Palette.PinInk : Palette.Muted, pinned);
            pinBtn.Click += (_, _) => PostBarAction(() => _ownerBar.TogglePinCurrent());
            AddWired(pinBtn);

            var closeBtn = MakeFlatButton("×", Palette.Paper, Palette.SoftCard, Palette.Muted, Palette.Paper, 0);
            closeBtn.AccessibleName = "关闭";
            closeBtn.Font = _fontTitle;
            closeBtn.Bounds = new Rectangle(pad + headerInner - btnSz, pad, btnSz, btnSz);
            closeBtn.Click += (_, _) => PostBarAction(() => _ownerBar.DismissPeek());
            AddWired(closeBtn);

            int inner = allowScroll
                ? Math.Max(S(100), headerInner - SystemInformation.VerticalScrollBarWidth - S(4))
                : headerInner;
            var body = new Panel
            {
                Location = new Point(pad, headerH),
                Size = new Size(headerInner, maxBodyH),
                BackColor = Palette.Paper,
            };
            body.SuspendLayout();
            int contentH = PopulateBody(body, slot, snapshot, ui, inner);
            body.ResumeLayout(false);

            if (allowScroll)
            {
                body.HorizontalScroll.Enabled = false;
                body.HorizontalScroll.Visible = false;
                body.HorizontalScroll.Maximum = 0;
                body.AutoScroll = true;
                body.AutoScrollMinSize = new Size(0, contentH);
                body.Height = maxBodyH;
            }
            else
            {
                body.Height = Math.Max(S(10), contentH);
            }
            AddWired(body);
            _scrollBody = body;
            return contentH;
        }
        finally
        {
            ResumeLayout(true);
            _rebuilding = false;
        }
    }

    private int PopulateBody(Panel body, PeekSlot slot, WorkshopSnapshot snapshot, BarUiState ui, int inner)
    {
        int y = 0;

        if (slot is PeekSlot.Lead or PeekSlot.Work or PeekSlot.Review)
        {
            int idx = slot == PeekSlot.Lead ? 0 : slot == PeekSlot.Work ? 1 : 2;
            Bitmap? img = idx == 0 ? _imgLead : idx == 1 ? _imgWork : _imgReview;
            string fb = idx == 0 ? "L" : idx == 1 ? "W" : "R";

            var card = new Panel
            {
                Bounds = new Rectangle(0, y, inner, S(56)),
                BackColor = Palette.SoftCard,
            };
            card.Paint += (_, pe) =>
            {
                pe.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
                FloatingBarForm.DrawCircularAvatar(pe.Graphics, img, new Rectangle(S(10), S(10), S(36), S(36)), fb, null, 0);
            };
            string who = snapshot.Loaded ? snapshot.RoleNames[idx] : "待读取";
            string status = snapshot.Loaded ? (snapshot.Paused ? "新单已暂停" : "以主窗为准") : "请打开主窗查看";
            card.Controls.Add(new Label { Text = who, Font = _fontBold, ForeColor = Palette.Ink, BackColor = Palette.SoftCard, AutoEllipsis = true, Bounds = new Rectangle(S(56), S(10), Math.Max(S(40), inner - S(66)), S(19)) });
            card.Controls.Add(new Label { Text = status, Font = _fontSmall, ForeColor = Palette.Muted, BackColor = Palette.SoftCard, AutoEllipsis = true, Bounds = new Rectangle(S(56), S(30), Math.Max(S(40), inner - S(66)), S(16)) });
            body.Controls.Add(card);
            y += S(64);

            string duty = idx == 0 ? "定方向、拆单、合并和验收。"
                        : idx == 1 ? "独立完成任务，交回成果。"
                        : "审稿、双盲和挑刺，自动回避主导与作者家族。";
            int dutyH = MeasureHeight(duty, _fontBody, inner);
            AddPanelLabel(body, duty, _fontBody, Palette.Body, 0, y, inner, dutyH);
            y += dutyH + S(12);

            string act = idx == 0 ? "lead" : idx == 1 ? "work" : "review";
            string actLabel = idx == 0 ? "更换主导" : idx == 1 ? "更换执行" : "调整评审分工";
            var btn = MakeFlatButton(actLabel, Palette.BrownBtn, Palette.BrownBtnHover, Color.White, Palette.BrownBtn, 0);
            btn.Bounds = new Rectangle(0, y, inner, S(34));
            btn.Click += (_, _) => PostBarAction(() => _onAction(act));
            body.Controls.Add(btn);
            y += S(34);

            if (slot == PeekSlot.Work && snapshot.Loaded && snapshot.WorkHasPriority)
            {
                y += S(8);
                var smartBtn = MakeFlatButton("恢复智能分配", Palette.NeutralBtn, Palette.NeutralBtnHover, Palette.Ink, Palette.NeutralBorder, 1);
                smartBtn.Bounds = new Rectangle(0, y, inner, S(32));
                smartBtn.Click += (_, _) => PostBarAction(() => _onAction("smart"));
                body.Controls.Add(smartBtn);
                y += S(36);

                const string hint = "仅进入编辑确认，不会立即采用";
                int hintH = MeasureHeight(hint, _fontSmall, inner);
                AddPanelLabel(body, hint, _fontSmall, Palette.Muted, 0, y, inner, hintH);
                y += hintH;
            }
            else if (slot == PeekSlot.Review)
            {
                y += S(8);
                var rulesBtn = MakeFlatButton("查看规则", Palette.NeutralBtn, Palette.NeutralBtnHover, Palette.Ink, Palette.NeutralBorder, 1);
                rulesBtn.Bounds = new Rectangle(0, y, inner, S(32));
                rulesBtn.Click += (_, _) => PostBarAction(() => _onAction("rules"));
                body.Controls.Add(rulesBtn);
                y += S(32);
            }
            return y;
        }

        if (slot == PeekSlot.Tasks)
        {
            int gap = S(8);
            int halfW = (inner - gap) / 2;
            int rightW = inner - gap - halfW;
            string runText = snapshot.RunningCount is int r ? r.ToString() : "—";
            string pendText = snapshot.PendingCount is int p ? p.ToString() : "—";
            bool hasRunning = snapshot.RunningCount is int rv && rv > 0;
            AddStatCard(body, runText, "运行中", hasRunning, 0, y, halfW, S(58));
            AddStatCard(body, pendText, "待处理", false, halfW + gap, y, rightW, S(58));
            y += S(66);

            string word = !snapshot.Loaded ? "状态读取中" : (snapshot.Paused ? "新单已暂停" : "新单运行中");
            string totalPart = snapshot.TotalJobs is int total
                ? (total == 0 ? " · 暂无工单" : $" · 共 {total} 单")
                : "";
            string updatedPart = snapshot.Updated is not null ? $" · 读取于 {snapshot.Updated}" : "";
            string statusLine = $"{word}{totalPart}{updatedPart}";
            int statusH = MeasureHeight(statusLine, _fontSmall, inner);
            AddPanelLabel(body, statusLine, _fontSmall, Palette.Muted, 0, y, inner, statusH);
            y += statusH + S(12);

            var btn = MakeFlatButton("查看任务记录", Palette.BrownBtn, Palette.BrownBtnHover, Color.White, Palette.BrownBtn, 0);
            btn.Bounds = new Rectangle(0, y, inner, S(34));
            btn.Click += (_, _) => PostBarAction(() => _onAction("tasks"));
            body.Controls.Add(btn);
            return y + S(34);
        }

        if (slot == PeekSlot.Quota)
        {
            var gCard = new Panel { BackColor = Palette.SoftCard };
            int gPad = S(12);
            int gInner = Math.Max(S(60), inner - gPad * 2);
            int gy = S(10);
            int tagW = Math.Min(S(48), gInner / 3);
            gCard.Controls.Add(new Label { Text = "Gemini", Font = _fontBold, ForeColor = Palette.Ink, BackColor = Palette.SoftCard, AutoEllipsis = true, Bounds = new Rectangle(gPad, gy, gInner - tagW, S(18)) });
            gCard.Controls.Add(new Label { Text = snapshot.QuotaStatus ?? "未知", Font = _fontSmall, ForeColor = Palette.Muted, BackColor = Palette.SoftCard, TextAlign = ContentAlignment.MiddleRight, Bounds = new Rectangle(gPad + gInner - tagW, gy, tagW, S(18)) });
            gy += S(24);
            gy = AddQuotaBar(gCard, "5 小时", snapshot.Five, gPad, gy, gInner) + S(10);
            gy = AddQuotaBar(gCard, "本周", snapshot.Week, gPad, gy, gInner) + S(12);
            gCard.Bounds = new Rectangle(0, y, inner, gy);
            body.Controls.Add(gCard);
            y += gy + S(8);

            var oCard = new Panel { BackColor = Palette.SoftCard };
            int oPad = S(12);
            int oInner = Math.Max(S(60), inner - oPad * 2);
            int oy = S(10);
            oCard.Controls.Add(new Label { Text = "其它三家", Font = _fontBold, ForeColor = Palette.Ink, BackColor = Palette.SoftCard, Bounds = new Rectangle(oPad, oy, oInner, S(18)) });
            oy += S(22);
            int noteW = Math.Min(S(84), oInner / 2);
            string[] others = ["Codex", "Claude", "CodeBuddy"];
            foreach (string name in others)
            {
                oCard.Controls.Add(new Label { Text = name, Font = _fontBody, ForeColor = Palette.Ink, BackColor = Palette.SoftCard, AutoEllipsis = true, Bounds = new Rectangle(oPad, oy, oInner - noteW, S(20)) });
                oCard.Controls.Add(new Label { Text = "余量未核实", Font = _fontSmall, ForeColor = Palette.Muted, BackColor = Palette.SoftCard, TextAlign = ContentAlignment.MiddleRight, Bounds = new Rectangle(oPad + oInner - noteW, oy, noteW, S(20)) });
                oy += S(22);
            }
            oCard.Bounds = new Rectangle(0, y, inner, oy + S(6));
            body.Controls.Add(oCard);
            y += oCard.Height + S(12);

            int bGap = S(8);
            int refW = Math.Min(S(78), inner / 3);
            int detW = Math.Max(S(80), inner - bGap - refW);
            var detBtn = MakeFlatButton("查看额度明细", Palette.BrownBtn, Palette.BrownBtnHover, Color.White, Palette.BrownBtn, 0);
            detBtn.Bounds = new Rectangle(0, y, detW, S(34));
            detBtn.Click += (_, _) => PostBarAction(() => _onAction("quota"));
            body.Controls.Add(detBtn);

            var refBtn = MakeFlatButton("刷新", Palette.NeutralBtn, Palette.NeutralBtnHover, Palette.Ink, Palette.NeutralBorder, 1);
            refBtn.Bounds = new Rectangle(detW + bGap, y, inner - bGap - detW, S(34));
            refBtn.Click += (_, _) => PostBarAction(() => _onAction("refresh"));
            body.Controls.Add(refBtn);
            return y + S(34);
        }

        // Settings pane (不放暂停)
        AddPanelLabel(body, "停靠边缘", _fontBold, Palette.Ink, 0, y, inner, S(18));
        y += S(24);

        DockEdge[] edges = [DockEdge.Left, DockEdge.Right, DockEdge.Top, DockEdge.Bottom];
        string[] edgeTexts = ["左", "右", "顶", "底"];
        int eGap = S(6);
        int eW = (inner - eGap * 3) / 4;
        for (int i = 0; i < 4; i++)
        {
            var targetEdge = edges[i];
            bool chosen = targetEdge == ui.Edge;
            int bw = i == 3 ? inner - i * (eW + eGap) : eW;
            var eb = MakeFlatButton(
                edgeTexts[i],
                chosen ? Palette.BrownBtn : Palette.NeutralBtn,
                chosen ? Palette.BrownBtnHover : Palette.NeutralBtnHover,
                chosen ? Color.White : Palette.Ink,
                chosen ? Palette.BrownBtn : Palette.NeutralBorder,
                1);
            eb.Bounds = new Rectangle(i * (eW + eGap), y, bw, S(28));
            eb.Click += (_, _) => PostBarAction(() => _ownerBar.DockTo(targetEdge));
            body.Controls.Add(eb);
        }
        y += S(38);

        int cbH = Math.Max(S(24), _fontBody.Height + S(6));
        var cbCompact = MakeCheckBox("紧凑显示", ui.CompactMode, 0, y, inner, cbH);
        cbCompact.CheckedChanged += (_, _) =>
        {
            if (_rebuilding) return;
            bool val = cbCompact.Checked;
            PostBarAction(() => _ownerBar.SetCompactMode(val));
        };
        body.Controls.Add(cbCompact);
        y += cbH;

        int indent = 0;
        const string compactHint = "关闭时展开露出已采用岗位说明";
        int compactHintH = MeasureHeight(compactHint, _fontSmall, Math.Max(S(60), inner - indent));
        AddPanelLabel(body, compactHint, _fontSmall, Palette.Muted, indent, y - S(2), Math.Max(S(60), inner - indent), compactHintH);
        y += compactHintH + S(2);

        var cbDim = MakeCheckBox("空闲时淡化", ui.DimWhenIdle, 0, y, inner, cbH);
        cbDim.CheckedChanged += (_, _) =>
        {
            if (_rebuilding) return;
            bool val = cbDim.Checked;
            PostBarAction(() => _ownerBar.SetDimWhenIdle(val));
        };
        body.Controls.Add(cbDim);
        y += cbH + S(2);

        var cbMotion = MakeCheckBox("减少动效", ui.ReduceMotion, 0, y, inner, cbH);
        cbMotion.CheckedChanged += (_, _) =>
        {
            if (_rebuilding) return;
            bool val = cbMotion.Checked;
            PostBarAction(() => _ownerBar.SetReduceMotion(val));
        };
        body.Controls.Add(cbMotion);
        y += cbH + S(10);

        AddPanelLabel(body, "窗口层级", _fontBold, Palette.Ink, 0, y, inner, S(18));
        y += S(24);

        int lGap = S(6);
        int lW = (inner - lGap) / 2;
        var topBtn = MakeFlatButton(
            "置顶显示",
            ui.AlwaysOnTop ? Palette.BrownBtn : Palette.NeutralBtn,
            ui.AlwaysOnTop ? Palette.BrownBtnHover : Palette.NeutralBtnHover,
            ui.AlwaysOnTop ? Color.White : Palette.Ink,
            ui.AlwaysOnTop ? Palette.BrownBtn : Palette.NeutralBorder,
            1);
        topBtn.Bounds = new Rectangle(0, y, lW, S(28));
        topBtn.Click += (_, _) => PostBarAction(() => _ownerBar.SetAlwaysOnTop(true));
        body.Controls.Add(topBtn);

        var deskBtn = MakeFlatButton(
            "贴在桌面",
            !ui.AlwaysOnTop ? Palette.BrownBtn : Palette.NeutralBtn,
            !ui.AlwaysOnTop ? Palette.BrownBtnHover : Palette.NeutralBtnHover,
            !ui.AlwaysOnTop ? Color.White : Palette.Ink,
            !ui.AlwaysOnTop ? Palette.BrownBtn : Palette.NeutralBorder,
            1);
        deskBtn.Bounds = new Rectangle(lW + lGap, y, inner - lGap - lW, S(28));
        deskBtn.Click += (_, _) => PostBarAction(() => _ownerBar.SetAlwaysOnTop(false));
        body.Controls.Add(deskBtn);
        y += S(36);

        bool canTemp = !ui.AlwaysOnTop;
        bool isTemp = canTemp && ui.TemporarilyFront;
        var tempBtn = MakeFlatButton(
            !canTemp ? "临时前置（贴桌面可用）" : (isTemp ? "回桌面层" : "临时前置"),
            !canTemp ? Palette.SoftCard : (isTemp ? Palette.PinBg : Palette.NeutralBtn),
            !canTemp ? Palette.SoftCard : Palette.NeutralBtnHover,
            !canTemp ? Palette.Muted : (isTemp ? Palette.PinInk : Palette.Ink),
            !canTemp ? Palette.Divider : Palette.NeutralBorder,
            1);
        tempBtn.Enabled = canTemp;
        tempBtn.Cursor = canTemp ? Cursors.Hand : Cursors.Default;
        tempBtn.Bounds = new Rectangle(0, y, inner, S(30));
        tempBtn.Click += (_, _) =>
        {
            if (!canTemp) return;
            bool next = !isTemp;
            PostBarAction(() => _ownerBar.SetTemporarilyFront(next));
        };
        body.Controls.Add(tempBtn);
        y += S(40);

        var exitBtn = MakeFlatButton(
            "退出工坊",
            Palette.RedExit,
            Palette.RedExitHover,
            Color.White,
            Palette.RedExitBorder,
            1);
        exitBtn.Bounds = new Rectangle(0, y, inner, S(35));
        exitBtn.Click += (_, _) => PostBarAction(() => _onAction("quit"));
        body.Controls.Add(exitBtn);
        y += S(43);

        var footBtn = MakeFlatButton(
            "打开河狸工坊 →",
            Palette.FootBg,
            Palette.FootHover,
            Palette.FootInk,
            Palette.Divider,
            1);
        footBtn.Bounds = new Rectangle(0, y, inner, S(31));
        footBtn.Click += (_, _) => PostBarAction(() => _onAction("home"));
        body.Controls.Add(footBtn);
        return y + S(31);
    }

    private void PostBarAction(Action action)
    {
        if (IsDisposed || !IsHandleCreated) return;
        try
        {
            BeginInvoke(() =>
            {
                if (!_ownerBar.IsDisposed) action();
            });
        }
        catch { }
    }

    private void ClearControls()
    {
        while (Controls.Count > 0)
        {
            var c = Controls[0];
            Controls.RemoveAt(0);
            c.Dispose();
        }
    }

    private void AddWired(Control c)
    {
        WireHover(c);
        Controls.Add(c);
    }

    private void WireHover(Control c)
    {
        c.MouseEnter += (_, _) => _ownerBar.NotifyPeekHover(true);
        c.MouseLeave += (_, _) =>
        {
            if (!IsDisposed && !Bounds.Contains(Cursor.Position))
                _ownerBar.NotifyPeekHover(false);
        };
        foreach (Control child in c.Controls) WireHover(child);
    }

    private Label AddLabel(string text, Font font, Color color, int x, int y, int w, int h, bool ellipsis = false)
    {
        var lbl = new Label
        {
            Text = text,
            Font = font,
            ForeColor = color,
            BackColor = Palette.Paper,
            AutoEllipsis = ellipsis,
            Bounds = new Rectangle(x, y, w, h),
        };
        AddWired(lbl);
        return lbl;
    }

    private static void AddPanelLabel(Control parent, string text, Font font, Color color, int x, int y, int w, int h)
    {
        parent.Controls.Add(new Label
        {
            Text = text,
            Font = font,
            ForeColor = color,
            BackColor = Palette.Paper,
            Bounds = new Rectangle(x, y, w, h),
        });
    }

    private CheckBox MakeCheckBox(string text, bool isChecked, int x, int y, int w, int h) => new()
    {
        Text = text,
        Checked = isChecked,
        CheckAlign = ContentAlignment.MiddleRight,
        TextAlign = ContentAlignment.MiddleLeft,
        Font = _fontBody,
        ForeColor = Palette.Ink,
        BackColor = Palette.Paper,
        AutoSize = false,
        AutoEllipsis = true,
        Bounds = new Rectangle(x, y, w, h),
        Cursor = Cursors.Hand,
    };

    private void AddStatCard(Control parent, string value, string caption, bool highlight, int x, int y, int w, int h)
    {
        Color bg = highlight ? Palette.PinBg : Palette.SoftCard;
        var card = new Panel
        {
            Bounds = new Rectangle(x, y, w, h),
            BackColor = bg,
        };
        card.Controls.Add(new Label
        {
            Text = value,
            Font = _fontStat,
            ForeColor = highlight ? Palette.PinInk : Palette.Ink,
            BackColor = bg,
            TextAlign = ContentAlignment.MiddleCenter,
            AutoEllipsis = true,
            Bounds = new Rectangle(S(6), S(6), Math.Max(S(20), w - S(12)), S(28)),
        });
        card.Controls.Add(new Label
        {
            Text = caption,
            Font = _fontSmall,
            ForeColor = highlight ? Palette.PinInk : Palette.Muted,
            BackColor = bg,
            TextAlign = ContentAlignment.MiddleCenter,
            AutoEllipsis = true,
            Bounds = new Rectangle(S(6), S(34), Math.Max(S(20), w - S(12)), S(18)),
        });
        parent.Controls.Add(card);
    }

    private int AddQuotaBar(Control parent, string label, double? ratio, int x, int y, int w)
    {
        string valText = ratio is double r ? $"{Math.Round(Math.Clamp(r, 0, 1) * 100):0}%" : "—";
        int valW = Math.Min(S(42), Math.Max(S(24), w / 3));
        parent.Controls.Add(new Label
        {
            Text = label,
            Font = _fontSmall,
            ForeColor = Palette.Body,
            BackColor = Palette.SoftCard,
            AutoEllipsis = true,
            Bounds = new Rectangle(x, y, Math.Max(S(30), w - valW), S(16)),
        });
        parent.Controls.Add(new Label
        {
            Text = valText,
            Font = _fontBold,
            ForeColor = ratio is null ? Palette.Muted : Palette.Ink,
            BackColor = Palette.SoftCard,
            TextAlign = ContentAlignment.MiddleRight,
            Bounds = new Rectangle(x + w - valW, y, valW, S(16)),
        });

        int barY = y + S(19);
        int barH = Math.Max(5, S(7));
        var track = new Panel
        {
            Bounds = new Rectangle(x, barY, w, barH),
            BackColor = Palette.SoftCard,
        };
        track.Paint += (_, pe) =>
        {
            var g = pe.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            var rect = new RectangleF(0.5f, 0.5f, track.Width - 1f, track.Height - 1f);
            float rad = rect.Height / 2f;
            using var tp = FloatingBarForm.RoundRect(rect, rad);
            using var tb = new SolidBrush(Palette.Paper);
            using var pen = new Pen(Palette.NeutralBorder, 1f);
            g.FillPath(tb, tp);
            if (ratio is double rv && rv > 0)
            {
                float fw = Math.Min(rect.Width, Math.Max(rect.Height, rect.Width * (float)Math.Clamp(rv, 0, 1)));
                using var fp = FloatingBarForm.RoundRect(new RectangleF(rect.X, rect.Y, fw, rect.Height), rad);
                using var fb = new SolidBrush(Palette.BrownBtn);
                g.FillPath(fb, fp);
            }
            g.DrawPath(pen, tp);
        };
        parent.Controls.Add(track);
        return barY + barH;
    }

    private Button MakeFlatButton(string text, Color bg, Color hover, Color fg, Color border, int borderSize)
    {
        var btn = new Button
        {
            Text = text,
            Font = _fontBold,
            BackColor = bg,
            ForeColor = fg,
            FlatStyle = FlatStyle.Flat,
            UseVisualStyleBackColor = false,
            Cursor = Cursors.Hand,
            TextAlign = ContentAlignment.MiddleCenter,
        };
        btn.FlatAppearance.BorderSize = borderSize;
        btn.FlatAppearance.BorderColor = border;
        btn.FlatAppearance.MouseOverBackColor = hover;
        btn.FlatAppearance.MouseDownBackColor = hover;
        return btn;
    }

    private static void DrawPinGlyph(Graphics g, Rectangle r, Color color, bool filled)
    {
        g.SmoothingMode = SmoothingMode.AntiAlias;
        float cx = r.X + r.Width / 2f;
        float cy = r.Y + r.Height / 2f;
        float u = Math.Min(r.Width, r.Height) / 20f;
        PointF[] head =
        [
            new(cx - 3.2f * u, cy - 5.2f * u),
            new(cx + 3.2f * u, cy - 5.2f * u),
            new(cx + 2.2f * u, cy - 0.8f * u),
            new(cx + 4.4f * u, cy + 1.4f * u),
            new(cx - 4.4f * u, cy + 1.4f * u),
            new(cx - 2.2f * u, cy - 0.8f * u),
        ];
        using var pen = new Pen(color, Math.Max(1.3f, 1.2f * u)) { StartCap = LineCap.Round, EndCap = LineCap.Round, LineJoin = LineJoin.Round };
        if (filled)
        {
            using var b = new SolidBrush(color);
            g.FillPolygon(b, head);
        }
        g.DrawPolygon(pen, head);
        g.DrawLine(pen, cx, cy + 1.4f * u, cx, cy + 5.8f * u);
    }

    private static int MeasureHeight(string text, Font font, int maxWidth)
    {
        var sz = TextRenderer.MeasureText(text, font, new Size(maxWidth, int.MaxValue), TextFormatFlags.WordBreak);
        return Math.Max(font.Height + 2, sz.Height + 4);
    }

    private static string EdgeLabel(DockEdge edge) => edge switch
    {
        DockEdge.Left => "左侧",
        DockEdge.Right => "右侧",
        DockEdge.Top => "顶部",
        DockEdge.Bottom => "底部",
        _ => "右侧",
    };

    private static string LayerLabel(BarUiState ui) =>
        ui.AlwaysOnTop ? "置顶" : (ui.TemporarilyFront ? "临时前置" : "贴桌面");

    private void EnsureFonts()
    {
        if (_fontDpi == _targetDpi) return;
        _fontDpi = _targetDpi;
        _fontTitle.Dispose();
        _fontStat.Dispose();
        _fontBold.Dispose();
        _fontBody.Dispose();
        _fontSmall.Dispose();
        _fontTitle = MakeFont(15, FontStyle.Bold);
        _fontStat = MakeFont(18, FontStyle.Bold);
        _fontBold = MakeFont(12, FontStyle.Bold);
        _fontBody = MakeFont(12, FontStyle.Regular);
        _fontSmall = MakeFont(11, FontStyle.Regular);
    }

    private Font MakeFont(int px, FontStyle style) =>
        new("Microsoft YaHei UI", Math.Max(8f, S(px)), style, GraphicsUnit.Pixel);

    private int S(int px) => (int)Math.Round(px * _targetDpi / 96.0);
}

internal readonly record struct BotQuickCommand(string Action, string? Value, string? Context = null);

internal static class BotProtocol
{
    public static bool IsAllowedAction(string? action) => action is
        "sync" or "chat" or "toggle" or "mode" or "target" or "save" or "off"
        or "panel" or "close" or "pin" or "effort" or "person";

    public static bool TryParseQuickCommand(string? raw, out BotQuickCommand command)
    {
        command = default;
        if (string.IsNullOrWhiteSpace(raw)) return false;
        try
        {
            using var doc = JsonDocument.Parse(raw);
            var root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object) return false;
            if (!root.TryGetProperty("action", out var actEl) || actEl.ValueKind != JsonValueKind.String) return false;
            string? action = actEl.GetString();
            if (action is null || (action != "resize" && !IsAllowedAction(action))) return false;

            string? value = null;
            if (root.TryGetProperty("value", out var valEl))
            {
                if (valEl.ValueKind == JsonValueKind.String) value = valEl.GetString();
                else if (valEl.ValueKind != JsonValueKind.Null) return false;
            }
            if (action is "effort" or "person")
            {
                if (value is null || value.Length > 1024) return false;
                if (action == "person")
                {
                    using var person = JsonDocument.Parse(value);
                }
            }
            if (action == "pin" && value is not ("1" or "0")) return false;

            if (action == "chat" && (value is not { Length: 6 } ||
                !System.Text.RegularExpressions.Regex.IsMatch(value, "^[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{6}$"))) return false;
            if (action == "resize" && !TryParseHeight(value, out _)) return false;
            string? context = null;
            if (root.TryGetProperty("context", out var ctx))
            {
                if (ctx.ValueKind != JsonValueKind.String) return false;
                context = ctx.GetString();
            }
            command = new BotQuickCommand(action, value, context);
            return true;
        }
        catch (JsonException)
        {
            return false;
        }
    }

    internal static bool TryParseHeight(string? value, out int height)
    {
        height = 0;
        return value is { Length: 3 } && value[0] is >= '1' and <= '5'
            && value[1] is >= '0' and <= '9' && value[2] is >= '0' and <= '9'
            && int.TryParse(value, out height) && height is >= 150 and <= 540;
    }

    public static string SerializeCommand(BotQuickCommand command)
    {
        if (!IsAllowedAction(command.Action))
            throw new ArgumentException($"Unsupported bot action: {command.Action}", nameof(command));
        if (command.Context is not null)
            return JsonSerializer.Serialize(new { action = command.Action, value = command.Value, context = command.Context });
        return command.Value is null
            ? JsonSerializer.Serialize(new { action = command.Action })
            : JsonSerializer.Serialize(new { action = command.Action, value = command.Value });
    }

    public static string BuildBotCommandScript(string commandJson)
    {
        string script = OriginalBotCommandScript(commandJson);
        return Program.Checking
            ? WindowsProbe.Trace(script, commandJson, true)
            : script;
    }

    private static string OriginalBotCommandScript(string commandJson) =>
        $"typeof window.botCommand==='function'?(window.botCommand(JSON.parse({JsonSerializer.Serialize(commandJson)})),true):false";

    public static string BuildBotSyncScript(string stateJson)
    {
        string script = OriginalBotSyncScript(stateJson);
        return Program.Checking
            ? WindowsProbe.Trace(script, stateJson, false)
            : script;
    }

    private static string OriginalBotSyncScript(string stateJson) =>
        $"typeof window.botSync==='function'?(window.botSync(JSON.parse({JsonSerializer.Serialize(stateJson)})),true):false";

    public static bool TryExtractBotStateJson(JsonElement root, out string? stateJson, out bool? botEnabled)
    {
        stateJson = null;
        botEnabled = null;
        if (root.ValueKind != JsonValueKind.Object) return false;
        if (!root.TryGetProperty("state", out var stateEl) || stateEl.ValueKind != JsonValueKind.Object) return false;
        stateJson = JsonSerializer.Serialize(stateEl);
        if (TryReadBool(stateEl, "enabled", out bool en)) botEnabled = en;
        else if (TryReadBool(stateEl, "on", out bool on)) botEnabled = on;
        else if (TryReadBool(stateEl, "active", out bool act)) botEnabled = act;
        return true;
    }

    private static bool TryReadBool(JsonElement obj, string name, out bool value)
    {
        value = false;
        if (!obj.TryGetProperty(name, out var el)) return false;
        if (el.ValueKind == JsonValueKind.True) { value = true; return true; }
        if (el.ValueKind == JsonValueKind.False) { value = false; return true; }
        return false;
    }
}

internal sealed partial class BotQuickForm : Form
{
    internal const int BaseWidth = 354;
    internal const int BaseHeight = 197;
    private int _logicalHeight = BaseHeight;
    private long? _outsideSince;
    private const int BaseRadius = 16;
    private bool _v3KeepOpen;

    internal void V3KeepOpen()
    {
        _v3KeepOpen = true;
        _outsideSince = null;
    }

    private sealed class V3HoverTimer(BotQuickForm form) : System.Windows.Forms.Timer
    {
        protected override void OnTick(EventArgs e)
        {
            if (form._v3KeepOpen || form.ContainsFocus || form._webView.ContainsFocus)
            {
                form._outsideSince = null;
                return;
            }
            base.OnTick(e);
        }
    }

    private readonly FloatingBarForm _ownerBar;
    private readonly string _htmlPath;
    private readonly Func<Task<CoreWebView2Environment>> _getEnvironmentAsync;
    private readonly Action<BotQuickCommand> _onCommand;
    private readonly Action _onRequestSync;
    internal string RequestedRoom = "";
    private readonly BundledPage _page = new();
    private readonly WebView2 _webView;
    private readonly CancellationTokenSource _cts = new();
    private readonly System.Windows.Forms.Timer _hoverTimer;

    private Task? _initTask;
    private int _targetDpi;
    private Size _regionSize;
    private int _regionRadius;
    private bool _allowExit;
    private void QuickError(string reason)
    {
        if (IsDisposed || _allowExit) return;
        if (Program.Checking) { WindowsProbe.Fatal(reason); return; }
        _missingHtml = true;
        _navReady = false;
        BeginInvoke(() => {
            if (IsDisposed || _allowExit) return;
            var answer = MessageBox.Show(this, reason + "\n请检查安装文件和 WebView2。", "河狸工坊",
                MessageBoxButtons.RetryCancel, MessageBoxIcon.Warning);
            if (answer == DialogResult.Retry && _webView.CoreWebView2 is CoreWebView2 core)
                _ = LoadHtmlAsync(core);
            else AllowExitAndClose();
        });
    }

    private async Task WatchQuickAsync()
    {
        await Task.Delay(30000);
        if (!_navReady && !_missingHtml) QuickError("搭档快选未就绪。");
    }
    private bool _loadingHtml;
    private bool _missingHtml;
    private bool _navReady;
    private bool _stateDelivered;
    private string? _latestStateJson;

    public bool IsPinned { get; private set; }

    public BotQuickForm(
        FloatingBarForm ownerBar,
        string htmlPath,
        Func<Task<CoreWebView2Environment>> getEnvironmentAsync,
        Action<BotQuickCommand> onCommand,
        Action onRequestSync)
    {
        _ownerBar = ownerBar;
        _htmlPath = htmlPath;
        _getEnvironmentAsync = getEnvironmentAsync;
        _onCommand = onCommand;
        _onRequestSync = onRequestSync;
        _targetDpi = Math.Max(96, DeviceDpi);

        FormBorderStyle = FormBorderStyle.None;
        ShowInTaskbar = false;
        TopMost = true;
        StartPosition = FormStartPosition.Manual;
        AutoScaleMode = AutoScaleMode.None;
        DoubleBuffered = true;
        KeyPreview = true;
        BackColor = Palette.Paper;
        Padding = new Padding(1);

        _webView = new WebView2
        {
            Dock = DockStyle.Fill,
            DefaultBackgroundColor = Palette.Paper,
        };
        Program.RestrictWeb(_webView);
        VisibleChanged += (_, _) =>
        {
            if (!Visible) _v3KeepOpen = false;
        };
        _webView.KeyDown += (_, e) =>
        {
            if (e.KeyCode == Keys.Escape && !_ownerBar.IsDisposed && _ownerBar.HandleEscape())
                e.Handled = true;
        };
        Controls.Add(_webView);

        // WebView2 子窗口不保证把鼠标进出事件传给外层窗体。
        _hoverTimer = new V3HoverTimer(this) { Interval = 40 };
        _hoverTimer.Tick += (_, _) =>
        {
            if (_allowExit || IsDisposed || !Visible || IsPinned || _ownerBar.IsDisposed)
            {
                _hoverTimer.Stop();
                return;
            }
            var point = Cursor.Position;
            if (Bounds.Contains(point) || _ownerBar.IsPointOnBot(point) || CheckForegroundOwnership() == 2)
            {
                _outsideSince = null;
                return;
            }
            long now = Environment.TickCount64;
            _outsideSince ??= now;
            if (now - _outsideSince.Value >= 300) _ownerBar.DismissBotQuick();
        };
    }

    protected override bool ShowWithoutActivation => true;

    protected override CreateParams CreateParams
    {
        get
        {
            var cp = base.CreateParams;
            cp.ExStyle |= 0x00000080; // WS_EX_TOOLWINDOW
            cp.ClassStyle |= 0x00020000; // CS_DROPSHADOW
            return cp;
        }
    }

    public void SetPinned(bool pinned)
    {
        if (_allowExit || IsDisposed) return;
        IsPinned = pinned;
        _outsideSince = null;
        if (pinned) _hoverTimer.Stop();
        else if (Visible) _hoverTimer.Start();
        if (_navReady && Visible && !_missingHtml) _ = SyncPinAsync();
    }

    public void CacheBotState(string stateJson)
    {
        if (_allowExit || IsDisposed) return;
        _latestStateJson = stateJson;
        _stateDelivered = false;
    }

    public void DeliverBotState(string stateJson)
    {
        if (_allowExit || IsDisposed) return;
        _latestStateJson = stateJson;
        _stateDelivered = false;
        if (_navReady && !_missingHtml && Visible)
            _ = FlushLatestStateAsync();
    }

    public void ShowPopover(
        DockEdge edge,
        bool effectiveTopMost,
        Rectangle anchorScreen,
        Rectangle railScreen,
        Rectangle area,
        int targetDpi)
    {
        if (_allowExit || IsDisposed) return;
        _outsideSince = null;
        UpdatePlacement(edge, effectiveTopMost, anchorScreen, railScreen, area, targetDpi);
        if (!Visible)
        {
            Show();
            if (_navReady && !_missingHtml) _ = SyncPinAsync();
        }
        if (!effectiveTopMost && IsHandleCreated)
        {
            NativeMethods.SetWindowPos(Handle, NativeMethods.HwndTop, 0, 0, 0, 0,
                NativeMethods.SwpNoMove | NativeMethods.SwpNoSize | NativeMethods.SwpNoActivate);
        }
        if (!IsPinned) _hoverTimer.Start();

        if (_initTask is null)
            _initTask = InitWebViewAsync();
        else if (_missingHtml && !_loadingHtml && File.Exists(_htmlPath) && !_webView.IsDisposed && _webView.CoreWebView2 is CoreWebView2 core)
            _ = LoadHtmlAsync(core);

        if (_navReady && !_missingHtml && !_stateDelivered && _latestStateJson is not null)
            _ = FlushLatestStateAsync();
        _onRequestSync();
    }

    public void UpdatePlacement(
        DockEdge edge,
        bool effectiveTopMost,
        Rectangle anchorScreen,
        Rectangle railScreen,
        Rectangle area,
        int targetDpi)
    {
        if (_allowExit || IsDisposed) return;
        _targetDpi = Math.Max(96, targetDpi);
        if (TopMost != effectiveTopMost) TopMost = effectiveTopMost;
        var next = ComputePopoverBounds(edge, anchorScreen, railScreen, area, _targetDpi, _logicalHeight);
        if (Bounds != next) Bounds = next;
        ApplyRoundRegion();
        if (Visible && !effectiveTopMost && IsHandleCreated)
        {
            NativeMethods.SetWindowPos(Handle, NativeMethods.HwndTop, 0, 0, 0, 0,
                NativeMethods.SwpNoMove | NativeMethods.SwpNoSize | NativeMethods.SwpNoActivate);
        }
        Invalidate();
    }

    public void HidePopover()
    {
        _hoverTimer.Stop();
        IsPinned = false;
        RequestedRoom = "";
        if (_navReady && !IsDisposed && !_missingHtml) _ = SyncPinAsync();
        if (!IsDisposed && Visible) Hide();
        if (!_allowExit && !_ownerBar.IsDisposed) _ownerBar.OnBotQuickHidden();
    }

    public void AllowExitAndClose()
    {
        _allowExit = true;
        _hoverTimer.Stop();
        if (IsDisposed) return;
        if (IsHandleCreated) Close();
        else Dispose();
    }

    protected override bool ProcessCmdKey(ref Message msg, Keys keyData)
    {
        if (keyData == Keys.Escape && !_ownerBar.IsDisposed && _ownerBar.HandleEscape())
            return true;
        return base.ProcessCmdKey(ref msg, keyData);
    }

    protected override void OnDpiChanged(DpiChangedEventArgs e)
    {
        base.OnDpiChanged(e);
        _targetDpi = Math.Max(96, e.DeviceDpiNew);
        ApplyRoundRegion();
        Invalidate();
    }

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        if (!_allowExit && e.CloseReason is not (CloseReason.WindowsShutDown or CloseReason.TaskManagerClosing or CloseReason.ApplicationExitCall))
        {
            e.Cancel = true;
            HidePopover();
            return;
        }
        base.OnFormClosing(e);
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        if (Width <= 0 || Height <= 0) return;
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.Clear(Palette.Paper);
        using var path = FloatingBarForm.RoundRect(new RectangleF(0.5f, 0.5f, Width - 1f, Height - 1f), S(BaseRadius));
        using var pen = new Pen(Palette.PaperBorder, 1f);
        g.DrawPath(pen, path);
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            _allowExit = true;
            _hoverTimer.Stop();
            _hoverTimer.Dispose();
            try { _cts.Cancel(); } catch { }
            _cts.Dispose();
            if (!_webView.IsDisposed) _webView.Dispose();
        }
        base.Dispose(disposing);
    }

    private async Task InitWebViewAsync()
    {
        try
        {
            var env = await _getEnvironmentAsync();
            if (_allowExit || IsDisposed || _webView.IsDisposed) return;

            await _webView.EnsureCoreWebView2Async(env);
            if (_allowExit || IsDisposed || _webView.IsDisposed || _webView.CoreWebView2 is null) return;

            var core = _webView.CoreWebView2;
            var s = core.Settings;
            s.IsScriptEnabled = true;
            s.IsWebMessageEnabled = true;
            s.AreHostObjectsAllowed = false;
            s.AreDevToolsEnabled = false;
            s.AreBrowserAcceleratorKeysEnabled = false;
            s.AreDefaultContextMenusEnabled = false;
            s.IsStatusBarEnabled = false;
            s.IsZoomControlEnabled = false;
            s.IsBuiltInErrorPageEnabled = false;

            core.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All);
            core.WebResourceRequested += (_, e) =>
            {
                if (!MainForm.IsAllowedResourceUri(e.Request.Uri))
                    e.Response = env.CreateWebResourceResponse(null, 403, "Blocked", "Content-Type: text/plain");
            };
            core.NavigationStarting += (_, e) => _page.Check(e);
            core.FrameNavigationStarting += (_, e) => e.Cancel = true;
            core.NewWindowRequested += (_, e) => e.Handled = true;
            core.DownloadStarting += (_, e) => { e.Cancel = true; e.Handled = true; };
            core.NavigationCompleted += (_, e) =>
            {
                if (_allowExit || IsDisposed || _missingHtml || !_page.Matches(e)) return;
                if (!e.IsSuccess) { QuickError("搭档快选加载失败。"); return; }
                _navReady = true;
                if (Visible)
                {
                    _ = SyncPinAsync();
                    if (_latestStateJson is not null)
                        _ = FlushLatestStateAsync();
                    _onRequestSync();
                }
            };
            core.ProcessFailed += (_, e) =>
            {
                if (e.ProcessFailedKind is CoreWebView2ProcessFailedKind.BrowserProcessExited
                    or CoreWebView2ProcessFailedKind.RenderProcessExited
                    or CoreWebView2ProcessFailedKind.RenderProcessUnresponsive)
                {
                    _navReady = false;
                    if (!_allowExit && !IsDisposed)
                    {
                        if (!_ownerBar.IsDisposed) _ownerBar.OnBotQuickHidden();
                        if (IsHandleCreated)
                        {
                            try { BeginInvoke(() => { if (!IsDisposed) AllowExitAndClose(); }); } catch { }
                        }
                    }
                }
            };
            core.WebMessageReceived += OnWebMessageReceived;

            await LoadHtmlAsync(core);
        }
        catch (OperationCanceledException) { }
        catch
        {
            if (!_allowExit && !IsDisposed)
            {
                _initTask = null;
                QuickError("搭档快选组件未能启动。");
            }
        }
    }

    private async Task LoadHtmlAsync(CoreWebView2 core)
    {
        if (_loadingHtml || _allowExit || IsDisposed || _webView.IsDisposed) return;
        _loadingHtml = true;
        try
        {
            if (!File.Exists(_htmlPath))
            {
                _missingHtml = true;
                _navReady = false;
                QuickError("找不到 bot-quick.html，请修复安装文件。");
                return;
            }

            string html = await File.ReadAllTextAsync(_htmlPath, Encoding.UTF8, _cts.Token);
            if (_allowExit || IsDisposed || _webView.IsDisposed || !ReferenceEquals(_webView.CoreWebView2, core)) return;
            _missingHtml = false;
            _navReady = false;
            _stateDelivered = false;
            _page.Start(core, html);
            _ = WatchQuickAsync();
        }
        catch (OperationCanceledException) { }
        catch
        {
            QuickError("无法读取搭档快选页面。");
        }
        finally
        {
            _loadingHtml = false;
        }
    }

    private void OnWebMessageReceived(object? sender, CoreWebView2WebMessageReceivedEventArgs e)
    {
        if (_allowExit || IsDisposed || _missingHtml) return;
        if (!MainForm.IsAllowedNavUri(e.Source)) return;

        string raw;
        try { raw = e.TryGetWebMessageAsString(); }
        catch (ArgumentException) { return; }

        if (!BotProtocol.TryParseQuickCommand(raw, out var cmd)) return;
        if (cmd.Action == "resize")
        {
            if (BotProtocol.TryParseHeight(cmd.Value, out int height) && height != _logicalHeight)
            {
                _logicalHeight = height;
                if (Visible && !_ownerBar.IsDisposed) _ownerBar.RepositionBotQuick();
            }
            return;
        }
        if (Visible || cmd.Action == "sync") _onCommand(cmd);
    }

    private async Task SyncPinAsync()
    {
        if (_webView.IsDisposed || _webView.CoreWebView2 is not CoreWebView2 core) return;
        try
        {
            await core.ExecuteScriptAsync(
                $"typeof window.botSetPinned==='function' && window.botSetPinned({JsonSerializer.Serialize(IsPinned)},{JsonSerializer.Serialize(RequestedRoom)})");
        }
        catch { }
    }

    private async Task FlushLatestStateAsync()
    {
        if (_allowExit || IsDisposed || !_navReady || _missingHtml || _webView.IsDisposed) return;
        var core = _webView.CoreWebView2;
        string? json = _latestStateJson;
        if (core is null || json is null) return;
        try
        {
            string script = BotProtocol.BuildBotSyncScript(json);
            string res = await core.ExecuteScriptAsync(script);
            if (!_allowExit && !IsDisposed && res == "true" && ReferenceEquals(_latestStateJson, json))
                _stateDelivered = true;
        }
        catch { }
    }

    private int CheckForegroundOwnership()
    {
        if (!IsHandleCreated) return 0;
        IntPtr fg = NativeMethods.GetForegroundWindow();
        if (fg == IntPtr.Zero) return 0;
        if (fg == Handle || NativeMethods.IsChild(Handle, fg)) return 1;
        if (NativeMethods.GetWindow(fg, NativeMethods.GwOwner) == Handle) return 2;
        try
        {
            var core = !_webView.IsDisposed ? _webView.CoreWebView2 : null;
            if (core is not null)
            {
                uint browserPid = core.BrowserProcessId;
                if (browserPid != 0)
                {
                    NativeMethods.GetWindowThreadProcessId(fg, out uint fgPid);
                    if (fgPid == browserPid) return 2;
                }
            }
        }
        catch { }
        return 0;
    }

    private void ApplyRoundRegion()
    {
        if (Width <= 0 || Height <= 0) return;
        int radius = S(BaseRadius);
        if (_regionSize == Size && _regionRadius == radius) return;
        _regionSize = Size;
        _regionRadius = radius;
        var old = Region;
        using var path = FloatingBarForm.RoundRect(new RectangleF(0, 0, Width, Height), radius);
        Region = new Region(path);
        old?.Dispose();
    }

    private int S(int px) => (int)Math.Round(px * _targetDpi / 96.0);

    internal static Rectangle ComputePopoverBounds(
        DockEdge edge,
        Rectangle anchorScreen,
        Rectangle railScreen,
        Rectangle area,
        int targetDpi,
        int logicalHeight = BaseHeight)
    {
        int Scale(int px) => (int)Math.Round(px * Math.Max(96, targetDpi) / 96.0);
        logicalHeight = Math.Clamp(logicalHeight, 150, 540);
        int margin = Math.Min(Scale(8), Math.Max(0,
            Math.Min(area.Width - Scale(BaseWidth), area.Height - Scale(150)) / 2));
        int gap = Scale(10);
        int maxW = Math.Max(1, area.Width - margin * 2);
        int maxH = Math.Max(1, area.Height - margin * 2);
        int width = Math.Min(maxW, Scale(BaseWidth));
        int height = Math.Min(maxH, Scale(logicalHeight));

        if (!railScreen.IsEmpty)
        {
            if (edge is DockEdge.Top or DockEdge.Bottom)
            {
                int availBelow = area.Bottom - margin - (railScreen.Bottom + gap);
                int availAbove = (railScreen.Top - gap) - (area.Top + margin);
                int bestAvail = Math.Max(availBelow, availAbove);
                if (bestAvail >= Scale(150))
                    height = Math.Min(height, bestAvail);
            }
            else
            {
                int availRight = area.Right - margin - (railScreen.Right + gap);
                int availLeft = (railScreen.Left - gap) - (area.Left + margin);
                int bestAvail = Math.Max(availRight, availLeft);
                if (bestAvail >= Scale(BaseWidth))
                    width = Math.Min(width, bestAvail);
            }
        }

        int minX = area.Left + margin;
        int maxX = Math.Max(minX, area.Right - margin - width);
        int minY = area.Top + margin;
        int maxY = Math.Max(minY, area.Bottom - margin - height);
        int x, y;
        if (railScreen.IsEmpty)
        {
            x = FloatingBarForm.Clamp(anchorScreen.Left - gap - width, minX, maxX);
            y = FloatingBarForm.Clamp(anchorScreen.Top + anchorScreen.Height / 2 - height / 2, minY, maxY);
        }
        else if (edge is DockEdge.Top or DockEdge.Bottom)
        {
            x = FloatingBarForm.Clamp(anchorScreen.Left + anchorScreen.Width / 2 - width / 2, minX, maxX);
            int belowY = railScreen.Bottom + gap;
            int aboveY = railScreen.Top - gap - height;
            y = edge == DockEdge.Top
                ? (belowY + height <= area.Bottom - margin ? belowY
                  : aboveY >= minY ? aboveY
                  : FloatingBarForm.Clamp(belowY, minY, maxY))
                : (aboveY >= minY ? aboveY
                  : belowY + height <= area.Bottom - margin ? belowY
                  : FloatingBarForm.Clamp(aboveY, minY, maxY));
        }
        else
        {
            y = FloatingBarForm.Clamp(anchorScreen.Top + anchorScreen.Height / 2 - height / 2, minY, maxY);
            int rightX = railScreen.Right + gap;
            int leftX = railScreen.Left - gap - width;
            x = edge == DockEdge.Left
                ? (rightX + width <= area.Right - margin ? rightX
                  : leftX >= minX ? leftX
                  : FloatingBarForm.Clamp(rightX, minX, maxX))
                : (leftX >= minX ? leftX
                  : rightX + width <= area.Right - margin ? rightX
                  : FloatingBarForm.Clamp(leftX, minX, maxX));
        }
        // 跨屏拖动时侧栏可能仍有一部分在另一块屏幕上。
        x = FloatingBarForm.Clamp(x, minX, maxX);
        y = FloatingBarForm.Clamp(y, minY, maxY);
        return new Rectangle(x, y, width, height);
    }
}
