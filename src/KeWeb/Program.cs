using System.Net;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using KnowledgeEmber.Coding;
using Microsoft.AspNetCore.Hosting.Server;
using Microsoft.AspNetCore.Hosting.Server.Features;
using Microsoft.AspNetCore.Http.Features;
using Microsoft.Win32.SafeHandles;

namespace KnowledgeEmber.Web;

internal static class Program
{
    private static async Task<int> Main(string[] args)
    {
        try
        {
            if (args.Length > 0 && (args[0] == "--cli" || args[0] == "code"))
                return await CodingCliRunner.RunAsync(args);

            var options = Options.Parse(args);
            // Publish one snapshot. A request arriving during startup waits for
            // the same build as later clients, never a partially filled index.
            var httpReady = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            var knowledgeIndex = httpReady.Task.ContinueWith(
                _ => new OfflineKnowledgeIndex(options.Root), TaskScheduler.Default);
            var binding = new ModelBinding(options.LlamaUrl, options.Context, options.ModelId, options.Generation);
            var files = new BundleFiles(options.Root, options.ReaderOnly, knowledgeIndex);
            // Constructing the coding workspace can write to the bundle. A reader
            // or --lan-readonly host must start from an immutable medium without creating user/.
            var codingApi = (options.ReaderOnly || options.LanReadOnly) ? null
                : new Lazy<CodingApiEndpoints>(() => new CodingApiEndpoints(options.Root, () => binding.Current));
            var ragApi = new OfflineRagEndpoints(knowledgeIndex, binding, options.LanReadOnly);
            var lanShare = new LanShareService(options.Root, options.LanReadOnly, options.ReaderOnly, options.BindAddress, options.LoopbackQrPreview);

            var builder = WebApplication.CreateSlimBuilder(new WebApplicationOptions
            {
                Args = [],
                ContentRootPath = options.Root
            });
            // A caller's ASPNETCORE/Kestrel settings must not add another listener.
            builder.Configuration.Sources.Clear();
            builder.Logging.ClearProviders();
            builder.Logging.SetMinimumLevel(LogLevel.Warning);
            builder.Logging.AddConsole(settings => settings.LogToStandardErrorThreshold = LogLevel.Trace);
            builder.WebHost.ConfigureKestrel(server =>
            {
                server.AddServerHeader = false;
                // Allow 2,000 percent-encoded Chinese characters to reach the application limit.
                server.Limits.MaxRequestLineSize = 32 * 1024;
                server.Listen(options.BindAddress, options.Port);
            });
            await using var app = builder.Build();
            app.Run(async context =>
            {
                // Kestrel normalizes dot segments in Request.Path. Check the original
                // target first, even when that normalization points at an API route.
                if (!BundleFiles.TryReadPath(context, out var rawPath, out var segments))
                {
                    context.Response.StatusCode = StatusCodes.Status404NotFound;
                    return;
                }
                string reqPath = context.Request.Path.Value ?? string.Empty;
                string normalizedPath = reqPath.TrimEnd('/').ToLowerInvariant();
                string method = context.Request.Method;

                // Hard read-only LAN firewall: block /coding, /api/coding/*, and all write/mutating requests.
                if (options.LanReadOnly)
                {
                    if (IsBlockedCodingPath(normalizedPath))
                    {
                        context.Response.StatusCode = StatusCodes.Status403Forbidden;
                        await context.Response.WriteAsJsonAsync(new { error = "局域网只读模式已彻底禁用编程工作台与 /api/coding/* 接口。" });
                        return;
                    }
                    bool allowedMethod = HttpMethods.IsGet(method)
                        || HttpMethods.IsHead(method)
                        || (HttpMethods.IsPost(method) && normalizedPath == "/api/ask");
                    if (!allowedMethod)
                    {
                        context.Response.StatusCode = StatusCodes.Status403Forbidden;
                        await context.Response.WriteAsJsonAsync(new { error = "局域网只读模式禁止写入操作，仅允许只读查阅与离线检索问答。" });
                        return;
                    }
                }

                if (normalizedPath == "/api/capabilities")
                {
                    await BundleCapabilities.WriteAsync(context, options, binding, knowledgeIndex);
                    return;
                }

                // LAN discovery & offline QR endpoints
                if (reqPath.Equals("/lan", StringComparison.OrdinalIgnoreCase))
                {
                    context.Response.Redirect("/lan/");
                    return;
                }
                if (reqPath.Equals("/lan/", StringComparison.OrdinalIgnoreCase))
                {
                    await lanShare.HandlePageAsync(context);
                    return;
                }
                if (normalizedPath == "/api/lan-info")
                {
                    await lanShare.HandleInfoAsync(context);
                    return;
                }
                if (normalizedPath == "/api/lan-qr")
                {
                    await lanShare.HandleQrSvgAsync(context);
                    return;
                }

                // Offline RAG retrieval & grounded Q&A endpoints (strictly read-only)
                if (reqPath.Equals("/ask", StringComparison.OrdinalIgnoreCase))
                {
                    context.Response.Redirect("/ask/" + context.Request.QueryString);
                    return;
                }
                if (reqPath.Equals("/ask/", StringComparison.OrdinalIgnoreCase))
                {
                    await ragApi.HandlePageAsync(context);
                    return;
                }
                if (normalizedPath == "/api/search")
                {
                    await ragApi.HandleSearchAsync(context);
                    return;
                }
                if (normalizedPath == "/api/ask")
                {
                    await ragApi.HandleAskAsync(context);
                    return;
                }

                // Local coding workbench API (strictly disabled in --reader-only and --lan-readonly)
                if (codingApi != null && (normalizedPath.StartsWith("/api/coding/", StringComparison.Ordinal)
                    || normalizedPath == "/api/coding"))
                {
                    CodingApiEndpoints workspace;
                    try { workspace = codingApi.Value; }
                    catch (Exception ex) when (ex is UnauthorizedAccessException or IOException or ArgumentException)
                    {
                        context.Response.StatusCode = StatusCodes.Status503ServiceUnavailable;
                        await context.Response.WriteAsJsonAsync(new { error = "workspace_error", message = "编程工作区不可用，请核对目录权限和链接。" });
                        return;
                    }
                    await workspace.HandleAsync(context);
                    return;
                }

                await files.ServeAsync(context, rawPath, segments);
            });

            await app.StartAsync();
            var addresses = app.Services.GetRequiredService<IServer>()
                .Features.Get<IServerAddressesFeature>()?.Addresses;
            string boundAddress = addresses?.Single() ?? throw new InvalidOperationException("无法取得监听地址。");
            int boundPort = new Uri(boundAddress).Port;
            lanShare.SetBoundPort(boundPort);
            var localAddress = options.BindAddress.Equals(IPAddress.Any) ? IPAddress.Loopback : options.BindAddress;
            string readyUrl = $"http://{localAddress}:{boundPort}/";

            if (options.LanReadOnly)
            {
                var lanInterfaces = lanShare.DiscoverInterfaces();
                var lanUrls = lanInterfaces.Select(i => i.Url).ToArray();
                bool shareable = lanShare.IsShareable(lanInterfaces);
                Console.Out.WriteLine(JsonSerializer.Serialize(new
                {
                    @event = "ready",
                    url = readyUrl,
                    model_id = binding.Current.ModelId,
                    generation = binding.Current.Generation,
                    effective_ctx = binding.Current.Context,
                    lan_readonly = true,
                    bind_host = options.BindAddress.ToString(),
                    shareable,
                    unavailable_reason = lanShare.UnavailableReason(lanInterfaces),
                    lan_urls = lanUrls,
                    qr_page = readyUrl + "lan/",
                    index_pending = true,
                    index_warnings = Array.Empty<string>()
                }));
            }
            else
            {
                Console.Out.WriteLine(JsonSerializer.Serialize(new
                {
                    @event = "ready",
                    url = readyUrl,
                    model_id = binding.Current.ModelId,
                    generation = binding.Current.Generation,
                    effective_ctx = binding.Current.Context,
                    bind_host = options.BindAddress.ToString(),
                    index_pending = true,
                    index_warnings = Array.Empty<string>()
                }));
            }
            Console.Out.Flush();
            httpReady.SetResult();

            if (options.OpenReader)
            {
                string url = options.LanReadOnly ? readyUrl + "lan/" : readyUrl;
                Console.Error.WriteLine($"请在本机浏览器打开 {url} 。阅读结束后按 Ctrl+C 关闭。");
                try
                {
                    using var browser = System.Diagnostics.Process.Start(
                        new System.Diagnostics.ProcessStartInfo(url) { UseShellExecute = true });
                }
                catch (Exception ex) when (ex is InvalidOperationException or System.ComponentModel.Win32Exception)
                {
                    Console.Error.WriteLine("未能自动打开浏览器，请手动复制上面的网址。");
                }
            }
            if (options.WatchStdin)
                _ = Task.Run(() => binding.WatchAsync(app.Lifetime));
            await app.WaitForShutdownAsync();
            return 0;
        }
        catch (Exception)
        {
            Console.Error.WriteLine("KE 网页服务启动失败，请核对盘目录、监听地址、本机模型地址与上下文大小。");
            return 1;
        }
    }

    private static bool IsBlockedCodingPath(string normalizedPath) =>
        normalizedPath == "/api/coding"
        || normalizedPath.StartsWith("/api/coding/", StringComparison.Ordinal)
        || normalizedPath == "/coding"
        || normalizedPath.StartsWith("/coding/", StringComparison.Ordinal)
        || normalizedPath == "/resources/coding"
        || normalizedPath.StartsWith("/resources/coding/", StringComparison.Ordinal);

}

internal sealed record Options(
    string Root,
    int Port,
    bool WatchStdin,
    bool ReaderOnly,
    bool OpenReader,
    bool LanReadOnly,
    IPAddress BindAddress,
    string? LlamaUrl,
    string? ModelId,
    long Generation,
    int Context,
    bool LoopbackQrPreview)
{
    internal static Options Parse(string[] args)
    {
        string? root = null;
        int port = 0;
        bool watchStdin = false;
        bool readerOnly = false, openReader = false, lanReadOnly = false;
        IPAddress? host = null;
        bool lanHostOption = false;
        string? llamaUrl = null;
        string? modelId = null;
        long? generation = null;
        int? ctx = null;
        bool qrPreview = false;

        for (int index = 0; index < args.Length; index++)
        {
            switch (args[index])
            {
                case "--root" when index + 1 < args.Length:
                    root = Path.GetFullPath(args[++index]);
                    break;
                case "--port" when index + 1 < args.Length:
                    if (!int.TryParse(args[++index], out port) || port is < 0 or > 65535)
                        throw new ArgumentException("端口须为 0 到 65535 的整数。");
                    break;
                case "--watch-stdin":
                    watchStdin = true;
                    break;
                case "--reader-only":
                    readerOnly = true;
                    break;
                case "--open-reader":
                    readerOnly = openReader = true;
                    break;
                case "--lan-readonly":
                    lanReadOnly = true;
                    readerOnly = true;
                    break;
                case "--host" or "--lan-host" when index + 1 < args.Length:
                {
                    if (host is not null)
                        throw new ArgumentException("只能指定一个监听地址。");
                    lanHostOption = args[index] == "--lan-host";
                    string rawHost = args[++index];
                    if (!IPAddress.TryParse(rawHost, out IPAddress? parsed) || parsed.AddressFamily != AddressFamily.InterNetwork)
                        throw new ArgumentException("监听地址须为合法的 IPv4 地址。");
                    host = parsed;
                    break;
                }
                case "--loopback-qr-preview":
                    qrPreview = true;
                    break;
                case "--model-id" when index + 1 < args.Length && modelId is null:
                    modelId = args[++index];
                    break;
                case "--generation" when index + 1 < args.Length && generation is null:
                    if (!long.TryParse(args[++index], System.Globalization.NumberStyles.None,
                        System.Globalization.CultureInfo.InvariantCulture, out long version))
                        throw new ArgumentException("模型绑定代次必须为非负整数。");
                    generation = version;
                    break;
                case "--ctx" when index + 1 < args.Length && ctx is null:
                    if (!int.TryParse(args[++index], System.Globalization.NumberStyles.None,
                        System.Globalization.CultureInfo.InvariantCulture, out int size) || !ModelBinding.ValidContext(size))
                        throw new ArgumentException("上下文大小必须在 512 至 262144 之间。");
                    ctx = size;
                    break;
                case "--llama-url" or "--chat" when index + 1 < args.Length && llamaUrl is null:
                {
                    string rawLlama = args[++index];
                    llamaUrl = OfflineRagEndpoints.NormalizeLoopbackLlamaUrl(rawLlama)
                        ?? throw new ArgumentException("--llama-url 仅允许本机回环地址 http://127.0.0.1:端口。");
                    break;
                }
                default:
                    throw new ArgumentException("无法识别启动参数 " + args[index] + "。");
            }
        }
        if (root is null || !Directory.Exists(root))
            throw new ArgumentException("请用 --root 指定已存在的 KE 盘目录。");
        if (!lanReadOnly && (lanHostOption || (host is not null && !IPAddress.IsLoopback(host))))
            throw new ArgumentException("--lan-host 或非回环地址必须与 --lan-readonly 同时启用。");

        IPAddress bindAddress = host ?? (lanReadOnly ? IPAddress.Any : IPAddress.Loopback);
        if (qrPreview && (!lanReadOnly || !IPAddress.IsLoopback(bindAddress)))
            throw new ArgumentException("二维码预览只允许使用回环只读服务。");
        // Standalone --chat callers have no publisher. Never infer an identity
        // for a versioned binding supplied by the launcher.
        if (llamaUrl is not null && generation is null) modelId ??= "manual";
        return new Options(root, port, watchStdin, readerOnly, openReader, lanReadOnly, bindAddress,
            llamaUrl, modelId, generation ?? 0, ctx ?? ModelBinding.DefaultContext(root), qrPreview);
    }
}

internal sealed class BundleFiles
{
    private readonly string root;
    private readonly bool readerOnly;
    private readonly Task<OfflineKnowledgeIndex> knowledgeIndex;
    private static readonly HashSet<string> PublicDirectories = new(StringComparer.OrdinalIgnoreCase)
        { "maps", "ocr", "glyphs", "vendor", "coding" };
    // The guide links to named files only. Never publish worksheets, arbitrary
    // examples, or personal notes discovered beside these files.
    private static readonly HashSet<string> ReaderFiles = new(StringComparer.OrdinalIgnoreCase)
    {
        "guide.html", "find.html", "LICENSE", "THIRD-PARTY.md",
        "core/index.html", "core/KE.txt", "core/locale-cn-card.html",
        "offgrid-power/index.html", "offgrid-power/OFFGRID-POWER.txt", "examples/powercalc/index.html"
    };
    private static readonly HashSet<string> ManualFiles = new(StringComparer.OrdinalIgnoreCase)
    {
        "manuals/index.html", "manuals/manuals-ui.js", "manuals/catalog.json",
        "manuals/LICENSES_AND_SCOPE.html", "manuals/evidence/manifest.json",
        "manuals/evidence/cc-by-4-legalcode.source.txt",
        "manuals/evidence/cdc-104068-record.source.txt", "manuals/evidence/cdc-132189-record.source.txt",
        "manuals/evidence/cdc-140835-record.source.txt", "manuals/evidence/cdc-158986-record.source.txt",
        "manuals/evidence/cdc-agency-materials.source.txt", "manuals/evidence/cdc-content-copyright.source.txt",
        "manuals/evidence/government-flood-plan-response.source.txt",
        "manuals/evidence/moenv-14042-body.source.txt", "manuals/evidence/moenv-913-license.source.txt",
        "manuals/evidence/moenv-license-chain.source.txt", "manuals/evidence/nema-copyright-body.source.txt",
        "manuals/evidence/nema-evacuate-body.source.txt", "manuals/evidence/nema-supplies-body.source.txt",
        "manuals/evidence/prc-copyright-law.source.txt",
        "manuals/evidence/prc-emergency-response-law-2024-body.source.txt",
        "manuals/evidence/prc-emergency-response-law-2024-response.source.txt"
    };
    private static readonly HashSet<string> ReservedNames = new(StringComparer.OrdinalIgnoreCase)
        { "CON", "CONIN$", "CONOUT$", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
          "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
          "COM¹", "COM²", "COM³", "LPT¹", "LPT²", "LPT³" };
    private static readonly Dictionary<string, string> ContentTypes = new(StringComparer.OrdinalIgnoreCase)
    {
        [".html"] = "text/html; charset=utf-8", [".htm"] = "text/html; charset=utf-8",
        [".txt"] = "text/plain; charset=utf-8", [".md"] = "text/plain; charset=utf-8",
        [".json"] = "application/json",
        [".css"] = "text/css; charset=utf-8", [".js"] = "text/javascript", [".mjs"] = "text/javascript",
        [".wasm"] = "application/wasm", [".pbf"] = "application/x-protobuf",
        [".pmtiles"] = "application/vnd.pmtiles", [".traineddata"] = "application/octet-stream",
        [".gz"] = "application/gzip", [".pdf"] = "application/pdf",
        [".png"] = "image/png", [".jpg"] = "image/jpeg", [".jpeg"] = "image/jpeg",
        [".gif"] = "image/gif", [".webp"] = "image/webp", [".svg"] = "image/svg+xml", [".ico"] = "image/x-icon",
        [".ttf"] = "font/ttf", [".otf"] = "font/otf", [".woff"] = "font/woff", [".woff2"] = "font/woff2"
    };

    internal BundleFiles(string root, bool readerOnly, Task<OfflineKnowledgeIndex> knowledgeIndex)
    {
        this.root = Path.TrimEndingDirectorySeparator(root);
        this.readerOnly = readerOnly;
        this.knowledgeIndex = knowledgeIndex;
    }

    internal static bool TryReadPath(HttpContext context, out string rawPath, out string[] segments)
    {
        string raw = context.Features.Get<IHttpRequestFeature>()?.RawTarget ?? "";
        rawPath = raw.Split('?', 2)[0];
        // Kestrel rejects some malformed request targets (including %00) before
        // dispatch with 400 and no body. Reject any NUL reaching us before routing.
        if (rawPath.Contains('\0') || rawPath.Contains("%00", StringComparison.Ordinal))
        {
            segments = [];
            return false;
        }
        // Decode RawTarget exactly once and never include the query string.
        string path = Uri.UnescapeDataString(rawPath);
        segments = path == "/" ? ["index.html"] : path.Trim('/').Split('/');
        return !path.Contains('\0') && rawPath.StartsWith('/') && !path.StartsWith("//", StringComparison.Ordinal)
            && segments.All(ValidSegment);
    }

    internal async Task ServeAsync(HttpContext context, string rawPath, string[] segments)
    {
        if (!HttpMethods.IsGet(context.Request.Method) && !HttpMethods.IsHead(context.Request.Method))
        {
            context.Response.StatusCode = StatusCodes.Status405MethodNotAllowed;
            context.Response.Headers.Allow = "GET, HEAD";
            return;
        }
        FileStream? stream = null;
        try
        {
            bool resourceAlias = segments[0].Equals("resources", StringComparison.OrdinalIgnoreCase);
            if (resourceAlias) segments = segments[1..];
            if (segments.Length == 0) segments = ["index.html"];
            if (readerOnly && segments[0].Equals("coding", StringComparison.OrdinalIgnoreCase))
            {
                context.Response.StatusCode = StatusCodes.Status404NotFound;
                return;
            }
            string name = string.Join('/', segments);
            bool directory = name.Equals("manuals", StringComparison.OrdinalIgnoreCase)
                || (!resourceAlias && (name.Equals("offgrid-power", StringComparison.OrdinalIgnoreCase)
                    || name.Equals("examples/powercalc", StringComparison.OrdinalIgnoreCase)));
            if (directory) name += "/index.html";

            bool reader = !resourceAlias && ReaderFiles.Contains(name);
            bool original = segments.Length == 3 && name.StartsWith("manuals/originals/", StringComparison.Ordinal);
            bool publicTree = PublicDirectories.Contains(segments[0]);
            if (!reader && !original && !publicTree && !ManualFiles.Contains(name)
                && !name.Equals("index.html", StringComparison.OrdinalIgnoreCase))
            {
                context.Response.StatusCode = StatusCodes.Status404NotFound;
                return;
            }
            string relative = reader ? name : "resources/" + name;
            if (publicTree && CheckComponents(root, relative).HasFlag(FileAttributes.Directory))
            {
                directory = true;
                relative += "/index.html";
            }
            string? contentType;
            if (relative.Equals("LICENSE", StringComparison.OrdinalIgnoreCase))
                contentType = "text/plain; charset=utf-8";
            else if (relative.Equals("THIRD-PARTY.md", StringComparison.OrdinalIgnoreCase))
                contentType = "text/markdown; charset=utf-8";
            else if (!ContentTypes.TryGetValue(Path.GetExtension(relative), out contentType))
            {
                context.Response.StatusCode = StatusCodes.Status404NotFound;
                return;
            }
            context.Response.Headers.XContentTypeOptions = "nosniff";
            if (original || relative.Equals("core/locale-cn-card.html", StringComparison.OrdinalIgnoreCase))
            {
                // Serve exactly the bytes admitted to the snapshot. Never reopen
                // a mutable on-disk original after checking its digest.
                await ServeVerifiedAsync(context, relative, contentType);
                return;
            }
            stream = OpenChecked(root, relative);
            if (directory && !rawPath.EndsWith('/'))
            {
                context.Response.Redirect(rawPath + "/" + context.Request.QueryString);
                return;
            }
            await Results.File(stream, contentType, lastModified: File.GetLastWriteTimeUtc(stream.SafeFileHandle),
                enableRangeProcessing: true).ExecuteAsync(context);
        }
        catch (OperationCanceledException) when (context.RequestAborted.IsCancellationRequested) { }
        catch (ArgumentException) when (!context.Response.HasStarted)
            { context.Response.StatusCode = StatusCodes.Status404NotFound; }
        catch (IOException)
        {
            if (!context.Response.HasStarted) context.Response.StatusCode = StatusCodes.Status404NotFound;
        }
        catch (UnauthorizedAccessException) when (!context.Response.HasStarted)
            { context.Response.StatusCode = StatusCodes.Status404NotFound; }
        finally
        {
            if (stream is not null) await stream.DisposeAsync();
        }
    }

    private async Task ServeVerifiedAsync(HttpContext context, string relative, string contentType)
    {
        OfflineKnowledgeIndex snapshot;
        try { snapshot = await knowledgeIndex.WaitAsync(TimeSpan.FromSeconds(10), context.RequestAborted); }
        catch (Exception) when (!context.RequestAborted.IsCancellationRequested)
        {
            context.Response.StatusCode = StatusCodes.Status503ServiceUnavailable;
            await context.Response.WriteAsJsonAsync(new { error = "原件校验暂不可用，请稍后重试。" });
            return;
        }
        if (!snapshot.TryGetVerifiedFile(relative, out var bytes))
        {
            context.Response.StatusCode = StatusCodes.Status404NotFound;
            return;
        }
        await Results.File(bytes, contentType, enableRangeProcessing: true).ExecuteAsync(context);
    }

    private static bool ValidSegment(string segment) =>
        segment.Length > 0 && !segment.StartsWith('.') && !segment.EndsWith('.') && !segment.EndsWith(' ')
        && !segment.Any(character => char.IsControl(character) || "\\:<>\"|?*".Contains(character))
        && !ReservedNames.Contains(segment.Split('.')[0].TrimEnd(' '));

    internal static FileStream OpenChecked(string root, string relativePath)
    {
        if (CheckComponents(root, relativePath).HasFlag(FileAttributes.Directory))
            throw new UnauthorizedAccessException("只允许常规文件。");
        string file = Path.GetFullPath(Path.Combine(root, relativePath));
        var stream = new FileStream(file, FileMode.Open, FileAccess.Read, FileShare.Read,
            64 * 1024, FileOptions.Asynchronous | FileOptions.SequentialScan);
        try
        {
            // Check the open handle too. A directory could have been swapped
            // between checking its components and opening the file.
            if (!FinalPath(stream.SafeFileHandle).Equals(file, StringComparison.OrdinalIgnoreCase))
                throw new UnauthorizedAccessException("文件链接超出允许的路径。");
            return stream;
        }
        catch
        {
            stream.Dispose();
            throw;
        }
    }

    private static FileAttributes CheckComponents(string root, string relativePath)
    {
        string[] segments = relativePath.Replace('\\', '/').Split('/');
        if (segments.Any(segment => !ValidSegment(segment)))
            throw new UnauthorizedAccessException("盘内相对路径无效。");
        string current = root;
        FileAttributes attributes = File.GetAttributes(current);
        if ((attributes & FileAttributes.ReparsePoint) != 0)
            throw new UnauthorizedAccessException("盘目录不能是文件链接。");
        foreach (string segment in segments)
        {
            current = Path.Combine(current, segment);
            attributes = File.GetAttributes(current);
            if ((attributes & FileAttributes.ReparsePoint) != 0)
                throw new UnauthorizedAccessException("资料目录不能包含文件链接。");
        }
        return attributes;
    }

    private static string FinalPath(SafeFileHandle handle)
    {
        var buffer = new StringBuilder(32768);
        uint length = GetFinalPathNameByHandle(handle, buffer, (uint)buffer.Capacity, 0);
        if (length == 0 || length >= buffer.Capacity)
            throw new IOException("无法核对打开文件的位置。");
        string path = buffer.ToString();
        if (path.StartsWith("\\\\?\\UNC\\", StringComparison.OrdinalIgnoreCase)) return "\\\\" + path[8..];
        return path.StartsWith("\\\\?\\", StringComparison.Ordinal) ? path[4..] : path;
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern uint GetFinalPathNameByHandle(SafeFileHandle file, StringBuilder path, uint length, uint flags);
}
