// Run against the delivered DLL. Use the real HTTP handler and filesystem
// without opening a listener or starting a model.
using System.Net;
using System.Reflection;
using System.Text;
using System.Text.Json;
using Microsoft.AspNetCore.Http;

internal static class WorkspaceApiTests
{
    // Keep a real run registered while another tab submits cancellation. The
    // first flush contains run_started. No model probe occurs before release.
    private sealed class PausedStream : MemoryStream
    {
        internal readonly TaskCompletionSource Started = new(TaskCreationOptions.RunContinuationsAsynchronously);
        internal readonly TaskCompletionSource Release = new(TaskCreationOptions.RunContinuationsAsynchronously);
        public override Task FlushAsync(CancellationToken token)
        {
            if (Length == 0) return Task.CompletedTask;
            Started.TrySetResult();
            return Release.Task;
        }
    }

    private static void Check(bool ok, string message)
    {
        if (!ok) throw new Exception(message);
    }

    internal static async Task Main(string[] args)
    {
        var root = Directory.CreateTempSubdirectory("ke-workspace-api-");
        try { await Exercise(root.FullName, Assembly.Load(File.ReadAllBytes(args[0]))); }
        finally { root.Delete(recursive: true); }
    }

    private static async Task Exercise(string root, Assembly assembly)
    {
        const BindingFlags Hidden = BindingFlags.Instance | BindingFlags.NonPublic;
        object Create(string name, params object?[] values) => Activator.CreateInstance(
            assembly.GetType("KnowledgeEmber." + name, true)!, Hidden, null, values, null)!;
        var model = Create("Web.ModelBinding", null, 4096, null, 1L);
        var currentModel = model.GetType().GetProperty("Current", Hidden)!.GetMethod!;
        var getter = currentModel.CreateDelegate(typeof(Func<>).MakeGenericType(currentModel.ReturnType), model);
        var app = Create("Coding.CodingApiEndpoints", root, getter);
        var handle = app.GetType().GetMethod("HandleAsync", Hidden)!.CreateDelegate<Func<HttpContext, Task>>(app);

        string token = "";
        DefaultHttpContext Request(string route, object? body, Stream output)
        {
            var ctx = new DefaultHttpContext();
            ctx.Connection.RemoteIpAddress = IPAddress.Loopback;
            ctx.Request.Host = new HostString("127.0.0.1");
            ctx.Request.Path = "/api/coding/" + route;
            ctx.Request.Method = body == null ? "GET" : "POST";
            if (route == "bootstrap") ctx.Request.Headers["X-KE-Bootstrap"] = "1";
            else ctx.Request.Headers["X-KE-Coding-Token"] = token;
            if (body != null) ctx.Request.Body = new MemoryStream(JsonSerializer.SerializeToUtf8Bytes(body));
            ctx.Response.Body = output;
            return ctx;
        }

        async Task<JsonElement> Api(string route, object? body = null, int expected = 200)
        {
            using var output = new MemoryStream();
            var ctx = Request(route, body, output);
            await handle(ctx);
            string raw = Encoding.UTF8.GetString(output.ToArray());
            Check(ctx.Response.StatusCode == expected, $"{route} HTTP {ctx.Response.StatusCode} {raw}");
            return JsonSerializer.Deserialize<JsonElement>(raw);
        }

        int conflicts = 0;
        async Task Reject(string route, object body, string id, long version)
        {
            var result = await Api(route, body, 409);
            Check(result.GetProperty("error").GetString() == "workspace_mismatch" &&
                result.GetProperty("workspaceId").GetString() == id &&
                result.GetProperty("workspaceVersion").GetInt64() == version, route + " incorrect conflict");
            conflicts++;
        }

        token = (await Api("bootstrap")).GetProperty("token").GetString()!;
        var first = await Api("workspaces");
        var initial = new { workspaceId = first.GetProperty("workspaceId").GetString(),
            workspaceVersion = first.GetProperty("workspaceVersion").GetInt64(), path = "A" };
        var a = await Api("workspaces/select", initial);
        long old = a.GetProperty("workspaceVersion").GetInt64();
        Check(a.GetProperty("active").GetString() == "A", "selection failed");
        string home = Path.Combine(root, "user", "workspace");
        foreach (string name in new[] { "A", "B" })
        {
            Directory.CreateDirectory(Path.Combine(home, name));
            File.WriteAllText(Path.Combine(home, name, "note.txt"), name);
        }

        string previous = "A";
        long version = old;
        foreach (string id in new[] { "B", "A" })
        {
            var view = await Api("workspaces/select", new { workspaceId = previous, workspaceVersion = version, path = id });
            long next = view.GetProperty("workspaceVersion").GetInt64();
            Check(next > version && view.GetProperty("active").GetString() == id, "wrong switch");
            version = next;
            previous = id;
            foreach (var (route, path) in new[] {
                ("file", "note.txt"), ("file", "new.txt"), ("exec", ""), ("checkpoints/restore", ""),
                ("workspaces/select", "unexpected"), ("workspaces/template", ""), ("agent/run", ""), ("agent/cancel", "") })
            {
                foreach (object wrong in new object[] {
                    new { workspaceId = "A", workspaceVersion = old }, new { }, new { workspaceId = id },
                    new { workspaceVersion = version }, new { workspaceId = "", workspaceVersion = version },
                    new { workspaceId = id, workspaceVersion = "" }, new { workspaceId = id, workspaceVersion = version - 1 },
                    new { workspaceId = "other", workspaceVersion = version }, new { workspaceId = id, workspaceVersion = false },
                    new { workspaceId = (string?)null, workspaceVersion = version } })
                {
                    var body = JsonSerializer.SerializeToElement(wrong).EnumerateObject()
                        .ToDictionary(field => field.Name, field => (object)field.Value);
                    if (path.Length != 0) body["path"] = path;
                    if (route == "workspaces/template") body["name"] = "unexpected";
                    if (route == "file") body["content"] = "changed";
                    if (route == "agent/run") body["task"] = "work";
                    if (route == "exec") body["command"] = "";
                    if (route == "checkpoints/restore") body["id"] = "unused";
                    await Reject(route, body, id, version);
                }
            }
            Check(!Directory.Exists(Path.Combine(home, "unexpected")), "stale project created");
            foreach (string name in new[] { "A", "B" })
            {
                string folder = Path.Combine(home, name);
                Check(File.ReadAllText(Path.Combine(folder, "note.txt")) == name &&
                    Directory.GetFileSystemEntries(folder).Length == 1, "stale write");
            }
        }
        Check(conflicts == 160, "mutation coverage");
        var project = await Api("workspaces/template", new { workspaceId = "A", workspaceVersion = version, name = "P" });
        version = project.GetProperty("workspaceVersion").GetInt64();
        Check(project.GetProperty("active").GetString() == "P" && File.Exists(Path.Combine(home, "P", "app.py")), "template failed");
        var current = new { workspaceId = "P", workspaceVersion = version };
        Check((await Api("agent/cancel", current)).GetProperty("ok").GetBoolean(), "idle cancellation");

        string previousRun = "expired";
        foreach (bool cancel in new[] { false, true })
        {
            using var stream = new PausedStream();
            var ctx = Request("agent/run", new { workspaceId = "P", workspaceVersion = version, task = "test" }, stream);
            var running = handle(ctx);
            try
            {
                await stream.Started.Task.WaitAsync(TimeSpan.FromSeconds(10));
                string line = Encoding.UTF8.GetString(stream.ToArray()).Split('\n').First(row => row.StartsWith("data: "));
                string runId = JsonSerializer.Deserialize<JsonElement>(line[6..]).GetProperty("runId").GetString()!;
                foreach (var invalid in new object[] {
                    current, new { workspaceId = "P", workspaceVersion = version, runId = previousRun },
                    new { workspaceId = "P", workspaceVersion = version - 1, runId },
                    new { workspaceId = "P", workspaceVersion = version, runId, task = "other" },
                    new { workspaceId = "P", workspaceVersion = version, runId, generation = 2 },
                    new { workspaceId = "P", workspaceVersion = version, runId, model_id = "other" } })
                    await Reject("agent/cancel", invalid, "P", version);
                if (cancel)
                    await Api("agent/cancel", new { workspaceId = "P", workspaceVersion = version, runId, task = "test", generation = 1 });
                previousRun = runId;
            }
            finally
            {
                stream.Release.TrySetResult();
                await running.WaitAsync(TimeSpan.FromSeconds(10));
            }
            string events = Encoding.UTF8.GetString(stream.ToArray());
            Check(ctx.Response.StatusCode == 200 && events.Contains(cancel ? "cancelled" : "model_unavailable"), events);
        }
        Check(conflicts == 172, "cancel coverage");

        string damaged = Path.Combine(home, "P", ".ke-harness", "checkpoints", "damaged");
        Directory.CreateDirectory(damaged);
        string seal = Path.Combine(damaged, "pending.seal");
        File.WriteAllText(seal, "{");
        var listing = await Api("checkpoints");
        Check(listing.GetProperty("items").GetArrayLength() == 0 &&
            listing.GetProperty("damaged").EnumerateArray().Single().GetString() == "damaged", "hidden WAL damage");
        var failure = await Api("checkpoints/restore", new { workspaceId = "P", workspaceVersion = version, id = "damaged" }, 409);
        Check(failure.GetProperty("error").GetString() == "workspace_error" && File.ReadAllText(seal) == "{", "damaged WAL accepted");
        Console.WriteLine($"workspace API passed: {conflicts} conflicts, current select/template/cancel accepted");
    }
}
