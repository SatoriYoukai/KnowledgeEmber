using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using KnowledgeEmber.Web;

namespace KnowledgeEmber.Coding;

internal sealed class CodingApiEndpoints
{
    private readonly WorkspaceSandbox sandbox;
    private readonly object runGate = new();
    private bool executingCommand;
    private static readonly HttpClient ProbeHttp = LocalHttpClientFactory.CreateLocalClient(TimeSpan.FromSeconds(5));
    private readonly Func<ModelEndpoint> getBoundModel;
    private readonly string sessionToken;
    private sealed record ActiveRun(string Id, string Task, ModelEndpoint Model, CancellationTokenSource Source);
    private ActiveRun? activeRun;

    internal CodingApiEndpoints(string keRoot, Func<ModelEndpoint> getBoundModel)
    {
        this.getBoundModel = getBoundModel;
        sandbox = new WorkspaceSandbox(keRoot);
        sessionToken = Convert.ToHexString(RandomNumberGenerator.GetBytes(32)).ToLowerInvariant();
    }

    internal WorkspaceSandbox Sandbox => sandbox;

    // Use the launcher's binding even if the workbench still has an old URL in session storage.
    // Uri.AbsoluteUri omits an explicit port 80, which the shared endpoint validator requires.
    private static string BoundAddress(ModelEndpoint model) =>
        model.Url is Uri url ? $"{url.Scheme}://{url.Host}:{url.Port}" : "";

    private static object Failure(string error, string message) => new { error, message };

    private static CheckpointSummary DisplayCheckpoint(CheckpointSummary checkpoint) => checkpoint with
    {
        PromptSummary = CodingTools.RedactPaths(checkpoint.PromptSummary),
        Files = checkpoint.Files.Select(file => file with
        {
            Path = CodingTools.RedactPaths(file.Path),
            BackupFile = null,
            BeforeSha256 = null,
            UnifiedDiff = CodingTools.RedactPaths(file.UnifiedDiff)
        }).ToList()
    };

    // Call under runGate. An A -> B -> A switch invalidates old drafts too.
    private WorkspaceSandbox.Context RequireWorkspace(JsonElement body)
    {
        var current = sandbox.Capture();
        if (body.ValueKind != JsonValueKind.Object ||
            !body.TryGetProperty("workspaceId", out var id) || id.ValueKind != JsonValueKind.String ||
            string.IsNullOrWhiteSpace(id.GetString()) || id.GetString() != current.WorkspaceId ||
            !body.TryGetProperty("workspaceVersion", out var version) || version.ValueKind != JsonValueKind.Number ||
            !version.TryGetInt64(out long value) || value != current.WorkspaceVersion)
            throw WorkspaceMismatch();
        return current;
    }

    // Unqualified reads stay available to older clients. Resolve qualified reads
    // against a frozen root, never against a second lookup after validation.
    private WorkspaceSandbox.Context CaptureForRead(IQueryCollection query)
    {
        lock (runGate)
        {
            var current = sandbox.Capture();
            if ((query.TryGetValue("workspaceId", out var id) && (id.Count != 1 || id[0] != current.WorkspaceId)) ||
                (query.TryGetValue("workspaceVersion", out var version) &&
                 (version.Count != 1 || !long.TryParse(version[0], out long value) || value != current.WorkspaceVersion)))
                throw WorkspaceMismatch();
            return current;
        }
    }

    private static CheckpointException WorkspaceMismatch() =>
        new("workspace_mismatch", "工作区、版本或运行任务已变化，操作已拒绝。请保留草稿并核对工作区。");

    private object WorkspaceView()
    {
        lock (runGate)
        {
            var current = sandbox.Capture();
            return new
            {
                active = current.WorkspaceId, workspaceId = current.WorkspaceId, workspaceVersion = current.WorkspaceVersion,
                defaultRoot = "user/workspace", workspaces = sandbox.ListWorkspaces()
            };
        }
    }

    // The constructor creates a starter workspace. Bootstrap reads its identity
    // via GET /workspaces. No POST is an implicit first selection.
    private object ChangeWorkspace(JsonElement body, Func<string> select)
    {
        lock (runGate)
        {
            RequireWorkspace(body);
            RequireIdle();
            select();
            return WorkspaceView();
        }
    }

    // Call under runGate. Only the specific run observed by the caller may be
    // stopped. An idle cancel with just the workspace reference is a no-op.
    private CancellationTokenSource? CancellationTarget(JsonElement body)
    {
        RequireWorkspace(body);
        var run = activeRun;
        if (run != null && !body.TryGetProperty("runId", out _)) throw WorkspaceMismatch();
        foreach (var field in body.EnumerateObject())
        {
            if (field.Name is "workspaceId" or "workspaceVersion") continue;
            var value = field.Value;
            if (run == null) throw WorkspaceMismatch();
            bool matches = field.Name switch
            {
                "runId" => value.ValueKind == JsonValueKind.String && value.GetString() == run.Id,
                "task" => value.ValueKind == JsonValueKind.String && value.GetString() == run.Task,
                "model_id" => value.ValueKind is JsonValueKind.String or JsonValueKind.Null && value.GetString() == run.Model.ModelId,
                "generation" => value.ValueKind == JsonValueKind.Number && value.TryGetInt64(out long generation)
                    && generation == run.Model.Generation,
                _ => false
            };
            if (!matches) throw WorkspaceMismatch();
        }
        return run?.Source;
    }

    // Manual saves and restores cannot interleave with an active turn:
    // rollback must never undo another client's successful write.
    private void RequireIdle()
    {
        if (executingCommand || activeRun != null)
            throw new CheckpointException("workspace_busy", "任务正在运行，请结束任务后再修改工作区。");
    }

    internal async Task HandleAsync(HttpContext context)
    {
        if (!IsSafeLoopbackRequest(context, out int rejectStatus, out string rejectReason))
        {
            context.Response.StatusCode = rejectStatus;
            await context.Response.WriteAsJsonAsync(Failure("forbidden", rejectReason));
            return;
        }

        string path = (context.Request.Path.Value ?? string.Empty).TrimEnd('/').ToLowerInvariant();
        string method = context.Request.Method.ToUpperInvariant();

        context.Response.Headers.CacheControl = "no-store";
        try
        {
            if (path == "/api/coding/bootstrap" && method == "GET")
            {
                if (context.Request.Headers["X-KE-Bootstrap"].ToString() != "1")
                {
                    context.Response.StatusCode = StatusCodes.Status403Forbidden;
                    await context.Response.WriteAsJsonAsync(Failure("forbidden", "缺少引导头 X-KE-Bootstrap。"));
                    return;
                }
                bool hasCodex = File.Exists(Path.Combine(sandbox.KeRoot, "runtimes", "windows-x64-codex", "codex.exe"));
                await context.Response.WriteAsJsonAsync(new { token = sessionToken, hasCodex });
                return;
            }

            if (!VerifyToken(context))
            {
                context.Response.StatusCode = StatusCodes.Status403Forbidden;
                await context.Response.WriteAsJsonAsync(Failure("forbidden", "会话令牌无效，请刷新编程工作台页面。"));
                return;
            }

            switch (path)
            {
                case "/api/coding/status" when method == "GET":
                {
                    var model = getBoundModel();
                    using var probe = CancellationTokenSource.CreateLinkedTokenSource(context.RequestAborted, model.Revoked);
                    var info = await ToolProtocol.ProbeEndpointAsync(ProbeHttp, BoundAddress(model), probe.Token, model.Context);
                    probe.Token.ThrowIfCancellationRequested();
                    await context.Response.WriteAsJsonAsync(new
                    {
                        model_id = model.ModelId,
                        generation = model.Generation,
                        reachable = info.Reachable,
                        error = info.Reachable ? null : "model_unavailable",
                        endpoint = info.Endpoint,
                        model = info.ModelAlias,
                        contextLength = info.ContextLength,
                        detail = info.Detail
                    });
                    return;
                }

                case "/api/coding/workspaces" when method == "GET":
                    await context.Response.WriteAsJsonAsync(WorkspaceView());
                    return;

                case "/api/coding/workspaces/select" when method == "POST":
                {
                    using var doc = await ReadJsonBodyAsync(context);
                    await context.Response.WriteAsJsonAsync(ChangeWorkspace(doc.RootElement,
                        () => sandbox.SelectWorkspace(doc.RootElement.GetProperty("path").GetString() ?? "")));
                    return;
                }

                case "/api/coding/workspaces/template" when method == "POST":
                {
                    using var doc = await ReadJsonBodyAsync(context);
                    await context.Response.WriteAsJsonAsync(ChangeWorkspace(doc.RootElement, () =>
                    {
                        string tpl = doc.RootElement.TryGetProperty("template", out var t) ? t.GetString() ?? "python-cli" : "python-cli";
                        string name = doc.RootElement.TryGetProperty("name", out var n) ? n.GetString() ?? "" : "";
                        return sandbox.CreateStarterProject(tpl, name);
                    }));
                    return;
                }

                case "/api/coding/files" when method == "GET":
                {
                    var workspace = CaptureForRead(context.Request.Query);
                    var res = new CodingTools(workspace).ListFiles(".", 4);
                    var items = CollectFlatFiles(workspace.WorkspaceRoot);
                    await context.Response.WriteAsJsonAsync(new
                    {
                        workspace = workspace.WorkspaceId, workspaceId = workspace.WorkspaceId,
                        workspaceVersion = workspace.WorkspaceVersion, tree = res.Output, files = items
                    });
                    return;
                }

                case "/api/coding/file" when method == "GET":
                {
                    string relPath = context.Request.Query["path"].ToString();
                    var workspace = CaptureForRead(context.Request.Query);
                    var (rel, full) = workspace.ResolveSafePath(relPath, allowMissingLeaf: false);
                    string content = WorkspaceSandbox.ReadUtf8(full);
                    await context.Response.WriteAsJsonAsync(new
                    {
                        workspaceId = workspace.WorkspaceId, workspaceVersion = workspace.WorkspaceVersion,
                        path = rel, content
                    });
                    return;
                }

                case "/api/coding/file" when method == "POST":
                {
                    using var doc = await ReadJsonBodyAsync(context);
                    ToolExecutionResult res;
                    CheckpointSummary? cp;
                    lock (runGate)
                    {
                        var workspace = RequireWorkspace(doc.RootElement);
                        RequireIdle();
                        string relPath = doc.RootElement.GetProperty("path").GetString() ?? "";
                        string content = doc.RootElement.GetProperty("content").GetString() ?? "";
                        var session = new CheckpointManager(workspace).BeginTurn($"手动保存 {relPath}");
                        try { res = new CodingTools(workspace).WriteFile(relPath, content, session); }
                        finally { cp = session.Commit(); }
                    }
                    await context.Response.WriteAsJsonAsync(new { ok = res.Ok, error = res.Error, message = res.Output, diff = res.Diff, checkpointId = cp?.Id });
                    return;
                }

                case "/api/coding/checkpoints" when method == "GET":
                {
                    var workspace = CaptureForRead(context.Request.Query);
                    var manager = new CheckpointManager(workspace);
                    await context.Response.WriteAsJsonAsync(new
                    {
                        workspaceId = workspace.WorkspaceId, workspaceVersion = workspace.WorkspaceVersion,
                        items = manager.ListCheckpoints(25).Select(DisplayCheckpoint).ToArray(),
                        damaged = manager.DamagedCheckpoints
                    });
                    return;
                }

                case "/api/coding/checkpoints/restore" when method == "POST":
                {
                    using var doc = await ReadJsonBodyAsync(context);
                    CheckpointSummary restored;
                    lock (runGate)
                    {
                        var workspace = RequireWorkspace(doc.RootElement);
                        RequireIdle();
                        string id = doc.RootElement.GetProperty("id").GetString() ?? "";
                        restored = new CheckpointManager(workspace).RestoreCheckpoint(id);
                    }
                    await context.Response.WriteAsJsonAsync(new { ok = true, restored = DisplayCheckpoint(restored) });
                    return;
                }

                case "/api/coding/exec" when method == "POST":
                {
                    using var doc = await ReadJsonBodyAsync(context);
                    WorkspaceSandbox.Context workspace;
                    lock (runGate)
                    {
                        workspace = RequireWorkspace(doc.RootElement);
                        RequireIdle();
                        executingCommand = true;
                    }
                    ToolExecutionResult res;
                    try
                    {
                        string cmd = doc.RootElement.GetProperty("command").GetString() ?? "";
                        int timeout = doc.RootElement.TryGetProperty("timeoutSec", out var ts) && ts.TryGetInt32(out int v) ? v : 45;
                        res = await new CodingTools(workspace).RunCommandAsync(cmd, timeout, null, context.RequestAborted);
                    }
                    finally
                    {
                        lock (runGate) executingCommand = false;
                    }
                    await context.Response.WriteAsJsonAsync(new { ok = res.Ok, error = res.Error, output = res.Output });
                    return;
                }

                case "/api/coding/agent/run" when method == "POST":
                {
                    using var doc = await ReadJsonBodyAsync(context);
                    var rootEl = doc.RootElement;
                    var model = getBoundModel();
                    string runId = Guid.NewGuid().ToString("N")[..12];
                    using var linkedCts = CancellationTokenSource.CreateLinkedTokenSource(context.RequestAborted, model.Revoked);

                    using var writeLock = new SemaphoreSlim(1, 1);

                    async Task EmitSseAsync(string eventName, object data)
                    {
                        if (context.RequestAborted.IsCancellationRequested) return;
                        await writeLock.WaitAsync(CancellationToken.None);
                        try
                        {
                            string payload = $"event: {eventName}\ndata: {JsonSerializer.Serialize(data)}\n\n";
                            await context.Response.WriteAsync(payload, CancellationToken.None);
                            await context.Response.Body.FlushAsync(CancellationToken.None);
                        }
                        catch (Exception ex) when (ex is OperationCanceledException or IOException or ObjectDisposedException)
                        {
                            // A failed stream must also stop the model and future edits.
                            try { linkedCts.Cancel(); } catch (ObjectDisposedException) { }
                        }
                        finally { writeLock.Release(); }
                    }

                    CodingAgentLoop agent;
                    AgentRunRequest req;
                    lock (runGate)
                    {
                        var workspace = RequireWorkspace(rootEl);
                        RequireIdle();
                        req = new AgentRunRequest(
                            Endpoint: BoundAddress(model),
                            Task: rootEl.TryGetProperty("task", out var tk) ? tk.GetString() ?? "" : "",
                            Mode: rootEl.TryGetProperty("mode", out var md) ? md.GetString() ?? "agent" : "agent",
                            VerifyCommand: rootEl.TryGetProperty("verifyCommand", out var vc) ? vc.GetString() ?? "" : "",
                            MaxSteps: rootEl.TryGetProperty("maxSteps", out var ms) && ms.TryGetInt32(out int msv) ? msv : 10,
                            AutoVerify: !rootEl.TryGetProperty("autoVerify", out var av) || av.GetBoolean(),
                            ContextLimit: model.Context
                        );
                        agent = new CodingAgentLoop(workspace);
                        activeRun = new(runId, req.Task, model, linkedCts);
                    }
                    try
                    {
                        context.Response.StatusCode = StatusCodes.Status200OK;
                        context.Response.ContentType = "text/event-stream; charset=utf-8";
                        await EmitSseAsync("run_started", new { runId, model_id = model.ModelId, generation = model.Generation });
                        await agent.RunAsync(req, EmitSseAsync, linkedCts.Token);
                    }
                    catch (Exception ex)
                    {
                        var failure = ex switch
                        {
                            CheckpointException failureState => Failure(failureState.Code, failureState.Message),
                            OperationCanceledException when model.Revoked.IsCancellationRequested =>
                                Failure("model_unavailable", "模型服务已切换或停止，请重新发起任务。"),
                            OperationCanceledException when linkedCts.IsCancellationRequested =>
                                Failure("cancelled", "任务已停止。"),
                            HttpRequestException { StatusCode: null } or OperationCanceledException =>
                                Failure("model_unavailable", "本机模型未绑定或连接失败，请检查启动器。"),
                            HttpRequestException or JsonException or InvalidOperationException =>
                                Failure("model_error", "本机模型响应异常，请稍后重试。"),
                            ArgumentException => Failure("invalid_request", "请检查任务描述及编程模式。"),
                            UnauthorizedAccessException or IOException =>
                                Failure("workspace_error", "无法访问工作区，请检查文件与权限。"),
                            _ => Failure("internal_error", "编程任务执行失败。")
                        };
                        await EmitSseAsync("error", failure);
                    }
                    finally
                    {
                        lock (runGate) activeRun = null;
                    }
                    return;
                }

                case "/api/coding/agent/cancel" when method == "POST":
                {
                    using var doc = await ReadJsonBodyAsync(context);
                    CancellationTokenSource? target;
                    lock (runGate) target = CancellationTarget(doc.RootElement);
                    // Do not run cancellation callbacks under the gate. This source
                    // cannot belong to a subsequent run, even if this one finished.
                    try { target?.Cancel(); } catch (ObjectDisposedException) { }
                    await context.Response.WriteAsJsonAsync(new { ok = true });
                    return;
                }

                default:
                    context.Response.StatusCode = StatusCodes.Status404NotFound;
                    await context.Response.WriteAsJsonAsync(Failure("not_found", "未找到编程接口端点。"));
                    return;
            }
        }
        catch (OperationCanceledException) when (context.RequestAborted.IsCancellationRequested)
        {
            // The caller disconnected.
        }
        catch (CheckpointException ex) when (ex.Code == "workspace_mismatch" && !context.Response.HasStarted)
        {
            WorkspaceSandbox.Context current;
            lock (runGate) current = sandbox.Capture();
            context.Response.StatusCode = StatusCodes.Status409Conflict;
            await context.Response.WriteAsJsonAsync(new
            {
                error = ex.Code, message = ex.Message, activeWorkspace = current.WorkspaceId, workspaceId = current.WorkspaceId,
                workspaceVersion = current.WorkspaceVersion
            });
        }
        catch (Exception ex) when (!context.Response.HasStarted)
        {
            var (status, failure) = ex switch
            {
                CheckpointException failureState => (409, Failure(failureState.Code, failureState.Message)),
                ArgumentException or JsonException or KeyNotFoundException or InvalidOperationException =>
                    (400, Failure("invalid_request", "请检查请求格式、字段和路径。")),
                UnauthorizedAccessException => (403, Failure("workspace_error", "无权访问此工作区或文件。")),
                FileNotFoundException or DirectoryNotFoundException =>
                    (404, Failure("workspace_error", "找不到工作区文件或检查点。")),
                IOException or InvalidDataException => (409, Failure("workspace_error", "无法读写工作区数据。")),
                OperationCanceledException => (503, Failure("model_unavailable", "本机模型服务已切换或停止。")),
                _ => (500, Failure("internal_error", "编程工作台暂时无法完成请求。"))
            };
            context.Response.StatusCode = status;
            await context.Response.WriteAsJsonAsync(failure);
        }
    }

    private bool VerifyToken(HttpContext context)
    {
        string provided = context.Request.Headers["X-KE-Coding-Token"].ToString();
        return !string.IsNullOrEmpty(provided)
            && CryptographicOperations.FixedTimeEquals(Encoding.UTF8.GetBytes(provided), Encoding.UTF8.GetBytes(sessionToken));
    }

    private static bool IsSafeLoopbackRequest(HttpContext context, out int status, out string reason)
    {
        status = StatusCodes.Status403Forbidden;
        reason = string.Empty;
        IPAddress? remote = context.Connection.RemoteIpAddress;
        if (remote is not null && !IPAddress.IsLoopback(remote))
        {
            reason = "仅允许本机回环请求。";
            return false;
        }
        string host = context.Request.Host.Host;
        if (!host.Equals("127.0.0.1", StringComparison.OrdinalIgnoreCase))
        {
            reason = "仅接受 127.0.0.1 Host 请求。";
            return false;
        }
        string secFetch = context.Request.Headers["Sec-Fetch-Site"].ToString();
        if (secFetch.Equals("cross-site", StringComparison.OrdinalIgnoreCase))
        {
            reason = "拒绝跨站点请求。";
            return false;
        }
        string origin = context.Request.Headers.Origin.ToString();
        if (!string.IsNullOrEmpty(origin))
        {
            if (!Uri.TryCreate(origin, UriKind.Absolute, out var originUri)
                || originUri.Scheme != Uri.UriSchemeHttp
                || originUri.Host != "127.0.0.1"
                || originUri.Port != context.Connection.LocalPort)
            {
                reason = "Origin 不匹配当前本地监听地址。";
                return false;
            }
        }
        return true;
    }

    private static async Task<JsonDocument> ReadJsonBodyAsync(HttpContext context)
    {
        using var reader = new StreamReader(context.Request.Body, Encoding.UTF8);
        string raw = await reader.ReadToEndAsync(context.RequestAborted);
        if (string.IsNullOrWhiteSpace(raw)) raw = "{}";
        return JsonDocument.Parse(raw, new JsonDocumentOptions { AllowDuplicateProperties = false });
    }

    private static List<string> CollectFlatFiles(string workspace)
    {
        var files = new List<string>();
        if (!Directory.Exists(workspace)) return files;
        var options = new EnumerationOptions { RecurseSubdirectories = true, AttributesToSkip = FileAttributes.ReparsePoint };
        foreach (string full in Directory.EnumerateFiles(workspace, "*", options))
        {
            string rel = Path.GetRelativePath(workspace, full).Replace('\\', '/');
            if (rel.Split('/').Any(s => s.StartsWith('.') || s is "node_modules" or "__pycache__" or "bin" or "obj"))
                continue;
            if ((File.GetAttributes(full) & FileAttributes.ReparsePoint) != 0) continue;
            files.Add(rel);
            if (files.Count >= 400) break;
        }
        files.Sort(StringComparer.OrdinalIgnoreCase);
        return files;
    }
}
