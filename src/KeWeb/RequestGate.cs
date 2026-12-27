using System.Net;

namespace KnowledgeEmber.Web;

// Waiting requests count against both global and IP quotas.
internal sealed class RequestGate(int concurrent, int queue, int perAddress, int perSecond)
{
    private sealed class Source
    {
        internal int Active, Count;
        internal long WindowStart;
    }

    private readonly SemaphoreSlim slots = new(concurrent, concurrent);
    private readonly Dictionary<IPAddress, Source> sources = new();
    private long nextSweep;
    private int pending;

    private Source? Admit(IPAddress ip, out string reason)
    {
        if (ip.IsIPv4MappedToIPv6) ip = ip.MapToIPv4();
        lock (sources)
        {
            long now = Environment.TickCount64;
            if (now >= nextSweep)
            {
                foreach (var pair in sources)
                    if (pair.Value.Active == 0 && now - pair.Value.WindowStart >= 1000)
                        sources.Remove(pair.Key);
                nextSweep = now + 1000;
            }
            reason = "source_limit";
            if (!sources.TryGetValue(ip, out var state))
            {
                if (sources.Count >= 1024) return null;
                sources.Add(ip, state = new Source { WindowStart = now });
            }
            if (now - state.WindowStart >= 1000)
            {
                state.WindowStart = now;
                state.Count = 0;
            }
            if (state.Count >= perSecond)
            {
                reason = "rate_limit";
                return null;
            }
            state.Count++;
            if (state.Active >= perAddress) return null;
            state.Active++;
            return state;
        }
    }

    private static Task RejectAsync(HttpContext context, string reason)
    {
        context.Response.StatusCode = StatusCodes.Status429TooManyRequests;
        context.Response.Headers.RetryAfter = "1";
        return context.Response.WriteAsJsonAsync(new { code = reason, error = "当前请求较多，请稍后重试。" },
            context.RequestAborted);
    }

    internal async Task RunAsync(HttpContext context, RequestDelegate action)
    {
        context.Response.Headers.CacheControl = "no-store";
        try
        {
            if (Interlocked.Increment(ref pending) > concurrent + queue)
            {
                Interlocked.Decrement(ref pending);
                await RejectAsync(context, "queue_full");
                return;
            }

            Source? source = null;
            try
            {
                source = Admit(context.Connection.RemoteIpAddress ?? IPAddress.None, out var reason);
                if (source is null)
                {
                    await RejectAsync(context, reason);
                    return;
                }
                if (!await slots.WaitAsync(TimeSpan.FromMilliseconds(250), context.RequestAborted))
                {
                    await RejectAsync(context, "queue_timeout");
                    return;
                }
                try { await action(context); }
                finally { slots.Release(); }
            }
            finally
            {
                if (source is not null)
                    lock (sources) source.Active--;
                Interlocked.Decrement(ref pending);
            }
        }
        catch (OperationCanceledException) when (context.RequestAborted.IsCancellationRequested) { }
    }
}
