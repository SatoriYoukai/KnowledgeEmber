using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace KnowledgeEmber
{
    internal sealed class ToolServices : IDisposable
    {
        private readonly string root;
        private OwnedTool web;
        private OwnedTool wiki;

        internal ToolServices(string root)
        {
            this.root = Path.GetFullPath(root);
        }

        internal string LibraryDiagnostics { get; private set; }
        internal string TranscriptionDiagnostics { get; private set; }

        // This entry must stay independent of web, wiki, model loading and writable storage.
        internal string StaticGuidePath()
        {
            foreach (string path in new[] { Path.Combine(root, "core", "index.html"), Path.Combine(root, "guide.html") })
            {
                try
                {
                    var file = new FileInfo(path);
                    if (file.Exists && file.Length > 0) return path;
                }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
            return null;
        }

        internal string OpenLibrary(CancellationToken token, string chatUrl)
        {
            EnsureWeb(token);

            string warning = null;
            try { EnsureWiki(token); }
            catch (OperationCanceledException) { throw; }
            catch (Exception error) { warning = "维基启动失败 " + error.Message; }
            token.ThrowIfCancellationRequested();
            LibraryDiagnostics = web.Details + Environment.NewLine +
                (wiki == null ? warning : wiki.Details);
            string wikiUrl = wiki != null && !wiki.HasExited ? wiki.Url : null;
            return LibraryUrl(web.Url, wikiUrl, chatUrl);
        }

        internal string OpenCodingWorkbench(CancellationToken token, string chatUrl)
        {
            EnsureWeb(token);
            token.ThrowIfCancellationRequested();
            LibraryDiagnostics = web.Details;
            return CodingUrl(web.Url, chatUrl);
        }

        private void EnsureWeb(CancellationToken token)
        {
            token.ThrowIfCancellationRequested();
            if (web != null && web.HasExited)
            {
                web.Dispose();
                web = null;
            }
            if (web == null)
            {
                string exe = Path.Combine(root, "runtimes", "windows-x64-ke-web", "ke-web.exe");
                var starting = OwnedTool.Start(root, "ke-web", exe,
                    "--root " + OwnedTool.QuotePath(root) + " --watch-stdin", true);
                try
                {
                    starting.WaitForWebReady(token);
                    web = starting;
                }
                catch { starting.Dispose(); throw; }
            }
        }

        private void EnsureWiki(CancellationToken token)
        {
            if (wiki != null && wiki.HasExited)
            {
                wiki.Dispose();
                wiki = null;
            }
            if (wiki != null) return;
            string exe = Path.Combine(root, "runtimes", "windows-x64-kiwix", "kiwix-serve.exe");
            string zim = Path.Combine(root, "resources", "wiki", "wikipedia_zh_all_maxi_2026-08.zim");
            if (!File.Exists(exe) || !File.Exists(zim))
                throw new FileNotFoundException("盘内缺少维基运行器或中文 ZIM。请核对资料清单。");
            int port = ServerRun.AvailablePort();
            string url = "http://127.0.0.1:" + port.ToString(CultureInfo.InvariantCulture) + "/";
            string args = "--address=127.0.0.1 --port=" + port.ToString(CultureInfo.InvariantCulture) +
                " " + OwnedTool.QuotePath(Path.Combine("resources", "wiki", Path.GetFileName(zim)));
            var starting = OwnedTool.Start(root, "kiwix", exe, args, false);
            try
            {
                starting.WaitForHttp(url, token);
                wiki = starting;
            }
            catch { starting.Dispose(); throw; }
        }

        internal string Transcribe(string source, CancellationToken token)
        {
            TranscriptionDiagnostics = null;
            if (!String.Equals(Path.GetExtension(source), ".wav", StringComparison.OrdinalIgnoreCase))
                throw new ArgumentException("请选择 WAV 录音文件。");
            string exe = Path.Combine(root, "runtimes", "windows-x64-whisper", "whisper-cli.exe");
            string model = Path.Combine(root, "models", "ggml-small.bin");
            if (!File.Exists(exe) || !File.Exists(model))
                throw new FileNotFoundException("盘内缺少转写运行器或 models/ggml-small.bin。请核对资料清单。");

            // Native argv may use the system code page. Only ASCII relative paths reach whisper.
            string relative = Path.Combine("work", "transcription-" + Guid.NewGuid().ToString("N"));
            string directory = Path.Combine(root, relative);
            Directory.CreateDirectory(directory);
            string input = Path.Combine(directory, "input.wav");
            string output = Path.Combine(directory, "result.txt");
            try
            {
                using (var read = new FileStream(source, FileMode.Open, FileAccess.Read, FileShare.Read))
                using (var write = new FileStream(input, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                {
                    var buffer = new byte[1024 * 1024];
                    int count;
                    while ((count = read.Read(buffer, 0, buffer.Length)) > 0)
                    {
                        token.ThrowIfCancellationRequested();
                        write.Write(buffer, 0, count);
                    }
                }
                token.ThrowIfCancellationRequested();
                string args = "--no-gpu --language zh --threads 2 --model models/ggml-small.bin --file " +
                    OwnedTool.QuotePath(Path.Combine(relative, "input.wav")) + " --output-txt --output-file " +
                    OwnedTool.QuotePath(Path.Combine(relative, "result"));
                using (OwnedTool run = OwnedTool.Start(root, "whisper", exe, args, false))
                {
                    try
                    {
                        run.WaitForExit(token);
                        if (run.ExitCode != 0)
                            throw new InvalidOperationException("录音转写失败，退出码 " + run.ExitCode + "。" +
                                Environment.NewLine + run.Tail());
                        if (!File.Exists(output))
                            throw new IOException("转写程序已退出，结果文件尚未生成。");
                        string text = File.ReadAllText(output, new UTF8Encoding(false, true));
                        if (String.IsNullOrWhiteSpace(text))
                            throw new InvalidOperationException("转写完成，本次录音尚未识别出文字。");
                        return text;
                    }
                    finally { TranscriptionDiagnostics = run.Details; }
                }
            }
            finally
            {
                // Delete only the known files created by this invocation, then the empty directory.
                try
                {
                    File.Delete(input);
                    File.Delete(output);
                    Directory.Delete(directory, false);
                }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
        }

        internal static string LibraryUrl(string webUrl, string wikiUrl, string chatUrl)
        {
            string wiki = String.IsNullOrEmpty(wikiUrl) ? "" :
                Uri.EscapeDataString(OwnedTool.LoopbackUrl(wikiUrl));
            string chat = String.IsNullOrEmpty(chatUrl) ? "" :
                Uri.EscapeDataString(OwnedTool.LoopbackUrl(chatUrl));
            return OwnedTool.LoopbackUrl(webUrl) + "?wiki=" + wiki + "&chat=" + chat;
        }

        internal static string CodingUrl(string webUrl, string chatUrl)
        {
            string baseUrl = OwnedTool.LoopbackUrl(webUrl).TrimEnd('/');
            string chat = String.IsNullOrEmpty(chatUrl) ? "" :
                Uri.EscapeDataString(OwnedTool.LoopbackUrl(chatUrl));
            return baseUrl + "/coding/?chat=" + chat;
        }

        internal static string WriteCodexConfig(string root, string chatUrl, string modelLabel)
        {
            string fullRoot = Path.GetFullPath(root);
            string codexHome = Path.Combine(fullRoot, "user", "codex-home");
            string workspace = Path.Combine(fullRoot, "user", "workspace");
            string tempDir = Path.Combine(fullRoot, "work", "codex-temp");
            Directory.CreateDirectory(codexHome);
            Directory.CreateDirectory(workspace);
            Directory.CreateDirectory(tempDir);

            string baseEndpoint = OwnedTool.LoopbackUrl(chatUrl).TrimEnd('/') + "/v1";
            string safeModel = String.IsNullOrWhiteSpace(modelLabel) ? "ke-local" : modelLabel.Trim();
            safeModel = safeModel.Replace("\\", "\\\\").Replace("\"", "\\\"").Replace("\r", "").Replace("\n", "");
            string escapedEndpoint = baseEndpoint.Replace("\\", "\\\\").Replace("\"", "\\\"");

            string toml =
                "model_provider = \"ke_local\"\n" +
                "model = \"" + safeModel + "\"\n" +
                "sandbox_mode = \"workspace-write\"\n" +
                "approval_policy = \"on-request\"\n" +
                "web_search = \"disabled\"\n" +
                "model_context_window = 16384\n" +
                "suppress_unstable_features_warning = true\n\n" +
                "[features]\n" +
                "multi_agent = false\n" +
                "goals = false\n" +
                "apps = false\n" +
                "plugins = false\n\n" +
                "[model_providers.ke_local]\n" +
                "name = \"Knowledge Ember Local\"\n" +
                "base_url = \"" + escapedEndpoint + "\"\n" +
                "wire_api = \"responses\"\n";

            string target = Path.Combine(codexHome, "config.toml");
            string temporary = UniqueSavePath(target, ".tmp");
            try
            {
                using (var stream = new FileStream(temporary, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                {
                    byte[] bytes = new UTF8Encoding(false).GetBytes(toml);
                    stream.Write(bytes, 0, bytes.Length);
                    stream.Flush(true);
                }
                if (File.Exists(target)) File.Replace(temporary, target, null, true);
                else File.Move(temporary, target);
                return target;
            }
            finally
            {
                try { File.Delete(temporary); }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
        }

        internal Process LaunchCodexTerminal(string chatUrl, string modelLabel)
        {
            string exe = Path.Combine(root, "runtimes", "windows-x64-codex", "codex.exe");
            if (!File.Exists(exe))
                throw new FileNotFoundException("盘内缺少随盘 Codex CLI 运行器：" + exe);

            string workspace = Path.Combine(root, "user", "workspace");
            string codexHome = Path.Combine(root, "user", "codex-home");
            string tempDir = Path.Combine(root, "work", "codex-temp");
            Directory.CreateDirectory(workspace);
            Directory.CreateDirectory(codexHome);
            Directory.CreateDirectory(tempDir);

            if (!String.IsNullOrEmpty(chatUrl))
                WriteCodexConfig(root, chatUrl, modelLabel);

            string starter = Path.Combine(root, "Start-KE-Codex.cmd");
            string cmd = File.Exists(starter)
                ? "/k \"" + starter + "\" --skip-git-repo-check"
                : "/k \"" + exe + "\" --skip-git-repo-check";

            var info = new ProcessStartInfo("cmd.exe", cmd)
            {
                WorkingDirectory = workspace,
                UseShellExecute = false,
                CreateNoWindow = false
            };
            info.EnvironmentVariables["CODEX_HOME"] = codexHome;
            info.EnvironmentVariables["TEMP"] = tempDir;
            info.EnvironmentVariables["TMP"] = tempDir;
            return Process.Start(info);
        }

        internal static TranscriptSaveResult SaveTranscript(string path, string text)
        {
            TranscriptSnapshot snapshot = TranscriptSnapshot.Capture(path);
            if (snapshot.Exists)
                throw new TranscriptSaveException("已有目标需要先确认覆盖版本。" + Environment.NewLine +
                    "目标 " + snapshot.Path, snapshot.Path, null, null, null, null);
            return SaveTranscript(path, text, snapshot);
        }

        internal static TranscriptSaveResult SaveTranscript(string path, string text, TranscriptSnapshot confirmed)
        {
            return SaveTranscript(path, text, confirmed, new TranscriptSaveOperations());
        }

        internal static TranscriptSaveResult SaveTranscript(string path, string text, TranscriptSnapshot confirmed,
            TranscriptSaveOperations operations)
        {
            path = Path.GetFullPath(path);
            if (confirmed == null) throw new ArgumentNullException("confirmed");
            if (operations == null) throw new ArgumentNullException("operations");
            if (!String.Equals(path, confirmed.Path, StringComparison.Ordinal))
                throw new ArgumentException("确认的目标路径与保存路径不一致。");
            string temporary = UniqueSavePath(path, ".tmp");
            string backup = confirmed.Exists ? UniqueSavePath(path, ".backup") : null;
            string recovery = null;
            bool written = false;
            bool published = false;
            try
            {
                WriteTranscript(temporary, text);
                written = true;
                TranscriptSnapshot newText = TranscriptSnapshot.Capture(temporary);
                if (confirmed.Exists)
                {
                    if (!confirmed.SameContent(TranscriptSnapshot.Capture(path)))
                        throw new IOException("目标在覆盖确认后发生变化，需要重新确认。");
                    operations.Replace(temporary, path, backup);
                }
                else operations.Move(temporary, path);
                published = true;

                // Keep the checked target version stable through backup cleanup and the final report.
                using (var heldTarget = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read))
                {
                    bool backupMatches = !confirmed.Exists ||
                        confirmed.SameContent(TranscriptSnapshot.Capture(backup));
                    bool targetMatches = newText.SameContent(TranscriptSnapshot.Capture(path, heldTarget));
                    if (!backupMatches || !targetMatches)
                    {
                        string retained = RetainNewText(temporary, text);
                        string report = SaveReport("保存后检测到版本冲突，需要核对。", path, temporary, backup,
                            recovery, "保留保存后的目标状态。", retained);
                        return new TranscriptSaveResult(true, report, temporary, backup, recovery);
                    }
                    if (backup != null)
                    {
                        try { operations.DeleteBackup(backup); }
                        catch (Exception error)
                        {
                            if (!(error is IOException) && !(error is UnauthorizedAccessException)) throw;
                            string retained = RetainNewText(temporary, text);
                            string report = SaveReport("新文本已保存，备份清理需要核对。", path, temporary, backup,
                                recovery, "备份清理返回错误，现存文件见下方。", error.Message + Environment.NewLine + retained);
                            return new TranscriptSaveResult(true, report, temporary, backup, recovery);
                        }
                    }
                    return new TranscriptSaveResult(false, SaveReport("转写结果已保存。", path, temporary, backup,
                        recovery, "保存完成。", null), temporary, backup, recovery);
                }
            }
            catch (Exception error)
            {
                if (!(error is IOException) && !(error is UnauthorizedAccessException)) throw;
                string retained = written ? RetainNewText(temporary, text) : "新文本暂存写入未完成。";
                string restored = published ? "保存后核对发生错误，保留目标当前状态。" :
                    RestoreMissingTarget(path, backup, confirmed, operations, ref recovery);
                string report = SaveReport("转写结果保存未完成，需要核对。", path, temporary, backup, recovery,
                    restored, "原始错误 0x" + error.HResult.ToString("X8", CultureInfo.InvariantCulture) +
                    " " + error.Message + Environment.NewLine + retained);
                throw new TranscriptSaveException(report, path, temporary, backup, recovery, error);
            }
        }

        private static string UniqueSavePath(string target, string suffix)
        {
            return Path.Combine(Path.GetDirectoryName(target), ".ke-transcript-" +
                Guid.NewGuid().ToString("N") + suffix);
        }

        private static void WriteTranscript(string path, string text)
        {
            using (var stream = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                using (var writer = new StreamWriter(stream, new UTF8Encoding(false), 1024, true))
                {
                    writer.Write(text);
                    writer.Flush();
                }
                stream.Flush(true);
            }
        }

        private static string RetainNewText(string temporary, string text)
        {
            try
            {
                if (!File.Exists(temporary)) WriteTranscript(temporary, text);
                return "新文本暂存已保留。";
            }
            catch (IOException error) { return "新文本暂存保留未完成 " + error.Message; }
            catch (UnauthorizedAccessException error) { return "新文本暂存保留未完成 " + error.Message; }
        }

        private static string RestoreMissingTarget(string target, string backup, TranscriptSnapshot confirmed,
            TranscriptSaveOperations operations, ref string recovery)
        {
            if (File.Exists(target)) return "目标仍然存在，当前内容见下方指纹。";
            if (backup == null || !File.Exists(backup)) return "目标缺失，未找到可读取的备份。";
            recovery = UniqueSavePath(target, ".recovery.tmp");
            try
            {
                TranscriptSnapshot backupVersion = TranscriptSnapshot.Capture(backup);
                operations.Copy(backup, recovery);
                using (var stream = new FileStream(recovery, FileMode.Open, FileAccess.ReadWrite, FileShare.Read))
                    stream.Flush(true);
                if (!backupVersion.SameContent(TranscriptSnapshot.Capture(recovery)))
                    throw new IOException("恢复副本与复制前的备份指纹不一致。");
                operations.Move(recovery, target);
                return confirmed.SameContent(backupVersion) ?
                    "已从备份恢复确认过的旧版本，备份原件已保留。" :
                    "已恢复备份中的版本，该版本与覆盖确认时的指纹不同，备份原件已保留。";
            }
            catch (IOException error) { return "恢复过程返回错误，当前目标状态见下方。 " + error.Message; }
            catch (UnauthorizedAccessException error) { return "恢复过程返回错误，当前目标状态见下方。 " + error.Message; }
        }

        private static string SaveReport(string heading, string target, string temporary, string backup,
            string recovery, string restoration, string detail)
        {
            var report = new StringBuilder(heading);
            report.AppendLine().Append("目标 ").Append(target);
            try { report.AppendLine().Append("当前目标 ").Append(TranscriptSnapshot.Capture(target).Description); }
            catch (IOException error) { report.AppendLine().Append("当前目标状态无法读取 ").Append(error.Message); }
            catch (UnauthorizedAccessException error) { report.AppendLine().Append("当前目标状态无法读取 ").Append(error.Message); }
            report.AppendLine().Append(restoration);
            AppendRetainedPath(report, "新文本暂存", temporary);
            AppendRetainedPath(report, "备份原件", backup);
            AppendRetainedPath(report, "恢复暂存", recovery);
            if (!String.IsNullOrEmpty(detail)) report.AppendLine().Append(detail);
            return report.ToString();
        }

        private static void AppendRetainedPath(StringBuilder report, string label, string path)
        {
            if (path == null) return;
            try
            {
                File.GetAttributes(path);
                report.AppendLine().Append(label).Append(" ").Append(path);
            }
            catch (FileNotFoundException) { }
            catch (DirectoryNotFoundException) { }
            catch (IOException error)
            {
                report.AppendLine().Append(label).Append("状态未能核实 ").Append(path).Append(" ").Append(error.Message);
            }
            catch (UnauthorizedAccessException error)
            {
                report.AppendLine().Append(label).Append("状态未能核实 ").Append(path).Append(" ").Append(error.Message);
            }
        }

        public void Dispose()
        {
            if (wiki != null) { wiki.Dispose(); wiki = null; }
            if (web != null) { web.Dispose(); web = null; }
        }
    }

    internal sealed class TranscriptSnapshot
    {
        internal readonly string Path;
        internal readonly bool Exists;
        internal readonly long Length;
        internal readonly string Sha256;

        private TranscriptSnapshot(string path, bool exists, long length, string sha256)
        {
            Path = path;
            Exists = exists;
            Length = length;
            Sha256 = sha256;
        }

        internal string Description
        {
            get { return Exists ? "字节数 " + Length + "，SHA-256 " + Sha256 : "目标不存在。"; }
        }

        internal static TranscriptSnapshot Capture(string path)
        {
            path = System.IO.Path.GetFullPath(path);
            try
            {
                using (var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read))
                    return Capture(path, stream);
            }
            catch (FileNotFoundException) { return new TranscriptSnapshot(path, false, 0, null); }
            catch (DirectoryNotFoundException) { return new TranscriptSnapshot(path, false, 0, null); }
        }

        internal static TranscriptSnapshot Capture(string path, FileStream stream)
        {
            stream.Position = 0;
            using (var hash = SHA256.Create())
                return new TranscriptSnapshot(System.IO.Path.GetFullPath(path), true, stream.Length,
                    BitConverter.ToString(hash.ComputeHash(stream)).Replace("-", "").ToLowerInvariant());
        }

        internal bool SameContent(TranscriptSnapshot other)
        {
            return Exists == other.Exists && (!Exists || (Length == other.Length && Sha256 == other.Sha256));
        }
    }

    internal class TranscriptSaveOperations
    {
        internal virtual void Replace(string source, string destination, string backup)
        {
            File.Replace(source, destination, backup);
        }

        internal virtual void Move(string source, string destination) { File.Move(source, destination); }
        internal virtual void Copy(string source, string destination) { File.Copy(source, destination, false); }
        internal virtual void DeleteBackup(string path) { File.Delete(path); }
    }

    internal sealed class TranscriptSaveResult
    {
        internal readonly bool NeedsAttention;
        internal readonly string Message;
        internal readonly string TemporaryPath;
        internal readonly string BackupPath;
        internal readonly string RecoveryPath;

        internal TranscriptSaveResult(bool needsAttention, string message, string temporary, string backup, string recovery)
        {
            NeedsAttention = needsAttention;
            Message = message;
            TemporaryPath = temporary;
            BackupPath = backup;
            RecoveryPath = recovery;
        }
    }

    internal sealed class TranscriptSaveException : IOException
    {
        internal readonly string TargetPath;
        internal readonly string TemporaryPath;
        internal readonly string BackupPath;
        internal readonly string RecoveryPath;

        internal TranscriptSaveException(string message, string target, string temporary, string backup,
            string recovery, Exception inner) : base(message, inner)
        {
            TargetPath = target;
            TemporaryPath = temporary;
            BackupPath = backup;
            RecoveryPath = recovery;
        }
    }

    internal sealed class OwnedTool : IDisposable
    {
        private readonly Process process;
        private readonly string details;
        private readonly bool watchStdin;
        private readonly Queue<string> tail = new Queue<string>();
        private readonly TaskCompletionSource<string> ready = new TaskCompletionSource<string>();
        private StreamWriter log;
        private string logPath;
        private string logError;
        private int disposed;

        private OwnedTool(string root, string name, Process process, bool watchStdin)
        {
            this.process = process;
            this.watchStdin = watchStdin;
            details = "运行器 " + process.StartInfo.FileName + Environment.NewLine +
                "启动参数 " + process.StartInfo.Arguments;
            try
            {
                string directory = Path.Combine(root, "logs");
                Directory.CreateDirectory(directory);
                logPath = Path.Combine(directory, name + "-" + DateTime.UtcNow.ToString("yyyyMMdd-HHmmss-fff",
                    CultureInfo.InvariantCulture) + "-" + Guid.NewGuid().ToString("N").Substring(0, 8) + ".log");
                log = new StreamWriter(new FileStream(logPath, FileMode.CreateNew, FileAccess.Write, FileShare.Read),
                    new UTF8Encoding(false));
                log.AutoFlush = true;
                WriteLog(details);
            }
            catch (IOException error) { logError = error.Message; CloseLog(); }
            catch (UnauthorizedAccessException error) { logError = error.Message; CloseLog(); }
        }

        internal string Url { get; private set; }
        internal bool HasExited { get { return process.HasExited; } }
        internal int ExitCode { get { return process.ExitCode; } }
        internal string Details
        {
            get
            {
                return details + Environment.NewLine +
                    (logError == null ? "日志 " + logPath : "日志写入失败 " + logError);
            }
        }

        internal static OwnedTool Start(string root, string name, string exe, string arguments, bool watchStdin)
        {
            if (!File.Exists(exe)) throw new FileNotFoundException("盘内缺少工具 " + exe + "。");
            var process = new Process
            {
                StartInfo = new ProcessStartInfo(exe, arguments)
                {
                    WorkingDirectory = root, UseShellExecute = false, CreateNoWindow = true,
                    RedirectStandardOutput = true, RedirectStandardError = true,
                    RedirectStandardInput = watchStdin, StandardOutputEncoding = Encoding.UTF8,
                    StandardErrorEncoding = Encoding.UTF8
                }
            };
            var run = new OwnedTool(root, name, process, watchStdin);
            process.OutputDataReceived += run.OnOutput;
            process.ErrorDataReceived += run.OnError;
            try
            {
                if (!process.Start()) throw new InvalidOperationException("工具未能启动。");
                run.WriteLog("PID " + process.Id);
                process.BeginOutputReadLine();
                process.BeginErrorReadLine();
                return run;
            }
            catch (Exception error)
            {
                run.WriteLog("启动失败 " + error.Message);
                run.Dispose();
                throw new InvalidOperationException(error.Message + Environment.NewLine + run.Details, error);
            }
        }

        internal void WaitForWebReady(CancellationToken token)
        {
            var elapsed = Stopwatch.StartNew();
            while (elapsed.Elapsed < TimeSpan.FromMinutes(2))
            {
                token.ThrowIfCancellationRequested();
                CheckRunning();
                if (ready.Task.IsCompleted)
                {
                    string url = ready.Task.GetAwaiter().GetResult();
                    int port = new Uri(url).Port;
                    if (ServerRun.OwnsListener(process.Id, port) && !process.HasExited &&
                        ServerRun.OwnsListener(process.Id, port))
                    {
                        Url = url;
                        WriteLog("服务就绪 " + url);
                        return;
                    }
                }
                token.WaitHandle.WaitOne(100);
            }
            throw new TimeoutException("等待本地资料服务就绪超过两分钟。" + Environment.NewLine + Details);
        }

        internal void WaitForHttp(string url, CancellationToken token)
        {
            url = LoopbackUrl(url);
            int port = new Uri(url).Port;
            var elapsed = Stopwatch.StartNew();
            while (elapsed.Elapsed < TimeSpan.FromMinutes(2))
            {
                token.ThrowIfCancellationRequested();
                CheckRunning();
                if (ServerRun.OwnsListener(process.Id, port) && Healthy(url) &&
                    !process.HasExited && ServerRun.OwnsListener(process.Id, port))
                {
                    Url = url;
                    WriteLog("服务就绪 " + url);
                    return;
                }
                token.WaitHandle.WaitOne(100);
            }
            throw new TimeoutException("等待离线维基就绪超过两分钟。" + Environment.NewLine + Details);
        }

        internal void WaitForExit(CancellationToken token)
        {
            while (!process.WaitForExit(100)) token.ThrowIfCancellationRequested();
            token.ThrowIfCancellationRequested();
            process.WaitForExit();
            WriteLog("工具退出，退出码 " + process.ExitCode);
        }

        private void CheckRunning()
        {
            if (!process.HasExited) return;
            process.WaitForExit();
            throw new InvalidOperationException("工具提前退出，退出码 " + process.ExitCode + "。" +
                Environment.NewLine + Details + Environment.NewLine + Tail());
        }

        private static bool Healthy(string url)
        {
            var request = (HttpWebRequest)WebRequest.Create(url);
            request.Proxy = null;
            request.AllowAutoRedirect = false;
            request.Timeout = 900;
            request.ReadWriteTimeout = 900;
            try
            {
                using (var response = (HttpWebResponse)request.GetResponse())
                    return response.StatusCode == HttpStatusCode.OK;
            }
            catch (WebException error)
            {
                if (error.Response != null) error.Response.Close();
                return false;
            }
        }

        private void OnOutput(object sender, DataReceivedEventArgs args)
        {
            OnError(sender, args);
            if (!watchStdin || args.Data == null || ready.Task.IsCompleted) return;
            try
            {
                var message = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(args.Data);
                object eventName;
                object url;
                if (message == null || !message.TryGetValue("event", out eventName) ||
                    !String.Equals(eventName as string, "ready", StringComparison.Ordinal) ||
                    !message.TryGetValue("url", out url))
                    throw new FormatException("资料服务没有返回约定的就绪消息。");
                ready.TrySetResult(LoopbackUrl(url as string));
            }
            catch (Exception error) { ready.TrySetException(error); }
        }

        private void OnError(object sender, DataReceivedEventArgs args)
        {
            if (String.IsNullOrWhiteSpace(args.Data)) return;
            lock (tail)
            {
                if (tail.Count >= 16) tail.Dequeue();
                tail.Enqueue(args.Data.Length > 1000 ? args.Data.Substring(0, 1000) : args.Data);
                WriteLog(args.Data);
            }
        }

        internal string Tail()
        {
            lock (tail) { return String.Join(Environment.NewLine, tail); }
        }

        internal static string LoopbackUrl(string value)
        {
            Uri url;
            if (!Uri.TryCreate(value, UriKind.Absolute, out url) || url.Scheme != "http" ||
                url.Host != "127.0.0.1" || url.Port <= 0 || url.AbsolutePath != "/" ||
                url.UserInfo.Length != 0 || url.Query.Length != 0 || url.Fragment.Length != 0)
                throw new FormatException("工具就绪地址必须是 127.0.0.1 的 HTTP 根地址。");
            return url.AbsoluteUri;
        }

        internal static string QuotePath(string value)
        {
            if (value.IndexOf('"') >= 0) throw new ArgumentException("路径含有不支持的引号。");
            int trailing = value.Length - value.TrimEnd('\\').Length;
            return "\"" + value + new string('\\', trailing) + "\"";
        }

        private void WriteLog(string message)
        {
            lock (tail)
            {
                if (log == null) return;
                try { log.WriteLine(DateTime.UtcNow.ToString("O", CultureInfo.InvariantCulture) + " " + message); }
                catch (IOException error) { logError = error.Message; CloseLog(); }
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

        public void Dispose()
        {
            if (Interlocked.Exchange(ref disposed, 1) != 0) return;
            try
            {
                if (!process.HasExited && watchStdin)
                {
                    try { process.StandardInput.Close(); }
                    catch (IOException error) { WriteLog("资料服务输入管道关闭时系统报告 " + error.Message); }
                    process.WaitForExit(2000);
                }
                if (!process.HasExited)
                {
                    process.Kill();
                    process.WaitForExit(2000);
                }
            }
            catch (InvalidOperationException) { }
            catch (Win32Exception error) { WriteLog("停止工具时系统报告 " + error.Message); }
            finally
            {
                process.Dispose();
                lock (tail) { CloseLog(); }
            }
        }
    }
}
