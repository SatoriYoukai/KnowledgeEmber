// Exercise the published endpoints and both embedded resources in memory.
// No second web listener or test-only service endpoint.
using System.Net;
using System.Reflection;
using System.Text.Json;
using Microsoft.AspNetCore.Http;

var assembly = Assembly.Load(File.ReadAllBytes(args[0]));
const BindingFlags Hidden = BindingFlags.Instance | BindingFlags.NonPublic;
object Create(string name, params object[] values) => Activator.CreateInstance(
    assembly.GetType("KnowledgeEmber.Web." + name, true)!, Hidden, null, values, null)!;
var index = Create("OfflineKnowledgeIndex", args[1]);
var ready = typeof(Task).GetMethod("FromResult")!.MakeGenericMethod(index.GetType()).Invoke(null, [index])!;
var model = Create("ModelBinding", args[2], 4096, "probe", 1L);
var api = Create("OfflineRagEndpoints", ready, model, false);
var ask = api.GetType().GetMethod("HandleAskAsync", Hidden)!;
var cases = JsonSerializer.Deserialize<string[]>(File.ReadAllBytes(args[3]))!;
int count = 0;
foreach (string question in cases)
{
    var context = new DefaultHttpContext();
    context.Connection.RemoteIpAddress = IPAddress.Loopback;
    context.Request.Host = new HostString("127.0.0.1");
    context.Request.Method = "POST";
    context.Request.ContentType = "application/json";
    context.Request.Body = new MemoryStream(JsonSerializer.SerializeToUtf8Bytes(new { question, useLlm = true }));
    using var response = new MemoryStream();
    context.Response.Body = response;
    await (Task)ask.Invoke(api, [context])!;
    using var doc = JsonDocument.Parse(response.ToArray());
    var data = doc.RootElement;
    if (context.Response.StatusCode != 200 || data.GetProperty("verified_originals_count").GetInt32() != 9
        || data.GetProperty("policy_unavailable").GetBoolean() || data.GetProperty("index_warnings").GetArrayLength() != 0)
        throw new Exception("Unexpected response or incomplete index");
    bool outside = data.GetProperty("mode").GetString() == "out_of_scope";
    if (outside && data.GetProperty("evidence").GetArrayLength() != 0)
        throw new Exception("Unexpected evidence for out-of-scope question");
    if (data.GetProperty("tier_a_warning").GetBoolean() &&
        (data.GetProperty("mode").GetString() != "tier_a_originals_only" ||
         data.GetProperty("model_evidence_count").GetInt32() != 0))
        throw new Exception("Tier-A guard bypassed");
    if (data.GetProperty("tier_a_emergency").GetBoolean())
    {
        if (!data.GetProperty("tier_a_warning").GetBoolean()) throw new Exception("Missing warning");
        foreach (var hit in data.GetProperty("evidence").EnumerateArray())
        {
            string? path = hit.GetProperty("path").GetString();
            if (path != "core/locale-cn-card.html" &&
                !data.GetProperty("verified_originals").EnumerateArray().Any(x => x.GetProperty("path").GetString() == path))
                throw new Exception("Unrelated emergency evidence");
        }
    }
    Console.WriteLine("ASK " + JsonSerializer.Serialize(new {
        evidence = data.GetProperty("evidence"),
        status_notice = outside ? data.GetProperty("status_notice").GetString() : null,
        answer = outside ? data.GetProperty("answer").GetString() : null,
        mode = data.GetProperty("mode"), tier_a_warning = data.GetProperty("tier_a_warning"),
        tier_a_emergency = data.GetProperty("tier_a_emergency"),
        model_evidence_count = data.GetProperty("model_evidence_count") }));
    if (++count % 40 == 0) await Task.Delay(1050);
}
