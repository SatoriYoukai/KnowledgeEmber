namespace KnowledgeEmber.Web;

internal static class LocalHttpClientFactory
{
    internal static HttpClient CreateLocalClient(TimeSpan timeout) =>
        new(new SocketsHttpHandler
        {
            AllowAutoRedirect = false,
            UseProxy = false,
            UseCookies = false,
            MaxResponseDrainSize = 0
        }) { Timeout = timeout };
}
