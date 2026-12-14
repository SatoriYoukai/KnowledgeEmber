using System.Collections.Concurrent;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace KnowledgeEmber.Coding;

internal sealed class CodingApiEndpoints
{
    private readonly WorkspaceSandbox sandbox;
    private readonly CheckpointManager checkpoints;
    private readonly CodingTools tools;
    private readonly CodingAgentLoop agent;
    private readonly HttpClient probeHttp = new() { Timeout = TimeSpan.FromSeconds(5) };
    private readonly string sessionToken;
    private readonly ConcurrentDictionary<string, CancellationTokenSource> activeRuns = new();

    internal CodingApiEndpoints(string keRoot)
    {
        sandbox = new WorkspaceSandbox(keRoot);
        checkpoints = new CheckpointManager(sandbox);
        tools = new CodingTools(sandbox);
        agent = new CodingAgentLoop(sandbox, checkpoints, tools);
        sessionToken = Convert.ToHexString(RandomNumberGenerator.GetBytes(32)).ToLowerInvariant();
    }

    internal WorkspaceSandbox Sandbox => sandbox;

    internal async Task HandleAsync(HttpContext context)
    {
        if (!IsSafeLoopbackRequest(context, out int rejectStatus, out string rejectReason))
        {
            context.Response.StatusCode = rejectStatus;
            await context.Response.WriteAsJsonAsync(new { error = rejectReason });
            return;
        }

        string path = (context.Request.Path.Value ?? string.Empty).TrimEnd('/').ToLowerInvariant();
        string method = context.Request.Method.ToUpperInvariant();

        if (path == "/api/coding/bootstrap" && method == "GET")
        {
            if (context.Request.Headers["X-KE-Bootstrap"].ToString() != "1")
            {
                context.Response.StatusCode = StatusCodes.Status403Forbidden;
                await context.Response.WriteAsJsonAsync(new { error = "缺少引导头 X-KE-Bootstrap。" });
                return;
            }
            context.Response.Headers.CacheControl = "no-store";
            bool hasCodex = File.Exists(Path.Combine(sandbox.KeRoot, "runtimes", "windows-x64-codex", "codex.exe"));
            await context.Response.WriteAsJsonAsync(new
            {
                token = sessionToken,
                activeWorkspace = sandbox.ActiveWorkspace,
                defaultWorkspaceRoot = sandbox.DefaultWorkspaceRoot,
                hasCodex
            });
            return;
        }

        if (!VerifyToken(context))
        {
            context.Response.StatusCode = StatusCodes.Status403Forbidden;
            await context.Response.WriteAsJsonAsync(new { error = "会话令牌无效，请刷新编程工作台页面。" });
            return;
        }

        context.Response.Headers.CacheControl = "no-store";

        try
        {
            switch (path)
            {
                case "/api/coding/status" when method == "GET":
                {
                    string endpoint = context.Request.Query["endpoint"].ToString();
                    if (string.IsNullOrWhiteSpace(endpoint))
                    {
                        await context.Response.WriteAsJsonAsync(new
                        {
                            reachable = false,
                            endpoint = "",
                            detail = "未检测到聊天服务端口，请先在启动器启动模型，或手动填入 http://127.0.0.1:端口。",
                            activeWorkspace = sandbox.ActiveWorkspace
                        });
                        return;
                    }
                    var info = await ToolProtocol.ProbeEndpointAsync(probeHttp, endpoint, context.RequestAborted);
                    await context.Response.WriteAsJsonAsync(new
                    {
                        reachable = info.Reachable,
                        endpoint = info.Endpoint,
                        model = info.ModelAlias,
                        contextLength = info.ContextLength,
                        detail = info.Detail,
                        activeWorkspace = sandbox.ActiveWorkspace
                    });
                    return;
                }

                case "/api/coding/workspaces" when method == "GET":
                    await context.Response.WriteAsJsonAsync(new
                    {
                        active = sandbox.ActiveWorkspace,
                        defaultRoot = sandbox.DefaultWorkspaceRoot,
                        workspaces = sandbox.ListWorkspaces()
                    });
                    return;

                case "/api/coding/workspaces/select" when method == "POST":
                {
                    using var doc = await ReadJsonBodyAsync(context);
                    string target = doc.RootElement.GetProperty("path").GetString() ?? "";
                    string active = sandbox.SelectWorkspace(target);
                    await context.Response.WriteAsJsonAsync(new { active, workspaces = sandbox.ListWorkspaces() });
                    return;
                }

                case "/api/coding/workspaces/template" when method == "POST":
                {
                    using var doc = await ReadJsonBodyAsync(context);
                    string tpl = doc.RootElement.TryGetProperty("template", out var t) ? t.GetString() ?? "python-cli" : "python-cli";
                    string name = doc.RootElement.TryGetProperty("name", out var n) ? n.GetString() ?? "" : "";
                    string active = sandbox.CreateStarterProject(tpl, name);
                    await context.Response.WriteAsJsonAsync(new { active, workspaces = sandbox.ListWorkspaces() });
                    return;
                }

                case "/api/coding/files" when method == "GET":
                {
                    var res = tools.ListFiles(".", 4);
                    var items = CollectFlatFiles(sandbox.ActiveWorkspace);
                    await context.Response.WriteAsJsonAsync(new { workspace = sandbox.ActiveWorkspace, tree = res.Output, files = items });
                    return;
                }

                case "/api/coding/file" when method == "GET":
                {
                    string relPath = context.Request.Query["path"].ToString();
                    var (rel, full) = sandbox.ResolveSafePath(relPath, allowMissingLeaf: false);
                    string content = WorkspaceSandbox.ReadUtf8(full);
                    await context.Response.WriteAsJsonAsync(new { path = rel, content });
                    return;
                }

                case "/api/coding/file" when method == "POST":
                {
                    using var doc = await ReadJsonBodyAsync(context);
                    string relPath = doc.RootElement.GetProperty("path").GetString() ?? "";
                    string content = doc.RootElement.GetProperty("content").GetString() ?? "";
                    var session = checkpoints.BeginTurn($"手动保存 {relPath}");
                    var res = tools.WriteFile(relPath, content, session);
                    var cp = session.Commit();
                    await context.Response.WriteAsJsonAsync(new { ok = res.Ok, message = res.Output, diff = res.Diff, checkpointId = cp?.Id });
                    return;
                }

                case "/api/coding/checkpoints" when method == "GET":
                    await context.Response.WriteAsJsonAsync(new { items = checkpoints.ListCheckpoints(25) });
                    return;

                case "/api/coding/checkpoints/restore" when method == "POST":
                {
                    using var doc = await ReadJsonBodyAsync(context);
                    string id = doc.RootElement.GetProperty("id").GetString() ?? "";
                    var restored = checkpoints.RestoreCheckpoint(id);
                    await context.Response.WriteAsJsonAsync(new { ok = true, restored });
                    return;
                }

                case "/api/coding/exec" when method == "POST":
                {
                    using var doc = await ReadJsonBodyAsync(context);
                    string cmd = doc.RootElement.GetProperty("command").GetString() ?? "";
                    int timeout = doc.RootElement.TryGetProperty("timeoutSec", out var ts) && ts.TryGetInt32(out int v) ? v : 45;
                    var res = await tools.RunCommandAsync(cmd, timeout, null, context.RequestAborted);
                    await context.Response.WriteAsJsonAsync(new { ok = res.Ok, output = res.Output });
                    return;
                }

                case "/api/coding/agent/run" when method == "POST":
                {
                    using var doc = await ReadJsonBodyAsync(context);
                    var rootEl = doc.RootElement;
                    string runId = Guid.NewGuid().ToString("N")[..12];
                    var req = new AgentRunRequest(
                        Endpoint: rootEl.TryGetProperty("endpoint", out var ep) ? ep.GetString() ?? "" : "",
                        Task: rootEl.TryGetProperty("task", out var tk) ? tk.GetString() ?? "" : "",
                        Mode: rootEl.TryGetProperty("mode", out var md) ? md.GetString() ?? "agent" : "agent",
                        VerifyCommand: rootEl.TryGetProperty("verifyCommand", out var vc) ? vc.GetString() ?? "" : "",
                        MaxSteps: rootEl.TryGetProperty("maxSteps", out var ms) && ms.TryGetInt32(out int msv) ? msv : 10,
                        AutoVerify: !rootEl.TryGetProperty("autoVerify", out var av) || av.GetBoolean()
                    );

                    using var linkedCts = CancellationTokenSource.CreateLinkedTokenSource(context.RequestAborted);
                    activeRuns[runId] = linkedCts;

                    context.Response.StatusCode = StatusCodes.Status200OK;
                    context.Response.ContentType = "text/event-stream; charset=utf-8";
                    var writeLock = new SemaphoreSlim(1, 1);

                    async Task EmitSseAsync(string eventName, object data)
                    {
                        await writeLock.WaitAsync(CancellationToken.None);
                        try
                        {
                            string payload = $"event: {eventName}\ndata: {JsonSerializer.Serialize(data)}\n\n";
                            await context.Response.WriteAsync(payload, CancellationToken.None);
                            await context.Response.Body.FlushAsync(CancellationToken.None);
                        }
                        catch { }
                        finally { writeLock.Release(); }
                    }

                    try
                    {
                        await EmitSseAsync("run_started", new { runId });
                        await agent.RunAsync(req, EmitSseAsync, linkedCts.Token);
                    }
                    catch (OperationCanceledException)
                    {
                        await EmitSseAsync("error", new { message = "任务已停止。" });
                    }
                    catch (Exception ex)
                    {
                        await EmitSseAsync("error", new { message = ex.Message });
                    }
                    finally
                    {
                        activeRuns.TryRemove(runId, out _);
                    }
                    return;
                }

                case "/api/coding/agent/cancel" when method == "POST":
                {
                    using var doc = await ReadJsonBodyAsync(context);
                    string runId = doc.RootElement.TryGetProperty("runId", out var r) ? r.GetString() ?? "" : "";
                    if (!string.IsNullOrEmpty(runId) && activeRuns.TryGetValue(runId, out var cts))
                        cts.Cancel();
                    else
                        foreach (var ctsAll in activeRuns.Values) ctsAll.Cancel();
                    await context.Response.WriteAsJsonAsync(new { ok = true });
                    return;
                }

                default:
                    context.Response.StatusCode = StatusCodes.Status404NotFound;
                    await context.Response.WriteAsJsonAsync(new { error = "未找到编程接口端点。" });
                    return;
            }
        }
        catch (Exception ex) when (ex is ArgumentException or JsonException or KeyNotFoundException)
        {
            context.Response.StatusCode = StatusCodes.Status400BadRequest;
            await context.Response.WriteAsJsonAsync(new { error = ex.Message });
        }
        catch (UnauthorizedAccessException ex)
        {
            context.Response.StatusCode = StatusCodes.Status403Forbidden;
            await context.Response.WriteAsJsonAsync(new { error = ex.Message });
        }
        catch (FileNotFoundException ex)
        {
            context.Response.StatusCode = StatusCodes.Status404NotFound;
            await context.Response.WriteAsJsonAsync(new { error = ex.Message });
        }
        catch (Exception ex)
        {
            context.Response.StatusCode = StatusCodes.Status500InternalServerError;
            await context.Response.WriteAsJsonAsync(new { error = ex.Message });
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
        return JsonDocument.Parse(raw);
    }

    private static List<string> CollectFlatFiles(string workspace)
    {
        var files = new List<string>();
        if (!Directory.Exists(workspace)) return files;
        foreach (string full in Directory.EnumerateFiles(workspace, "*", SearchOption.AllDirectories))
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
