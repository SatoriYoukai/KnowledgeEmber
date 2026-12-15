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

    internal sealed class LauncherWindow : Form
    {
        private readonly string root;
        private readonly Label status;
        private readonly TextBox diagnostics;
        private readonly Button start;
        private readonly Button cpu;
        private readonly Button stop;
        private readonly Button library;
        private readonly Button codingWorkbench;
        private readonly Button codexCli;
        private readonly Button transcribe;
        private readonly Label toolStatus;
        private readonly ProgressBar loadingProgress;
        private readonly ToolServices tools;
        private readonly ComboBox modelChoice;
        private readonly ComboBox backendChoice;
        private readonly CheckBox vision;
        private readonly CheckBox codingMode;
        private readonly FlowLayoutPanel advanced;
        private readonly System.Windows.Forms.Timer monitor;
        private CancellationTokenSource pending;
        private CancellationTokenSource libraryPending;
        private CancellationTokenSource transcriptionPending;
        private Stopwatch loading;
        private string loadingLabel;
        private ServerRun server;
        private bool ready;
        private bool closing;

        internal LauncherWindow(string root)
        {
            this.root = root;
            tools = new ToolServices(root);
            Text = "智识火种 · Knowledge Ember";
            Font = new Font("Microsoft YaHei UI", 10F);
            AutoScaleMode = AutoScaleMode.Dpi;
            StartPosition = FormStartPosition.CenterScreen;
            ClientSize = new Size(800, 580);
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
            codingWorkbench = MakeButton("编程工作台", false);
            codexCli = MakeButton("Codex 终端", false);
            transcribe = MakeButton("转写录音", false);
            stop = MakeButton("停止助手", false);
            actions.Controls.AddRange(new Control[] { guide, start, cpu, stop, library, codingWorkbench, codexCli, transcribe });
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
            modelChoice = MakeChoice(new[] { "自动", "1.7B", "4B", "9B", "27B", "Qwen4 35B-A3B（试用）" });
            modelChoice.Width = 210;
            backendChoice = MakeChoice(new[] { "自动", "CPU", "CUDA" });
            vision = new CheckBox
            {
                Text = "启用图片（9B / 27B / 35B）", AutoSize = true, Checked = true,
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
            modelChoice.SelectedIndexChanged += delegate
            {
                vision.Enabled = modelChoice.SelectedIndex >= 3;
            };

            status = MakeLabel("点击「开始使用」，KE 会选择合适的模型。", Font, 12, 9);
            status.MaximumSize = new Size(630, 0);
            layout.Controls.Add(status, 0, 5);
            loadingProgress = new ProgressBar
            {
                Dock = DockStyle.Top, Height = 8, Style = ProgressBarStyle.Marquee,
                MarqueeAnimationSpeed = 30, Visible = false, Margin = new Padding(0, 0, 0, 8)
            };
            layout.Controls.Add(loadingProgress, 0, 6);
            toolStatus = MakeLabel("「查应急资料」直接打开盘内小册，无须启动助手或百科服务。", Font, 0, 7);
            toolStatus.MaximumSize = new Size(650, 0);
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
            codingWorkbench.Click += async delegate { await OpenCodingWorkbenchAsync(); };
            codexCli.Click += delegate { OpenCodexCli(); };
            transcribe.Click += async delegate { await TranscribeAsync(); };
            stop.Click += delegate { StopFromWindow(); };
            monitor = new System.Windows.Forms.Timer { Interval = 1000 };
            monitor.Tick += delegate { MonitorServer(); };
            monitor.Start();
            AcceptButton = start;
            RefreshButtons();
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
            start.Enabled = pending == null;
            start.Text = ready ? "打开聊天" : "开始使用";
            cpu.Enabled = pending == null && server == null;
            stop.Enabled = pending != null || server != null;
            advanced.Enabled = pending == null && server == null;
            loadingProgress.Visible = pending != null;
            library.Enabled = libraryPending == null;
            codingWorkbench.Enabled = libraryPending == null;
            transcribe.Text = transcriptionPending == null ? "转写录音" : "取消转写";
        }

        private async Task StartAsync(bool cpuOnly)
        {
            if (closing) return;
            if (ready && server != null)
            {
                OpenChat(server.Url);
                return;
            }
            if (pending != null || server != null) return;

            pending = new CancellationTokenSource();
            loading = Stopwatch.StartNew();
            var token = pending.Token;
            string model = new[] { "auto", "1.7b", "4b", "9b", "27b", "35b" }[modelChoice.SelectedIndex];
            string backend = new[] { "auto", "cpu", "cuda" }[backendChoice.SelectedIndex];
            bool enableVision = vision.Checked;
            bool useCodingMode = codingMode.Checked;
            loadingLabel = cpuOnly ? "正在启动 CPU 保底 1.7B" :
                (model == "auto" ? "正在自动选择模型" : "正在启动 " + model.ToUpperInvariant());
            RefreshButtons();
            status.Text = loadingLabel + "，正在检查设备和盘内文件…";
            diagnostics.Clear();
            try
            {
                LaunchProfile profile = await Task.Run(
                    () => Bundle.Choose(root, cpuOnly, model, backend, enableVision, useCodingMode), token);
                token.ThrowIfCancellationRequested();
                status.Text = "正在加载「" + profile.Label + "」，请保留这个窗口。";
                loadingLabel = "正在加载「" + profile.Label + "」";
                diagnostics.Text = profile.Description;
                server = ServerRun.Start(profile);
                ServerRun run = server;
                diagnostics.Text = profile.Description + Environment.NewLine + run.Details;
                TimeSpan remaining = TimeSpan.FromMinutes(8) - loading.Elapsed;
                if (remaining <= TimeSpan.Zero) throw new TimeoutException("启动达到八分钟时限。");
                await Task.Run(() => run.WaitUntilReady(token, remaining), token);
                token.ThrowIfCancellationRequested();
                ready = true;
                run.RecordClickToReady(loading.Elapsed);
                status.Text = "「" + profile.Label + "」已就绪。";
                diagnostics.Text = profile.Description + Environment.NewLine + run.Details + Environment.NewLine +
                    "点击到就绪 " + loading.Elapsed.TotalSeconds.ToString("F2", CultureInfo.InvariantCulture) + " 秒";
                OpenChat(run.Url);
            }
            catch (OperationCanceledException)
            {
                if (!closing) status.Text = "已停止启动。";
            }
            catch (Exception error)
            {
                if (!closing)
                {
                    status.Text = token.IsCancellationRequested ? "已停止启动。" :
                        (cpuOnly ? "助手启动失败。可查阅下方详情或打开应急资料。" :
                         "助手启动失败。可点击「CPU 保底」重试。");
                    diagnostics.Text = ErrorDetails(error.Message, server);
                }
            }
            finally
            {
                if (!ready || closing) EndServer();
                pending.Dispose();
                pending = null;
                loading = null;
                if (closing) Close();
                else RefreshButtons();
            }
        }

        private static string ErrorDetails(string message, ServerRun run)
        {
            return run == null ? message : message + Environment.NewLine + run.Details +
                Environment.NewLine + run.Tail();
        }

        private void StopFromWindow()
        {
            if (pending != null)
            {
                pending.Cancel();
                status.Text = "正在停止启动…";
                return;
            }
            EndServer();
            status.Text = "助手已停止。";
            diagnostics.Clear();
            RefreshButtons();
        }

        private void MonitorServer()
        {
            if (pending != null && loading != null && !closing)
            {
                if (!pending.IsCancellationRequested)
                    status.Text = loadingLabel + "，已等待 " + (int)loading.Elapsed.TotalSeconds + " 秒。" +
                        (loading.Elapsed.TotalSeconds >= 60 ? "首次加载可能需要数分钟，可点击「停止助手」。" : "");
                return;
            }
            if (!ready || server == null || !server.HasExited) return;
            diagnostics.Text = ErrorDetails("本地运行器已经退出。", server);
            EndServer();
            status.Text = "助手已退出。可重新开始，或点击「CPU 保底」。";
            RefreshButtons();
        }

        private void EndServer()
        {
            if (server != null)
            {
                server.Dispose();
                server = null;
            }
            ready = false;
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
            if (closing || libraryPending != null) return;
            libraryPending = new CancellationTokenSource();
            var token = libraryPending.Token;
            RefreshButtons();
            toolStatus.Text = "正在打开百科与工具… 等候时仍可点击「查应急资料」。";
            try
            {
                string url = await Task.Run(() => tools.OpenLibrary(token, null), token);
                token.ThrowIfCancellationRequested();
                // OpenLibrary leaves its final chat field empty until the LLM state is rechecked here.
                if (ready && server != null && !server.HasExited)
                    url += Uri.EscapeDataString(OwnedTool.LoopbackUrl(server.Url));
                toolStatus.Text = "离线资料已就绪。关闭 KE 窗口将停止资料服务。";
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
                if (closing) Close();
                else RefreshButtons();
            }
        }

        private async Task OpenCodingWorkbenchAsync()
        {
            if (closing || libraryPending != null) return;
            libraryPending = new CancellationTokenSource();
            var token = libraryPending.Token;
            RefreshButtons();
            toolStatus.Text = "正在打开本地编程工作台…";
            try
            {
                string chatUrl = ready && server != null && !server.HasExited ? server.Url : null;
                string url = await Task.Run(() => tools.OpenCodingWorkbench(token, chatUrl), token);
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
                if (closing) Close();
                else RefreshButtons();
            }
        }

        private void OpenCodexCli()
        {
            if (closing) return;
            if (!ready || server == null || server.HasExited)
            {
                toolStatus.Text = "请先点击「开始使用」启动本地模型，再打开 Codex 终端。";
                return;
            }
            try
            {
                using (Process launched = tools.LaunchCodexTerminal(server.Url, server.ModelLabel))
                {
                    toolStatus.Text = "已启动 Codex 终端，配置写入盘内 user\\codex-home。";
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
                        // Confirmation follows capture so it identifies an exact existing version.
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
                if (closing) Close();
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

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            base.OnFormClosing(e);
            if (e.Cancel) return;
            closing = true;
            if (pending != null || libraryPending != null || transcriptionPending != null)
            {
                e.Cancel = true;
                monitor.Stop();
                if (pending != null) pending.Cancel();
                if (libraryPending != null) libraryPending.Cancel();
                if (transcriptionPending != null) transcriptionPending.Cancel();
                status.Text = "正在停止 KE 服务并关闭窗口…";
                return;
            }
            monitor.Dispose();
            EndServer();
            tools.Dispose();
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

        internal LaunchProfile(string label, string runtime, string model, string projector, bool cuda)
            : this(label, runtime, model, projector, cuda, 4096, -1, false, false) { }

        internal LaunchProfile(string label, string runtime, string model, string projector, bool cuda,
            int context, int gpuLayers, bool cpuProjector)
            : this(label, runtime, model, projector, cuda, context, gpuLayers, cpuProjector, false) { }

        internal LaunchProfile(string label, string runtime, string model, string projector, bool cuda,
            int context, int gpuLayers, bool cpuProjector, bool codingMode)
        {
            Label = label;
            Runtime = runtime;
            Model = model;
            Projector = projector;
            Cuda = cuda;
            Context = context;
            GpuLayers = gpuLayers;
            CpuProjector = cpuProjector;
            CodingMode = codingMode;
        }

        internal string Description
        {
            get
            {
                return (Cuda ? "NVIDIA 加速" : "纯 CPU") + " · " +
                    (Projector == null ? "文字" : "文字和图片") + " · " + Context + " token 上下文" +
                    (Cuda && GpuLayers >= 0 ? " · GPU 层数 " + GpuLayers : "") +
                    (Projector != null && CpuProjector ? " · 视觉投影使用 CPU" : "") +
                    (CodingMode ? " · 编程增强" : "");
            }
        }
    }

    internal static class Bundle
    {
        private const string Qwen4Directory = "qwen4-35b-a3b";
        private const string Qwen4Shard = "Qwen4-35B-A3B-Q4_K_M-{0:00000}-of-00003.gguf";
        private const string Qwen4Projector = "mmproj-Qwen4-35B-A3B-Q8_0.gguf";

        private sealed class Asset
        {
            public string target { get; set; }
            public long bytes { get; set; }
        }

        private sealed class Catalog
        {
            public Asset[] assets { get; set; }
        }

        // Reject truncation and accidentally swapped parts before starting the runner.
        // Use the build-time catalogue, not a second unverified file on the copied disk.
        // Equal length never substitutes for the receiver's full SHA-256 verification.
        internal static void CheckQwen4Sizes(LaunchProfile profile, Func<string, long> length)
        {
            if (!Path.GetFileName(profile.Model).StartsWith("Qwen4-35B-A3B-", StringComparison.Ordinal))
                return;
            var sizes = new Dictionary<string, long>(StringComparer.Ordinal);
            using (Stream stream = typeof(Bundle).Assembly.GetManifestResourceStream("KnowledgeEmber.Assets"))
            {
                if (stream == null) throw new InvalidDataException("启动器缺少内置模型清单，请按制盘说明重新构建。");
                using (var reader = new StreamReader(stream, Encoding.UTF8))
                {
                    var parser = new System.Web.Script.Serialization.JavaScriptSerializer();
                    Catalog catalog = parser.Deserialize<Catalog>(reader.ReadToEnd());
                    string prefix = "models/" + Qwen4Directory + "/";
                    foreach (Asset row in catalog.assets)
                        if (row.target.StartsWith(prefix, StringComparison.Ordinal))
                            sizes.Add(row.target.Substring(prefix.Length), row.bytes);
                }
            }
            string folder = Path.GetDirectoryName(profile.Model);
            for (int i = 1; i <= (profile.Projector == null ? 3 : 4); ++i)
            {
                string name = i == 4 ? Qwen4Projector : String.Format(CultureInfo.InvariantCulture, Qwen4Shard, i);
                long expected;
                if (!sizes.TryGetValue(name, out expected) || expected < 1)
                    throw new InvalidDataException("启动器内置清单缺少 Qwen4 文件记录。" + Environment.NewLine + name);
                long actual = length(Path.Combine(folder, name));
                if (actual != expected)
                    throw new InvalidDataException(String.Format(CultureInfo.InvariantCulture,
                        "Qwen4 文件大小不符，已停止加载。{0}{1}{0}预期 {2} 字节，实际 {3} 字节。请用验盘器核对，或改选 CPU 保底。",
                        Environment.NewLine, name, expected, actual));
            }
        }

        // llama.cpp opens all three adjacent shards when given the first. Check them
        // here so that a partial copy is diagnosed before the server starts loading.
        private static string Qwen4Entry(string directory)
        {
            string entry = null;
            for (int i = 1; i <= 3; ++i)
            {
                string shard = Path.Combine(directory, String.Format(CultureInfo.InvariantCulture, Qwen4Shard, i));
                if (!Present(shard))
                    throw new FileNotFoundException("Qwen4 模型分片缺失或为空。请补齐同一目录下的三个分片。" +
                        Environment.NewLine + shard, shard);
                if (i == 1) entry = shard;
            }
            return entry;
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
            string backendChoice, bool enableVision, bool codingMode)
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

            string runtimes = Path.Combine(root, "runtimes");
            string models = Path.Combine(root, "models");
            string cpu = Path.Combine(runtimes, "windows-" + arch + "-cpu", "llama-server.exe");
            string cuda = Path.Combine(runtimes, "windows-x64-cuda", "llama-server.exe");
            string small = Path.Combine(models, "spark-1.7b.gguf");
            string standard = Path.Combine(models, "spark-4b.gguf");
            string qwen = Path.Combine(models, "qwen-9b.gguf");
            string large = Path.Combine(models, "qwen-27b.gguf");
            if (backendChoice != "auto" && backendChoice != "cpu" && backendChoice != "cuda")
                throw new ArgumentException("无法识别所选后端。");
            if (modelChoice != "auto")
            {
                // Keep this unbenchmarked profile out of auto-selection and never
                // try to load it with the older runtime used by the existing tiers.
                bool qwen4 = modelChoice == "35b";
                string selected;
                switch (modelChoice)
                {
                    case "1.7b": selected = small; break;
                    case "4b": selected = standard; break;
                    case "9b": selected = qwen; break;
                    case "27b": selected = large; break;
                    case "35b":
                        if (arch != "x64")
                            throw new InvalidOperationException("Qwen4 35B 试用档需要 x64 Windows。");
                        cpu = Path.Combine(runtimes, "qwen4-windows-x64-cpu", "llama-server.exe");
                        cuda = Path.Combine(runtimes, "qwen4-windows-x64-cuda", "llama-server.exe");
                        selected = Qwen4Entry(Path.Combine(models, Qwen4Directory));
                        break;
                    default: throw new ArgumentException("无法识别所选模型。");
                }
                bool useCuda = backendChoice == "cuda" ||
                    (backendChoice == "auto" && arch == "x64" && Present(cuda) && Machine.NvidiaFreeMiB() > 0);
                if (useCuda && arch != "x64")
                    throw new InvalidOperationException("CUDA 入口需要 x64 Windows 和 NVIDIA 显卡。请改选 CPU。");
                string runtime = useCuda ? cuda : cpu;
                if (!Present(runtime))
                    throw new FileNotFoundException("盘内缺少所选运行器 " + runtime + "。", runtime);
                if (!Present(selected))
                    throw new FileNotFoundException("盘内缺少所选模型 " + selected + "。");
                bool qwenModel = selected == qwen || selected == large || qwen4;
                string projector = null;
                if (qwenModel && enableVision)
                {
                    projector = qwen4 ? Path.Combine(models, Qwen4Directory, Qwen4Projector) :
                        Path.Combine(models, Path.GetFileNameWithoutExtension(selected) + "-mmproj.gguf");
                    if (!Present(projector))
                        throw new FileNotFoundException("盘内缺少所选视觉组件 " + projector + "。可取消图片选项后重试。", projector);
                }
                CheckCpuMemory(useCuda);
                string label = cpuOnly ? "CPU 保底 1.7B" :
                    (qwen4 ? "Qwen4 35B-A3B（试用）" : "手选 " + modelChoice.ToUpperInvariant());
                int manualContext = codingMode
                    ? (useCuda && qwenModel ? 12288 : 16384)
                    : (qwenModel ? 2048 : 4096);
                // The b13267 runner can size GPU offload for the available VRAM.
                // A fixed number of layers from the older models is not comparable for this MoE.
                return new LaunchProfile(label, runtime, selected, projector,
                    useCuda, manualContext, useCuda && qwenModel && !qwen4 ? 12 : -1, qwenModel, codingMode);
            }
            if (backendChoice != "cpu" && arch == "x64" && Present(cuda))
            {
                int free = Machine.NvidiaFreeMiB();
                if (free >= 22528 && Present(large))
                    return GpuProfile("强机 27B", cuda, large, free >= 23552,
                        codingMode ? (free >= 24576 ? 16384 : 12288) : 4096, codingMode);
                if (free >= 6144 && Present(qwen))
                    return GpuProfile("增强 9B", cuda, qwen, free >= 7168,
                        codingMode ? (free >= 8192 ? 16384 : 12288) : 4096, codingMode);
                if (free >= 4480 && Present(standard))
                    return GpuProfile("标准 4B", cuda, standard, false, codingMode ? 16384 : 4096, codingMode);
                if (free >= 2560 && Present(small))
                    return GpuProfile("轻量 1.7B", cuda, small, false, codingMode ? 16384 : 4096, codingMode);
            }

            if (backendChoice == "cuda")
                throw new InvalidOperationException("未找到适合当前可用显存的 CUDA 档位。可手选已备齐的模型，或点击「CPU 保底」。");

            if (!Present(cpu))
                throw new FileNotFoundException("盘内缺少 Windows " + arch + " CPU 运行器。请重新复制完整的 KE 文件夹。");

            ulong freeRam = CheckCpuMemory(false);
            int cpuContext = codingMode ? 16384 : 4096;
            if (freeRam >= 6656 && Present(standard))
                return new LaunchProfile("标准 4B", cpu, standard, null, false, cpuContext, -1, false, codingMode);
            if (Present(small))
                return new LaunchProfile("轻量 1.7B", cpu, small, null, false, cpuContext, -1, false, codingMode);
            throw new FileNotFoundException("盘内缺少轻量模型 models/spark-1.7b.gguf。请重新复制完整的 KE 文件夹。");
        }

        private static ulong CheckCpuMemory(bool useCuda)
        {
            ulong freeRam = Machine.FreeMemoryMiB();
            if (!useCuda && freeRam > 0 && freeRam < 2304)
                throw new InvalidOperationException("可用内存不足。请关闭暂时不用的程序，然后重试。");
            return freeRam;
        }

        private static LaunchProfile GpuProfile(string label, string runtime, string model, bool enableVision,
            int context, bool codingMode)
        {
            string projector = Path.Combine(Path.GetDirectoryName(model), Path.GetFileNameWithoutExtension(model) + "-mmproj.gguf");
            return new LaunchProfile(label, runtime, model, enableVision && Present(projector) ? projector : null,
                true, context, -1, false, codingMode);
        }

        private static bool Present(string path)
        {
            var file = new FileInfo(path);
            return file.Exists && file.Length > 0;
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
        private readonly Queue<string> tail = new Queue<string>();
        private readonly string details;
        private StreamWriter log;
        private string logPath;
        private string logError;
        private long readyMilliseconds;
        private int disposed;

        private ServerRun(Process process, int port, LaunchProfile profile, string arguments)
        {
            this.process = process;
            this.port = port;
            ModelLabel = Path.GetFileNameWithoutExtension(profile.Model);
            details = "运行器 " + profile.Runtime + Environment.NewLine +
                "模型 " + profile.Model + Environment.NewLine +
                "视觉组件 " + (profile.Projector ?? "未启用") + Environment.NewLine +
                "启动参数 " + arguments;
            try
            {
                // Runtimes have a fixed layout. Models may live in nested shard directories.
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
        internal string Url { get { return "http://127.0.0.1:" + port.ToString(CultureInfo.InvariantCulture) + "/"; } }
        internal bool HasExited { get { return process.HasExited; } }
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
            Bundle.CheckQwen4Sizes(profile, path => new FileInfo(path).Length);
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
            string args = "--offline --host 127.0.0.1 --port " + port.ToString(CultureInfo.InvariantCulture) +
                " -m " + QuotePath(profile.Model) + " -c " +
                profile.Context.ToString(CultureInfo.InvariantCulture) + " -np 1";
            if (!profile.Cuda) args += " -ngl 0";
            else if (profile.GpuLayers >= 0) args += " -ngl " + profile.GpuLayers.ToString(CultureInfo.InvariantCulture);
            string modelName = Path.GetFileName(profile.Model);
            bool qwen4 = modelName.StartsWith("Qwen4-35B-A3B-", StringComparison.Ordinal);
            if (modelName.StartsWith("spark-", StringComparison.Ordinal) || qwen4)
                args += " --reasoning off";
            if (qwen4)
            {
                args += " --load-mode mmap --lazy-mode on --no-repack --no-warmup";
                if (profile.Cuda) args += " --fit on";
                if (profile.Projector == null) args += " --no-mmproj";
            }
            if (profile.Projector != null)
            {
                args += " --mmproj " + QuotePath(profile.Projector);
                if (profile.CpuProjector) args += " --no-mmproj-offload";
            }
            if (profile.CodingMode)
                args += " -ctk q8_0 -ctv q8_0";
            return args;
        }

        private static string QuotePath(string path)
        {
            // Windows file names cannot contain quotes. These paths name files, so they end without a backslash.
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
                    process.WaitForExit();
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
                    if (address == 0x0100007f && localPort == port && Marshal.ReadInt32(buffer, offset + 20) == pid)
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

        public void Dispose()
        {
            if (Interlocked.Exchange(ref disposed, 1) != 0) return;
            try
            {
                if (!process.HasExited)
                {
                    try
                    {
                        process.Refresh();
                        WriteLog("停止助手，进程内存峰值字节 " + process.PeakWorkingSet64);
                    }
                    catch (Win32Exception error) { WriteLog("读取进程内存峰值时系统报告 " + error.Message); }
                    process.Kill();
                    process.WaitForExit(2000);
                }
            }
            catch (InvalidOperationException) { }
            catch (Win32Exception error) { WriteLog("停止助手时系统报告 " + error.Message); }
            finally
            {
                process.Dispose();
                lock (tail) { CloseLog(); }
            }
        }
    }
}
