using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace KnowledgeEmber.Web;

// A request observes a single generation, including its cancellation token.
internal sealed record ModelEndpoint(Uri? Url, int Context, string? ModelId, long Generation, CancellationToken Revoked)
{
    internal int MaxTokens => Context switch
    {
        <= 2048 => Math.Min(Context / 6, 320),
        < 8192 => Math.Min(Context / 6, 512),
        _ => 700
    };
}

internal sealed class ModelBinding
{
    private CancellationTokenSource lifetime = new();
    private ModelEndpoint current;
    internal ModelEndpoint Current => Volatile.Read(ref current);

    internal ModelBinding(string? url, int ctx, string? modelId, long generation)
    {
        if (!ValidContext(ctx) || !ValidIdentity(url, modelId) || generation < 0)
            throw new InvalidDataException("模型绑定参数无效。");
        current = new(ParseUrl(url), ctx, modelId, generation, lifetime.Token);
    }

    // No filesystem paths or display labels in the control channel or public status.
    private static bool ValidIdentity(string? url, string? modelId) => url is null ? modelId is null :
        modelId is not null && Regex.IsMatch(modelId, @"\A[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\z", RegexOptions.None, TimeSpan.FromMilliseconds(250));

    internal bool IsCurrent(ModelEndpoint request)
    {
        var now = Current;
        return request.Generation == now.Generation && request.ModelId == now.ModelId &&
            !request.Revoked.IsCancellationRequested;
    }

    private static Uri? ParseUrl(string? raw) => raw is null ? null :
        new Uri(OfflineRagEndpoints.NormalizeLoopbackLlamaUrl(raw) ?? throw new InvalidDataException());

    internal static bool ValidContext(int value) => value is >= 512 and <= 262144;

    internal static int DefaultContext(string root)
    {
        using var doc = BundleCapabilities.ReadJson(root, "release-manifest.json", 4 * 1024 * 1024);
        if (doc != null && doc.RootElement.TryGetProperty("runtime_config", out var config)
            && config.ValueKind == JsonValueKind.Object && config.TryGetProperty("default_ctx_size", out var ctx)
            && ctx.ValueKind == JsonValueKind.Number && ctx.TryGetInt32(out int value) && ValidContext(value))
            return value;
        return 4096;
    }

    // The launcher's inherited pipe is the only writer. No HTTP control endpoint.
    // Bad frames or EOF invalidate the binding and terminate this child.
    internal async Task WatchAsync(IHostApplicationLifetime host)
    {
        try
        {
            // Accept one legacy UTF-8 preamble at pipe startup only. Do not
            // switch encodings or relax strict UTF-8 decoding on later frames.
            using var reader = new StreamReader(Console.OpenStandardInput(), new UTF8Encoding(false, true),
                detectEncodingFromByteOrderMarks: false);
            bool firstFrame = true;
            while (await reader.ReadLineAsync(host.ApplicationStopping) is string line)
            {
                if (firstFrame && line.StartsWith('\uFEFF')) line = line[1..];
                firstFrame = false;
                if (line.Length > 1024) break;
                using var doc = JsonDocument.Parse(line, new() { AllowDuplicateProperties = false, MaxDepth = 2 });
                var message = doc.RootElement;
                if (message.ValueKind != JsonValueKind.Object ||
                    !message.TryGetProperty("event", out var kind) || kind.GetString() != "model" ||
                    !message.TryGetProperty("id", out var id) || !Guid.TryParseExact(id.GetString(), "N", out _) ||
                    !message.TryGetProperty("url", out var url) ||
                    !message.TryGetProperty("model_id", out var modelId) ||
                    !message.TryGetProperty("generation", out var version) || !version.TryGetInt64(out long generation) ||
                    generation < 0 || !ValidIdentity(url.GetString(), modelId.GetString()) ||
                    !message.TryGetProperty("ctx", out var ctx) || !ctx.TryGetInt32(out int size) || !ValidContext(size))
                    break;
                Uri? endpoint = ParseUrl(url.GetString());
                string? name = modelId.GetString();
                var active = Current;
                if (generation > active.Generation)
                {
                    var previous = lifetime;
                    lifetime = new CancellationTokenSource();
                    active = new ModelEndpoint(endpoint, size, name, generation, lifetime.Token);
                    Volatile.Write(ref current, active);
                    previous.Cancel();
                    previous.Dispose();
                }

                // A concurrent reader startup may already have this exact binding.
                // Confirm an exact replay without cancelling in-flight work. Older
                // or conflicting frames get a negative receipt for the live version.
                bool matches = generation == active.Generation && name == active.ModelId &&
                    endpoint == active.Url && size == active.Context;
                Console.Out.WriteLine(JsonSerializer.Serialize(new
                {
                    @event = !matches ? "model-stale" : endpoint is null ? "model-unbound" : "model-bound",
                    id = id.GetString(),
                    model_id = active.ModelId,
                    generation = active.Generation
                }));
                Console.Out.Flush();
            }
        }
        catch (Exception ex) when (ex is IOException or InvalidDataException or JsonException
            or InvalidOperationException or DecoderFallbackException or OperationCanceledException) { }
        finally
        {
            lifetime.Cancel();
            host.StopApplication();
        }
    }
}
