using System;
using System.Collections;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Security.Cryptography;
using System.Web.Script.Serialization;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace KnowledgeEmber
{
    internal static class Program
    {
        [STAThread]
        private static int Main(string[] args)
        {
            string root = AppDomain.CurrentDomain.BaseDirectory;
            if (args.Length == 1 && args[0] == "--self-test") return SelfTest(root);
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new LauncherWindow(root));
            return 0;
        }

        private static int SelfTest(string root)
        {
            try
            {
                LaunchProfile profile = Bundle.Choose(root, true);
                if (profile.Descriptor.CarryOnly)
                    throw new InvalidOperationException("仅随盘携带，未保证本机可运行。自动检测跳过该模型，请在窗口中手动确认。");
                using (var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(30)))
                using (ServerRun run = ServerRun.Start(profile))
                {
                    run.WaitUntilReady(timeout.Token);
                    Console.WriteLine("CPU health OK at " + run.Url);
                }
                return 0;
            }
            catch (Exception error)
            {
                Console.Error.WriteLine(error.Message);
                return 1;
            }
        }
    }

    internal sealed class ModelChoiceItem
    {
        internal readonly string Key;
        internal readonly string Text;
        internal readonly bool SupportsVision;
        internal readonly bool IsAuto;

        internal ModelChoiceItem(string key, string text, bool supportsVision, bool isAuto)
        {
            Key = key;
            Text = text;
            SupportsVision = supportsVision;
            IsAuto = isAuto;
        }

        public override string ToString()
        {
            return Text;
        }
    }

    // All transitions are made on the UI thread. An outstanding operation releases
    // its own slot before asking the coordinator to re-check the close request.
    internal sealed class ShutdownCoordinator
    {
        internal bool Requested { get; private set; }
        internal bool Finishing { get; private set; }
        internal bool Complete { get; private set; }

        internal void Request() { Requested = true; }

        internal bool TryBegin(bool hasPendingOperations)
        {
            if (!Requested || Finishing || Complete || hasPendingOperations) return false;
            Finishing = true;
            return true;
        }

        internal void Finish(bool exitedCleanly)
        {
            Finishing = false;
            Complete = exitedCleanly;
            Requested = exitedCleanly;
        }
    }

    internal sealed class LauncherWindow : Form
    {
        private readonly string root;
        private readonly Label status;
        private readonly TextBox diagnostics;
        private readonly Button start;
        private readonly Button cpu;
        private readonly Button stop;
        private readonly Button library;
        private readonly Button wikiButton;
        private readonly Button lanShareButton;
        private readonly Button codingWorkbench;
        private readonly Button codexCli;
        private readonly Button transcribe;
        private readonly Label toolStatus;
        private readonly ProgressBar loadingProgress;
        private readonly ToolServices tools;
        private readonly Action<string> openChat;
        private readonly ComboBox modelChoice;
        private readonly ComboBox backendChoice;
        private readonly CheckBox vision;
        private readonly CheckBox codingMode;
        private readonly FlowLayoutPanel advanced;
        private readonly System.Windows.Forms.Timer monitor;
        private CancellationTokenSource pending;
        private CancellationTokenSource libraryPending;
        private CancellationTokenSource wikiPending;
        private CancellationTokenSource lanPending;
        private CancellationTokenSource transcriptionPending;
        private Stopwatch loading;
        private string loadingLabel;
        private ServerRun server;
        private bool ready;
        private bool stoppingServer;
        private readonly ShutdownCoordinator shutdown = new ShutdownCoordinator();
        private bool closing { get { return shutdown.Requested; } }
        private Task stopOperation;
        private TaskCompletionSource<bool> startupFinished;
        private string closeFailure;

        private readonly HostMemory memory;

        internal LauncherWindow(string root, HostMemory memory = null, Action<string> openChat = null)
        {
            this.root = root;
            this.memory = memory;
            this.openChat = openChat ?? OpenChat;
            tools = new ToolServices(root);
            Text = "智识火种 · Knowledge Ember";
            Font = new Font("Microsoft YaHei UI", 10F);
            AutoScaleMode = AutoScaleMode.Dpi;
            StartPosition = FormStartPosition.CenterScreen;
            ClientSize = new Size(820, 600);
            MinimumSize = new Size(650, 420);
            BackColor = Color.FromArgb(248, 248, 246);

            var layout = new TableLayoutPanel
            {
                Dock = DockStyle.Fill, Padding = new Padding(24), ColumnCount = 1, RowCount = 10,
                AutoScroll = true
            };
            layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100F));
            Controls.Add(layout);

            var title = MakeLabel("智识火种  KE", new Font(Font.FontFamily, 23F, FontStyle.Bold), 0, 3);
            title.ForeColor = Color.FromArgb(91, 44, 22);
            layout.Controls.Add(title, 0, 0);
            layout.Controls.Add(MakeLabel("断网时也能使用的本地助手和应急资料。", Font, 0, 20), 0, 1);

            var actions = new FlowLayoutPanel
            {
                Dock = DockStyle.Top, AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink,
                WrapContents = true, Margin = Padding.Empty
            };
            start = MakeButton("开始使用", true);
            cpu = MakeButton("CPU 保底", false);
            var guide = MakeButton("查应急资料", false);
            library = MakeButton("百科与工具", false);
            wikiButton = MakeButton("打开离线维基", false);
            lanShareButton = MakeButton("手机局域网共享", false);
            codingWorkbench = MakeButton("编程工作台", false);
            codexCli = MakeButton("Codex 终端", false);
            transcribe = MakeButton("转写录音", false);
            stop = MakeButton("停止助手", false);
            actions.Controls.AddRange(new Control[] { guide, start, cpu, stop, library, wikiButton, lanShareButton, codingWorkbench, codexCli, transcribe });
            layout.Controls.Add(actions, 0, 2);

            var advancedToggle = new LinkLabel
            {
                Text = "高级选项 ▸", AutoSize = true, Margin = new Padding(0, 9, 0, 5)
            };
            layout.Controls.Add(advancedToggle, 0, 3);
            advanced = new FlowLayoutPanel
            {
                Dock = DockStyle.Top, AutoSize = true, WrapContents = true,
                Margin = Padding.Empty, Visible = false
            };
            modelChoice = new ComboBox
            {
                DropDownStyle = ComboBoxStyle.DropDownList, Width = 320,
                Margin = new Padding(6, 0, 12, 0)
            };
            PopulateModelChoices();
            backendChoice = MakeChoice(new[] { "自动", "CPU", "CUDA" });
            vision = new CheckBox
            {
                Text = "启用图片（仅支持图文模型）", AutoSize = true, Checked = true,
                Margin = new Padding(12, 5, 0, 0), Enabled = false
            };
            codingMode = new CheckBox
            {
                Text = "编程增强上下文", AutoSize = true, Checked = false,
                Margin = new Padding(12, 5, 0, 0)
            };
            advanced.Controls.AddRange(new Control[]
            {
                MakeLabel("模型", Font, 5, 0), modelChoice,
                MakeLabel("后端", Font, 5, 0), backendChoice, vision, codingMode
            });
            layout.Controls.Add(advanced, 0, 4);
            advancedToggle.LinkClicked += delegate
            {
                advanced.Visible = !advanced.Visible;
                advancedToggle.Text = advanced.Visible ? "高级选项 ▾" : "高级选项 ▸";
            };
            modelChoice.SelectedIndexChanged += delegate { UpdateVisionControl(); };
            UpdateVisionControl();

            status = MakeLabel("点击「开始使用」，KE 会选择合适的模型。", Font, 12, 9);
            status.MaximumSize = new Size(650, 0);
            layout.Controls.Add(status, 0, 5);
            loadingProgress = new ProgressBar
            {
                Dock = DockStyle.Top, Height = 8, Style = ProgressBarStyle.Marquee,
                MarqueeAnimationSpeed = 30, Visible = false, Margin = new Padding(0, 0, 0, 8)
            };
            layout.Controls.Add(loadingProgress, 0, 6);
            toolStatus = MakeLabel("「查应急资料」直接打开盘内小册，无须启动助手或百科服务。", Font, 0, 7);
            toolStatus.MaximumSize = new Size(670, 0);
            layout.Controls.Add(toolStatus, 0, 7);
            layout.Controls.Add(MakeLabel("运行详情", Font, 3, 4), 0, 8);
            diagnostics = new TextBox
            {
                Dock = DockStyle.Fill, Multiline = true, ReadOnly = true,
                ScrollBars = ScrollBars.Vertical, TabStop = false, BackColor = Color.White,
                Margin = Padding.Empty, Text = "模型和运行器均从当前盘读取。"
            };
            layout.Controls.Add(diagnostics, 0, 9);

            start.Click += async delegate { await StartAsync(false); };
            cpu.Click += async delegate { await StartAsync(true); };
            guide.Click += delegate { OpenStaticGuide(); };
            library.Click += async delegate { await OpenLibraryAsync(); };
            wikiButton.Click += async delegate { await OpenWikiAsync(); };
            lanShareButton.Click += async delegate { await ToggleLanShareAsync(); };
            codingWorkbench.Click += async delegate { await OpenCodingWorkbenchAsync(); };
            codexCli.Click += delegate { OpenCodexCli(); };
            transcribe.Click += async delegate { await TranscribeAsync(); };
            stop.Click += async delegate { await StopFromWindowAsync(); };
            monitor = new System.Windows.Forms.Timer { Interval = 1000 };
            monitor.Tick += delegate { MonitorServer(); };
            monitor.Start();
            AcceptButton = start;
            RefreshButtons();
        }

        private void PopulateModelChoices()
        {
            modelChoice.Items.Clear();
            modelChoice.Items.Add(new ModelChoiceItem("auto", "自动（按本机显存/内存择优）", true, true));
            List<ModelDescriptor> discovered = Bundle.DiscoverModels(root);
            foreach (ModelDescriptor desc in discovered)
            {
                modelChoice.Items.Add(new ModelChoiceItem(desc.Id, desc.Summary, desc.SupportsVision, false));
            }
            if (discovered.Count == 0)
            {
                modelChoice.Items.Add(new ModelChoiceItem("1.7b", "1.7B（未检测到模型文件）", false, false));
                modelChoice.Items.Add(new ModelChoiceItem("4b", "4B（未检测到模型文件）", false, false));
                modelChoice.Items.Add(new ModelChoiceItem("9b", "9B（未检测到模型文件）", true, false));
            }
            modelChoice.SelectedIndex = 0;
        }

        private void UpdateVisionControl()
        {
            var selected = modelChoice.SelectedItem as ModelChoiceItem;
            if (selected == null || selected.IsAuto)
            {
                vision.Enabled = false;
                vision.Text = "启用图片（自动按模型与显存决定）";
                return;
            }
            if (selected.SupportsVision)
            {
                vision.Enabled = true;
                vision.Text = "启用图片（此模型支持视觉投影）";
            }
            else
            {
                vision.Enabled = false;
                vision.Checked = false;
                vision.Text = "启用图片（当前所选模型为纯文字）";
            }
        }

        private EffectiveRuntimeConfig ActiveRuntimeConfig()
        {
            if (ready && server != null && !server.HasExited)
                return server.EffectiveConfig;
            return null;
        }

        private static Label MakeLabel(string text, Font font, int top, int bottom)
        {
            return new Label
            {
                Text = text, AutoSize = true, Font = font,
                ForeColor = Color.FromArgb(45, 43, 40), Margin = new Padding(0, top, 0, bottom)
            };
        }

        private static Button MakeButton(string text, bool primary)
        {
            var button = new Button
            {
                Text = text, AutoSize = true, MinimumSize = new Size(112, 42),
                Padding = new Padding(8, 4, 8, 4), Margin = new Padding(0, 0, 8, 5)
            };
            if (primary)
            {
                button.FlatStyle = FlatStyle.Flat;
                button.BackColor = Color.FromArgb(127, 56, 29);
                button.ForeColor = Color.White;
            }
            return button;
        }

        private static ComboBox MakeChoice(string[] values)
        {
            var choice = new ComboBox
            {
                DropDownStyle = ComboBoxStyle.DropDownList, Width = 90,
                Margin = new Padding(6, 0, 12, 0)
            };
            choice.Items.AddRange(values);
            choice.SelectedIndex = 0;
            return choice;
        }

        private void RefreshButtons()
        {
            if (closing) return;
            ToolServicesSnapshot snap = tools.GetSnapshot();
            start.Enabled = pending == null && !stoppingServer;
            start.Text = ready ? "打开聊天" : "开始使用";
            cpu.Enabled = pending == null && server == null && !stoppingServer;
            stop.Enabled = (pending != null || server != null) && !stoppingServer;
            stop.Text = stoppingServer ? "正在停止…" : "停止助手";
            advanced.Enabled = pending == null && server == null && !stoppingServer;
            loadingProgress.Visible = pending != null || stoppingServer;
            library.Enabled = libraryPending == null && !stoppingServer;
            wikiButton.Enabled = wikiPending == null;
            wikiButton.Text = wikiPending != null ? "正在启动维基…" : (snap.WikiRunning ? "打开离线维基（已就绪）" : "打开离线维基");
            lanShareButton.Enabled = lanPending == null && !stoppingServer;
            lanShareButton.Text = lanPending != null ? "正在切换共享…" : (snap.LanShareRunning ? "关闭手机局域网共享" : "开启手机局域网共享");
            codingWorkbench.Enabled = libraryPending == null && !stoppingServer;
            transcribe.Text = transcriptionPending == null ? "转写录音" : "取消转写";
        }

        private async Task StartAsync(bool cpuOnly)
        {
            if (closing || stoppingServer) return;
            if (ready && server != null)
            {
                if (server.HasExited) { MonitorServer(); return; }
                openChat(server.EffectiveConfig.ModelEndpoint);
                return;
            }
            if (pending != null || server != null) return;

            startupFinished = new TaskCompletionSource<bool>();
            pending = new CancellationTokenSource();
            loading = Stopwatch.StartNew();
            var token = pending.Token;
            var selectedItem = modelChoice.SelectedItem as ModelChoiceItem;
            string model = selectedItem != null ? selectedItem.Key : "auto";
            string backend = new[] { "auto", "cpu", "cuda" }[backendChoice.SelectedIndex];
            bool enableVision = vision.Checked;
            bool useCodingMode = codingMode.Checked;
            loadingLabel = cpuOnly ? "正在启动 CPU 保底 1.7B" :
                (model == "auto" ? "正在自动选择模型" : "正在启动 " + (selectedItem != null ? selectedItem.Text : model));
            RefreshButtons();
            status.Text = loadingLabel + "，正在检查设备和盘内文件…";
            diagnostics.Clear();
            bool shouldStopServer = false;
            try
            {
                LaunchProfile profile = await Task.Run(
                    () => Bundle.Choose(root, cpuOnly, model, backend, enableVision, useCodingMode, memory), token);
                token.ThrowIfCancellationRequested();
                status.Text = "正在加载「" + profile.Label + "」，请保留这个窗口。";
                loadingLabel = "正在加载「" + profile.Label + "」";
                diagnostics.Text = profile.Description;
                if (profile.Descriptor.CarryOnly && MessageBox.Show(this,
                    "仅随盘携带，未保证本机可运行。启动可能耗尽可用内存。仍要手动试运行吗？",
                    "模型尚未通过本机运行验证", MessageBoxButtons.YesNo, MessageBoxIcon.Warning,
                    MessageBoxDefaultButton.Button2) != DialogResult.Yes)
                    throw new OperationCanceledException();
                token.ThrowIfCancellationRequested();
                server = await Task.Run(() => ServerRun.Start(profile), token);
                token.ThrowIfCancellationRequested();
                ServerRun run = server;
                diagnostics.Text = profile.Description + Environment.NewLine + run.Details;
                TimeSpan remaining = TimeSpan.FromMinutes(8) - loading.Elapsed;
                if (remaining <= TimeSpan.Zero) throw new TimeoutException("启动达到八分钟时限。");
                await Task.Run(() => run.WaitUntilReady(token, remaining), token);
                token.ThrowIfCancellationRequested();
                await Task.Run(() => tools.SetModelBinding(run.EffectiveConfig), token);
                token.ThrowIfCancellationRequested();
                if (run.HasExited) throw new InvalidOperationException("资料服务更新期间本地运行器已经退出。");
                ToolServices.ModelBinding published = tools.CurrentModel;
                if (published.ModelId != run.EffectiveConfig.ModelId || published.Context != run.EffectiveConfig.ContextSize ||
                    published.Endpoint != run.EffectiveConfig.ModelEndpoint)
                    throw new InvalidOperationException("资料服务的模型绑定已变更。");
                ready = true;
                run.RecordClickToReady(loading.Elapsed);
                status.Text = "「" + profile.Label + "」已就绪。";
                diagnostics.Text = profile.Description + Environment.NewLine + run.Details + Environment.NewLine +
                    "模型绑定 " + published.ModelId + " · 第 " + published.Generation.ToString(CultureInfo.InvariantCulture) +
                    " 代" + Environment.NewLine +
                    "点击到就绪 " + loading.Elapsed.TotalSeconds.ToString("F2", CultureInfo.InvariantCulture) + " 秒";
                openChat(run.EffectiveConfig.ModelEndpoint);
            }
            catch (OperationCanceledException)
            {
                shouldStopServer = true;
                if (!closing) status.Text = "已停止启动。";
            }
            catch (Exception error)
            {
                shouldStopServer = true;
                if (!closing)
                {
                    status.Text = token.IsCancellationRequested ? "已停止启动。" :
                        (cpuOnly ? "助手启动失败。可查阅下方详情或打开应急资料。" :
                         "助手启动失败。可点击「CPU 保底」重试。");
                    diagnostics.Text = ErrorDetails(error.Message, server);
                }
            }
            try
            {
                if (shouldStopServer || !ready || closing)
                {
                    StopResult result = await EndServerAsync();
                    if (result != null && !result.ExitedCleanly) ReportStopFailure(result.Diagnostic);
                }
            }
            catch (Exception error) { ReportStopFailure(error.Message); }
            finally
            {
                pending.Dispose();
                pending = null;
                loading = null;
                startupFinished.TrySetResult(true);
                if (closing) TryFinishShutdown();
                else RefreshButtons();
            }
        }

        private static string ErrorDetails(string message, ServerRun run)
        {
            return run == null ? message : message + Environment.NewLine + run.Details +
                Environment.NewLine + run.Tail();
        }

        private Task StopFromWindowAsync()
        {
            if (stopOperation != null && !stopOperation.IsCompleted) return stopOperation;
            if (closing) return Task.FromResult(true);
            if (pending != null)
            {
                pending.Cancel();
                status.Text = "正在停止启动…";
                return startupFinished.Task;
            }
            if (server == null) return Task.FromResult(true);
            stopOperation = StopModelAndBindingsAsync(false);
            return stopOperation;
        }

        private void ReportStopFailure(string diagnostic)
        {
            if (closing) closeFailure = diagnostic;
            status.Text = "尚未确认服务退出。请检查运行详情，重试停止或按 PID 在任务管理器中处理。";
            diagnostics.AppendText(Environment.NewLine + diagnostic);
        }

        private async Task StopModelAndBindingsAsync(bool unexpectedExit)
        {
            stoppingServer = true;
            ready = false;
            status.Text = "正在撤销资料页和局域网共享的模型连接并停止助手…";
            RefreshButtons();
            try
            {
                StopResult stopped = await EndServerAsync();
                if (stopped != null && !stopped.ExitedCleanly) ReportStopFailure(stopped.Diagnostic);
                else if (!closing)
                {
                    status.Text = unexpectedExit ? "助手已退出。可重新开始，或点击「CPU 保底」。" : "助手已确认停止。";
                    toolStatus.Text = "已撤销模型连接。离线资料仍可使用。";
                    if (!unexpectedExit) diagnostics.Clear();
                }
            }
            catch (Exception error) { ReportStopFailure(error.Message); }
            finally
            {
                stoppingServer = false;
                if (closing) TryFinishShutdown();
                else RefreshButtons();
            }
        }

        private void MonitorServer()
        {
            if (closing) return;
            if (pending != null && loading != null)
            {
                if (!pending.IsCancellationRequested)
                    status.Text = loadingLabel + "，已等待 " + (int)loading.Elapsed.TotalSeconds + " 秒。" +
                        (loading.Elapsed.TotalSeconds >= 60 ? "首次加载可能需要数分钟，可点击「停止助手」。" : "");
                return;
            }
            if (!ready || server == null || stoppingServer || !server.HasExited) return;
            diagnostics.Text = ErrorDetails("本地运行器已经退出。", server);
            stopOperation = StopModelAndBindingsAsync(true);
        }

        private async Task<StopResult> EndServerAsync()
        {
            ServerRun target = server;
            ready = false;
            if (target == null) return null;
            // This also covers cancellation or failure while publishing readiness.
            // Do not release the port until both consumers acknowledged revocation
            // or we have confirmed that the affected processes exited.
            if (tools.CurrentModel.Endpoint != null)
            {
                // A worker may have already assembled a browser URL with the
                // old chat parameter while its UI continuation is still queued.
                if (libraryPending != null) libraryPending.Cancel();
                if (lanPending != null) lanPending.Cancel();
            }
            await Task.Run(() => tools.SetModelBinding(null));
            StopResult result = await target.StopAsync();
            if (result.ExitedCleanly && server == target) server = null;
            return result;
        }

        private void OpenChat(string url)
        {
            try { Process.Start(new ProcessStartInfo(url) { UseShellExecute = true }); }
            catch (Win32Exception)
            {
                status.Text = "助手已就绪。请在浏览器中打开下方地址。";
                diagnostics.Text = url;
            }
        }

        private async Task OpenLibraryAsync()
        {
            if (closing || stoppingServer || libraryPending != null) return;
            libraryPending = new CancellationTokenSource();
            var token = libraryPending.Token;
            RefreshButtons();
            toolStatus.Text = "正在打开百科与工具… 等候时仍可点击「查应急资料」。";
            try
            {
                string url = await Task.Run(() => tools.OpenLibrary(token), token);
                token.ThrowIfCancellationRequested();
                toolStatus.Text = "离线资料页已秒开（百科按需懒启动）。关闭 KE 窗口将停止资料服务。";
                diagnostics.AppendText(Environment.NewLine + tools.LibraryDiagnostics);
                try { Process.Start(new ProcessStartInfo(url) { UseShellExecute = true }); }
                catch (Win32Exception)
                {
                    toolStatus.Text = "资料已就绪。请在浏览器打开运行详情中的地址。";
                    diagnostics.AppendText(Environment.NewLine + url);
                }
            }
            catch (OperationCanceledException) { }
            catch (Exception error)
            {
                if (!closing)
                {
                    diagnostics.AppendText(Environment.NewLine + error.Message);
                    OpenStaticGuide();
                }
            }
            finally
            {
                libraryPending.Dispose();
                libraryPending = null;
                if (closing) TryFinishShutdown();
                else RefreshButtons();
            }
        }

        private async Task OpenWikiAsync()
        {
            if (closing || wikiPending != null) return;
            wikiPending = new CancellationTokenSource();
            var token = wikiPending.Token;
            RefreshButtons();
            toolStatus.Text = "正在按需启动离线知识库（Kiwix）… 资料页与应急小册仍可继续使用。";
            try
            {
                string wikiUrl = await Task.Run(() => tools.OpenWiki(token), token);
                token.ThrowIfCancellationRequested();
                toolStatus.Text = "离线知识库（Kiwix）已就绪。";
                diagnostics.AppendText(Environment.NewLine + tools.WikiDiagnostics);
                try { Process.Start(new ProcessStartInfo(wikiUrl) { UseShellExecute = true }); }
                catch (Win32Exception)
                {
                    toolStatus.Text = "离线维基已就绪。请在浏览器打开运行详情中的地址。";
                    diagnostics.AppendText(Environment.NewLine + wikiUrl);
                }
            }
            catch (OperationCanceledException) { }
            catch (Exception error)
            {
                if (!closing)
                {
                    toolStatus.Text = "离线维基启动失败，其余资料与工具不受影响。";
                    diagnostics.AppendText(Environment.NewLine + error.Message);
                }
            }
            finally
            {
                wikiPending.Dispose();
                wikiPending = null;
                if (closing) TryFinishShutdown();
                else RefreshButtons();
            }
        }

        private async Task ToggleLanShareAsync()
        {
            if (closing || stoppingServer || lanPending != null) return;
            lanPending = new CancellationTokenSource();
            var token = lanPending.Token;
            RefreshButtons();
            try
            {
                if (tools.IsLanShareRunning)
                {
                    toolStatus.Text = "正在后台停止手机局域网只读共享…";
                    StopResult stopRes = await tools.StopLanShareAsync();
                    if (!stopRes.ExitedCleanly) ReportStopFailure(stopRes.Diagnostic);
                    else if (!closing) toolStatus.Text = "已确认关闭手机局域网只读共享。";
                    return;
                }
                toolStatus.Text = "正在开启手机局域网只读共享（--lan-readonly，彻底阻断写入与编程接口）…";
                string qrPageUrl = await Task.Run(() => tools.StartLanShare(token), token);
                token.ThrowIfCancellationRequested();
                toolStatus.Text = "手机局域网只读共享已开启。手机连同一热点或 Wi-Fi 扫页面二维码即可浏览。";
                diagnostics.AppendText(Environment.NewLine + tools.LanShareDiagnostics + Environment.NewLine + "二维码页 " + qrPageUrl);
                try { Process.Start(new ProcessStartInfo(qrPageUrl) { UseShellExecute = true }); }
                catch (Win32Exception)
                {
                    toolStatus.Text = "手机局域网共享已开启。请在本机浏览器打开运行详情中的二维码页。";
                }
            }
            catch (OperationCanceledException) { }
            catch (Exception error)
            {
                if (!closing)
                {
                    toolStatus.Text = "手机局域网只读共享切换失败。" + error.Message;
                    diagnostics.AppendText(Environment.NewLine + error.Message);
                }
            }
            finally
            {
                lanPending.Dispose();
                lanPending = null;
                if (closing) TryFinishShutdown();
                else RefreshButtons();
            }
        }

        private async Task OpenCodingWorkbenchAsync()
        {
            if (closing || stoppingServer || libraryPending != null) return;
            libraryPending = new CancellationTokenSource();
            var token = libraryPending.Token;
            RefreshButtons();
            toolStatus.Text = "正在打开本地编程工作台…";
            try
            {
                string url = await Task.Run(() => tools.OpenCodingWorkbench(token), token);
                token.ThrowIfCancellationRequested();
                toolStatus.Text = "编程工作台已就绪。关闭 KE 窗口将停止服务。";
                diagnostics.AppendText(Environment.NewLine + tools.LibraryDiagnostics);
                try { Process.Start(new ProcessStartInfo(url) { UseShellExecute = true }); }
                catch (Win32Exception)
                {
                    toolStatus.Text = "编程工作台已就绪。请在浏览器打开运行详情中的地址。";
                    diagnostics.AppendText(Environment.NewLine + url);
                }
            }
            catch (OperationCanceledException) { }
            catch (Exception error)
            {
                if (!closing)
                {
                    toolStatus.Text = "编程工作台打开失败。";
                    diagnostics.AppendText(Environment.NewLine + error.Message);
                }
            }
            finally
            {
                libraryPending.Dispose();
                libraryPending = null;
                if (closing) TryFinishShutdown();
                else RefreshButtons();
            }
        }

        private void OpenCodexCli()
        {
            if (closing) return;
            EffectiveRuntimeConfig cfg = ActiveRuntimeConfig();
            if (cfg == null)
            {
                toolStatus.Text = "请先点击「开始使用」启动本地模型，再打开 Codex 终端。";
                return;
            }
            try
            {
                using (Process launched = tools.LaunchCodexTerminal(cfg.ModelEndpoint, cfg.ModelLabel, cfg.ContextSize))
                {
                    toolStatus.Text = "已启动 Codex 终端（上下文 " + cfg.ContextSize + " token），配置写入盘内 user\\codex-home。";
                }
            }
            catch (Exception error)
            {
                toolStatus.Text = "Codex 终端启动失败。";
                diagnostics.AppendText(Environment.NewLine + error.Message);
            }
        }

        private async Task TranscribeAsync()
        {
            if (closing) return;
            if (transcriptionPending != null)
            {
                transcriptionPending.Cancel();
                toolStatus.Text = "正在取消转写…";
                return;
            }
            string source;
            using (var choose = new OpenFileDialog
            {
                Title = "选择普通话 WAV 录音", Filter = "WAV 录音 (*.wav)|*.wav",
                CheckFileExists = true, Multiselect = false
            })
            {
                if (choose.ShowDialog(this) != DialogResult.OK) return;
                source = choose.FileName;
            }
            transcriptionPending = new CancellationTokenSource();
            var token = transcriptionPending.Token;
            RefreshButtons();
            toolStatus.Text = "正在转写录音，可点击「取消转写」。";
            try
            {
                string text = await Task.Run(() => tools.Transcribe(source, token), token);
                token.ThrowIfCancellationRequested();
                diagnostics.AppendText(Environment.NewLine + tools.TranscriptionDiagnostics);
                using (var save = new SaveFileDialog
                {
                    Title = "将转写结果保存到硬盘", Filter = "UTF-8 文本 (*.txt)|*.txt", DefaultExt = "txt",
                    AddExtension = true, OverwritePrompt = false, InitialDirectory = root,
                    FileName = Path.GetFileNameWithoutExtension(source) + ".txt"
                })
                {
                    bool saved = false;
                    while (save.ShowDialog(this) == DialogResult.OK)
                    {
                        TranscriptSnapshot confirmed;
                        try { confirmed = TranscriptSnapshot.Capture(save.FileName); }
                        catch (IOException error)
                        {
                            throw new TranscriptSaveException("无法读取待确认的保存目标。" + Environment.NewLine +
                                "目标 " + save.FileName + Environment.NewLine + error.Message,
                                save.FileName, null, null, null, error);
                        }
                        catch (UnauthorizedAccessException error)
                        {
                            throw new TranscriptSaveException("无法读取待确认的保存目标。" + Environment.NewLine +
                                "目标 " + save.FileName + Environment.NewLine + error.Message,
                                save.FileName, null, null, null, error);
                        }
                        if (confirmed.Exists && MessageBox.Show(this,
                            "将用本次转写结果覆盖以下文件。" + Environment.NewLine + "目标 " + confirmed.Path +
                            Environment.NewLine + "待确认版本 " + confirmed.Description + Environment.NewLine +
                            "确认覆盖这个版本吗？", "确认覆盖转写文件", MessageBoxButtons.YesNo,
                            MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) != DialogResult.Yes)
                            continue;
                        TranscriptSaveResult result = ToolServices.SaveTranscript(save.FileName, text, confirmed);
                        diagnostics.AppendText(Environment.NewLine + result.Message);
                        toolStatus.Text = result.NeedsAttention ? "保存结果需要核对，请查看恢复信息。" :
                            "转写结果已保存到 " + save.FileName;
                        if (result.NeedsAttention)
                            MessageBox.Show(this, result.Message, "保存结果需要核对", MessageBoxButtons.OK,
                                MessageBoxIcon.Warning);
                        saved = true;
                        break;
                    }
                    if (!saved) toolStatus.Text = "转写已完成，本次结果尚未保存。";
                }
            }
            catch (OperationCanceledException)
            {
                if (!closing) toolStatus.Text = "录音转写已取消。";
            }
            catch (TranscriptSaveException error)
            {
                if (!closing)
                {
                    toolStatus.Text = "转写结果保存未完成，请查看恢复信息。";
                    diagnostics.AppendText(Environment.NewLine + error.Message);
                    MessageBox.Show(this, error.Message, "保存结果需要核对", MessageBoxButtons.OK,
                        MessageBoxIcon.Warning);
                }
            }
            catch (Exception error)
            {
                if (!closing)
                {
                    toolStatus.Text = "转写失败。请查看运行详情。";
                    diagnostics.AppendText(Environment.NewLine + error.Message + Environment.NewLine +
                        tools.TranscriptionDiagnostics);
                }
            }
            finally
            {
                transcriptionPending.Dispose();
                transcriptionPending = null;
                if (closing) TryFinishShutdown();
                else RefreshButtons();
            }
        }

        private void OpenStaticGuide()
        {
            string path = tools.StaticGuidePath();
            if (path != null)
            {
                try
                {
                    Process.Start(new ProcessStartInfo(path) { UseShellExecute = true });
                    toolStatus.Text = "已直接打开盘内资料。" + path;
                    return;
                }
                catch (Win32Exception) { }
            }
            MessageBox.Show(this, path == null ? "盘内缺少 core/index.html 和 guide.html，请核对资料清单。" :
                "请用浏览器打开 " + path,
                "查应急资料", MessageBoxButtons.OK, MessageBoxIcon.Information);
        }

        private bool HasPendingOperations()
        {
            return pending != null || libraryPending != null || wikiPending != null ||
                lanPending != null || transcriptionPending != null || stoppingServer;
        }

        private void TryFinishShutdown()
        {
            if (shutdown.TryBegin(HasPendingOperations())) BeginAsyncShutdown();
        }

        private async void BeginAsyncShutdown()
        {
            // Never re-enter Close inside OnFormClosing, including a no-service exit.
            await Task.Yield();
            var failures = new List<string>();
            if (closeFailure != null) failures.Add(closeFailure);
            else
            {
                try
                {
                    IList<StopResult> toolStops = await tools.StopAllAsync();
                    foreach (StopResult result in toolStops)
                        if (!result.ExitedCleanly) failures.Add(result.Diagnostic);
                    if (failures.Count == 0)
                    {
                        StopResult serverStop = await EndServerAsync();
                        if (serverStop != null && !serverStop.ExitedCleanly) failures.Add(serverStop.Diagnostic);
                    }
                }
                catch (Exception error) { failures.Add(error.Message); }
            }
            shutdown.Finish(failures.Count == 0);
            if (IsDisposed) return;
            if (shutdown.Complete)
            {
                Close();
                return;
            }
            ReportStopFailure(String.Join(Environment.NewLine, failures));
            toolStatus.Text = "关闭未完成。再次关闭窗口可重试，未退出进程的 PID 见运行详情。";
            monitor.Start();
            RefreshButtons();
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            base.OnFormClosing(e);
            if (e.Cancel) return;
            if (shutdown.Complete)
            {
                monitor.Dispose();
                return;
            }
            e.Cancel = true;
            if (closing) return;
            shutdown.Request();
            closeFailure = null;
            monitor.Stop();
            if (pending != null) pending.Cancel();
            if (libraryPending != null) libraryPending.Cancel();
            if (wikiPending != null) wikiPending.Cancel();
            if (lanPending != null) lanPending.Cancel();
            if (transcriptionPending != null) transcriptionPending.Cancel();
            status.Text = "正在后台停止 KE 服务并确认退出…";
            loadingProgress.Visible = true;
            TryFinishShutdown();
        }
    }

    // Read only numeric context and known llama.cpp cache types. No manifest
    // string is passed verbatim as an argument or used to select an executable.
    internal sealed class RuntimePreferences
    {
        internal int? Context;
        internal string CacheTypeK;
        internal string CacheTypeV;
        internal bool CarryOnly;
        internal string Warning;

        private static object Get(Dictionary<string, object> row, params string[] keys)
        {
            if (row == null) return null;
            object result;
            foreach (string key in keys)
                if (row.TryGetValue(key, out result)) return result;
            return null;
        }

        private static string Cache(object value)
        {
            string text = value as string;
            switch (text)
            {
                case "f16": case "bf16": case "q8_0": case "q5_0": case "q5_1":
                case "q4_0": case "q4_1": case "iq4_nl": return text;
                default: return null;
            }
        }

        private static bool IsCarryOnly(object value)
        {
            return (value is bool && (bool)value) || value as string == "carry_only_unverified_on_host";
        }

        private void Apply(Dictionary<string, object> row)
        {
            if (row == null) return;
            object ctx = Get(row, "ctx", "ctx_size", "default_ctx_size", "recommended_ctx", "context_size");
            if (ctx is int && (int)ctx >= 1024 && (int)ctx <= 1048576) Context = (int)ctx;
            object kv = Get(row, "kv", "kv_cache_quant", "kv_quant");
            var pair = kv as Dictionary<string, object>;
            CacheTypeK = Cache(Get(row, "cache_type_k")) ?? Cache(Get(pair, "cache_type_k", "k")) ?? Cache(kv) ?? CacheTypeK;
            CacheTypeV = Cache(Get(row, "cache_type_v")) ?? Cache(Get(pair, "cache_type_v", "v")) ?? Cache(kv) ?? CacheTypeV;
            CarryOnly |= IsCarryOnly(Get(row, "carry_only")) || IsCarryOnly(Get(row, "carry_only_unverified_on_host"))
                || IsCarryOnly(Get(row, "status")) || IsCarryOnly(Get(row, "run_status"));
        }

        private void ApplyModel(object models, ModelDescriptor model)
        {
            string firstId = model.Id + "-00001";
            var map = models as Dictionary<string, object>;
            Apply(Get(map, model.Id, firstId, Path.GetFileName(model.Path)) as Dictionary<string, object>);
            var array = models as object[];
            if (array == null) return;
            foreach (object item in array)
            {
                var row = item as Dictionary<string, object>;
                string id = Get(row, "id", "model_id", "asset_id") as string;
                if (id == model.Id || id == firstId) Apply(row);
            }
        }

        internal static void Load(string root, List<ModelDescriptor> models)
        {
            if (models.Count == 0) return;
            foreach (string rel in new[] { "release-manifest.json", "build-records/release-manifest.json", "config/runtime-config.json" })
            {
                try
                {
                    const int max = 16 * 1024 * 1024;
                    string json = Bundle.ReadJsonFile(Path.Combine(root, rel), max);
                    var parser = new JavaScriptSerializer { MaxJsonLength = max, RecursionLimit = 48 };
                    var release = parser.DeserializeObject(json) as Dictionary<string, object>;
                    if (release == null) throw new InvalidDataException();
                    var config = Get(release, "runtime_config") as Dictionary<string, object>;
                    var inputs = Get(release, "plan_inputs", "inputs") as Dictionary<string, object>;
                    foreach (ModelDescriptor model in models)
                    {
                        RuntimePreferences pref = model.Preferences;
                        pref.Apply(release);
                        pref.Apply(config);
                        pref.ApplyModel(release, model);
                        pref.ApplyModel(Get(release, "models", "per_model"), model);
                        pref.ApplyModel(config, model);
                        pref.ApplyModel(Get(config, "models", "per_model"), model);
                        if (model.Id == "qwen4-35b-a3b-ud-q4km")
                            pref.CarryOnly |= IsCarryOnly(Get(inputs, "addon_35b_status"));
                    }
                    return;
                }
                catch (FileNotFoundException) { continue; }
                catch (DirectoryNotFoundException) { continue; }
                catch (Exception error)
                {
                    if (!(error is IOException || error is InvalidDataException || error is UnauthorizedAccessException ||
                        error is ArgumentException || error is InvalidOperationException || error is FormatException ||
                        error is OverflowException)) throw;
                    foreach (ModelDescriptor model in models)
                        model.Preferences.Warning = rel + " 无法核验，请手动选择并确认模型。";
                    return;
                }
            }
        }
    }

    internal sealed class ModelDescriptor
    {
        internal readonly string Id;
        internal readonly string Slot;
        internal readonly string Family;
        internal readonly string DisplayName;
        internal readonly string Path;
        internal readonly string ProjectorPath;
        internal readonly string ExpectedProjectorPath;
        internal readonly bool SupportsVision;
        internal readonly int RequiredMinLlamaBuild;
        internal readonly int RecommendedCtxSize;
        internal readonly string KvQuant;
        internal readonly bool IsQwen4;
        internal readonly bool Is35bMoe;
        internal readonly bool IsSpark;
        internal readonly int ShardCount;
        internal readonly long ExpectedBytes;
        internal readonly long ExpectedProjectorBytes;
        internal readonly string FileProblem;
        internal readonly string ProjectorProblem;
        internal readonly RuntimePreferences Preferences = new RuntimePreferences();
        internal bool CarryOnly { get { return Preferences.CarryOnly; } }

        internal string Summary
        {
            get
            {
                return (CarryOnly ? "仅随盘携带，未保证本机可运行 · " : "") +
                    (Preferences.Warning == null ? "" : Preferences.Warning + " · ") +
                    (FileProblem == null ? "" : FileProblem + " · ") +
                    (ProjectorProblem == null ? "" : "视觉组件" + ProjectorProblem + " · ") + DisplayName;
            }
        }

        internal ModelDescriptor(
            string id, string slot, string family, string displayName,
            string path, string projectorPath, string expectedProjectorPath,
            bool supportsVision, int requiredMinLlamaBuild, int recommendedCtxSize,
            string kvQuant, bool isQwen4, bool is35bMoe, bool isSpark, int shardCount)
        {
            Id = id;
            Slot = slot;
            Family = family;
            DisplayName = displayName;
            Path = path;
            ProjectorPath = projectorPath;
            ExpectedProjectorPath = expectedProjectorPath;
            SupportsVision = supportsVision;
            RequiredMinLlamaBuild = requiredMinLlamaBuild;
            RecommendedCtxSize = recommendedCtxSize;
            KvQuant = kvQuant;
            IsQwen4 = isQwen4;
            Is35bMoe = is35bMoe;
            IsSpark = isSpark;
            ShardCount = shardCount;
            ExpectedBytes = Bundle.LockedBytes(path);
            string projection = projectorPath ?? expectedProjectorPath;
            ExpectedProjectorBytes = supportsVision && projection != null ? Bundle.LockedBytes(projection) : 0;
            var problems = new List<string>();
            foreach (string part in Bundle.ModelParts(this))
            {
                string problem = Bundle.InspectFile(part);
                if (problem != null) problems.Add(problem);
            }
            if (problems.Count > 0) FileProblem = String.Join("、", problems);
            if (supportsVision) ProjectorProblem = projection == null ? "缺少配套记录" : Bundle.InspectFile(projection);
        }
    }

    internal sealed class EffectiveRuntimeConfig
    {
        internal readonly string ModelId;
        internal readonly string ModelLabel;
        internal readonly int ContextSize;
        internal readonly string CacheTypeK;
        internal readonly string CacheTypeV;
        internal readonly string ModelEndpoint;
        internal readonly string DowngradeReason;
        internal readonly bool CarryOnly;
        internal string KvQuant { get { return CacheTypeK == CacheTypeV ? CacheTypeK : CacheTypeK + "/" + CacheTypeV; } }

        internal EffectiveRuntimeConfig(string modelId, string modelLabel, int contextSize,
            string cacheTypeK, string cacheTypeV, string modelEndpoint, string downgradeReason, bool carryOnly)
        {
            ModelId = modelId;
            ModelLabel = modelLabel;
            ContextSize = contextSize;
            CacheTypeK = cacheTypeK;
            CacheTypeV = cacheTypeV;
            ModelEndpoint = modelEndpoint;
            DowngradeReason = downgradeReason;
            CarryOnly = carryOnly;
        }

        internal EffectiveRuntimeConfig WithEndpoint(string endpoint)
        {
            return new EffectiveRuntimeConfig(ModelId, ModelLabel, ContextSize, CacheTypeK, CacheTypeV, endpoint,
                DowngradeReason, CarryOnly);
        }
    }

    internal sealed class LaunchProfile
    {
        internal readonly string Label;
        internal readonly string Runtime;
        internal readonly string Model;
        internal readonly string Projector;
        internal readonly bool Cuda;
        internal readonly int Context;
        internal readonly int GpuLayers;
        internal readonly bool CpuProjector;
        internal readonly bool CodingMode;
        internal readonly bool QuantizedKvCache;
        internal readonly string KvQuant;
        internal readonly ModelDescriptor Descriptor;
        internal readonly EffectiveRuntimeConfig EffectiveConfig;

        internal LaunchProfile(string label, string runtime, ModelDescriptor model, string projector, bool cuda,
            int gpuLayers, bool cpuProjector, bool codingMode, EffectiveRuntimeConfig config)
        {
            Label = label;
            Runtime = runtime;
            Model = model.Path;
            Projector = projector;
            Cuda = cuda;
            Context = config.ContextSize;
            GpuLayers = gpuLayers;
            CpuProjector = cpuProjector;
            CodingMode = codingMode;
            KvQuant = config.KvQuant;
            QuantizedKvCache = !String.IsNullOrEmpty(KvQuant);
            Descriptor = model;
            EffectiveConfig = config;
        }

        internal string Description
        {
            get
            {
                string kvText = String.IsNullOrEmpty(KvQuant) ? "" : (" · " + KvQuant.ToUpperInvariant() + " KV 内存保护");
                return (Cuda ? "NVIDIA 加速" : "纯 CPU") + " · " +
                    (Projector == null ? "文字" : "文字和图片") + " · " + Context + " token 上下文" +
                    (Cuda && GpuLayers >= 0 ? " · GPU 层数 " + GpuLayers : "") +
                    (Projector != null && CpuProjector ? " · 视觉投影使用 CPU" : "") +
                    kvText + (CodingMode ? " · 编程增强" : "") +
                    (Descriptor.CarryOnly ? " · 仅随盘携带，未保证本机可运行" : "") +
                    (Descriptor.Preferences.Warning == null ? "" : " · " + Descriptor.Preferences.Warning) +
                    (EffectiveConfig.DowngradeReason == null ? "" : " · " + EffectiveConfig.DowngradeReason);
            }
        }
    }

    internal static class Bundle
    {
        private const int Qwen4MinLlamaBuild = 13267;
        private const string Qwen4Directory = "qwen4-35b-a3b";
        private const string Qwen4Shard = "Qwen4-35B-A3B-Q4_K_M-{0:00000}-of-00003.gguf";
        private const string Qwen4Projector = "mmproj-Qwen4-35B-A3B-Q8_0.gguf";

        private const string Addon35bDirectory = "addon-35b";
        private const string Qwen4V03Shard = "Qwen4-35B-A3B-UD-Q4_K_M-{0:00000}-of-00002.gguf";
        private const string Qwen4V03Projector = "mmproj-Qwen4-35B-A3B-F16.gguf";
        // Existing assets are read from the launcher's embedded lock. Entries added
        // by config/v03-manifest.json are not in that resource yet.
        private static readonly Dictionary<string, long> Sizes = ReadLockedSizes();

        private static Dictionary<string, long> ReadLockedSizes()
        {
            var sizes = new Dictionary<string, long>(StringComparer.OrdinalIgnoreCase)
            {
                { "qwen35-4b-q4km.gguf", 2740937888L },
                { "qwen35-4b-mmproj-f16.gguf", 672423616L },
                { "gemma-4-e4b-it-q4km.gguf", 4977171584L },
                { "qwen-9b-ud-q4kxl.gguf", 5966095584L },
                { "Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf", 23664328800L },
                { "Qwen4-35B-A3B-UD-Q4_K_M-00002-of-00002.gguf", 11520258240L },
                { "mmproj-Qwen4-35B-A3B-F16.gguf", 899283200L },
                { "Qwen3.5-35B-A3B-Q4_K_M.gguf", 22016023168L },
                { "Qwen3.5-35B-A3B-UD-IQ4_XS.gguf", 17486174848L }
            };
            using (Stream stream = typeof(Bundle).Assembly.GetManifestResourceStream("KnowledgeEmber.Assets"))
            {
                if (stream == null) throw new InvalidDataException("启动器缺少内置模型清单，请按制盘说明重新构建。");
                using (var reader = new StreamReader(stream, Encoding.UTF8))
                {
                    Catalog catalog = new JavaScriptSerializer().Deserialize<Catalog>(reader.ReadToEnd());
                    foreach (Asset row in catalog.assets)
                        if (row.target.StartsWith("models/", StringComparison.Ordinal))
                            sizes.Add(Path.GetFileName(row.target), row.bytes);
                }
            }
            sizes["spark-x26-1.7b-q4km.gguf"] = sizes["spark-1.7b.gguf"];
            sizes["spark-x26-4b-q4km.gguf"] = sizes["spark-4b.gguf"];
            sizes["qwen35-9b-q4km.gguf"] = sizes["qwen-9b.gguf"];
            sizes["qwen35-9b-mmproj-f16.gguf"] = sizes["qwen-9b-mmproj.gguf"];
            sizes["qwen35-9b-q4km-mmproj.gguf"] = sizes["qwen-9b-mmproj.gguf"];
            sizes["qwen35-4b-q4km-mmproj.gguf"] = sizes["qwen35-4b-mmproj-f16.gguf"];
            sizes["qwen-4b-mmproj.gguf"] = sizes["qwen35-4b-mmproj-f16.gguf"];
            return sizes;
        }

        private sealed class Asset
        {
            public string target { get; set; }
            public long bytes { get; set; }
        }

        private sealed class Catalog
        {
            public Asset[] assets { get; set; }
        }

        internal static long LockedBytes(string path)
        {
            long value;
            if (path == null || !Sizes.TryGetValue(Path.GetFileName(path), out value) || value < 1)
                throw new InvalidDataException("内置清单缺少模型或投影的大小记录。" + path);
            return value;
        }

        internal static IEnumerable<string> ModelParts(ModelDescriptor model)
        {
            yield return model.Path;
            for (int i = 2; i <= model.ShardCount; ++i)
                yield return Path.Combine(Path.GetDirectoryName(model.Path), String.Format(
                    CultureInfo.InvariantCulture, model.ShardCount == 2 ? Qwen4V03Shard : Qwen4Shard, i));
        }

        internal static string InspectFile(string path)
        {
            long length = FileLength(path);
            if (length <= 0) return "缺件或不可读 " + Path.GetFileName(path);
            return length == LockedBytes(path) ? null : "尺寸不匹配 " + Path.GetFileName(path);
        }

        internal static void CheckQwen4Sizes(LaunchProfile profile, Func<string, long> length)
        {
            CheckModelSizes(profile, length);
        }

        private static void CheckSize(string path, Func<string, long> length)
        {
            long expected = LockedBytes(path);
            long actual = length(path);
            if (actual != expected)
                throw new InvalidDataException(String.Format(CultureInfo.InvariantCulture,
                    "模型或视觉组件缺失、不可读或大小不符，已停止加载。{0}{1}{0}预期 {2} 字节，实际 {3} 字节。请用验盘器核对。",
                    Environment.NewLine, path, expected, actual));
        }

        internal static void CheckModelSizes(LaunchProfile profile, Func<string, long> length)
        {
            ModelDescriptor model = profile.Descriptor;
            if (model == null || profile.Model != model.Path ||
                (profile.Projector != null && (!model.SupportsVision || profile.Projector != model.ProjectorPath)))
                throw new InvalidDataException("所选模型或投影不在配套清单内。");
            foreach (string part in ModelParts(model)) CheckSize(part, length);
            if (profile.Projector != null) CheckSize(profile.Projector, length);
        }

        private static string FirstPresent(string folder, params string[] names)
        {
            string found = null;
            foreach (string name in names)
            {
                string full = Path.Combine(folder, name);
                long length = FileLength(full);
                if (length == LockedBytes(full)) return full;
                if (length >= 0 && found == null) found = full;
            }
            return found;
        }

        private static string ResolveProjectorForDescriptor(string folder, out string expectedPath, params string[] candidates)
        {
            expectedPath = candidates.Length > 0 ? Path.Combine(folder, candidates[0]) : null;
            return FirstPresent(folder, candidates);
        }

        internal static List<ModelDescriptor> DiscoverModels(string root)
        {
            string fullRoot = Path.GetFullPath(root);
            string modelsDir = Path.Combine(fullRoot, "models");
            string addonDir = Path.Combine(modelsDir, Addon35bDirectory);
            string legacyQwen4Dir = Path.Combine(modelsDir, Qwen4Directory);
            var list = new List<ModelDescriptor>();

            string spark17 = FirstPresent(modelsDir, "spark-1.7b.gguf", "spark-x26-1.7b-q4km.gguf");
            if (spark17 != null)
            {
                list.Add(new ModelDescriptor(
                    "spark-x26-1.7b-q4km", "1.7b", "Spark-X2.6", "Spark-X2.6-1.7B Q4_K_M（轻量纯文字）",
                    spark17, null, null, false, 0, 4096, null, false, false, true, 1));
            }

            string qwen35_4b = FirstPresent(modelsDir, "qwen35-4b-q4km.gguf");
            if (qwen35_4b != null)
            {
                string expProj;
                string proj = ResolveProjectorForDescriptor(modelsDir, out expProj,
                    "qwen35-4b-mmproj-f16.gguf", "qwen35-4b-q4km-mmproj.gguf", "qwen-4b-mmproj.gguf");
                list.Add(new ModelDescriptor(
                    "qwen35-4b-q4km", "4b", "Qwen3.5",
                    proj != null ? "Qwen3.5-4B Q4_K_M（支持图文）" : "Qwen3.5-4B Q4_K_M（纯文字 · 未装投影）",
                    qwen35_4b, proj, expProj, true, 0, 8192, "q8_0", false, false, false, 1));
            }

            string spark4b = FirstPresent(modelsDir, "spark-4b.gguf", "spark-x26-4b-q4km.gguf");
            if (spark4b != null)
            {
                list.Add(new ModelDescriptor(
                    "spark-x26-4b-q4km", "4b", "Spark-X2.6", "Spark-X2.6-4B Q4_K_M（中文问答 · 纯文字）",
                    spark4b, null, null, false, 0, 8192, "q8_0", false, false, true, 1));
            }

            string gemma4b = FirstPresent(modelsDir, "gemma-4-e4b-it-q4km.gguf");
            if (gemma4b != null)
            {
                list.Add(new ModelDescriptor(
                    "gemma4-e4b-it-q4km", "4b", "Gemma-4", "Gemma-4-E4B-it Q4_K_M（多语对照 · 纯文字）",
                    gemma4b, null, null, false, 0, 8192, "q8_0", false, false, false, 1));
            }

            string qwen9b = FirstPresent(modelsDir, "qwen-9b.gguf", "qwen35-9b-q4km.gguf");
            if (qwen9b != null)
            {
                string stem = Path.GetFileNameWithoutExtension(qwen9b);
                string expProj;
                string proj = ResolveProjectorForDescriptor(modelsDir, out expProj,
                    stem + "-mmproj.gguf", "qwen35-9b-mmproj-f16.gguf", "qwen-9b-mmproj.gguf");
                list.Add(new ModelDescriptor(
                    "qwen35-9b-q4km", "9b", "Qwen3.5",
                    proj != null ? "Qwen3.5-9B Q4_K_M（支持图文）" : "Qwen3.5-9B Q4_K_M（纯文字 · 缺投影）",
                    qwen9b, proj, expProj, true, 0, 8192, "q8_0", false, false, false, 1));
            }

            string qwen9bUd = FirstPresent(modelsDir, "qwen-9b-ud-q4kxl.gguf");
            if (qwen9bUd != null)
            {
                // The v0.3 lock binds mmproj-F16 only to the standard 9B.
                list.Add(new ModelDescriptor(
                    "qwen35-9b-ud-q4kxl", "9b", "Qwen3.5", "Qwen3.5-9B UD-Q4_K_XL（高精度 · 纯文字）",
                    qwen9bUd, null, null, false, 0, 8192, "q8_0", false, false, false, 1));
            }

            string qwen27b = FirstPresent(modelsDir, "qwen-27b.gguf");
            if (qwen27b != null)
            {
                string expProj;
                string proj = ResolveProjectorForDescriptor(modelsDir, out expProj, "qwen-27b-mmproj.gguf");
                list.Add(new ModelDescriptor(
                    "qwen38-27b-q4km", "27b", "Qwen3.8",
                    proj != null ? "Qwen3.8-27B Q4_K_M（强机 · 支持图文）" : "Qwen3.8-27B Q4_K_M（强机 · 纯文字）",
                    qwen27b, proj, expProj, true, 0, 8192, "q8_0", false, false, false, 1));
            }

            // Qwen3.5-35B-A3B single-file models: strictly text-only, NEVER paired with Qwen4 projectors or Qwen4 label.
            string qwen35_35b_q4km = FirstPresent(addonDir, "Qwen3.5-35B-A3B-Q4_K_M.gguf");
            if (qwen35_35b_q4km != null)
            {
                list.Add(new ModelDescriptor(
                    "qwen35-35b-a3b-q4km", "35b", "Qwen3.5", "Qwen3.5-35B-A3B Q4_K_M（纯文字 · addon-35b）",
                    qwen35_35b_q4km, null, null, false, 0, 8192, "q4_0", false, true, false, 1));
            }

            string qwen35_35b_iq4xs = FirstPresent(addonDir, "Qwen3.5-35B-A3B-UD-IQ4_XS.gguf");
            if (qwen35_35b_iq4xs != null)
            {
                list.Add(new ModelDescriptor(
                    "qwen35-35b-a3b-ud-iq4xs", "35b", "Qwen3.5", "Qwen3.5-35B-A3B UD-IQ4_XS（纯文字 · addon-35b）",
                    qwen35_35b_iq4xs, null, null, false, 0, 8192, "q4_0", false, true, false, 1));
            }

            // Qwen4-35B-A3B v0.3 2-shard pack (requires llama.cpp >= b13267 for qwen4 pretokenizer)
            string v03Shard1 = Path.Combine(addonDir, String.Format(CultureInfo.InvariantCulture, Qwen4V03Shard, 1));
            string v03Shard2 = Path.Combine(addonDir, String.Format(CultureInfo.InvariantCulture, Qwen4V03Shard, 2));
            if (FileLength(v03Shard1) >= 0 || FileLength(v03Shard2) >= 0)
            {
                string expProj;
                string proj = ResolveProjectorForDescriptor(addonDir, out expProj, Qwen4V03Projector);
                list.Add(new ModelDescriptor(
                    "qwen4-35b-a3b-ud-q4km", "35b", "Qwen4",
                    proj != null ? "Qwen4-35B-A3B UD-Q4_K_M（双分片图文 · addon-35b）" : "Qwen4-35B-A3B UD-Q4_K_M（双分片 · addon-35b）",
                    v03Shard1, proj, expProj, true, Qwen4MinLlamaBuild, 8192, "q4_0", true, true, false, 2));
            }

            // Legacy Qwen4-35B-A3B 3-shard pack (requires llama.cpp >= b13267 for qwen4 pretokenizer)
            string leg1 = Path.Combine(legacyQwen4Dir, String.Format(CultureInfo.InvariantCulture, Qwen4Shard, 1));
            string leg2 = Path.Combine(legacyQwen4Dir, String.Format(CultureInfo.InvariantCulture, Qwen4Shard, 2));
            string leg3 = Path.Combine(legacyQwen4Dir, String.Format(CultureInfo.InvariantCulture, Qwen4Shard, 3));
            if (FileLength(leg1) >= 0 || FileLength(leg2) >= 0 || FileLength(leg3) >= 0)
            {
                string expProj;
                string proj = ResolveProjectorForDescriptor(legacyQwen4Dir, out expProj, Qwen4Projector);
                list.Add(new ModelDescriptor(
                    "qwen4-35b-a3b-q4km-legacy", "35b", "Qwen4",
                    proj != null ? "Qwen4-35B-A3B Q4_K_M（旧版三分片图文 · addon-35b）" : "Qwen4-35B-A3B Q4_K_M（旧版三分片 · addon-35b）",
                    leg1, proj, expProj, true, Qwen4MinLlamaBuild, 8192, "q4_0", true, true, false, 3));
            }

            RuntimePreferences.Load(fullRoot, list);
            return list;
        }

        private static ModelDescriptor ResolveLegacy35bOrDiagnose(string modelsDir, List<ModelDescriptor> discovered)
        {
            // Keep deterministic order when legacy slot "35b" is explicitly requested:
            // legacy 3-shard Qwen4 (if complete) -> v0.3 2-shard Qwen4 (if complete or partial) -> Qwen3.5 single-file 35B -> diagnose missing.
            foreach (ModelDescriptor d in discovered)
                if (d.Id == "qwen4-35b-a3b-q4km-legacy" && ModelPartsPresent(d)) return d;

            string addonDir = Path.Combine(modelsDir, Addon35bDirectory);
            string v03Shard1 = Path.Combine(addonDir, String.Format(CultureInfo.InvariantCulture, Qwen4V03Shard, 1));
            string v03Shard2 = Path.Combine(addonDir, String.Format(CultureInfo.InvariantCulture, Qwen4V03Shard, 2));
            if (FileLength(v03Shard1) >= 0 || FileLength(v03Shard2) >= 0)
            {
                if (!Present(v03Shard1))
                    throw new FileNotFoundException(
                        "未安装完整的可选大包 addon-35b（Qwen4-35B-A3B-UD 分片 1 缺失或为空）。请补齐 models/addon-35b/ 下的两个分片；16 GB 消费机日常推荐 9B 或 4B。" +
                        Environment.NewLine + v03Shard1, v03Shard1);
                if (!Present(v03Shard2))
                    throw new FileNotFoundException(
                        "未安装完整的可选大包 addon-35b（Qwen4-35B-A3B-UD 分片 2 缺失或为空）。请补齐 models/addon-35b/ 下的两个分片；16 GB 消费机日常推荐 9B 或 4B。" +
                        Environment.NewLine + v03Shard2, v03Shard2);
                foreach (ModelDescriptor d in discovered)
                    if (d.Id == "qwen4-35b-a3b-ud-q4km") return d;
            }

            foreach (ModelDescriptor d in discovered)
                if (d.Id == "qwen35-35b-a3b-q4km" || d.Id == "qwen35-35b-a3b-ud-iq4xs") return d;

            string legacyDir = Path.Combine(modelsDir, Qwen4Directory);
            for (int i = 1; i <= 3; ++i)
            {
                string shard = Path.Combine(legacyDir, String.Format(CultureInfo.InvariantCulture, Qwen4Shard, i));
                if (!Present(shard))
                    throw new FileNotFoundException(
                        "未安装可选大包 addon-35b（Qwen4-35B-A3B 分片缺失或为空）。如需离线启用 35B，请先选装 addon-35b（models/addon-35b/ 两个分片或旧版 models/qwen4-35b-a3b/ 三个分片）；16 GB 消费机日常推荐 9B 或 4B。" +
                        Environment.NewLine + shard, shard);
            }
            throw new FileNotFoundException("未安装 35B 模型。");
        }

        internal static string ReadJsonFile(string path, int maxBytes)
        {
            if (!IsRegularPath(path, false)) throw new InvalidDataException("拒绝链接或目录。");
            using (var input = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read))
            {
                if (input.Length < 1 || input.Length > maxBytes) throw new InvalidDataException("清单长度不合法。");
                var bytes = new byte[(int)input.Length];
                int used = 0;
                while (used < bytes.Length)
                {
                    int count = input.Read(bytes, used, bytes.Length - used);
                    if (count == 0) throw new EndOfStreamException();
                    used += count;
                }
                if (input.ReadByte() != -1) throw new InvalidDataException("读取清单时文件发生变化。");
                string json = new UTF8Encoding(false, true).GetString(bytes);
                return json.Length > 0 && json[0] == '\ufeff' ? json.Substring(1) : json;
            }
        }

        private static Dictionary<string, object> ReadReceipt(string path)
        {
            return new ReceiptReader(ReadJsonFile(path, 64 * 1024)).Read();
        }

        // JavaScriptSerializer accepts bare names and silently overwrites duplicate
        // keys. Decode only single, syntactically validated JSON scalars with it.
        // The sole permitted nesting is an array of file records at the root.
        private sealed class ReceiptReader
        {
            private static readonly Regex Scalar = new Regex(
                @"\G(?:""(?>[^""\\\x00-\x1f]|\\(?:[""\\/bfnrt]|u[0-9a-fA-F]{4}))*""|-?(?:0|[1-9][0-9]*)|true|false|null)",
                RegexOptions.CultureInvariant, TimeSpan.FromMilliseconds(500));
            private readonly JavaScriptSerializer decoder = new JavaScriptSerializer();
            private readonly string json;
            private int offset;

            internal ReceiptReader(string json) { this.json = json; }

            private void SkipSpace()
            {
                while (offset < json.Length && " \r\n\t".IndexOf(json[offset]) >= 0) ++offset;
            }

            private bool Take(char c)
            {
                SkipSpace();
                if (offset == json.Length || json[offset] != c) return false;
                ++offset;
                return true;
            }

            private void Require(char c)
            {
                if (!Take(c)) throw new InvalidDataException("运行器收据格式无效。");
            }

            private object ReadScalar()
            {
                SkipSpace();
                Match token = Scalar.Match(json, offset);
                if (!token.Success) throw new InvalidDataException("运行器收据字段格式无效。");
                offset += token.Length;
                return decoder.DeserializeObject(token.Value);
            }

            private Dictionary<string, object> ReadRecord(bool root)
            {
                Require('{');
                var row = new Dictionary<string, object>(StringComparer.Ordinal);
                var keys = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                do
                {
                    string key = ReadScalar() as string;
                    if (key == null || !Regex.IsMatch(key, @"\A[A-Za-z0-9_./-]+\z") || !keys.Add(key))
                        throw new InvalidDataException("运行器收据字段缺失或重复。");
                    Require(':');
                    if (root && (key == "runtime_files" || key == "companion_files"))
                    {
                        Require('[');
                        var files = new List<Dictionary<string, object>>();
                        do { files.Add(ReadRecord(false)); } while (Take(','));
                        Require(']');
                        row.Add(key, files);
                    }
                    else row.Add(key, ReadScalar());
                } while (Take(','));
                Require('}');
                return row;
            }

            internal Dictionary<string, object> Read()
            {
                var receipt = ReadRecord(true);
                SkipSpace();
                if (offset != json.Length) throw new InvalidDataException("运行器收据末尾存在多余内容。");
                return receipt;
            }
        }

        private struct RuntimeFingerprint
        {
            private readonly long bytes;
            private readonly string sha256;

            internal RuntimeFingerprint(Dictionary<string, object> row)
            {
                object length, digest;
                if (!row.TryGetValue("bytes", out length) || !(length is int || length is long) ||
                    !row.TryGetValue("sha256", out digest) || !(digest is string) ||
                    !Regex.IsMatch((string)digest, @"\A[0-9a-f]{64}\z"))
                    throw new InvalidDataException("运行器收据缺少有效的长度或摘要。");
                bytes = Convert.ToInt64(length, CultureInfo.InvariantCulture);
                if (bytes <= 0) throw new InvalidDataException("运行器文件长度必须为正整数。");
                sha256 = (string)digest;
            }

            internal bool Matches(Stream stream)
            {
                if (stream.Length != bytes) return false;
                stream.Position = 0;
                using (var sha = SHA256.Create())
                    return BitConverter.ToString(sha.ComputeHash(stream)).Replace("-", "").ToLowerInvariant() == sha256;
            }
        }

        private static string RuntimeFilePath(string directory, Dictionary<string, object> row)
        {
            object value;
            if (!row.TryGetValue("path", out value) || !(value is string))
                throw new InvalidDataException("配套文件缺少相对路径。");
            string path = ((string)value).Replace('/', '\\');
            foreach (string part in path.Split('\\'))
            {
                if (part.Length == 0 || part.EndsWith(".", StringComparison.Ordinal) ||
                    part.EndsWith(" ", StringComparison.Ordinal) || part.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0 ||
                    Regex.IsMatch(part, @"\p{Cc}|\A(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|\z)",
                        RegexOptions.IgnoreCase | RegexOptions.CultureInvariant))
                    throw new InvalidDataException("配套文件路径无效。");
            }
            return Path.Combine(directory, path);
        }

        private static bool VerifyRuntimeFiles(string directory, Dictionary<string, object> receipt,
            string exe, RuntimeFingerprint main)
        {
            // Only companion_files can establish the inventory. If the legacy
            // field is also present it must describe exactly the same files.
            if (!receipt.ContainsKey("companion_files")) return false;
            Dictionary<string, RuntimeFingerprint> registered = null;
            foreach (string field in new[] { "companion_files", "runtime_files" })
            {
                object value;
                if (!receipt.TryGetValue(field, out value)) continue;
                var rows = value as List<Dictionary<string, object>>;
                if (rows == null || rows.Count == 0 || (registered != null && rows.Count != registered.Count))
                    return false;
                var files = new Dictionary<string, RuntimeFingerprint>(StringComparer.OrdinalIgnoreCase);
                foreach (var row in rows)
                {
                    string path = RuntimeFilePath(directory, row);
                    var fingerprint = new RuntimeFingerprint(row);
                    RuntimeFingerprint prior;
                    if (registered != null && (!registered.TryGetValue(path, out prior) || !prior.Equals(fingerprint)))
                        return false;
                    files.Add(path, fingerprint); // duplicate relative paths are invalid
                }
                if (registered == null) registered = files;
            }
            RuntimeFingerprint listedExe;
            if (registered.TryGetValue(exe, out listedExe) && !listedExe.Equals(main)) return false;
            registered[exe] = main;

            // Walk one level at a time, rejecting links before descending. Remove
            // checked entries so absent files and unlisted binaries both fail.
            var pending = new Stack<string>();
            bool hasDll = false;
            pending.Push(directory);
            while (pending.Count > 0)
            {
                string current = pending.Pop();
                if (!IsRegularPath(current, true)) return false;
                foreach (string path in Directory.EnumerateFileSystemEntries(current))
                {
                    FileAttributes attributes = File.GetAttributes(path);
                    if ((attributes & FileAttributes.ReparsePoint) != 0) return false;
                    if ((attributes & FileAttributes.Directory) != 0)
                    {
                        pending.Push(path);
                        continue;
                    }
                    bool server = String.Equals(path, exe, StringComparison.OrdinalIgnoreCase);
                    if (!server && path.EndsWith(".exe", StringComparison.OrdinalIgnoreCase)) return false;
                    bool dll = path.EndsWith(".dll", StringComparison.OrdinalIgnoreCase);
                    RuntimeFingerprint fingerprint;
                    if (registered.TryGetValue(path, out fingerprint))
                    {
                        if (!IsRegularPath(path, false)) return false;
                        if (!server)
                        {
                            using (var stream = File.OpenRead(path))
                                if (!fingerprint.Matches(stream)) return false;
                        }
                        if (dll) hasDll = true;
                        registered.Remove(path);
                    }
                    else if (dll || server) return false;
                }
            }
            return hasDll && registered.Count == 0;
        }

        private static bool HasExecutableHeader(Stream stream)
        {
            // e_lfanew is an unsigned DWORD. Widen it before adding sizes, and
            // keep the same open handle for the subsequent receipt hash.
            long size = stream.Length;
            if (size < 64) return false;
            stream.Position = 0;
            using (var reader = new BinaryReader(stream, Encoding.UTF8, true))
            {
                if (reader.ReadUInt16() != 0x5A4D) return false;
                stream.Position = 0x3C;
                long pe = reader.ReadUInt32();
                long optional = pe + 24;
                if (pe < 64 || optional > size) return false;
                stream.Position = pe;
                if (reader.ReadUInt32() != 0x00004550) return false;
                int machine = reader.ReadUInt16();
                int sections = reader.ReadUInt16();
                if ((machine != 0x8664 && machine != 0xAA64) || sections == 0) return false;

                stream.Position = pe + 20;
                int optionalSize = reader.ReadUInt16();
                long table = optional + optionalSize;
                long tableEnd = table + sections * 40L;
                if (optionalSize < 112 || tableEnd > size) return false;
                stream.Position = optional;
                if (reader.ReadUInt16() != 0x020B) return false;
                stream.Position = optional + 32;
                uint sectionAlignment = reader.ReadUInt32();
                uint fileAlignment = reader.ReadUInt32();
                if (fileAlignment < 512 || (fileAlignment & (fileAlignment - 1)) != 0 ||
                    sectionAlignment < fileAlignment) return false;
                stream.Position = optional + 60;
                long headers = reader.ReadUInt32();
                if (headers < tableEnd || headers > size) return false;
                stream.Position = optional + 108;
                long directories = reader.ReadUInt32();
                if (directories > 16 || 112 + directories * 8 > optionalSize) return false;

                for (long section = table; section < tableEnd; section += 40)
                {
                    stream.Position = section + 16;
                    long rawSize = reader.ReadUInt32();
                    long rawOffset = reader.ReadUInt32();
                    if (rawSize != 0 && rawOffset + rawSize > size) return false;
                }
                return true;
            }
        }

        private static bool ValidExecutable(string exe)
        {
            try
            {
                if (!IsRegularPath(exe, false)) return false;
                using (var stream = File.OpenRead(exe)) return HasExecutableHeader(stream);
            }
            catch (IOException) { return false; }
            catch (UnauthorizedAccessException) { return false; }
        }

        internal static int InferLlamaBuild(string runtimeDir)
        {
            if (String.IsNullOrEmpty(runtimeDir)) return 0;
            try
            {
                runtimeDir = Path.GetFullPath(runtimeDir);
                string exe = Path.Combine(runtimeDir, "llama-server.exe");
                if (!IsRegularPath(exe, false)) return 0;
                using (var stream = File.OpenRead(exe))
                {
                    if (!HasExecutableHeader(stream)) return 0;
                    int build = 0;
                    foreach (string name in new[] { "runtime-version.json", "llama-version.json", "runtime-receipt.json", "version.json" })
                    {
                        Dictionary<string, object> row;
                        try { row = ReadReceipt(Path.Combine(runtimeDir, name)); }
                        catch (FileNotFoundException) { continue; }
                        object value;
                        if (!row.TryGetValue("build", out value) || !(value is int) || (int)value < Qwen4MinLlamaBuild ||
                            (build != 0 && build != (int)value)) return 0;
                        build = (int)value;
                        foreach (string alias in row.Keys)
                        {
                            switch (alias.ToLowerInvariant())
                            {
                                case "build_number": case "llama_build": case "llama_cpp_build": case "version": break;
                                default: continue;
                            }
                            value = row[alias];
                            string label = value as string;
                            if (label != null && label.StartsWith("b", StringComparison.OrdinalIgnoreCase))
                                label = label.Substring(1);
                            int other;
                            if (value is int) other = (int)value;
                            else if (!Int32.TryParse(label, NumberStyles.None, CultureInfo.InvariantCulture, out other))
                                return 0;
                            if (other != build) return 0;
                        }
                        var main = new RuntimeFingerprint(row);
                        if (!main.Matches(stream) || !VerifyRuntimeFiles(runtimeDir, row, exe, main)) return 0;
                    }
                    return build;
                }
            }
            catch (IOException) { }
            catch (InvalidDataException) { }
            catch (UnauthorizedAccessException) { }
            catch (ArgumentException) { }
            catch (InvalidOperationException) { }
            catch (FormatException) { }
            catch (OverflowException) { }
            catch (RegexMatchTimeoutException) { }
            catch (CryptographicException) { }
            return 0;
        }

        internal static void RequireRuntime(LaunchProfile profile)
        {
            int required = profile.Descriptor.RequiredMinLlamaBuild;
            if (!String.Equals(Path.GetFileName(profile.Runtime), "llama-server.exe", StringComparison.OrdinalIgnoreCase) ||
                !ValidExecutable(profile.Runtime) || (required > 0 &&
                InferLlamaBuild(Path.GetDirectoryName(profile.Runtime)) < required))
                throw new InvalidDataException(required == 0 ? "请核验本机 llama-server.exe 运行器。" :
                    "请核验 Qwen4 主程序和配套运行库的长度与摘要，收据要求 build ≥ " + required + "。");
        }

        private static void AddWildcardRuntimes(List<string> candidates, string runtimes, string prefix, string suffix)
        {
            try
            {
                if (!IsRegularPath(runtimes, true)) return;
                var matches = new List<string>();
                foreach (string dir in Directory.GetDirectories(runtimes))
                {
                    string name = Path.GetFileName(dir);
                    if (name.StartsWith(prefix, StringComparison.OrdinalIgnoreCase)
                        && (String.IsNullOrEmpty(suffix) || name.EndsWith(suffix, StringComparison.OrdinalIgnoreCase)))
                    {
                        matches.Add(dir);
                    }
                }
                matches.Sort(StringComparer.OrdinalIgnoreCase);
                matches.Reverse();
                foreach (string dir in matches)
                {
                    string exe = Path.Combine(dir, "llama-server.exe");
                    if (!candidates.Contains(exe)) candidates.Add(exe);
                }
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }

        // Probe llama.cpp runtime directories respecting model minimum build requirements.
        // When requiredMinBuild >= 13267 (Qwen4), legacy b12211 directories without the qwen4
        // pretokenizer are strictly excluded.
        internal static string ResolveRuntime(string runtimes, string arch, bool useCuda, int requiredMinBuild, out string preferredPath)
        {
            var candidates = new List<string>();
            bool requireQwen4 = requiredMinBuild >= Qwen4MinLlamaBuild;
            if (requireQwen4)
            {
                if (useCuda)
                {
                    candidates.Add(Path.Combine(runtimes, "qwen4-windows-x64-cuda", "llama-server.exe"));
                    candidates.Add(Path.Combine(runtimes, "windows-x64-llama-b13267-cuda", "llama-server.exe"));
                    AddWildcardRuntimes(candidates, runtimes, "windows-x64-llama-", "-cuda");
                    candidates.Add(Path.Combine(runtimes, "windows-x64-llama-cuda", "llama-server.exe"));
                    candidates.Add(Path.Combine(runtimes, "windows-x64-llama", "llama-server.exe"));
                }
                else
                {
                    candidates.Add(Path.Combine(runtimes, "qwen4-windows-x64-cpu", "llama-server.exe"));
                    candidates.Add(Path.Combine(runtimes, "windows-x64-llama-b13267-cpu", "llama-server.exe"));
                    AddWildcardRuntimes(candidates, runtimes, "windows-x64-llama-", "-cpu");
                    candidates.Add(Path.Combine(runtimes, "windows-x64-llama-cpu", "llama-server.exe"));
                    candidates.Add(Path.Combine(runtimes, "windows-x64-llama", "llama-server.exe"));
                }
                // An upgraded runtime can still be installed in a legacy directory.
                // Apply the same receipt check regardless of the folder name.
                candidates.Add(Path.Combine(runtimes, useCuda ? "windows-x64-cuda" : "windows-x64-cpu", "llama-server.exe"));
                preferredPath = Path.Combine(runtimes,
                    useCuda ? "windows-x64-llama-b13267-cuda" : "windows-x64-llama-b13267-cpu",
                    "llama-server.exe");
            }
            else if (useCuda)
            {
                candidates.Add(Path.Combine(runtimes, "windows-x64-llama-b13267-cuda", "llama-server.exe"));
                AddWildcardRuntimes(candidates, runtimes, "windows-x64-llama-", "-cuda");
                candidates.Add(Path.Combine(runtimes, "windows-x64-llama-cuda", "llama-server.exe"));
                candidates.Add(Path.Combine(runtimes, "windows-x64-llama", "llama-server.exe"));
                candidates.Add(Path.Combine(runtimes, "windows-x64-cuda", "llama-server.exe"));
                candidates.Add(Path.Combine(runtimes, "qwen4-windows-x64-cuda", "llama-server.exe"));
                preferredPath = candidates[0];
            }
            else if (arch == "x64")
            {
                candidates.Add(Path.Combine(runtimes, "windows-x64-llama-b13267-cpu", "llama-server.exe"));
                AddWildcardRuntimes(candidates, runtimes, "windows-x64-llama-", "-cpu");
                candidates.Add(Path.Combine(runtimes, "windows-x64-llama-cpu", "llama-server.exe"));
                candidates.Add(Path.Combine(runtimes, "windows-x64-llama", "llama-server.exe"));
                candidates.Add(Path.Combine(runtimes, "windows-x64-cpu", "llama-server.exe"));
                candidates.Add(Path.Combine(runtimes, "qwen4-windows-x64-cpu", "llama-server.exe"));
                preferredPath = candidates[0];
            }
            else
            {
                AddWildcardRuntimes(candidates, runtimes, "windows-" + arch + "-llama-", "-cpu");
                candidates.Add(Path.Combine(runtimes, "windows-" + arch + "-llama-cpu", "llama-server.exe"));
                candidates.Add(Path.Combine(runtimes, "windows-" + arch + "-llama", "llama-server.exe"));
                candidates.Add(Path.Combine(runtimes, "windows-" + arch + "-cpu", "llama-server.exe"));
                preferredPath = candidates[0];
            }

            foreach (string candidate in candidates)
            {
                if (!ValidExecutable(candidate)) continue;
                if (requiredMinBuild > 0)
                {
                    int build = InferLlamaBuild(Path.GetDirectoryName(candidate));
                    if (build < requiredMinBuild) continue;
                }
                return candidate;
            }
            return null;
        }

        internal static EffectiveRuntimeConfig ComputeEffectiveConfig(
            ModelDescriptor desc, bool useCuda, bool codingMode, ulong freeRamMiB, int freeVramMiB)
        {
            RuntimePreferences pref = desc.Preferences;
            int requested = pref.Context ?? (codingMode ? 16384 : desc.RecommendedCtxSize);
            int limit = 32768;
            string reason = "启动器上下文上限";
            ulong available = useCuda ? (ulong)Math.Max(0, freeVramMiB) : freeRamMiB;
            if (desc.Is35bMoe && freeRamMiB < 28672 && (!useCuda || freeVramMiB < 24576))
            {
                limit = 4096;
                reason = "35B 可用内存或显存不足";
            }
            else if (useCuda && ((desc.Slot == "27b" && freeVramMiB < 24576) ||
                     (desc.Slot == "9b" && freeVramMiB < 8192)))
            {
                limit = 12288;
                reason = "可用显存偏低";
            }
            else if (available < 16384)
            {
                limit = 16384;
                reason = useCuda ? "可用显存偏低" : "可用内存偏低";
            }
            if (available > 0 && available < 8192 && !desc.Is35bMoe)
            {
                limit = available < 4096 ? 4096 : 8192;
                reason = useCuda ? "可用显存偏低" : "可用内存偏低";
            }
            int ctx = Math.Min(requested, limit);
            string kv = desc.KvQuant ?? (codingMode ? "q8_0" : null);
            string k = pref.CacheTypeK ?? kv ?? pref.CacheTypeV;
            string v = pref.CacheTypeV ?? kv ?? pref.CacheTypeK;
            return new EffectiveRuntimeConfig(desc.Id, Path.GetFileNameWithoutExtension(desc.Path), ctx, k, v, null,
                ctx == requested ? null : reason + "，上下文从 " + requested + " 降至 " + ctx, pref.CarryOnly);
        }

        private static ModelDescriptor FindSlotDescriptor(List<ModelDescriptor> discovered, string slot)
        {
            foreach (ModelDescriptor d in discovered)
                if (String.Equals(d.Slot, slot, StringComparison.OrdinalIgnoreCase)) return d;
            return null;
        }

        private static ModelDescriptor FindById(List<ModelDescriptor> discovered, string id)
        {
            foreach (ModelDescriptor d in discovered)
                if (String.Equals(d.Id, id, StringComparison.OrdinalIgnoreCase)) return d;
            return null;
        }

        internal static LaunchProfile Choose(string root, bool cpuOnly)
        {
            return Choose(root, cpuOnly, "auto", "auto", true, false);
        }

        internal static LaunchProfile Choose(string root, bool cpuOnly, string modelChoice,
            string backendChoice, bool enableVision)
        {
            return Choose(root, cpuOnly, modelChoice, backendChoice, enableVision, false);
        }

        internal static LaunchProfile Choose(string root, bool cpuOnly, string modelChoice,
            string backendChoice, bool enableVision, bool codingMode, HostMemory memory = null)
        {
            if (cpuOnly)
            {
                modelChoice = "1.7b";
                backendChoice = "cpu";
                enableVision = false;
            }
            string arch = Machine.NativeArchitecture();
            if (arch == null)
                throw new InvalidOperationException("当前 Windows 架构没有可用运行器。请使用 x64 或 ARM64 Windows。");

            if (backendChoice != "auto" && backendChoice != "cpu" && backendChoice != "cuda")
                throw new ArgumentException("无法识别所选后端。");

            if (memory == null)
                memory = new HostMemory(Machine.FreeMemoryMiB(),
                    arch == "x64" && backendChoice != "cpu" ? Machine.NvidiaFreeMiB() : 0);
            string runtimes = Path.Combine(root, "runtimes");
            string models = Path.Combine(root, "models");
            List<ModelDescriptor> discovered = DiscoverModels(root);

            if (modelChoice != "auto")
            {
                ModelDescriptor desc = FindById(discovered, modelChoice);
                if (desc == null)
                {
                    switch (modelChoice)
                    {
                        case "1.7b":
                            desc = FindSlotDescriptor(discovered, "1.7b");
                            if (desc == null)
                            {
                                string missing = Path.Combine(models, "spark-1.7b.gguf");
                                throw new FileNotFoundException("盘内缺少所选模型 " + missing + "。", missing);
                            }
                            break;
                        case "4b":
                            desc = FindSlotDescriptor(discovered, "4b");
                            if (desc == null)
                            {
                                string missing = Path.Combine(models, "spark-4b.gguf");
                                throw new FileNotFoundException("盘内缺少所选模型 " + missing + "。", missing);
                            }
                            break;
                        case "9b":
                            desc = FindSlotDescriptor(discovered, "9b");
                            if (desc == null)
                            {
                                string missing = Path.Combine(models, "qwen-9b.gguf");
                                throw new FileNotFoundException("盘内缺少所选模型 " + missing + "。", missing);
                            }
                            break;
                        case "27b":
                            desc = FindSlotDescriptor(discovered, "27b");
                            if (desc == null)
                            {
                                string missing = Path.Combine(models, "qwen-27b.gguf");
                                throw new FileNotFoundException("盘内缺少所选模型 " + missing + "。", missing);
                            }
                            break;
                        case "35b":
                            if (arch != "x64")
                                throw new InvalidOperationException("35B 可选包（addon-35b）需要 x64 Windows。");
                            desc = ResolveLegacy35bOrDiagnose(models, discovered);
                            break;
                        default:
                            throw new ArgumentException("无法识别所选模型：" + modelChoice);
                    }
                }
                foreach (string part in ModelParts(desc))
                    if (!Present(part)) throw new FileNotFoundException("所选模型缺件或为空。" + part, part);
                if (desc.Is35bMoe && arch != "x64")
                    throw new InvalidOperationException(desc.Family + " 35B 可选包（addon-35b）需要 x64 Windows。");

                string cpuPreferred;
                string cudaPreferred;
                string cpu = backendChoice == "cuda" ? null :
                    ResolveRuntime(runtimes, arch, false, desc.RequiredMinLlamaBuild, out cpuPreferred);
                string cuda = arch == "x64" && backendChoice != "cpu"
                    ? ResolveRuntime(runtimes, arch, true, desc.RequiredMinLlamaBuild, out cudaPreferred)
                    : null;
                int freeVram = backendChoice == "cpu" ? 0 : memory.VramMiB;
                bool useCuda = backendChoice == "cuda" || (backendChoice == "auto" && arch == "x64" && cuda != null && freeVram > 0);
                if (useCuda && arch != "x64")
                    throw new InvalidOperationException("CUDA 入口需要 x64 Windows 和 NVIDIA 显卡。请改选 CPU。");

                string runtime = useCuda ? cuda : cpu;
                if (runtime == null)
                {
                    if (desc.RequiredMinLlamaBuild >= Qwen4MinLlamaBuild)
                    {
                        string expected = useCuda
                            ? Path.Combine(runtimes, "windows-x64-llama-b13267-cuda", "llama-server.exe")
                            : Path.Combine(runtimes, "windows-x64-llama-b13267-cpu", "llama-server.exe");
                        throw new FileNotFoundException(
                            "缺少通过核验的 Qwen4 llama.cpp (≥ b" + desc.RequiredMinLlamaBuild + ") 运行器。请核对收据中的 build、主程序和配套文件的正整数 bytes、小写 sha256 及必填的 companion_files 清单。" +
                            Environment.NewLine + expected, expected);
                    }
                    string fallbackExpected = useCuda
                        ? Path.Combine(runtimes, "windows-x64-cuda", "llama-server.exe")
                        : Path.Combine(runtimes, "windows-" + arch + "-cpu", "llama-server.exe");
                    throw new FileNotFoundException("盘内缺少所选运行器 " + fallbackExpected + "。", fallbackExpected);
                }

                string projector = null;
                if (desc.SupportsVision && enableVision)
                {
                    if (desc.ProjectorPath != null)
                    {
                        projector = desc.ProjectorPath;
                    }
                    else
                    {
                        throw new FileNotFoundException(
                            "盘内缺少所选视觉组件 " + desc.ExpectedProjectorPath + "。可取消图片选项后重试。",
                            desc.ExpectedProjectorPath);
                    }
                }
                ulong freeRam = CheckCpuMemory(useCuda, memory.RamMiB);
                EffectiveRuntimeConfig eff = ComputeEffectiveConfig(desc, useCuda, codingMode, freeRam, freeVram);
                string label = cpuOnly ? "CPU 保底 1.7B" : desc.DisplayName;
                int gpuLayers = useCuda && (desc.Slot == "9b" || desc.Slot == "27b") ? 12 : -1;
                bool cpuProjector = projector != null;
                return new LaunchProfile(label, runtime, desc, projector, useCuda, gpuLayers, cpuProjector, codingMode, eff);
            }

            // Manual choices remain visible with their diagnostics. Only verified
            // primary files without a carry-only flag qualify for recommendation.
            discovered.RemoveAll(d => d.CarryOnly || d.FileProblem != null || d.Preferences.Warning != null);
            if (discovered.Count == 0)
                throw new FileNotFoundException("没有可自动推荐的完整模型。请检查盘内文件或手动选择仅随盘携带的模型。");
            string autoCpuPref;
            string autoCudaPref;
            string autoCpu = ResolveRuntime(runtimes, arch, false, 0, out autoCpuPref);
            string autoCuda = arch == "x64" ? ResolveRuntime(runtimes, arch, true, 0, out autoCudaPref) : null;
            ModelDescriptor small = FindSlotDescriptor(discovered, "1.7b");
            ModelDescriptor standard = FindSlotDescriptor(discovered, "4b");
            ModelDescriptor qwen = FindSlotDescriptor(discovered, "9b");
            ModelDescriptor large = FindSlotDescriptor(discovered, "27b");

            if (backendChoice != "cpu" && arch == "x64" && autoCuda != null)
            {
                int free = memory.VramMiB;
                if (free >= 22528 && large != null)
                    return GpuProfile("强机 27B", autoCuda, large, free >= 23552, codingMode, memory);
                if (free >= 6144 && qwen != null)
                    return GpuProfile("增强 9B", autoCuda, qwen, free >= 7168, codingMode, memory);
                if (free >= 4480 && standard != null)
                    return GpuProfile("标准 4B", autoCuda, standard, standard.SupportsVision && free >= 5120, codingMode, memory);
                if (free >= 2560 && small != null)
                    return GpuProfile("轻量 1.7B", autoCuda, small, false, codingMode, memory);
            }

            if (backendChoice == "cuda")
                throw new InvalidOperationException("未找到适合当前可用显存的 CUDA 档位。可手选已备齐的模型，或点击「CPU 保底」。");

            if (autoCpu == null)
                throw new FileNotFoundException("盘内缺少 Windows " + arch + " CPU 运行器。请重新复制完整的 KE 文件夹。");

            ulong freeRamAuto = CheckCpuMemory(false, memory.RamMiB);
            if (freeRamAuto >= 6656 && standard != null)
            {
                EffectiveRuntimeConfig eff = ComputeEffectiveConfig(standard, false, codingMode, freeRamAuto, 0);
                return new LaunchProfile("标准 4B · " + standard.Family, autoCpu, standard, null, false, -1, false, codingMode, eff);
            }
            if (small != null)
            {
                EffectiveRuntimeConfig eff = ComputeEffectiveConfig(small, false, codingMode, freeRamAuto, 0);
                return new LaunchProfile("轻量 1.7B", autoCpu, small, null, false, -1, false, codingMode, eff);
            }
            throw new FileNotFoundException("盘内缺少轻量模型 models/spark-1.7b.gguf。请重新复制完整的 KE 文件夹。");
        }

        private static ulong CheckCpuMemory(bool useCuda, ulong freeRam)
        {
            if (!useCuda && freeRam > 0 && freeRam < 2304)
                throw new InvalidOperationException("可用内存不足。请关闭暂时不用的程序，然后重试。");
            return freeRam;
        }

        private static LaunchProfile GpuProfile(string label, string runtime, ModelDescriptor desc,
            bool enableVision, bool codingMode, HostMemory memory)
        {
            string projector = (enableVision && desc.SupportsVision && desc.ProjectorProblem == null) ? desc.ProjectorPath : null;
            EffectiveRuntimeConfig eff = ComputeEffectiveConfig(desc, true, codingMode, memory.RamMiB, memory.VramMiB);
            return new LaunchProfile(label, runtime, desc, projector, true, -1, false, codingMode, eff);
        }

        internal static bool IsRegularPath(string path, bool directory)
        {
            string fullPath = Path.GetFullPath(path);
            var parent = Directory.GetParent(fullPath);
            if (parent != null && !IsRegularPath(parent.FullName, true)) return false;
            var flags = File.GetAttributes(fullPath);
            return (flags & FileAttributes.ReparsePoint) == 0 &&
                ((flags & FileAttributes.Directory) != 0) == directory;
        }

        internal static long FileLength(string path)
        {
            try { return IsRegularPath(path, false) ? new FileInfo(path).Length : -1; }
            catch (IOException) { return -1; }
            catch (UnauthorizedAccessException) { return -1; }
        }

        private static bool Present(string path)
        {
            return FileLength(path) > 0;
        }

        private static bool ModelPartsPresent(ModelDescriptor model)
        {
            foreach (string part in ModelParts(model))
                if (!Present(part)) return false;
            return true;
        }
    }

    internal sealed class HostMemory
    {
        internal readonly ulong RamMiB;
        internal readonly int VramMiB;

        internal HostMemory(ulong ramMiB, int vramMiB)
        {
            RamMiB = ramMiB;
            VramMiB = vramMiB;
        }
    }

    internal static class Machine
    {
        internal static string NativeArchitecture()
        {
            try
            {
                ushort processMachine;
                ushort nativeMachine;
                if (IsWow64Process2(GetCurrentProcess(), out processMachine, out nativeMachine))
                    return nativeMachine == 0xaa64 ? "arm64" : nativeMachine == 0x8664 ? "x64" : null;
            }
            catch (EntryPointNotFoundException) { }

            string arch = Environment.GetEnvironmentVariable("PROCESSOR_ARCHITEW6432") ??
                Environment.GetEnvironmentVariable("PROCESSOR_ARCHITECTURE");
            if (String.Equals(arch, "ARM64", StringComparison.OrdinalIgnoreCase)) return "arm64";
            return String.Equals(arch, "AMD64", StringComparison.OrdinalIgnoreCase) ? "x64" : null;
        }

        internal static ulong FreeMemoryMiB()
        {
            var status = new MemoryStatus { Length = (uint)Marshal.SizeOf(typeof(MemoryStatus)) };
            return GlobalMemoryStatusEx(ref status) ? status.AvailablePhysical / (1024 * 1024) : 0;
        }

        internal static int NvidiaFreeMiB()
        {
            string exe = Path.Combine(Environment.SystemDirectory, "nvidia-smi.exe");
            if (!File.Exists(exe)) return 0;
            try
            {
                using (var probe = Process.Start(new ProcessStartInfo(exe,
                    "--query-gpu=memory.free --format=csv,noheader,nounits")
                {
                    UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true
                }))
                {
                    Task<string> output = probe.StandardOutput.ReadToEndAsync();
                    if (!probe.WaitForExit(2000))
                    {
                        probe.Kill();
                        return 0;
                    }
                    if (probe.ExitCode != 0 || !output.Wait(250)) return 0;
                    int largest = 0;
                    foreach (string line in output.Result.Split('\n'))
                    {
                        int value;
                        if (Int32.TryParse(line.Trim(), NumberStyles.None, CultureInfo.InvariantCulture, out value))
                            largest = Math.Max(largest, value);
                    }
                    return largest;
                }
            }
            catch (Win32Exception) { return 0; }
            catch (InvalidOperationException) { return 0; }
            catch (AggregateException) { return 0; }
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct MemoryStatus
        {
            internal uint Length, Load;
            internal ulong TotalPhysical, AvailablePhysical, TotalPage, AvailablePage;
            internal ulong TotalVirtual, AvailableVirtual, AvailableExtendedVirtual;
        }

        [DllImport("kernel32.dll")]
        private static extern IntPtr GetCurrentProcess();

        [DllImport("kernel32.dll")]
        [return: MarshalAs(UnmanagedType.Bool)]
        private static extern bool IsWow64Process2(IntPtr process, out ushort processMachine, out ushort nativeMachine);

        [DllImport("kernel32.dll")]
        [return: MarshalAs(UnmanagedType.Bool)]
        private static extern bool GlobalMemoryStatusEx(ref MemoryStatus buffer);
    }

    internal sealed class ServerRun : IDisposable
    {
        private readonly Process process;
        private readonly int port;
        private readonly object stopLock = new object();
        private readonly object stopTaskLock = new object();
        private Task<StopResult> stopTask;
        private readonly Queue<string> tail = new Queue<string>();
        private readonly string details;
        private StreamWriter log;
        private string logPath;
        private string logError;
        private long readyMilliseconds;
        private int processId;
        private bool handleDisposed;
        private StopResult lastStopResult;

        private ServerRun(Process process, int port, LaunchProfile profile, string arguments)
        {
            this.process = process;
            this.port = port;
            ModelLabel = Path.GetFileNameWithoutExtension(profile.Model);
            string endpoint = "http://127.0.0.1:" + port.ToString(CultureInfo.InvariantCulture) + "/";
            EffectiveConfig = profile.EffectiveConfig.WithEndpoint(endpoint);
            details = "运行器 " + profile.Runtime + Environment.NewLine +
                "模型 " + profile.Model + Environment.NewLine +
                "视觉组件 " + (profile.Projector ?? "未启用") + Environment.NewLine +
                "上下文 " + EffectiveConfig.ContextSize + " token" +
                (String.IsNullOrEmpty(EffectiveConfig.KvQuant) ? "" : " · KV " + EffectiveConfig.KvQuant) + Environment.NewLine +
                "启动参数 " + arguments;
            try
            {
                string directory = LogDirectory(profile);
                Directory.CreateDirectory(directory);
                logPath = Path.Combine(directory, "llama-" + DateTime.UtcNow.ToString("yyyyMMdd-HHmmss-fff",
                    CultureInfo.InvariantCulture) + "-" + Guid.NewGuid().ToString("N").Substring(0, 8) + ".log");
                log = new StreamWriter(new FileStream(logPath, FileMode.CreateNew, FileAccess.Write, FileShare.Read),
                    new UTF8Encoding(false));
                log.AutoFlush = true;
                WriteLog(details);
            }
            catch (IOException error) { logError = error.Message; CloseLog(); }
            catch (UnauthorizedAccessException error) { logError = error.Message; CloseLog(); }
        }

        internal static string LogDirectory(LaunchProfile profile)
        {
            string runtimeDir = Path.GetDirectoryName(profile.Runtime);
            return Path.Combine(Path.GetDirectoryName(Path.GetDirectoryName(runtimeDir)), "logs");
        }

        internal string ModelLabel { get; private set; }
        internal EffectiveRuntimeConfig EffectiveConfig { get; private set; }
        internal string Url { get { return EffectiveConfig.ModelEndpoint; } }
        internal StopResult LastStopResult { get { lock (stopLock) { return lastStopResult; } } }
        internal bool HasExited
        {
            get
            {
                lock (stopLock)
                {
                    if (handleDisposed) return true;
                    try { return process.HasExited; }
                    catch (InvalidOperationException) { return true; }
                }
            }
        }
        internal string Details
        {
            get
            {
                return details + Environment.NewLine + Url + Environment.NewLine +
                    (logError == null ? "日志 " + logPath : "日志写入失败 " + logError) +
                    (readyMilliseconds > 0 ? Environment.NewLine + "加载耗时 " +
                        (readyMilliseconds / 1000.0).ToString("F2", CultureInfo.InvariantCulture) + " 秒" : "");
            }
        }

        internal static ServerRun Start(LaunchProfile profile)
        {
            Bundle.CheckModelSizes(profile, Bundle.FileLength);
            Bundle.RequireRuntime(profile);
            int port = AvailablePort();
            string args = BuildArguments(profile, port);
            var info = new ProcessStartInfo(profile.Runtime, args)
            {
                WorkingDirectory = Path.GetDirectoryName(profile.Runtime), UseShellExecute = false,
                CreateNoWindow = true, RedirectStandardError = true, RedirectStandardOutput = true,
                StandardErrorEncoding = Encoding.UTF8, StandardOutputEncoding = Encoding.UTF8
            };
            var inheritedOptions = new List<string>();
            foreach (DictionaryEntry entry in info.EnvironmentVariables)
            {
                string key = (string)entry.Key;
                if (key.StartsWith("LLAMA_ARG_", StringComparison.OrdinalIgnoreCase)) inheritedOptions.Add(key);
            }
            foreach (string key in inheritedOptions) info.EnvironmentVariables.Remove(key);

            var process = new Process { StartInfo = info };
            var run = new ServerRun(process, port, profile, args);
            process.OutputDataReceived += run.OnOutput;
            process.ErrorDataReceived += run.OnOutput;
            try
            {
                if (!process.Start()) throw new InvalidOperationException("无法启动盘内运行器。");
                run.processId = process.Id;
                run.WriteLog("PID " + process.Id);
                process.BeginOutputReadLine();
                process.BeginErrorReadLine();
                return run;
            }
            catch (Exception error)
            {
                run.WriteLog("启动失败 " + error.Message);
                string failureDetails = run.Details;
                run.Dispose();
                throw new InvalidOperationException(error.Message + Environment.NewLine + failureDetails, error);
            }
        }

        internal static string BuildArguments(LaunchProfile profile, int port)
        {
            EffectiveRuntimeConfig cfg = profile.EffectiveConfig;
            string args = "--offline --host 127.0.0.1 --port " + port.ToString(CultureInfo.InvariantCulture) +
                " -m " + QuotePath(profile.Model) + " --ctx-size " +
                cfg.ContextSize.ToString(CultureInfo.InvariantCulture) + " -np 1";
            if (!profile.Cuda) args += " -ngl 0";
            else if (profile.GpuLayers >= 0) args += " -ngl " + profile.GpuLayers.ToString(CultureInfo.InvariantCulture);
            string modelName = Path.GetFileName(profile.Model);
            bool is35bMoe = (profile.Descriptor != null && profile.Descriptor.Is35bMoe)
                || modelName.StartsWith("Qwen4-35B-A3B-", StringComparison.Ordinal)
                || modelName.StartsWith("Qwen3.5-35B-A3B-", StringComparison.Ordinal);
            bool isSpark = (profile.Descriptor != null && profile.Descriptor.IsSpark)
                || modelName.StartsWith("spark-", StringComparison.OrdinalIgnoreCase);
            if (isSpark || is35bMoe)
                args += " --reasoning off";
            if (is35bMoe)
            {
                args += " --load-mode mmap --lazy-mode on --no-repack --no-warmup";
                if (profile.Cuda) args += " --fit on";
            }
            if (profile.Projector == null && (is35bMoe || profile.Descriptor.SupportsVision ||
                profile.Descriptor.Id == "qwen35-9b-ud-q4kxl")) args += " --no-mmproj";
            if (profile.Projector != null)
            {
                args += " --mmproj " + QuotePath(profile.Projector);
                if (profile.CpuProjector) args += " --no-mmproj-offload";
            }
            if (!String.IsNullOrEmpty(cfg.KvQuant))
                args += " -ctk " + cfg.CacheTypeK + " -ctv " + cfg.CacheTypeV;
            return args;
        }

        private static string QuotePath(string path)
        {
            return "\"" + path + "\"";
        }

        internal static int AvailablePort()
        {
            var socket = new TcpListener(IPAddress.Loopback, 0);
            try
            {
                socket.Start();
                return ((IPEndPoint)socket.LocalEndpoint).Port;
            }
            finally { socket.Stop(); }
        }

        internal void WaitUntilReady(CancellationToken token)
        {
            WaitUntilReady(token, TimeSpan.FromMinutes(8));
        }

        internal void WaitUntilReady(CancellationToken token, TimeSpan timeout)
        {
            var elapsed = Stopwatch.StartNew();
            while (elapsed.Elapsed < timeout)
            {
                token.ThrowIfCancellationRequested();
                if (process.HasExited)
                {
                    throw new InvalidOperationException("本地运行器提前退出，退出码 " + process.ExitCode + "。");
                }
                if (OwnsListener(process.Id, port) && Healthy() && !process.HasExited && OwnsListener(process.Id, port))
                {
                    readyMilliseconds = elapsed.ElapsedMilliseconds;
                    WriteLog("服务就绪，加载耗时毫秒 " + readyMilliseconds);
                    return;
                }
                token.WaitHandle.WaitOne(250);
            }
            throw new TimeoutException("模型启动达到八分钟时限。请检查移动盘，或改用较小的 CPU 保底模型。");
        }

        internal void RecordClickToReady(TimeSpan elapsed)
        {
            WriteLog("点击到就绪耗时毫秒 " + (long)elapsed.TotalMilliseconds);
        }

        private bool Healthy()
        {
            var request = (HttpWebRequest)WebRequest.Create(Url + "health");
            request.Proxy = null;
            request.AllowAutoRedirect = false;
            request.Timeout = 900;
            request.ReadWriteTimeout = 900;
            try
            {
                using (var response = (HttpWebResponse)request.GetResponse())
                    return response.StatusCode == HttpStatusCode.OK;
            }
            catch (WebException e)
            {
                if (e.Response != null) e.Response.Close();
                return false;
            }
        }

        internal static bool OwnsListener(int pid, int port)
        {
            return OwnsListener(pid, port, false);
        }

        internal static bool OwnsListener(int pid, int port, bool allowAnyAddress)
        {
            const int IpV4 = 2;
            const int OwnerPidListener = 3;
            const uint InsufficientBuffer = 122;
            int length = 0;
            if (GetExtendedTcpTable(IntPtr.Zero, ref length, false, IpV4, OwnerPidListener, 0) != InsufficientBuffer)
                return false;

            IntPtr buffer = Marshal.AllocHGlobal(length);
            try
            {
                if (GetExtendedTcpTable(buffer, ref length, false, IpV4, OwnerPidListener, 0) != 0) return false;
                int count = Marshal.ReadInt32(buffer);
                for (int row = 0; row < count; row++)
                {
                    int offset = 4 + row * 24;
                    int address = Marshal.ReadInt32(buffer, offset + 4);
                    int networkPort = Marshal.ReadInt32(buffer, offset + 8);
                    int localPort = ((networkPort & 255) << 8) | ((networkPort >> 8) & 255);
                    bool addressMatch = address == 0x0100007f || (allowAnyAddress && address == 0);
                    if (addressMatch && localPort == port && Marshal.ReadInt32(buffer, offset + 20) == pid)
                        return true;
                }
                return false;
            }
            finally { Marshal.FreeHGlobal(buffer); }
        }

        [DllImport("iphlpapi.dll")]
        private static extern uint GetExtendedTcpTable(IntPtr table, ref int size, bool order,
            int family, int tableClass, uint reserved);

        private void OnOutput(object sender, DataReceivedEventArgs args)
        {
            if (String.IsNullOrWhiteSpace(args.Data)) return;
            string line = args.Data.Length > 600 ? args.Data.Substring(0, 600) : args.Data;
            lock (tail)
            {
                if (tail.Count >= 12) tail.Dequeue();
                tail.Enqueue(line);
                WriteLog(args.Data);
            }
        }

        private void WriteLog(string message)
        {
            lock (tail)
            {
                if (log == null) return;
                try { log.WriteLine(DateTime.UtcNow.ToString("O", CultureInfo.InvariantCulture) + " " + message); }
                catch (IOException error)
                {
                    logError = error.Message;
                    CloseLog();
                }
            }
        }

        private void CloseLog()
        {
            StreamWriter writer = log;
            log = null;
            if (writer == null) return;
            try { writer.Dispose(); }
            catch (IOException error) { logError = error.Message; }
        }

        internal string Tail()
        {
            lock (tail) { return String.Join(Environment.NewLine, tail); }
        }

        internal Task<StopResult> StopAsync()
        {
            // The synchronous worker holds stopLock while waiting on the OS. Keep
            // the UI's task lookup independent from that potentially long wait.
            lock (stopTaskLock)
            {
                if (stopTask == null || stopTask.IsCompleted) stopTask = Task.Run(() => Stop());
                return stopTask;
            }
        }

        internal StopResult Stop()
        {
            return Stop(2000, true);
        }

        internal StopResult Stop(int waitTimeoutMs, bool killProcess)
        {
            lock (stopLock)
            {
                if (handleDisposed)
                {
                    return lastStopResult ?? new StopResult(true, false, processId, "llama-server", "助手已退出。");
                }
                bool exited = false;
                bool timedOut = false;
                string diag = null;
                try
                {
                    if (process.HasExited)
                    {
                        exited = true;
                        diag = "助手已退出（PID " + processId + "）。";
                    }
                    else
                    {
                        try
                        {
                            process.Refresh();
                            WriteLog("停止助手，进程内存峰值字节 " + process.PeakWorkingSet64);
                        }
                        catch (Win32Exception error) { WriteLog("读取进程内存峰值时系统报告 " + error.Message); }
                        if (killProcess) process.Kill();
                        exited = process.WaitForExit(waitTimeoutMs);
                        if (!exited && !process.HasExited)
                        {
                            timedOut = true;
                            diag = "停止助手超时，进程仍未确认退出（PID " + processId + "）。";
                            WriteLog(diag);
                        }
                        else
                        {
                            exited = true;
                            diag = "助手已确认退出（PID " + processId + "）。";
                            WriteLog(diag);
                        }
                    }
                }
                catch (InvalidOperationException error)
                {
                    try { exited = processId == 0 || process.HasExited; }
                    catch (InvalidOperationException) { exited = false; }
                    catch (Win32Exception) { exited = false; }
                    diag = (exited ? "助手已退出" : "助手未确认退出") + "（PID " + processId + "）。" + error.Message;
                }
                catch (Win32Exception error)
                {
                    diag = "停止助手时系统报告错误（PID " + processId + "）：" + error.Message;
                    WriteLog(diag);
                }

                lastStopResult = new StopResult(exited, timedOut, processId, "llama-server", diag);
                if (exited)
                {
                    process.Dispose();
                    handleDisposed = true;
                    lock (tail) { CloseLog(); }
                }
                return lastStopResult;
            }
        }

        public void Dispose()
        {
            // Never drop the only owned process handle when termination failed.
            Stop();
        }
    }
}
