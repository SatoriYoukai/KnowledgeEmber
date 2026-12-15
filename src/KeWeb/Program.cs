using System.Net;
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
            var files = new BundleFiles(options.Root, options.ReaderOnly);
            // Constructing the coding workspace can write to the bundle. A reader
            // must start from an immutable medium without even creating user/.
            var codingApi = options.ReaderOnly ? null : new CodingApiEndpoints(options.Root);
            var builder = WebApplication.CreateSlimBuilder(new WebApplicationOptions
            {
                Args = [],
                ContentRootPath = options.Root
            });
            // A caller's ASPNETCORE/Kestrel settings must not add another listener.
            builder.Configuration.Sources.Clear();
            builder.Logging.ClearProviders();
            builder.Logging.AddConsole(settings => settings.LogToStandardErrorThreshold = LogLevel.Trace);
            builder.WebHost.ConfigureKestrel(server =>
            {
                server.AddServerHeader = false;
                server.Listen(IPAddress.Loopback, options.Port);
            });
            await using var app = builder.Build();
            app.Run(context =>
            {
                string reqPath = context.Request.Path.Value ?? string.Empty;
                if (codingApi != null && (reqPath.StartsWith("/api/coding/", StringComparison.OrdinalIgnoreCase)
                    || reqPath.Equals("/api/coding", StringComparison.OrdinalIgnoreCase)))
                    return codingApi.HandleAsync(context);
                return files.ServeAsync(context);
            });
            await app.StartAsync();
            var addresses = app.Services.GetRequiredService<IServer>()
                .Features.Get<IServerAddressesFeature>()?.Addresses;
            string address = addresses?.Single() ?? throw new InvalidOperationException("无法取得回环地址。");
            Console.Out.WriteLine(JsonSerializer.Serialize(new { @event = "ready", url = address.TrimEnd('/') + "/" }));
            Console.Out.Flush();
            if (options.OpenReader)
            {
                string url = address.TrimEnd('/') + "/";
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
                _ = StopOnInputCloseAsync(app.Lifetime);
            await app.WaitForShutdownAsync();
            return 0;
        }
        catch (Exception error)
        {
            Console.Error.WriteLine("KE 网页服务启动失败。" + error.Message);
            return 1;
        }
    }

    private static async Task StopOnInputCloseAsync(IHostApplicationLifetime lifetime)
    {
        try
        {
            char[] buffer = new char[128];
            while (await Console.In.ReadAsync(buffer) > 0) { }
        }
        catch (IOException) { }
        finally { lifetime.StopApplication(); }
    }
}

internal sealed record Options(string Root, int Port, bool WatchStdin, bool ReaderOnly, bool OpenReader)
{
    internal static Options Parse(string[] args)
    {
        string? root = null;
        int port = 0;
        bool watchStdin = false;
        bool readerOnly = false, openReader = false;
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
                default:
                    throw new ArgumentException("无法识别启动参数 " + args[index] + "。");
            }
        }
        if (root is null || !Directory.Exists(root))
            throw new ArgumentException("请用 --root 指定已存在的 KE 盘目录。");
        return new Options(root, port, watchStdin, readerOnly, openReader);
    }
}

internal sealed class BundleFiles
{
    private readonly string root;
    private readonly bool readerOnly;
    private static readonly HashSet<string> PublicDirectories = new(StringComparer.OrdinalIgnoreCase)
        { "manuals", "maps", "ocr", "glyphs", "vendor", "coding" };
    // The guide links to these three reader files outside resources/. Never expose
    // the whole core directory or automatically include personal worksheets.
    private static readonly HashSet<string> ReaderFiles = new(StringComparer.OrdinalIgnoreCase)
        { "guide.html", "find.html", "core/index.html", "core/KE.txt" };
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

    internal BundleFiles(string root, bool readerOnly)
    {
        this.root = Path.TrimEndingDirectorySeparator(root);
        this.readerOnly = readerOnly;
    }

    internal async Task ServeAsync(HttpContext context)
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
            string raw = context.Features.Get<IHttpRequestFeature>()?.RawTarget ?? "/";
            string rawPath = raw.Split('?', 2)[0];
            if (!rawPath.StartsWith('/'))
                throw new ArgumentException("只接受本地文件路径。");
            // RawTarget is decoded exactly once. Request.Path is already partly decoded by Kestrel.
            string path = Uri.UnescapeDataString(rawPath);
            if (rawPath.StartsWith("//", StringComparison.Ordinal) || path.StartsWith("//", StringComparison.Ordinal))
                throw new ArgumentException("文件路径须以单个斜杠开始。");
            string[] segments = path.Trim('/').Split('/');
            if (path == "/") segments = ["index.html"];
            if (segments.Any(segment => !ValidSegment(segment)))
                throw new ArgumentException("文件路径无效。");
            bool resourceAlias = segments[0].Equals("resources", StringComparison.OrdinalIgnoreCase);
            if (resourceAlias) segments = segments[1..];
            if (segments.Length == 0) segments = ["index.html"];
            if (readerOnly && segments[0].Equals("coding", StringComparison.OrdinalIgnoreCase))
            {
                context.Response.StatusCode = StatusCodes.Status404NotFound;
                return;
            }
            string relative;
            bool reader = !resourceAlias && ReaderFiles.Contains(string.Join('/', segments));
            if (reader)
                relative = Path.Combine(segments);
            else if ((segments.Length == 1 && segments[0].Equals("index.html", StringComparison.OrdinalIgnoreCase))
                || PublicDirectories.Contains(segments[0]))
                relative = Path.Combine(["resources", .. segments]);
            else
            {
                context.Response.StatusCode = StatusCodes.Status404NotFound;
                return;
            }
            string file = Path.GetFullPath(Path.Combine(root, relative));
            CheckComponents(file);
            if (Directory.Exists(file))
            {
                if (reader)
                {
                    context.Response.StatusCode = StatusCodes.Status404NotFound;
                    return;
                }
                if (!rawPath.EndsWith('/'))
                {
                    context.Response.Redirect(rawPath + "/");
                    return;
                }
                file = Path.Combine(file, "index.html");
                CheckComponents(file);
            }
            if (!ContentTypes.TryGetValue(Path.GetExtension(file), out string? contentType))
            {
                context.Response.StatusCode = StatusCodes.Status404NotFound;
                return;
            }
            stream = new FileStream(file, FileMode.Open, FileAccess.Read, FileShare.Read,
                64 * 1024, FileOptions.Asynchronous | FileOptions.SequentialScan);
            // Check the opened handle too, so replacing a directory during the check cannot escape the bundle.
            if (!FinalPath(stream.SafeFileHandle).Equals(file, StringComparison.OrdinalIgnoreCase))
                throw new UnauthorizedAccessException("文件链接超出允许的路径。");
            context.Response.Headers.XContentTypeOptions = "nosniff";
            await Results.File(stream, contentType, lastModified: File.GetLastWriteTimeUtc(file),
                enableRangeProcessing: true).ExecuteAsync(context);
        }
        catch (OperationCanceledException) when (context.RequestAborted.IsCancellationRequested) { }
        catch (ArgumentException) when (!context.Response.HasStarted)
            { context.Response.StatusCode = StatusCodes.Status400BadRequest; }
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

    private static bool ValidSegment(string segment) =>
        segment.Length > 0 && !segment.StartsWith('.') && !segment.EndsWith('.') && !segment.EndsWith(' ')
        && !segment.Any(character => char.IsControl(character) || "\\:<>\"|?*".Contains(character))
        && !ReservedNames.Contains(segment.Split('.')[0].TrimEnd(' '));

    private void CheckComponents(string file)
    {
        string prefix = Path.EndsInDirectorySeparator(root) ? root : root + Path.DirectorySeparatorChar;
        if (!file.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
            throw new UnauthorizedAccessException("文件超出盘内目录。");
        string current = root;
        if ((File.GetAttributes(current) & FileAttributes.ReparsePoint) != 0)
            throw new UnauthorizedAccessException("盘目录不能是文件链接。");
        foreach (string segment in Path.GetRelativePath(root, file).Split(Path.DirectorySeparatorChar))
        {
            current = Path.Combine(current, segment);
            if ((File.GetAttributes(current) & FileAttributes.ReparsePoint) != 0)
                throw new UnauthorizedAccessException("资料目录不能包含文件链接。");
        }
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
