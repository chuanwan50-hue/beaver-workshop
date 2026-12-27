// WindowsProbe.cs
// vhkv-v3-win01 / .NET 10 / Windows Forms / WebView2
// 仅由 --v3-check <尚不存在的本机绝对目录> 进入。
// 输出位于该专用目录的 probe 子目录。
// 使用原版窗口、原生桥、WebView2 捕获和 WinForms 绘制。
// 不使用系统输入模拟、鼠标定位、桌面截图或全局钩子。
// 页面业务断言由 v3Check 提供。按显式验收参数才打开独立原聊天。

using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Imaging;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;
using P = Beaver.WindowsProbe;

namespace Beaver;

internal static class WindowsProbe
{
    private static readonly ConcurrentDictionary<string, object> Facts = new();
    private static readonly List<BotQuickCommand> Sent = new();
    private static readonly Stopwatch Clock = new();
    private static readonly object ReportLock = new();
    private static readonly JsonSerializerOptions JsonOptions = new() { WriteIndented = true };
    private static string? _output;
    private static volatile string _phase = "startup";
    private static int _finished;
    private static int _exitCode = 1;

    internal static void Arm(string data)
    {
        if (!Program.Checking || data != Program.DataDirectory)
            throw new InvalidOperationException("拒绝在非验收目录执行。");

        _output = Program.Child("probe");
        Clock.Start();
        Note("dataDirectory", data);
        Note("outputDirectory", _output);
        Note("startedUtc", DateTimeOffset.UtcNow);

        // 不依赖 UI 消息循环。即使初始化或模态窗口卡住，进程也有硬截止时间。
        var watchdog = new Thread(() =>
        {
            Thread.Sleep(150_000);
            if (Volatile.Read(ref _finished) != 0) return;
            try { Finish(124, "整体验收超时，最后阶段 " + _phase); }
            finally { Environment.Exit(124); }
        })
        {
            IsBackground = true,
            Name = "BeaverV3ProbeWatchdog"
        };
        watchdog.Start();
    }

    internal static int Run()
    {
        if (!Program.Checking || _output is null) return 64;
        string? failure = "验收流程完成前窗口已退出。";
        int code = 1;
        Phase("construct");
        var form = new MainForm();

        form.Shown += async (_, _) =>
        {
            try
            {
                await Task.Yield();
                await form.CheckWindowsAsync();
                failure = null;
                code = 0;
            }
            catch (Exception ex)
            {
                failure = ex.ToString();
                code = ex is TimeoutException ? 124 : 1;
            }
            finally
            {
                try { form.StopWindowsCheck(); }
                catch (Exception ex)
                {
                    failure = (failure ?? "") + "\n退出失败 " + ex;
                    code = 1;
                    Application.ExitThread();
                }
            }
        };

        Application.Run(form);
        return Finish(code, failure);
    }

    internal static void Fatal(string error)
    {
        if (!Program.Checking) throw new InvalidOperationException(error);
        try { Finish(1, error); }
        finally { Environment.Exit(1); }
    }

    internal static int Finish(int code, string? error)
    {
        lock (ReportLock)
        {
            if (_finished != 0) return _exitCode;
            try
            {
                var report = new
                {
                    ticket = "vhkv-v3-win01",
                    version = "0.2.0-dev.9",
                    ok = code == 0,
                    exitCode = code,
                    phase = _phase,
                    elapsedMs = Clock.ElapsedMilliseconds,
                    finishedUtc = DateTimeOffset.UtcNow,
                    error,
                    results = Facts.ToDictionary(p => p.Key, p => p.Value)
                };

                string json = JsonSerializer.Serialize(report, JsonOptions);
                if (_output is not null)
                {
                    string tmp = Path.Combine(_output, "probe.json.tmp");
                    File.WriteAllText(tmp, json, new UTF8Encoding(false));
                    File.Move(tmp, Path.Combine(_output, "probe.json"), true);
                }
                else
                {
                    // 无效或已存在的验收目录绝不写入。
                    Console.Error.WriteLine(json);
                }
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine(ex);
                code = 74;
            }

            _exitCode = code;
            Volatile.Write(ref _finished, 1);
            return code;
        }
    }

    internal static void Phase(string name) => _phase = name;
    internal static void Note(string name, object value) => Facts[name] = value;

    internal static void Require(bool condition, string message)
    {
        if (!condition) throw new InvalidOperationException(message);
    }

    internal static string FilePath(string name)
    {
        if (!Program.Checking || _output is null)
            throw new InvalidOperationException("未初始化验收输出目录。");
        return Path.Combine(_output, name);
    }

    internal static Task Wait(string reason, Func<bool> condition, int timeout = 12_000)
        => Wait(reason, () => Task.FromResult(condition()), timeout);

    internal static async Task Wait(
        string reason, Func<Task<bool>> condition, int timeout = 12_000)
    {
        var elapsed = Stopwatch.StartNew();
        while (elapsed.ElapsedMilliseconds < timeout)
        {
            int remaining = Math.Max(1, timeout - (int)elapsed.ElapsedMilliseconds);
            try
            {
                if (await condition().WaitAsync(TimeSpan.FromMilliseconds(remaining)))
                    return;
            }
            catch (TimeoutException)
            {
                break;
            }
            await Task.Delay(80);
        }
        throw new TimeoutException(reason);
    }

    internal static async Task<JsonElement> Js(CoreWebView2 core, string script)
    {
        string json = await core.ExecuteScriptAsync(script)
            .WaitAsync(TimeSpan.FromSeconds(8));
        return JsonSerializer.Deserialize<JsonElement>(json);
    }

    internal static async Task Ready(CoreWebView2 core, string role)
    {
        await Wait(role + " 页面脚本未就绪", async () =>
        {
            var result = await Js(core,
                "document.readyState==='complete' && typeof window.v3Check==='function'");
            return result.ValueKind == JsonValueKind.True;
        }, 30_000);
    }

    internal static async Task<JsonElement> Stage(CoreWebView2 core, string stage)
    {
        Phase(stage);
        string key = "__vhkv_" + Guid.NewGuid().ToString("N");
        string k = JsonSerializer.Serialize(key);
        string s = JsonSerializer.Serialize(stage);

        // ExecuteScriptAsync 不直接依赖 Promise 解包。
        // 注入一次，异步执行一次，后续只轮询独立结果槽。
        string start = $$"""
            (() => {
                const k = {{k}};
                window[k] = {done:false};
                Promise.resolve()
                  .then(() => window.v3Check({{s}}))
                  .then(value => {
                      const text = JSON.stringify(value);
                      if (typeof text !== "string")
                          throw new Error("v3Check 未返回可序列化结果");
                      window[k] = {done:true, ok:true, value:JSON.parse(text)};
                  })
                  .catch(e => {
                      window[k] = {
                          done:true, ok:false,
                          error:String(e && (e.stack || e.message) || e)
                      };
                  });
                return true;
            })()
            """;

        Require((await Js(core, start)).ValueKind == JsonValueKind.True,
            stage + " 注入失败");

        JsonElement envelope = default;
        try
        {
            await Wait(stage + " Promise 超时", async () =>
            {
                envelope = await Js(core, "window[" + k + "] || null");
                return envelope.ValueKind == JsonValueKind.Object
                    && envelope.TryGetProperty("done", out var done)
                    && done.ValueKind == JsonValueKind.True;
            }, 25_000);

            if (!envelope.GetProperty("ok").GetBoolean())
            {
                Note(stage, envelope);
                throw new InvalidOperationException(
                    stage + " 页面异常 " + envelope.GetProperty("error").GetString());
            }

            JsonElement value = envelope.GetProperty("value").Clone();
            Note(stage, value);
            Require(value.ValueKind == JsonValueKind.Object,
                stage + " 未返回 JSON 对象");

            foreach (string flag in new[] { "ok", "pass", "success", "passed" })
                if (value.TryGetProperty(flag, out var v))
                    Require(v.ValueKind != JsonValueKind.False,
                        stage + " 页面报告失败，见 probe.json");

            if (value.TryGetProperty("failures", out var failures)
                && failures.ValueKind == JsonValueKind.Array)
                Require(failures.GetArrayLength() == 0, stage + " 页面断言失败");

            return value;
        }
        finally
        {
            try { await Js(core, "delete window[" + k + "]"); }
            catch { }
        }
    }

    internal static async Task Capture(
        WebView2 view, string name, Rectangle windowBounds)
    {
        Require(view.Visible && !view.IsDisposed && view.CoreWebView2 is not null,
            name + " WebView2 不可见或未初始化");

        await Task.Delay(250);
        string path = FilePath(name + ".png");
        await using (var output = new FileStream(path, FileMode.CreateNew,
            FileAccess.Write, FileShare.None, 8192, true))
        {
            await view.CoreWebView2!.CapturePreviewAsync(
                CoreWebView2CapturePreviewImageFormat.Png, output)
                .WaitAsync(TimeSpan.FromSeconds(12));
            await output.FlushAsync();
        }

        using var image = new Bitmap(path);
        Note(name + "Capture", new
        {
            file = Path.GetFileName(path),
            image.Width,
            image.Height,
            viewport = view.ClientSize,
            windowBounds,
            dpi = view.DeviceDpi,
            bytes = new FileInfo(path).Length
        });

        Require(image.Width > 1 && image.Height > 1, name + " 捕获尺寸异常");
        Require(Math.Abs(image.Width - view.ClientSize.Width) <= 2
            && Math.Abs(image.Height - view.ClientSize.Height) <= 2,
            name + " 捕获尺寸与实际 WebView2 视口不符");
        Require(HasContent(image), name + " 捕获结果为空白");
    }

    internal static bool HasContent(Bitmap image)
    {
        int first = image.GetPixel(0, 0).ToArgb();
        int dx = Math.Max(1, image.Width / 60);
        int dy = Math.Max(1, image.Height / 60);
        for (int y = 0; y < image.Height; y += dy)
            for (int x = 0; x < image.Width; x += dx)
                if (image.GetPixel(x, y).ToArgb() != first) return true;
        return false;
    }

    // 原桥脚本的返回值和执行次数保持不变。
    // 仅在原脚本实际找到并调用页面处理函数后记录投递内容。
    internal static string Trace(string script, string json, bool command)
    {
        string record = command
            ? "(window.__vhkvCommands ??= []).push(value)"
            : "window.__vhkvState = value";
        return "(()=>{const delivered=(" + script + ");"
            + "if(delivered){const value=JSON.parse(" + JsonSerializer.Serialize(json)
            + ");" + record + ";}return delivered;})()";
    }

    internal static void Track(BotQuickCommand command)
    {
        if (command.Action is "person" or "effort" or "save" or "off")
            Sent.Add(command);
    }

    internal static async Task CheckForwarding(CoreWebView2 main)
    {
        Phase("command-forwarding");
        JsonElement received = default;

        await Wait("快选动作未完整转发到主页面", async () =>
        {
            received = await Js(main,
                """
                (window.__vhkvCommands || []).filter(x =>
                    ["person","effort","save","off"].includes(x.action))
                """);
            if (received.ValueKind != JsonValueKind.Array
                || received.GetArrayLength() != Sent.Count) return false;

            for (int i = 0; i < Sent.Count; i++)
            {
                var expected = JsonSerializer.Deserialize<JsonElement>(
                    BotProtocol.SerializeCommand(Sent[i]));
                if (!JsonElement.DeepEquals(expected, received[i])) return false;
            }
            return true;
        });

        Note("commandForwarding", new
        {
            received,
            personCommands = Sent.Count(x => x.Action == "person"),
            effortCommands = Sent.Count(x => x.Action == "effort"),
            saveCommands = Sent.Count(x => x.Action == "save"),
            offCommands = Sent.Count(x => x.Action == "off"),
            exactMatch = true
        });
    }

    internal static void Protocol()
    {
        Phase("protocol");

        static bool Accept(string action, object? value)
        {
            string raw = JsonSerializer.Serialize(new { action, value });
            if (!BotProtocol.TryParseQuickCommand(raw, out var command)) return false;
            if (command.Action != action) return false;
            if (action == "resize") return true;
            string encoded = BotProtocol.SerializeCommand(command);
            using var doc = JsonDocument.Parse(encoded);
            return doc.RootElement.GetProperty("action").GetString() == action
                && (value is not string text
                    || doc.RootElement.GetProperty("value").GetString() == text);
        }

        string person = JsonSerializer.Serialize(new { id = "probe", name = "验收河狸" });
        Require(Accept("person", person), "拒绝了合法 person JSON 字符串");
        Require(Accept("effort", new string('a', 1024)), "拒绝了 1024 字符 effort");
        Require(!Accept("effort", new string('a', 1025)), "接受了超长 effort");
        Require(!Accept("person", "\"" + new string('a', 1023) + "\""),
            "接受了超长 person");
        Require(!Accept("person", "{") && !Accept("person", null)
            && !Accept("person", new { id = 1 }) && !Accept("effort", 1),
            "快选协议接受了非法参数");
        Require(Accept("resize", "150") && Accept("resize", "540")
            && !Accept("resize", "149") && !Accept("resize", "541"),
            "快选高度协议边界异常");
        Require(!Accept("v3chat", "anything") && !Accept("unknown", ""),
            "快选协议接受了未授权动作");
        Require(Accept("chat", "234567") && !Accept("chat", "123456"),
            "原版聊天码验证异常");

        Note("protocol", new
        {
            personJson = true,
            effortMaxLength = 1024,
            heightMin = 150,
            heightMax = 540,
            legacyChatCode = true
        });
    }

    internal static void ShortScreens()
    {
        Phase("short-screen");
        var samples = new List<object>();

        foreach (int dpi in new[] { 96, 120, 144, 192 })
        foreach (var area in new[]
        {
            new Rectangle(0, 0, 1366, 728),
            new Rectangle(-1280, 37, 1280, 360),
            new Rectangle(80, -420, 480, 210),
            new Rectangle(-320, 0, 320, 132)
        })
        foreach (DockEdge edge in Enum.GetValues<DockEdge>())
        foreach (int logical in new[] { 149, 150, 197, 540, 541 })
        {
            int Scale(int n) => (int)Math.Round(n * dpi / 96.0);
            int thickness = Math.Min(Scale(54), Math.Min(area.Width, area.Height));
            bool horizontal = edge is DockEdge.Top or DockEdge.Bottom;

            Rectangle rail = horizontal
                ? new Rectangle(area.Left,
                    edge == DockEdge.Top ? area.Top : area.Bottom - thickness,
                    area.Width, thickness)
                : new Rectangle(
                    edge == DockEdge.Right ? area.Right - thickness : area.Left,
                    area.Top, thickness, area.Height);

            var anchor = new Rectangle(rail.Left, rail.Top,
                Math.Min(40, rail.Width), Math.Min(40, rail.Height));
            Rectangle result = BotQuickForm.ComputePopoverBounds(
                edge, anchor, rail, area, dpi, logical);

            Require(result.Width > 0 && result.Height > 0 && area.Contains(result),
                $"短屏越界 {edge} {dpi} DPI {area} {result}");
            Require(result.Width == Math.Min(area.Width, Scale(354)),
                $"快选短屏宽度异常 {edge} {dpi} DPI {result}");
            Require(result.Height <= Math.Min(area.Height, Scale(540)),
                "快选超过最大高度");
            Require(result.Height >= Math.Min(area.Height, Scale(150)),
                "工作区允许时快选低于最小高度");

            if (logical == 540)
                samples.Add(new { edge = edge.ToString(), dpi, area, result });
        }

        Note("shortScreens", new
        {
            cases = samples.Count * 5,
            samples
        });
    }
}

internal sealed partial class MainForm
{
    internal void StopWindowsCheck()
    {
        if (!IsDisposed && !_exiting) ForceExit(false);
    }

    internal async Task CheckWindowsAsync()
    {
        P.Require(Program.Checking, "未启用验收模式。");
        P.Protocol();
        P.ShortScreens();

        P.Phase("main-ready");
        await P.Wait("管理窗 WebView2 加载超时", () =>
        {
            P.Require(!_webFailed && !IsDisposed, "管理窗初始化失败");
            return Visible && _navReady && _webReady
                && _webView.CoreWebView2 is not null;
        }, 35_000);

        CoreWebView2 main = _webView.CoreWebView2;
        await P.Ready(main, "管理窗");
        await P.Stage(main, "home");
        await P.Capture(_webView, "home", Bounds);
        foreach(var page in new[]{"roles","members","tasks","rules"}) {
            await P.Stage(main,page);
            await P.Capture(_webView,page,Bounds);
        }
        await P.Stage(main, "main");
        await P.Capture(_webView, "main", Bounds);

        P.Note("mainWindow", new
        {
            Bounds,
            ClientSize,
            dpi = DeviceDpi,
            webReady = _webReady,
            navigationReady = _navReady,
            dataDirectory = _dataDir,
            webViewDirectory = _webViewDir
        });

        P.Phase("rail-compact");
        P.Require(_bar.Visible && !_bar.IsDisposed && _bar.Owner is null,
            "独立悬浮栏未显示或错误绑定了主窗 Owner");

        _bar.SetCompactMode(true);
        await Task.Delay(250);
        _bar.CheckRail(true, "compact");

        P.Phase("rail-expanded");
        _bar.SetCompactMode(false);
        await Task.Delay(250);
        _bar.CheckRail(false, "expanded");

        P.Phase("rail-collapse");
        _bar.SetCompactMode(true);
        await Task.Delay(200);
        _bar.CheckRail(true, null);
        P.Note("railCollapse", new { restored = true, _bar.Bounds });

        P.Phase("main-close");
        Close();
        await P.Wait("关闭管理窗后未进入隐藏状态",
            () => !Visible || WindowState == FormWindowState.Minimized);
        await Task.Delay(250);
        P.Require(!IsDisposed && !_exiting && _bar.Visible && !_bar.IsDisposed,
            "关闭管理窗导致悬浮栏或应用退出");
        P.Note("mainClose", new
        {
            mainVisible = Visible,
            mainDisposed = IsDisposed,
            railVisible = _bar.Visible,
            railIndependent = _bar.Owner is null
        });

        // 通过原版双河狸入口所用的方法打开真实快选。
        P.Phase("quick-open");
        _bar.OpenBotQuick();
        await P.Wait("双河狸入口未打开快选",
            () => _botQuick is { IsDisposed: false, Visible: true });
        BotQuickForm quick = _botQuick!;
        quick.SetPinned(true);

        await P.Wait("快选 WebView2 加载超时",
            () => quick.CheckReady, 35_000);
        CoreWebView2 quickCore = quick.CheckBrowser.CoreWebView2;
        await P.Ready(quickCore, "快选");

        P.Require(!_bar.IsDisposed && _bar.Visible,
            "打开快选后悬浮栏消失");
        await quick.CheckFocusAsync();
        quick.SetPinned(false);
        await Task.Delay(1200);
        P.Require(quick.Visible && !quick.IsDisposed,
            "快选存在输入焦点时被悬停计时器收起");

        await P.Stage(quickCore, "quick");
        await Task.Delay(300);
        quick.CheckBounds("quickBounds");
        await P.Capture(quick.CheckBrowser, "quick", quick.Bounds);
        await CheckStateAsync(quick, "initialState");

        // 编辑阶段使用未固定的原版快选，避免固定状态掩盖自动关闭问题。
        quick.SetPinned(false);
        await quick.CheckFocusAsync();
        await P.Stage(quickCore, "menu");
        await P.Capture(quick.CheckBrowser,"menu",quick.Bounds);
        await P.Stage(quickCore, "edit");
        await Task.Delay(350);
        P.Require(quick.Visible && !quick.IsDisposed,
            "编辑或保存后快选被自动关闭");
        P.Note("afterEdit", new
        {
            quick.Visible,
            quick.IsPinned,
            sameWindow = ReferenceEquals(quick, _botQuick),
            sameDocumentHost = ReferenceEquals(quickCore, quick.CheckBrowser.CoreWebView2)
        });

        await P.CheckForwarding(main);

        // 记录真实编辑控件当前值和文档身份，手动收起后验证同页恢复。
        P.Phase("draft-fold");
        string draftKey = "__vhkvDraft_" + Guid.NewGuid().ToString("N");
        string key = JsonSerializer.Serialize(draftKey);
        const string fields = """
            Array.from(document.getElementById('v3-mount').shadowRoot.querySelectorAll(
                'input:not([type=hidden]):not([type=password]),textarea,select,[contenteditable=true],button[aria-pressed],button[data-field]'
            )).filter(e => !e.disabled).map(e => ({
                id:e.id, name:e.name || "", tag:e.tagName, type:e.type || "",
                action:e.dataset.act, field:e.dataset.field, pressed:e.getAttribute('aria-pressed'),
                value:e.isContentEditable || e.tagName==='BUTTON' ? e.textContent : e.value,
                checked:!!e.checked
            }))
            """;
        var before = await P.Js(quickCore,
            "(()=>{window[" + key + "]=true;return " + fields + ";})()");
        P.Require(before.ValueKind == JsonValueKind.Array && before.GetArrayLength() > 0,
            "无法读取快选编辑控件");

        var closeSent = await P.Js(quickCore,
            """
            (() => {
                window.chrome.webview.postMessage(JSON.stringify({action:"close"}));
                return true;
            })()
            """);
        P.Require(closeSent.ValueKind == JsonValueKind.True,
            "快选手动收起指令未发出");

        await P.Wait("快选手动收起失败", () => !quick.Visible || quick.IsDisposed);
        P.Require(!quick.IsDisposed, "收起快选销毁了原有 WebView2");
        P.Require(_bar.Visible, "收起快选导致侧栏隐藏");

        _bar.OpenBotQuick();
        await P.Wait("快选重新展开失败",
            () => quick.Visible && quick.CheckReady);
        P.Require(ReferenceEquals(quick, _botQuick)
            && ReferenceEquals(quickCore, quick.CheckBrowser.CoreWebView2),
            "重新展开时替换了快选窗口或 WebView2");

        quick.SetPinned(true);
        await Task.Delay(400);
        var sameDocument = await P.Js(quickCore, "window[" + key + "]===true");
        var after = await P.Js(quickCore, fields);

        P.Note("draft", new
        {
            sameDocument = sameDocument.ValueKind == JsonValueKind.True,
            fieldCount = before.GetArrayLength(),
            fieldsPreserved = JsonElement.DeepEquals(before, after),
            hasEditableFieldEvidence = before.GetArrayLength() != 0
        });
        P.Require(sameDocument.ValueKind == JsonValueKind.True,
            "收起并重新展开时快选文档被重载");
        P.Require(JsonElement.DeepEquals(before, after),
            "收起并重新展开后编辑控件内容发生变化");
        await P.Js(quickCore, "delete window[" + key + "]");

        P.Phase("main-reopen");
        ShowMain();
        await P.Wait("管理窗重新打开失败",
            () => Visible && WindowState != FormWindowState.Minimized && _webReady);
        P.Require(ReferenceEquals(main, _webView.CoreWebView2),
            "重新打开管理窗时重建了原有 WebView2");

        await P.Stage(main, "saved");
        await P.Capture(_webView,"saved",Bounds);
        await P.CheckForwarding(main);
        await CheckStateAsync(quick, "savedState");
        quick.CheckBounds("reopenedQuickBounds");

        P.Note("pageStages", new[] { "main", "quick", "edit", "saved" });
        P.Note("verificationScope", new
        {
            nativeWindows = true,
            originalBridge = true,
            pageBusinessAssertions = "window.v3Check",
            chatPersistence = "由共用原聊天及页面业务验收负责",
            injectedSystemInput = false,
            desktopCapture = false
        });
        if (Program.CheckChat)
        {
            await P.Stage(main,"openChat");
            var pidFile=Path.Combine(_dataDir, "工坊数据", "协作", "原聊天", "pid");
            await P.Wait("原聊天进程没有启动",()=>File.Exists(pidFile),35000);
            P.Note("chatLaunched", true);
        }
        P.Phase("complete");
    }

    private async Task CheckStateAsync(BotQuickForm quick, string label)
    {
        P.Phase(label);
        RequestBotSync();

        JsonElement delivered = default;
        JsonElement state = default;
        bool? enabled = null;

        await P.Wait(label + " 主窗、侧栏与快选状态未同步", async () =>
        {
            string? raw = _lastBotStateJson;
            if (raw is null || !quick.CheckStateDelivered(raw)) return false;

            state = JsonSerializer.Deserialize<JsonElement>(raw);
            delivered = await P.Js(quick.CheckBrowser.CoreWebView2,
                "window.__vhkvState ?? null");

            if (!JsonElement.DeepEquals(state, delivered)) return false;
            if (_lastBotStateJson != raw) return false;

            enabled = null;
            foreach (string field in new[] { "enabled", "on", "active" })
            {
                if (state.TryGetProperty(field, out var value)
                    && value.ValueKind is JsonValueKind.True or JsonValueKind.False)
                {
                    enabled = value.GetBoolean();
                    break;
                }
            }

            return enabled is null || enabled == _bar.CheckBotEnabled;
        }, 15_000);

        // 不假定共用 HTML 的名册字段名称。保留整个已投递状态，
        // 由四阶段返回值提供具体的人员、项目与保存业务证据。
        P.Note(label, new
        {
            exactStateMatch = true,
            state,
            delivered,
            railEnabled = _bar.CheckBotEnabled,
            expectedEnabled = enabled
        });
    }
}

internal sealed partial class FloatingBarForm
{
    internal bool? CheckBotEnabled => _botEnabled;

    internal void CheckRail(bool compact, string? imageName)
    {
        P.Require(Visible && !IsDisposed && IsHandleCreated,
            "侧栏窗口未显示");
        P.Require(CompactMode == compact, "侧栏展开状态异常");
        P.Require(!IsHorizontal, "初始验收侧栏应为竖向停靠");

        int expected = S(compact ? 54 : 142);
        P.Require(Width == expected,
            $"侧栏实际宽 {Width}，预期 {expected}，DPI {DeviceDpi}");
        P.Require(Height > 0 && ClientSize.Height > 0,
            "侧栏高度异常");
        P.Require(_slots.Length == 7, "原版七个侧栏槽位缺失");
        P.Require(_imgLead is not null && _imgWork is not null
            && _imgReview is not null && _imgBot is not null,
            "三角色或双河狸原版图像缺失");

        static Point Center(Rectangle r)
            => new(r.Left + r.Width / 2, r.Top + r.Height / 2);

        var roles = new[] { _slots[1], _slots[2], _slots[3] };
        foreach (Rectangle rect in roles.Append(_botRect).Append(_gripRect))
        {
            P.Require(rect.Width > 0 && rect.Height > 0
                && ClientRectangle.Contains(Center(rect)),
                "角色、双河狸入口或四点抓手命中区无效 " + rect);
        }

        P.Require(roles.Select(Center).Distinct().Count() == 3,
            "三角色入口重叠");
        P.Require(!roles.Any(r => r.Contains(Center(_botRect))),
            "双河狸入口与角色入口重叠");
        P.Require(_botQuickFactory is not null, "双河狸快选工厂未连接");

        if (imageName is null) return;
        Refresh();
        using var bitmap = new Bitmap(Width, Height, PixelFormat.Format32bppArgb);
        DrawToBitmap(bitmap, new Rectangle(0, 0, Width, Height));
        P.Require(P.HasContent(bitmap), "侧栏 DrawToBitmap 为空白");

        string path = P.FilePath(imageName + ".png");
        bitmap.Save(path, ImageFormat.Png);
        P.Note(imageName, new
        {
            file = Path.GetFileName(path),
            bounds = Bounds,
            client = ClientSize,
            dpi = DeviceDpi,
            logicalWidth = compact ? 54 : 142,
            expectedPixelWidth = expected,
            edge = CurrentEdge.ToString(),
            compact = CompactMode,
            grip = _gripRect,
            bot = _botRect,
            roles,
            slots = _slots.ToArray(),
            assets = new
            {
                lead = _imgLead!.Size,
                work = _imgWork!.Size,
                review = _imgReview!.Size,
                bot = _imgBot!.Size
            }
        });
    }
}

internal sealed partial class BotQuickForm
{
    internal WebView2 CheckBrowser => _webView;

    internal bool CheckReady => !IsDisposed && Visible && _navReady
        && !_missingHtml && _webView.CoreWebView2 is not null;

    internal bool CheckStateDelivered(string raw)
        => _stateDelivered && _latestStateJson == raw;

    internal async Task CheckFocusAsync()
    {
        P.Phase("quick-focus");
        P.Require(CheckReady, "快选尚未就绪，无法验收焦点");

        // 仅操作本应用自己的窗口和 WebView2，不发送键鼠输入。
        Activate();
        _webView.Focus();
        var core = _webView.CoreWebView2;

        var target = await P.Js(core,
            """
            (() => {
                const box = document.getElementById('v3-mount').shadowRoot;
                const e = Array.from(box.querySelectorAll(
                    'textarea,input:not([type=hidden]):not([type=password]),' +
                    '[contenteditable=true],select,button'
                )).find(x => !x.disabled && x.getClientRects().length);
                if (e) e.focus({preventScroll:true});
                return {
                    element:e ? e.tagName : null,
                    type:e ? (e.type || "") : "",
                    focused:document.hasFocus() && !!e && box.activeElement===e
                };
            })()
            """);

        await P.Wait("快选未取得有效 WebView2 输入焦点", async () =>
        {
            var focused = await P.Js(core, "document.hasFocus()");
            return Visible && (ContainsFocus || _webView.ContainsFocus)
                && focused.ValueKind == JsonValueKind.True;
        }, 5000);

        P.Require(target.GetProperty("focused").GetBoolean(), "快选没有控件获得焦点");
        P.Note("quickFocus", new
        {
            target,
            windowFocus = ContainsFocus,
            browserFocus = _webView.ContainsFocus,
            documentFocus = true
        });
    }

    internal void CheckBounds(string key)
    {
        Rectangle area = Screen.FromControl(this).WorkingArea;
        int dpi = Math.Max(96, _targetDpi);
        int Scale(int px) => (int)Math.Round(px * dpi / 96.0);
        int expectedWidth = Math.Min(area.Width, Scale(354));

        P.Note(key, new
        {
            actual = Bounds,
            workArea = area,
            logicalWidth = BaseWidth,
            logicalHeight = _logicalHeight,
            expectedWidth,
            targetDpi = dpi,
            actualDpi = DeviceDpi,
            pinned = IsPinned
        });

        P.Require(Visible && !IsDisposed, "快选不可见");
        P.Require(BaseWidth == 354, "快选逻辑宽度不是 354");
        P.Require(_logicalHeight is >= 150 and <= 540, "快选逻辑高度越界");
        P.Require(area.Contains(Bounds), "快选实际窗口超出工作区");
        P.Require(Math.Abs(Width - expectedWidth) <= 1,
            $"快选实际宽度 {Width}，预期 {expectedWidth}");
        P.Require(Height >= Math.Min(area.Height, Scale(150)) - 1
            && Height <= Math.Min(area.Height, Scale(540)) + 1,
            "快选实际高度越界");
    }
}
