using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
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
using System.Xml;
using System.Xml.Linq;

namespace KnowledgeEmber
{
    internal sealed class StopResult
    {
        internal readonly bool ExitedCleanly;
        internal readonly bool TimedOut;
        internal readonly int ProcessId;
        internal readonly string ProcessName;
        internal readonly string Diagnostic;

        internal StopResult(bool exitedCleanly, bool timedOut, int processId, string processName, string diagnostic)
        {
            ExitedCleanly = exitedCleanly;
            TimedOut = timedOut;
            ProcessId = processId;
            ProcessName = processName;
            Diagnostic = diagnostic;
        }
    }

    internal sealed class ToolServicesSnapshot
    {
        internal readonly bool WebRunning;
        internal readonly string WebUrl;
        internal readonly bool WikiRunning;
        internal readonly string WikiUrl;
        internal readonly IList<string> MountedZims;
        internal readonly IList<string> UnconfirmedZims;
        internal readonly bool LanShareRunning;
        internal readonly string LanShareUrl;
        internal readonly string LibraryDiagnostics;
        internal readonly string WikiDiagnostics;
        internal readonly string LanShareDiagnostics;
        internal readonly string LastStopDiagnostic;

        internal ToolServicesSnapshot(
            bool webRunning, string webUrl,
            bool wikiRunning, string wikiUrl, IList<string> mountedZims,
            bool lanShareRunning, string lanShareUrl,
            string libraryDiagnostics, string wikiDiagnostics,
            string lanShareDiagnostics, string lastStopDiagnostic, IList<string> unconfirmedZims = null)
        {
            WebRunning = webRunning;
            WebUrl = webUrl;
            WikiRunning = wikiRunning;
            WikiUrl = wikiUrl;
            MountedZims = new ReadOnlyCollection<string>(
                mountedZims == null ? new List<string>() : new List<string>(mountedZims));
            UnconfirmedZims = new ReadOnlyCollection<string>(
                unconfirmedZims == null ? new List<string>() : new List<string>(unconfirmedZims));
            LanShareRunning = lanShareRunning;
            LanShareUrl = lanShareUrl;
            LibraryDiagnostics = libraryDiagnostics;
            WikiDiagnostics = wikiDiagnostics;
            LanShareDiagnostics = lanShareDiagnostics;
            LastStopDiagnostic = lastStopDiagnostic;
        }
    }

    internal sealed class ToolServices : IDisposable
    {
        internal sealed class ServiceSlot
        {
            internal readonly object Sync = new object();
            internal readonly string Name;
            internal long Generation;
            internal OwnedTool Current;
            internal OwnedTool PendingCleanup;
            internal Task<OwnedTool> Starting;
            internal CancellationTokenSource StartingCts;
            internal int WaiterCount;
            internal bool Accepted;
            internal bool Stopping;
            internal Task<StopResult> StopTask;

            internal ServiceSlot(string name) { Name = name; }
        }

        private readonly string root;
        private readonly ServiceSlot webSlot = new ServiceSlot("ke-web");
        private readonly ServiceSlot wikiSlot = new ServiceSlot("kiwix");
        private readonly ServiceSlot lanSlot = new ServiceSlot("ke-web-lan");
        private readonly ServiceSlot transcriptionSlot = new ServiceSlot("whisper");
        private readonly object modelUpdates = new object();
        private volatile ModelBinding activeModel = new ModelBinding(null, 4096, null, 0);

        internal ModelBinding CurrentModel { get { return activeModel; } }

        internal sealed class ModelBinding
        {
            internal readonly string Endpoint;
            internal readonly int Context;
            internal readonly string ModelId;
            internal readonly long Generation;

            internal ModelBinding(string endpoint, int context, string modelId, long generation)
            {
                if (context < 512 || context > 262144) throw new ArgumentOutOfRangeException("context");
                Endpoint = String.IsNullOrEmpty(endpoint) ? null : OwnedTool.LoopbackUrl(endpoint);
                if (Endpoint == null ? modelId != null : modelId == null ||
                    !System.Text.RegularExpressions.Regex.IsMatch(modelId, @"\A[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\z"))
                    throw new ArgumentException("模型绑定标识无效。", "modelId");
                Context = context;
                ModelId = modelId;
                Generation = generation;
            }
        }
        private readonly object snapshotLock = new object();
        private volatile ToolServicesSnapshot snapshot;
        private IList<string> mountedZims = new List<string>();
        private IList<string> unconfirmedZims = new List<string>();
        private string libraryDiagnostics;
        private string wikiDiagnostics;
        private string wikiWarnings;
        private string lanShareDiagnostics;
        private string lanShareUrl;
        private string lastStopDiagnostic;
        private volatile bool disposed;

        internal ToolServices(string root)
        {
            this.root = Path.GetFullPath(root);
            snapshot = new ToolServicesSnapshot(false, null, false, null, null, false, null, null, null, null, null);
        }

        internal ToolServicesSnapshot GetSnapshot()
        {
            PublishSnapshot();
            return snapshot;
        }

        internal string LibraryDiagnostics { get { return snapshot.LibraryDiagnostics; } }
        internal string WikiDiagnostics { get { return snapshot.WikiDiagnostics; } }
        internal string LanShareDiagnostics { get { return snapshot.LanShareDiagnostics; } }
        internal string LanShareUrl { get { return snapshot.LanShareUrl; } }
        internal string LastStopDiagnostic { get { return snapshot.LastStopDiagnostic; } }
        internal string TranscriptionDiagnostics { get; private set; }
        internal bool IsWikiRunning { get { return IsSlotRunning(wikiSlot); } }
        internal bool IsLanShareRunning { get { return IsSlotRunning(lanSlot); } }
        internal bool HasRunningServices
        {
            get { return HasWork(webSlot) || HasWork(wikiSlot) || HasWork(lanSlot) || HasWork(transcriptionSlot); }
        }

        private static bool HasWork(ServiceSlot slot)
        {
            lock (slot.Sync)
            {
                return slot.Stopping || slot.Starting != null || slot.Current != null || slot.PendingCleanup != null;
            }
        }

        private static bool IsSlotRunning(ServiceSlot slot)
        {
            lock (slot.Sync)
            {
                return slot.PendingCleanup != null || (slot.Current != null && !slot.Current.HasExited);
            }
        }

        private static OwnedTool GetLive(ServiceSlot slot)
        {
            lock (slot.Sync)
            {
                if (slot.Current != null && !slot.Current.HasExited) return slot.Current;
                return null;
            }
        }

        private void PublishSnapshot()
        {
            lock (snapshotLock)
            {
                OwnedTool webTool = GetLive(webSlot);
                OwnedTool wikiTool = GetLive(wikiSlot);
                OwnedTool lanTool = GetLive(lanSlot);
                if (lanTool == null) lanShareUrl = null;
                snapshot = new ToolServicesSnapshot(
                    webTool != null, webTool != null ? webTool.Url : null,
                    wikiTool != null, wikiTool != null ? wikiTool.Url : null,
                    wikiTool != null ? mountedZims : new List<string>(),
                    lanTool != null, lanTool != null ? lanShareUrl : null,
                    libraryDiagnostics, wikiDiagnostics, lanShareDiagnostics, lastStopDiagnostic,
                    wikiTool != null ? unconfirmedZims : null);
            }
        }

        // Only a live generation can be reused. Web model changes use the child's
        // private stdin pipe, leaving already open browser and LAN URLs intact.
        internal OwnedTool EnsureService(ServiceSlot slot, Func<CancellationToken, OwnedTool> starter,
            CancellationToken callerToken, Action<OwnedTool, CancellationToken> waitReady = null)
        {
            Task<OwnedTool> pending;
            long generation;
            callerToken.ThrowIfCancellationRequested();
            OwnedTool dead = null;
            lock (slot.Sync)
            {
                if (disposed) throw new ObjectDisposedException("ToolServices");
                if (slot.Stopping || (slot.StopTask != null && !slot.StopTask.IsCompleted))
                    throw new OperationCanceledException(slot.Name + " 正在停止，请稍后重试。");
                if (slot.PendingCleanup != null)
                    throw new InvalidOperationException(slot.PendingCleanup.LastStopResult.Diagnostic);
                if (slot.Current != null && slot.Current.HasExited)
                {
                    dead = slot.Current;
                    slot.Current = null;
                }
                if (slot.Current == null && slot.Starting != null && slot.Starting.IsCompleted)
                    ReleaseStartLocked(slot);
                if (slot == transcriptionSlot && (slot.Current != null || slot.Starting != null))
                    throw new InvalidOperationException("已有录音正在转写。");
                if (slot.Current != null)
                {
                    slot.Accepted = true;
                    return slot.Current;
                }
                if (slot.Starting == null)
                {
                    var cts = new CancellationTokenSource();
                    long myGeneration = ++slot.Generation;
                    slot.StartingCts = cts;
                    slot.Accepted = false;
                    slot.Starting = Task.Run(() => RunStart(slot, starter, waitReady, cts, myGeneration));
                }
                generation = slot.Generation;
                pending = slot.Starting;
                slot.WaiterCount++;
            }
            if (dead != null) dead.Dispose();

            try
            {
                pending.Wait(callerToken);
                lock (slot.Sync)
                {
                    callerToken.ThrowIfCancellationRequested();
                    if (slot.Generation != generation || slot.Stopping || slot.Current != pending.Result)
                        throw new OperationCanceledException(slot.Name + " 的启动已取消。");
                    slot.Accepted = true;
                    return pending.Result;
                }
            }
            catch (AggregateException error)
            {
                throw error.Flatten().InnerException;
            }
            finally
            {
                lock (slot.Sync)
                {
                    if (slot.Starting == pending && --slot.WaiterCount == 0 && !slot.Stopping)
                    {
                        // Cancellation can win the race with a just-published result.
                        // Reclaim it only if no other caller took ownership.
                        if (!slot.Accepted && callerToken.IsCancellationRequested)
                            StopSlotAsync(slot);
                        else
                            ReleaseStartLocked(slot);
                    }
                }
            }
        }

        // Called only while holding slot.Sync. Retain the actual task until completion
        // so even a stop racing the worker's finally can wait for the full startup.
        private static void ReleaseStartLocked(ServiceSlot slot)
        {
            if (slot.Starting == null || !slot.Starting.IsCompleted) return;
            slot.Starting = null;
            slot.StartingCts.Dispose();
            slot.StartingCts = null;
            slot.WaiterCount = 0;
        }

        private OwnedTool RunStart(ServiceSlot slot, Func<CancellationToken, OwnedTool> starter,
            Action<OwnedTool, CancellationToken> waitReady, CancellationTokenSource cts, long myGeneration)
        {
            OwnedTool started = null;
            try
            {
                cts.Token.ThrowIfCancellationRequested();
                started = starter(cts.Token);
                if (waitReady != null) waitReady(started, cts.Token);
                lock (slot.Sync)
                {
                    if (!cts.IsCancellationRequested && slot.Generation == myGeneration && !slot.Stopping && !disposed)
                    {
                        slot.Current = started;
                        started = null; // ownership transferred while holding the generation lock
                        return slot.Current;
                    }
                }
                throw new OperationCanceledException(cts.Token);
            }
            finally
            {
                // The worker owns rejected processes until they exit. StopSlotAsync waits
                // for this worker, so a failed cleanup remains reachable for a retry.
                if (started != null)
                {
                    StopResult cleanup = started.Stop();
                    if (!cleanup.ExitedCleanly)
                    {
                        lock (slot.Sync) { slot.PendingCleanup = started; }
                        lock (snapshotLock) { lastStopDiagnostic = cleanup.Diagnostic; }
                    }
                }
                PublishSnapshot();
            }
        }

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

        // Standalone callers (including RunLiveTools) may supply an initial model.
        // The launcher publishes model changes separately from navigation.
        internal string OpenLibrary(CancellationToken token, string chatUrl, int context = 4096)
        {
            token.ThrowIfCancellationRequested();
            SetModelBinding(chatUrl, context);
            return OpenLibrary(token);
        }

        internal string OpenLibrary(CancellationToken token)
        {
            // Open ke-web immediately without blocking up to 2 minutes on kiwix-serve startup.
            // Offline Wikipedia is started lazily on demand via OpenWiki().
            OwnedTool webTool = EnsureWeb(token, false);
            token.ThrowIfCancellationRequested();
            OwnedTool wikiTool = GetLive(wikiSlot);
            string wikiUrl = wikiTool != null ? wikiTool.Url : null;
            lock (snapshotLock)
            {
                libraryDiagnostics = webTool.Details + Environment.NewLine +
                    (wikiUrl == null
                        ? "离线维基采用按需懒启动：点击「打开离线维基」后再启动，避免阻塞资料页。"
                        : wikiDiagnostics ?? wikiTool.Details);
            }
            PublishSnapshot();
            return LibraryUrl(webTool.Url, wikiUrl, CurrentModel.Endpoint);
        }

        internal string OpenWiki(CancellationToken token)
        {
            OwnedTool wikiTool = EnsureWiki(token);
            token.ThrowIfCancellationRequested();
            OwnedTool webTool = GetLive(webSlot);
            lock (snapshotLock)
            {
                string zimSummary = "Kiwix 目录确认已挂载 " + mountedZims.Count.ToString(CultureInfo.InvariantCulture) +
                    " 个 ZIM 书库，未确认 " + unconfirmedZims.Count.ToString(CultureInfo.InvariantCulture) + " 个。";
                wikiDiagnostics = wikiTool.Details + Environment.NewLine + zimSummary;
                if (!String.IsNullOrEmpty(wikiWarnings)) wikiDiagnostics += Environment.NewLine + wikiWarnings;
                libraryDiagnostics = (webTool != null ? webTool.Details + Environment.NewLine : "") + wikiDiagnostics;
            }
            PublishSnapshot();
            return OwnedTool.LoopbackUrl(wikiTool.Url);
        }

        internal string StartLanShare(CancellationToken token)
        {
            OwnedTool lanTool;
            try
            {
                lanTool = EnsureWeb(token, true);
            }
            catch (InvalidOperationException error)
            {
                lock (snapshotLock) { lanShareDiagnostics = error.Message; }
                PublishSnapshot();
                throw;
            }
            token.ThrowIfCancellationRequested();
            string qrUrl = OwnedTool.LoopbackUrl(lanTool.Url).TrimEnd('/') + "/lan/";
            lock (snapshotLock)
            {
                lanShareDiagnostics = lanTool.Details;
                lanShareUrl = qrUrl;
            }
            PublishSnapshot();
            return qrUrl;
        }

        internal void StopLanShare()
        {
            StopLanShareWithResult();
        }

        internal StopResult StopLanShareWithResult()
        {
            return StopLanShareAsync().GetAwaiter().GetResult();
        }

        internal Task<StopResult> StopLanShareAsync()
        {
            return StopSlotAsync(lanSlot);
        }

        internal void SetModelBinding(EffectiveRuntimeConfig config)
        {
            if (config == null) PublishModel(null, 4096, null);
            else PublishModel(config.ModelEndpoint, config.ContextSize, config.ModelId);
        }

        // Standalone callers without a launcher model descriptor.
        internal void SetModelBinding(string endpoint, int context)
        {
            PublishModel(endpoint, context, String.IsNullOrEmpty(endpoint) ? null : "manual");
        }

        // Allocate one generation for both readers, independently of service
        // slot generations and per-message GUIDs. RunStart reads this immutable
        // snapshot only after registering under slot.Sync.
        private void PublishModel(string endpoint, int context, string modelId)
        {
            lock (modelUpdates)
            {
                if (disposed) throw new ObjectDisposedException("ToolServices");
                var next = new ModelBinding(endpoint, context, modelId, checked(activeModel.Generation + 1));
                activeModel = next;
                var failures = new List<string>();
                SynchronizeBinding(lanSlot, next, failures);
                SynchronizeBinding(webSlot, next, failures);
                if (failures.Count > 0)
                    throw new InvalidOperationException(String.Join(Environment.NewLine, failures));
            }
        }

        private void SynchronizeBinding(ServiceSlot slot, ModelBinding target, List<string> failures)
        {
            Task<OwnedTool> starting;
            lock (slot.Sync) { starting = slot.Starting; }
            if (starting != null && !starting.IsCompleted)
            {
                // Failed starts clean up in RunStart. A hung start may still
                // have the old endpoint and must be stopped before port release.
                try { starting.Wait(2000); }
                catch (AggregateException) { }
            }
            OwnedTool current;
            Task<StopResult> stop = null;
            lock (slot.Sync)
            {
                current = slot.Current;
                if (slot.Stopping || slot.PendingCleanup != null ||
                    (current == null && starting != null && slot.Starting == starting && !starting.IsCompleted))
                    stop = StopSlotAsync(slot);
            }
            if (current != null && !current.HasExited && !current.TryBindModel(target))
            {
                // Never kill a replacement process. A different live generation
                // necessarily started with the new binding already installed.
                lock (slot.Sync)
                {
                    if (slot.Current == current || slot.Stopping || slot.PendingCleanup == current)
                        stop = StopSlotAsync(slot);
                }
            }
            if (stop != null)
            {
                StopResult result = stop.GetAwaiter().GetResult();
                if (!result.ExitedCleanly) failures.Add(result.Diagnostic);
            }
        }

        internal Task<IList<StopResult>> StopAllAsync()
        {
            return StopGroupAsync(lanSlot, wikiSlot, webSlot, transcriptionSlot);
        }

        internal IList<StopResult> StopAll()
        {
            return StopAllAsync().GetAwaiter().GetResult();
        }

        private async Task<IList<StopResult>> StopGroupAsync(params ServiceSlot[] slots)
        {
            var tasks = new List<Task<StopResult>>();
            foreach (ServiceSlot slot in slots) tasks.Add(StopSlotAsync(slot));
            StopResult[] results = await Task.WhenAll(tasks).ConfigureAwait(false);
            var failures = new List<string>();
            foreach (StopResult result in results)
                if (!result.ExitedCleanly) failures.Add(result.Diagnostic);
            lock (snapshotLock)
            {
                lastStopDiagnostic = failures.Count > 0 ? String.Join(Environment.NewLine, failures) : "所选工具服务已确认退出。";
            }
            PublishSnapshot();
            return results;
        }

        internal Task<StopResult> StopSlotAsync(ServiceSlot slot)
        {
            lock (slot.Sync)
            {
                if (slot.StopTask != null && !slot.StopTask.IsCompleted) return slot.StopTask;
                ++slot.Generation;
                slot.Stopping = true;
                Task<OwnedTool> starting = slot.Starting;
                OwnedTool tool = slot.Current ?? slot.PendingCleanup;
                slot.Current = null;
                slot.PendingCleanup = null;
                if (slot.StartingCts != null) slot.StartingCts.Cancel();
                slot.StopTask = Task.Run(() => FinishStopAsync(slot, starting, tool));
                return slot.StopTask;
            }
        }

        private async Task<StopResult> FinishStopAsync(ServiceSlot slot, Task<OwnedTool> starting, OwnedTool tool)
        {
            if (starting != null)
            {
                // Startup exceptions are reported to the original callers. RunStart's
                // finally handles cleanup before this await can complete.
                try { await starting.ConfigureAwait(false); }
                catch (Exception) { }
                lock (slot.Sync) { ReleaseStartLocked(slot); }
            }
            StopResult result;
            if (tool != null)
            {
                result = tool.Stop();
                if (!result.ExitedCleanly)
                    lock (slot.Sync) { slot.PendingCleanup = tool; }
            }
            else
            {
                lock (slot.Sync)
                {
                    result = slot.PendingCleanup == null
                        ? new StopResult(true, false, 0, slot.Name, slot.Name + " 已确认未运行。")
                        : slot.PendingCleanup.LastStopResult;
                }
            }
            lock (snapshotLock)
            {
                lastStopDiagnostic = result.Diagnostic;
                if (slot == lanSlot)
                {
                    lanShareUrl = null;
                    if (!result.ExitedCleanly) lanShareDiagnostics = result.Diagnostic;
                }
            }
            PublishSnapshot();
            lock (slot.Sync) { slot.Stopping = false; }
            return result;
        }

        internal string OpenCodingWorkbench(CancellationToken token)
        {
            OwnedTool webTool = EnsureWeb(token, false);
            token.ThrowIfCancellationRequested();
            lock (snapshotLock)
            {
                libraryDiagnostics = webTool.Details;
            }
            PublishSnapshot();
            return CodingUrl(webTool.Url, CurrentModel.Endpoint);
        }

        private OwnedTool EnsureWeb(CancellationToken token, bool lan)
        {
            ServiceSlot slot = lan ? lanSlot : webSlot;
            string exe = Path.Combine(root, "runtimes", "windows-x64-ke-web", "ke-web.exe");
            ModelBinding model = null;
            return EnsureService(slot, startToken =>
            {
                model = CurrentModel;
                string args = "--root " + OwnedTool.QuotePath(root) + " --watch-stdin --ctx " +
                    model.Context.ToString(CultureInfo.InvariantCulture) + " --generation " +
                    model.Generation.ToString(CultureInfo.InvariantCulture);
                if (lan) args += " --lan-readonly";
                if (model.Endpoint != null)
                    args += " --llama-url " + OwnedTool.QuotePath(model.Endpoint) + " --model-id " + model.ModelId;
                return OwnedTool.Start(root, slot.Name, exe, args, true);
            }, token, (tool, startToken) => tool.WaitForWebReady(startToken, lan, model));
        }

        internal static List<string> DiscoverZimFiles(string root)
        {
            return DiscoverZimFiles(root, new List<string>());
        }

        internal static List<string> DiscoverZimFiles(string root, IList<string> diagnostics,
            CancellationToken token = default(CancellationToken))
        {
            var found = new List<string>();
            string fullRoot = Path.GetFullPath(root);
            try
            {
                // Inspect ancestors in top-down order, before traversing any component.
                var ancestors = new Stack<DirectoryInfo>();
                for (var dir = new DirectoryInfo(fullRoot); dir != null; dir = dir.Parent)
                    ancestors.Push(dir);
                while (ancestors.Count > 0)
                {
                    if (IsZimLink(File.GetAttributes(ancestors.Pop().FullName), ".", diagnostics)) return found;
                }
                if (IsZimLink(File.GetAttributes(Path.Combine(fullRoot, "resources")), "resources", diagnostics))
                    return found;
            }
            catch (IOException) { ZimWarning(diagnostics, "无法读取 ZIM 根目录。"); return found; }
            catch (UnauthorizedAccessException) { ZimWarning(diagnostics, "无法访问 ZIM 根目录。"); return found; }

            foreach (string folder in new[] { "wiki", "zim" })
                ScanZims(fullRoot, Path.Combine("resources", folder), 0, found, diagnostics, token);
            found.Sort(CompareZimPriority);
            return found;
        }

        private static bool IsZimLink(FileAttributes attributes, string relative, IList<string> diagnostics)
        {
            if ((attributes & FileAttributes.ReparsePoint) == 0) return false;
            ZimWarning(diagnostics, "已跳过重解析点 " + relative);
            return true;
        }

        private static void ZimWarning(IList<string> diagnostics, string warning)
        {
            if (diagnostics.Count < 64) diagnostics.Add(warning);
            else if (diagnostics.Count == 64) diagnostics.Add("其余 ZIM 扫描警告已省略。");
        }

        private static void ScanZims(string root, string relative, int depth, List<string> found,
            IList<string> diagnostics, CancellationToken token)
        {
            string directory = Path.Combine(root, relative);
            try
            {
                token.ThrowIfCancellationRequested();
                if (IsZimLink(File.GetAttributes(directory), relative, diagnostics)) return;
                foreach (string file in Directory.EnumerateFileSystemEntries(directory))
                {
                    token.ThrowIfCancellationRequested();
                    string item = Path.Combine(relative, Path.GetFileName(file));
                    try
                    {
                        FileAttributes attributes = File.GetAttributes(file);
                        if (IsZimLink(attributes, item, diagnostics)) continue;
                        if ((attributes & FileAttributes.Directory) != 0)
                        {
                            if (depth < 4) ScanZims(root, item, depth + 1, found, diagnostics, token);
                            else ZimWarning(diagnostics, "超出 ZIM 扫描深度 " + item);
                        }
                        else if (String.Equals(Path.GetExtension(file), ".zim", StringComparison.OrdinalIgnoreCase))
                        {
                            using (var stream = new FileStream(file, FileMode.Open, FileAccess.Read, FileShare.Read))
                            {
                                if (stream.ReadByte() == 0x5A && stream.ReadByte() == 0x49 &&
                                    stream.ReadByte() == 0x4D && stream.ReadByte() == 0x04)
                                    found.Add(item);
                                else ZimWarning(diagnostics, "ZIM 文件头无效 " + item);
                            }
                        }
                    }
                    catch (IOException) { ZimWarning(diagnostics, "无法读取 " + item); }
                    catch (UnauthorizedAccessException) { ZimWarning(diagnostics, "无法访问 " + item); }
                }
            }
            catch (FileNotFoundException) { if (depth > 0) ZimWarning(diagnostics, "目录缺失 " + relative); }
            catch (DirectoryNotFoundException) { if (depth > 0) ZimWarning(diagnostics, "目录缺失 " + relative); }
            catch (IOException) { ZimWarning(diagnostics, "无法读取目录 " + relative); }
            catch (UnauthorizedAccessException) { ZimWarning(diagnostics, "无法访问目录 " + relative); }
        }

        private static int ZimPriorityRank(string relativePath)
        {
            string name = Path.GetFileName(relativePath).ToLowerInvariant();
            if (name.StartsWith("wikipedia_zh_all_maxi", StringComparison.Ordinal)) return 0;
            if (name.StartsWith("wikipedia_zh_all_nopic", StringComparison.Ordinal)) return 1;
            if (name.StartsWith("wikipedia_zh_top_mini", StringComparison.Ordinal)) return 2;
            if (name.StartsWith("wikipedia_zh", StringComparison.Ordinal)) return 3;
            if (name.Contains("_zh_") || name.Contains("_zh-cn_") || name.Contains("-zh-")) return 4;
            return 5;
        }

        private static int CompareZimPriority(string a, string b)
        {
            int ra = ZimPriorityRank(a);
            int rb = ZimPriorityRank(b);
            if (ra != rb) return ra.CompareTo(rb);
            string na = Path.GetFileName(a);
            string nb = Path.GetFileName(b);
            // Prefer newer dated releases within Chinese Wikipedia variants; deterministic alphabetical otherwise.
            int byName = ra <= 3 ? StringComparer.OrdinalIgnoreCase.Compare(nb, na) : StringComparer.OrdinalIgnoreCase.Compare(na, nb);
            if (byName != 0) return byName;
            int byPath = StringComparer.OrdinalIgnoreCase.Compare(a, b);
            return byPath != 0 ? byPath : StringComparer.Ordinal.Compare(a, b);
        }

        internal const int WikiCommandLimit = 28000;

        internal static string BuildWikiArguments(string exe, int port, IEnumerable<string> candidates,
            out List<string> candidateZims, IList<string> diagnostics)
        {
            var sorted = new List<string>(candidates);
            sorted.Sort(CompareZimPriority);
            candidateZims = new List<string>();
            var args = new StringBuilder("--address=127.0.0.1 --port=");
            args.Append(port.ToString(CultureInfo.InvariantCulture));
            // ProcessStartInfo quotes the executable and adds a space. Count UTF-16
            // code units for the complete CreateProcessW command, including the NUL.
            int overhead = OwnedTool.QuotePath(exe).Length + 2;
            foreach (string relative in sorted)
            {
                string quoted = OwnedTool.QuotePath(relative);
                if (overhead + args.Length + 1 + quoted.Length > WikiCommandLimit)
                {
                    diagnostics.Add("ZIM 命令行达到安全长度上限，已截断 " +
                        (sorted.Count - candidateZims.Count).ToString(CultureInfo.InvariantCulture) + " 个低优先级书库。");
                    break;
                }
                args.Append(' ').Append(quoted);
                candidateZims.Add(relative);
            }
            return args.ToString();
        }

        private static XElement ReadWikiPage(OwnedTool tool, Uri page, CancellationToken token)
        {
            const int limit = 2 * 1024 * 1024;
            token.ThrowIfCancellationRequested();
            if (tool.HasExited || !ServerRun.OwnsListener(tool.ProcessId, page.Port)) return null;
            var request = (HttpWebRequest)WebRequest.Create(page);
            request.Proxy = null;
            request.AllowAutoRedirect = false;
            request.KeepAlive = false;
            request.Timeout = request.ReadWriteTimeout = 2500;
            try
            {
                using (var timeout = CancellationTokenSource.CreateLinkedTokenSource(token))
                using (timeout.Token.Register(request.Abort))
                {
                    timeout.CancelAfter(3000);
                    using (var response = (HttpWebResponse)request.GetResponse())
                    {
                        if (response.StatusCode != HttpStatusCode.OK || response.ContentLength > limit) return null;
                        using (var stream = response.GetResponseStream())
                        using (var body = new MemoryStream())
                        {
                            // Bound bytes even for chunked responses and multibyte XML.
                            byte[] buffer = new byte[16384];
                            int count;
                            while ((count = stream.Read(buffer, 0, Math.Min(buffer.Length, limit + 1 - (int)body.Length))) > 0)
                            {
                                if (body.Length + count > limit) return null;
                                body.Write(buffer, 0, count);
                            }
                            if (response.ContentLength >= 0 && response.ContentLength != body.Length) return null;
                            body.Position = 0;
                            var settings = new XmlReaderSettings
                            {
                                XmlResolver = null, DtdProcessing = DtdProcessing.Prohibit, MaxCharactersInDocument = limit
                            };
                            using (var reader = XmlReader.Create(body, settings))
                            {
                                XElement feed = XDocument.Load(reader).Root;
                                if (feed == null || feed.Name.LocalName != "feed" || timeout.IsCancellationRequested ||
                                    tool.HasExited || !ServerRun.OwnsListener(tool.ProcessId, page.Port)) return null;
                                return feed;
                            }
                        }
                    }
                }
            }
            catch (WebException error) { if (error.Response != null) error.Response.Close(); }
            catch (IOException) { }
            catch (ObjectDisposedException) { }
            catch (XmlException) { }
            token.ThrowIfCancellationRequested();
            return null;
        }

        private static HashSet<string> ReadWikiCatalog(OwnedTool tool, CancellationToken token,
            List<string> candidates, IList<string> diagnostics)
        {
            var origin = new Uri(OwnedTool.LoopbackUrl(tool.Url));
            var books = WikiBookNames(candidates);
            foreach (string path in new[] { "catalog/v2/entries?count=-1", "catalog/v2/entries", "catalog/root.xml" })
            {
                Uri page = new Uri(origin, path);
                XElement feed = ReadWikiPage(tool, page, token);
                if (feed == null) continue;

                // A valid first feed (including an empty one) is authoritative.
                // Keep only distinct entry identities and confirmed paths across pages.
                var visited = new HashSet<string>(StringComparer.Ordinal) { page.AbsoluteUri };
                var entries = new Dictionary<string, string>(StringComparer.Ordinal);
                long? total = null;
                bool truncated = false;
                while (true)
                {
                    token.ThrowIfCancellationRequested();
                    string href = null;
                    bool hasNext = false, hasTotal = false;
                    foreach (XElement item in feed.Elements())
                    {
                        if (item.Name.LocalName == "entry")
                        {
                            if (!MatchWikiEntry(item, books, entries)) truncated = true;
                        }
                        else if (item.Name.LocalName == "totalResults")
                        {
                            long value;
                            if (hasTotal || item.HasElements ||
                                !Int64.TryParse(item.Value.Trim(), NumberStyles.None, CultureInfo.InvariantCulture, out value) ||
                                (total.HasValue && value != total.Value)) truncated = true;
                            else total = value;
                            hasTotal = true;
                        }
                        else if (item.Name.LocalName == "link" && (string)item.Attribute("rel") == "next")
                        {
                            // Multiple next links are ambiguous. Never follow either.
                            href = hasNext ? null : (string)item.Attribute("href");
                            hasNext = true;
                        }
                    }
                    if (!hasNext) break;
                    Uri next;
                    if (visited.Count >= 64 || String.IsNullOrWhiteSpace(href) || href.Length > 4096 ||
                        !Uri.TryCreate(page, href, out next) || next.Scheme != origin.Scheme ||
                        next.Host != origin.Host || next.Port != origin.Port || !next.IsLoopback ||
                        next.UserInfo.Length != 0 || next.Fragment.Length != 0 || !visited.Add(next.AbsoluteUri))
                    {
                        truncated = true;
                        break;
                    }
                    page = next;
                    feed = ReadWikiPage(tool, page, token);
                    if (feed == null) { truncated = true; break; }
                }
                if (truncated || (total.HasValue && entries.Count != total.Value))
                    diagnostics.Add("kiwix_catalog_truncated 书库目录不完整，已读取去重条目 " +
                        entries.Count.ToString(CultureInfo.InvariantCulture) + " / " +
                        (total.HasValue ? total.Value.ToString(CultureInfo.InvariantCulture) : "未知") +
                        "，仅列出实际确认的挂载。");
                var confirmed = new HashSet<string>(entries.Values, StringComparer.OrdinalIgnoreCase);
                confirmed.Remove(null);
                if (confirmed.Count == 0) diagnostics.Add("kiwix_catalog_empty 书库目录为空或无可核实的条目。");
                return confirmed;
            }
            token.ThrowIfCancellationRequested();
            diagnostics.Add("kiwix_catalog_unavailable 书库目录查询失败，无法核实挂载。");
            return new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        }

        private static void RegisterBookName(Dictionary<string, string> books, string name, string path)
        {
            string previous;
            // A bare book name may describe several editions or files. Do not guess which one mounted.
            if (books.TryGetValue(name, out previous) && previous != path) books[name] = null;
            else books[name] = path;
        }

        private static Dictionary<string, string> WikiBookNames(List<string> candidateZims)
        {
            var books = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            foreach (string path in candidateZims)
            {
                string stem = Path.GetFileNameWithoutExtension(path);
                RegisterBookName(books, Path.GetFileName(path), path);
                RegisterBookName(books, stem, path);
                // Kiwix Name metadata can omit the dated release and Wikimedia flavour.
                string logical = System.Text.RegularExpressions.Regex.Replace(stem, @"_[0-9]{4}-[0-9]{2}[a-z]?$", "");
                RegisterBookName(books, logical, path);
                RegisterBookName(books, System.Text.RegularExpressions.Regex.Replace(logical, @"_(mini|nopic|maxi)$", ""), path);
            }
            return books;
        }

        private static bool MatchWikiEntry(XElement entry, Dictionary<string, string> books,
            Dictionary<string, string> entries)
        {
            string id = null, slug = null, name = null, match = null;
            bool conflict = false;
            foreach (XElement field in entry.Elements())
            {
                string key;
                bool contentLink = field.Name.LocalName == "link";
                if (contentLink)
                {
                    const string prefix = "/content/";
                    string href = (string)field.Attribute("href");
                    if (href == null || !href.StartsWith(prefix, StringComparison.Ordinal)) continue;
                    if (href.Length > 4096) return false;
                    // Content links supply identifiers, never navigation targets.
                    key = Uri.UnescapeDataString(href.Substring(prefix.Length).TrimEnd('/'));
                    if (key.Length > 0) slug = "link:" + key;
                }
                else if (!field.HasElements && (field.Name.LocalName == "name" || field.Name.LocalName == "id"))
                {
                    key = field.Value.Trim();
                    if (key.Length > 4096) return false;
                    if (key.Length == 0) continue;
                    if (field.Name.LocalName == "id")
                    {
                        if (id != null) return false;
                        id = "id:" + key;
                    }
                    else name = "name:" + key;
                }
                else continue;

                string path;
                if (key.Length == 0 || !books.TryGetValue(key, out path) || path == null)
                {
                    // A generic Name must not override a link to a different or ambiguous edition.
                    if (contentLink) conflict = true;
                    continue;
                }
                if (match != null && match != path) conflict = true;
                match = path;
            }

            // Older feeds may omit the Atom ID. Never count a repeated ID twice
            // or use conflicting copies of it to confirm two books.
            string identity = id ?? slug ?? name;
            if (identity == null) return false;
            if (conflict) match = null;
            string previous;
            if (entries.TryGetValue(identity, out previous) && previous != match)
            {
                entries[identity] = null;
                return false;
            }
            entries[identity] = match;
            return true;
        }

        private OwnedTool EnsureWiki(CancellationToken token)
        {
            string url = null;
            List<string> candidateZims = null;
            var diagnostics = new List<string>();
            return EnsureService(wikiSlot, startToken =>
            {
                string exe = Path.Combine(root, "runtimes", "windows-x64-kiwix", "kiwix-serve.exe");
                if (!File.Exists(exe))
                    throw new FileNotFoundException("盘内缺少离线维基运行器 runtimes\\windows-x64-kiwix\\kiwix-serve.exe。请核对资料清单。", exe);
                var zims = DiscoverZimFiles(root, diagnostics, startToken);
                int port = ServerRun.AvailablePort();
                url = "http://127.0.0.1:" + port.ToString(CultureInfo.InvariantCulture) + "/";
                string args = BuildWikiArguments(exe, port, zims, out candidateZims, diagnostics);
                lock (snapshotLock) { wikiWarnings = wikiDiagnostics = String.Join(Environment.NewLine, diagnostics); }
                if (candidateZims.Count == 0)
                    throw new FileNotFoundException("盘内未找到可挂载的 ZIM 文件（已扫描 resources\\wiki 与 resources\\zim）。" +
                        Environment.NewLine + wikiWarnings);
                startToken.ThrowIfCancellationRequested();
                return OwnedTool.Start(root, "kiwix", exe, args, false);
            }, token, (tool, startToken) =>
            {
                tool.WaitForHttp(url, startToken);
                var confirmed = ReadWikiCatalog(tool, startToken, candidateZims, diagnostics);
                var missing = candidateZims.FindAll(path => !confirmed.Contains(path));
                foreach (string path in missing) diagnostics.Add("zim_unconfirmed:" + path + " 未确认挂载。");
                startToken.ThrowIfCancellationRequested();
                lock (snapshotLock)
                {
                    mountedZims = candidateZims.FindAll(confirmed.Contains);
                    unconfirmedZims = missing;
                    wikiWarnings = String.Join(Environment.NewLine, diagnostics);
                }
            });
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
                OwnedTool run = EnsureService(transcriptionSlot,
                    startToken => OwnedTool.Start(root, "whisper", exe, args, false), token);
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
                finally
                {
                    StopResult stop = StopSlotAsync(transcriptionSlot).GetAwaiter().GetResult();
                    TranscriptionDiagnostics = run.Details + Environment.NewLine + stop.Diagnostic;
                    if (!stop.ExitedCleanly) throw new InvalidOperationException(stop.Diagnostic);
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
            return WriteCodexConfig(root, chatUrl, modelLabel, 8192);
        }

        internal static string WriteCodexConfig(string root, string chatUrl, string modelLabel, int modelContextWindow)
        {
            if (modelContextWindow < 1024 || modelContextWindow > 1048576)
                throw new ArgumentOutOfRangeException("modelContextWindow", "模型上下文窗口必须在 1024 到 1048576 token 之间。");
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
                "model_context_window = " + modelContextWindow.ToString(CultureInfo.InvariantCulture) + "\n" +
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
            return LaunchCodexTerminal(chatUrl, modelLabel, 8192);
        }

        internal Process LaunchCodexTerminal(string chatUrl, string modelLabel, int modelContextWindow)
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
                WriteCodexConfig(root, chatUrl, modelLabel, modelContextWindow);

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
            disposed = true;
            StopAll();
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
        private static readonly object controlStartLock = new object();
        private static readonly UTF8Encoding controlEncoding = new UTF8Encoding(false);
        private readonly Process process;
        private readonly string toolName;
        private readonly string details;
        private readonly bool watchStdin;
        private readonly object stopLock = new object();
        private readonly Queue<string> tail = new Queue<string>();
        private readonly TaskCompletionSource<Dictionary<string, object>> ready =
            new TaskCompletionSource<Dictionary<string, object>>();
        private volatile TaskCompletionSource<Dictionary<string, object>> bindingAck;
        private StreamWriter log;
        private string logPath;
        private string logError;
        private int processId;
        private bool handleDisposed;
        private StopResult lastStopResult;

        private OwnedTool(string root, string name, Process process, bool watchStdin)
        {
            this.process = process;
            this.toolName = name;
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
        internal int ProcessId { get { return processId; } }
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
        internal int ExitCode { get { return process.ExitCode; } }
        internal string Details
        {
            get
            {
                return details + Environment.NewLine +
                    (logError == null ? "日志 " + logPath : "日志写入失败 " + logError);
            }
        }

        private static bool StartWithControlPipe(Process child)
        {
            // Framework 4.x auto-flushes its stdin writer inside Process.Start.
            // On CP 65001 this can emit a BOM before we even get the BaseStream.
            // Serialize Web/LAN starts and restore the same console code page
            // and preamble policy immediately after the writer is constructed.
            lock (controlStartLock)
            {
                Encoding original = Console.InputEncoding;
                if (original.CodePage != controlEncoding.CodePage || original.GetPreamble().Length == 0)
                    return child.Start();
                Console.InputEncoding = controlEncoding;
                try { return child.Start(); }
                finally { Console.InputEncoding = original; }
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
                bool started = watchStdin ? StartWithControlPipe(process) : process.Start();
                if (!started) throw new InvalidOperationException("工具未能启动。");
                run.processId = process.Id;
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
            WaitForWebReady(token, false);
        }

        internal void WaitForWebReady(CancellationToken token, bool allowAnyAddress,
            ToolServices.ModelBinding expected = null)
        {
            var elapsed = Stopwatch.StartNew();
            while (elapsed.Elapsed < TimeSpan.FromMinutes(2))
            {
                token.ThrowIfCancellationRequested();
                CheckRunning();
                if (ready.Task.IsCompleted)
                {
                    var message = ready.Task.GetAwaiter().GetResult();
                    string url = LoopbackUrl(message["url"] as string);
                    object context;
                    if (expected != null && (!MatchesBinding(message, expected) ||
                        !message.TryGetValue("effective_ctx", out context) || !Object.Equals(context, expected.Context)))
                        throw new InvalidOperationException("资料服务未确认初始模型绑定。");
                    int port = new Uri(url).Port;
                    if (ServerRun.OwnsListener(process.Id, port, allowAnyAddress) && !process.HasExited &&
                        ServerRun.OwnsListener(process.Id, port, allowAnyAddress))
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

        private static bool MatchesBinding(Dictionary<string, object> message, ToolServices.ModelBinding target)
        {
            object modelId, generation;
            return message.TryGetValue("model_id", out modelId) && Object.Equals(modelId, target.ModelId) &&
                message.TryGetValue("generation", out generation) && (generation is int || generation is long) &&
                Convert.ToInt64(generation, CultureInfo.InvariantCulture) == target.Generation;
        }

        // ToolServices serializes writers. Only the inherited pipe can change
        // this process's model, and only its own stdout can acknowledge it.
        internal bool TryBindModel(ToolServices.ModelBinding target)
        {
            string id = Guid.NewGuid().ToString("N");
            var ack = new TaskCompletionSource<Dictionary<string, object>>();
            try
            {
                bindingAck = ack;
                lock (stopLock)
                {
                    if (!watchStdin || handleDisposed || process.HasExited) return false;
                    string line = new JavaScriptSerializer().Serialize(
                        new { @event = "model", id = id, url = target.Endpoint, ctx = target.Context,
                            model_id = target.ModelId, generation = target.Generation });
                    byte[] frame = controlEncoding.GetBytes(line + "\n");
                    Stream pipe = process.StandardInput.BaseStream;
                    pipe.Write(frame, 0, frame.Length);
                    pipe.Flush();
                }
                if (ack.Task.Wait(2000))
                {
                    var reply = ack.Task.Result;
                    object messageId;
                    if (reply.TryGetValue("id", out messageId) && Object.Equals(messageId, id) &&
                        Object.Equals(reply["event"], target.Endpoint == null ? "model-unbound" : "model-bound") &&
                        MatchesBinding(reply, target)) return true;
                }
                WriteLog("模型绑定未获确认，正在关闭此资料服务。");
                return false;
            }
            catch (IOException) { return false; }
            catch (InvalidOperationException) { return false; }
            catch (Win32Exception) { return false; }
            finally { bindingAck = null; }
        }

        private void OnOutput(object sender, DataReceivedEventArgs args)
        {
            OnError(sender, args);
            if (!watchStdin || args.Data == null) return;
            var ack = bindingAck;
            if (ready.Task.IsCompleted && ack == null) return;
            try
            {
                var message = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(args.Data);
                object eventName;
                object url;
                if (ack != null)
                {
                    if (message != null && message.TryGetValue("event", out eventName) &&
                        (Object.Equals(eventName, "model-bound") || Object.Equals(eventName, "model-unbound") ||
                         Object.Equals(eventName, "model-stale")))
                        ack.TrySetResult(message);
                    return;
                }
                if (message == null || !message.TryGetValue("event", out eventName) ||
                    !String.Equals(eventName as string, "ready", StringComparison.Ordinal) ||
                    !message.TryGetValue("url", out url))
                    throw new FormatException("资料服务没有返回约定的就绪消息。");
                if (toolName == "ke-web-lan")
                {
                    object shareable;
                    if (!message.TryGetValue("shareable", out shareable) || !Object.Equals(shareable, true))
                    {
                        object reasonValue;
                        message.TryGetValue("unavailable_reason", out reasonValue);
                        string reason = reasonValue as string;
                        if (String.IsNullOrWhiteSpace(reason))
                            reason = "未确认可共享的私网网卡，请检查局域网连接和资料服务版本。";
                        throw new InvalidOperationException("局域网共享不可用：" + reason);
                    }
                }
                ready.TrySetResult(message);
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
            const string prefix = "http://127.0.0.1:";
            string portString = value != null && value.StartsWith(prefix, StringComparison.OrdinalIgnoreCase)
                ? value.Substring(prefix.Length) : "";
            if (portString.EndsWith("/", StringComparison.Ordinal))
                portString = portString.Substring(0, portString.Length - 1);
            int port;
            if (!Int32.TryParse(portString, NumberStyles.None, CultureInfo.InvariantCulture, out port) ||
                port < 1 || port > 65535 || portString.IndexOf('\0') >= 0)
                throw new FormatException("工具就绪地址必须是 127.0.0.1 的 HTTP 根地址，且带有有效端口。");
            return prefix + port.ToString(CultureInfo.InvariantCulture) + "/";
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

        internal StopResult Stop()
        {
            return Stop(2000, 2000, true);
        }

        internal StopResult Stop(int gracefulTimeoutMs, int killTimeoutMs, bool killOnTimeout)
        {
            lock (stopLock)
            {
                if (handleDisposed)
                {
                    return lastStopResult ?? new StopResult(true, false, processId, toolName, toolName + " 已退出。");
                }
                bool exited = false;
                bool timedOut = false;
                string diag = null;
                try
                {
                    if (watchStdin && processId != 0)
                    {
                        // The original writer owns the BaseStream. Closing it sends EOF
                        // even when there was no model update during this run.
                        try { process.StandardInput.Close(); }
                        catch (IOException error) { WriteLog("资料服务输入管道关闭时系统报告 " + error.Message); }
                        catch (InvalidOperationException) { }
                    }
                    if (process.HasExited)
                    {
                        exited = true;
                        diag = toolName + " 已退出（PID " + processId + "）。";
                    }
                    else
                    {
                        if (watchStdin) exited = process.WaitForExit(gracefulTimeoutMs);
                        if (!exited && !process.HasExited)
                        {
                            if (killOnTimeout)
                            {
                                process.Kill();
                                exited = process.WaitForExit(killTimeoutMs);
                            }
                            else
                            {
                                exited = process.WaitForExit(killTimeoutMs);
                            }
                        }
                        else
                        {
                            exited = true;
                        }
                        if (!exited && !process.HasExited)
                        {
                            timedOut = true;
                            diag = "停止 " + toolName + " 超时，进程仍未确认退出（PID " + processId + "）。";
                            WriteLog(diag);
                        }
                        else
                        {
                            exited = true;
                            diag = toolName + " 已确认退出（PID " + processId + "）。";
                            WriteLog(diag);
                        }
                    }
                }
                catch (Exception error)
                {
                    // A failed handle operation is not confirmation that a live
                    // process exited. Keep its handle and PID available for a retry.
                    exited = processId == 0;
                    diag = exited ? toolName + " 未启动。" :
                        "停止 " + toolName + " 时未确认退出（PID " + processId + "）：" + error.Message;
                    WriteLog(diag);
                }

                lastStopResult = new StopResult(exited, timedOut, processId, toolName, diag);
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
            Stop();
        }
    }
}
