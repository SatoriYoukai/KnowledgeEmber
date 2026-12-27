using System.Net.Http.Headers;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using KnowledgeEmber.Web;

namespace KnowledgeEmber.Coding;

internal sealed record ParsedToolCall(string Id, string Name, JsonElement Arguments);

internal sealed record ModelTurnResponse(string Content, string Reasoning, List<ParsedToolCall> ToolCalls, string? FinishReason);

internal sealed record LlmEndpointInfo(bool Reachable, string Endpoint, string ModelAlias, int ContextLength, string Detail);

internal static class ToolProtocol
{
    private static readonly TimeSpan ParseTimeout = TimeSpan.FromSeconds(1);
    private static readonly Regex ThinkRegex = new(@"<think>(.*?)</think>", RegexOptions.Singleline | RegexOptions.IgnoreCase | RegexOptions.Compiled, ParseTimeout);
    private static readonly Regex QwenToolCallRegex = new(@"<tool_call>\s*(\{.*?\})\s*</tool_call>", RegexOptions.Singleline | RegexOptions.IgnoreCase | RegexOptions.Compiled, ParseTimeout);
    private static readonly Regex KeToolRegex = new(@"<ke_tool\s+name=[""']([a-zA-Z0-9_]+)[""']\s*>\s*(\{.*?\})\s*</ke_tool>", RegexOptions.Singleline | RegexOptions.IgnoreCase | RegexOptions.Compiled, ParseTimeout);
    private static readonly Regex KeEditRegex = new(@"<ke_edit\s+path=[""']([^""']+)[""']\s*>\s*<search>(.*?)</search>\s*<replace>(.*?)</replace>\s*</ke_edit>", RegexOptions.Singleline | RegexOptions.IgnoreCase | RegexOptions.Compiled, ParseTimeout);

    internal static JsonArray BuildToolSchemas(bool allowEdit, bool allowShell)
    {
        var arr = new JsonArray
        {
            MakeTool("list_files", "List files in workspace.", new JsonObject
            {
                ["type"] = "object",
                ["properties"] = new JsonObject
                {
                    ["path"] = new JsonObject { ["type"] = "string", ["description"] = "Relative directory, default '.'" },
                    ["max_depth"] = new JsonObject { ["type"] = "integer", ["description"] = "Depth 1-6" }
                }
            }),
            MakeTool("read_file", "Read numbered lines from a workspace file.", new JsonObject
            {
                ["type"] = "object",
                ["required"] = new JsonArray("path"),
                ["properties"] = new JsonObject
                {
                    ["path"] = new JsonObject { ["type"] = "string" },
                    ["start_line"] = new JsonObject { ["type"] = "integer" },
                    ["end_line"] = new JsonObject { ["type"] = "integer" }
                }
            }),
            MakeTool("search_files", "Search text or regex across workspace files.", new JsonObject
            {
                ["type"] = "object",
                ["required"] = new JsonArray("query"),
                ["properties"] = new JsonObject
                {
                    ["query"] = new JsonObject { ["type"] = "string" },
                    ["path"] = new JsonObject { ["type"] = "string" },
                    ["file_pattern"] = new JsonObject { ["type"] = "string" },
                    ["is_regex"] = new JsonObject { ["type"] = "boolean" }
                }
            })
        };

        if (allowEdit)
        {
            arr.Add(MakeTool("edit_file", "Patch a file cleanly using unique search/replace block.", new JsonObject
            {
                ["type"] = "object",
                ["required"] = new JsonArray("path", "search", "replace"),
                ["properties"] = new JsonObject
                {
                    ["path"] = new JsonObject { ["type"] = "string" },
                    ["search"] = new JsonObject { ["type"] = "string", ["description"] = "Exact existing snippet with enough context to be unique" },
                    ["replace"] = new JsonObject { ["type"] = "string" }
                }
            }));
            arr.Add(MakeTool("write_file", "Create or overwrite a file cleanly.", new JsonObject
            {
                ["type"] = "object",
                ["required"] = new JsonArray("path", "content"),
                ["properties"] = new JsonObject
                {
                    ["path"] = new JsonObject { ["type"] = "string" },
                    ["content"] = new JsonObject { ["type"] = "string" }
                }
            }));
        }

        if (allowShell)
        {
            arr.Add(MakeTool("run_command", "Run a local shell/build/test command in the workspace.", new JsonObject
            {
                ["type"] = "object",
                ["required"] = new JsonArray("command"),
                ["properties"] = new JsonObject
                {
                    ["command"] = new JsonObject { ["type"] = "string" },
                    ["timeout_sec"] = new JsonObject { ["type"] = "integer" }
                }
            }));
            arr.Add(MakeTool("verify_workspace", "Run workspace tests to verify changes.", new JsonObject
            {
                ["type"] = "object",
                ["properties"] = new JsonObject
                {
                    ["command"] = new JsonObject { ["type"] = "string" }
                }
            }));
        }
        return arr;
    }

    private static JsonObject MakeTool(string name, string description, JsonObject parameters) => new()
    {
        ["type"] = "function",
        ["function"] = new JsonObject
        {
            ["name"] = name,
            ["description"] = description,
            ["parameters"] = parameters
        }
    };

    internal static async Task<LlmEndpointInfo> ProbeEndpointAsync(
        HttpClient http, string endpoint, CancellationToken ct, int? contextLimit = null)
    {
        ct.ThrowIfCancellationRequested();
        int fallback = contextLimit ?? 4096;
        if (!TryNormalizeLoopbackEndpoint(endpoint, out string baseUrl, out string error))
            return new LlmEndpointInfo(false, "", "", fallback, error);

        try
        {
            using var propsResp = await http.GetAsync(baseUrl + "/props", ct);
            if (propsResp.IsSuccessStatusCode)
            {
                string json = await propsResp.Content.ReadAsStringAsync(ct);
                using var doc = JsonDocument.Parse(json);
                var root = doc.RootElement;
                int nCtx = fallback;
                if (root.TryGetProperty("default_generation_settings", out var dgs)
                    && dgs.TryGetProperty("n_ctx", out var ctxProp) && ctxProp.TryGetInt32(out int parsedCtx))
                {
                    if (!ModelBinding.ValidContext(parsedCtx))
                        return new LlmEndpointInfo(false, baseUrl, "", fallback, "模型上下文大小无效。");
                    nCtx = Math.Min(contextLimit ?? parsedCtx, parsedCtx);
                }
                string alias = root.TryGetProperty("model_alias", out var ma) && ma.ValueKind == JsonValueKind.String
                    ? ma.GetString() ?? "local-model"
                    : "local-model";
                if (alias == "local-model" && root.TryGetProperty("model_path", out var mp) && mp.ValueKind == JsonValueKind.String)
                {
                    string mpVal = mp.GetString() ?? "";
                    if (!string.IsNullOrEmpty(mpVal)) alias = Path.GetFileName(mpVal);
                }
                if (string.IsNullOrWhiteSpace(alias) || alias.Length > 120
                    || alias.IndexOfAny(['/', '\\', ':']) >= 0 || alias.Any(char.IsControl))
                    alias = "local-model";
                return new LlmEndpointInfo(true, baseUrl, alias, nCtx, $"已连接 ({alias}, n_ctx={nCtx})");
            }
            if ((int)propsResp.StatusCode is >= 300 and < 400)
                return new LlmEndpointInfo(false, baseUrl, "", fallback, "模型服务不允许重定向。");
            using var healthResp = await http.GetAsync(baseUrl + "/health", ct);
            if (healthResp.IsSuccessStatusCode)
                return new LlmEndpointInfo(true, baseUrl, "local-model", fallback, "已连接 (/health 正常)");
            return new LlmEndpointInfo(false, baseUrl, "", fallback, $"模型服务返回状态 {(int)healthResp.StatusCode}");
        }
        catch (Exception ex) when (!ct.IsCancellationRequested &&
            ex is HttpRequestException or OperationCanceledException or JsonException or InvalidOperationException or IOException)
        {
            return new LlmEndpointInfo(false, baseUrl, "", fallback, "无法连接本机模型或读取其状态。");
        }
    }

    internal static bool TryNormalizeLoopbackEndpoint(string endpoint, out string normalized, out string error)
    {
        normalized = string.Empty;
        error = string.Empty;
        if (string.IsNullOrWhiteSpace(endpoint))
        {
            error = "未绑定本机模型，请在启动器中启动模型或为命令行指定 --endpoint。";
            return false;
        }
        // Keep the explicit /v1 spelling accepted by the CLI, with the same authority
        // checks as the web launcher and no DNS or client-controlled path prefix.
        string candidate = endpoint.Trim();
        if (candidate.EndsWith("/v1/", StringComparison.OrdinalIgnoreCase)) candidate = candidate[..^4];
        else if (candidate.EndsWith("/v1", StringComparison.OrdinalIgnoreCase)) candidate = candidate[..^3];
        normalized = OfflineRagEndpoints.NormalizeLoopbackLlamaUrl(candidate) ?? "";
        if (normalized.Length == 0)
        {
            error = "出于安全限制，仅允许访问 http://127.0.0.1:<端口>/ 本地模型端点。";
            return false;
        }
        return true;
    }

    internal static async Task<ModelTurnResponse> CompleteTurnAsync(
        HttpClient http,
        string baseEndpoint,
        JsonArray messages,
        JsonArray tools,
        int maxTokens,
        bool sendNativeTools,
        Func<string, Task>? onTextDelta,
        Func<string, Task>? onReasoningDelta,
        CancellationToken ct)
    {
        var payload = new JsonObject
        {
            ["model"] = "ke-local",
            ["messages"] = messages.DeepClone(),
            ["temperature"] = 0.2,
            ["max_tokens"] = maxTokens,
            ["stream"] = true
        };
        if (sendNativeTools && tools.Count > 0)
        {
            payload["tools"] = tools.DeepClone();
            payload["tool_choice"] = "auto";
        }

        using var req = new HttpRequestMessage(HttpMethod.Post, baseEndpoint + "/v1/chat/completions")
        {
            Content = new StringContent(payload.ToJsonString(), Encoding.UTF8, "application/json")
        };
        req.Headers.Accept.Add(new MediaTypeWithQualityHeaderValue("text/event-stream"));

        using var resp = await http.SendAsync(req, HttpCompletionOption.ResponseHeadersRead, ct);
        // Never include an upstream error body in exceptions, tool results or SSE.
        resp.EnsureSuccessStatusCode();

        var contentSb = new StringBuilder();
        var reasoningSb = new StringBuilder();
        var toolBuilders = new SortedDictionary<int, (string Id, string Name, StringBuilder Args)>();
        string? finishReason = null;

        await using var stream = await resp.Content.ReadAsStreamAsync(ct);
        using var reader = new StreamReader(stream, Encoding.UTF8);

        // The UI concatenates these channels separately. Neither a channel
        // switch nor an intervening tool fragment ends the other channel's
        // line. Dispose both tails even on cancellation or invalid JSON.
        await using var text = new CodingTools.PathDeltaBuffer(onTextDelta);
        await using var reasoning = new CodingTools.PathDeltaBuffer(onReasoningDelta);
        string? line;
        while ((line = await reader.ReadLineAsync(ct)) is not null)
        {
            if (line.Length == 0 || !line.StartsWith("data:", StringComparison.Ordinal)) continue;
            string data = line[5..].Trim();
            if (data == "[DONE]") break;

            using var doc = JsonDocument.Parse(data);
            var root = doc.RootElement;
            if (!root.TryGetProperty("choices", out var choices) || choices.GetArrayLength() == 0) continue;
            var choice = choices[0];
            if (choice.TryGetProperty("finish_reason", out var fr) && fr.ValueKind == JsonValueKind.String)
                finishReason = fr.GetString();

            if (!choice.TryGetProperty("delta", out var delta)) continue;
            if (delta.TryGetProperty("reasoning_content", out var rc) && rc.ValueKind == JsonValueKind.String)
            {
                string chunk = rc.GetString() ?? "";
                reasoningSb.Append(chunk);
                await reasoning.AppendAsync(chunk);
            }
            if (delta.TryGetProperty("content", out var ctEl) && ctEl.ValueKind == JsonValueKind.String)
            {
                string chunk = ctEl.GetString() ?? "";
                contentSb.Append(chunk);
                await text.AppendAsync(chunk);
            }
            if (delta.TryGetProperty("tool_calls", out var tcs) && tcs.ValueKind == JsonValueKind.Array)
            {
                foreach (var tc in tcs.EnumerateArray())
                {
                    int idx = tc.TryGetProperty("index", out var ix) && ix.TryGetInt32(out int parsedIdx) ? parsedIdx : 0;
                    if (!toolBuilders.TryGetValue(idx, out var entry))
                        entry = ("call_" + Guid.NewGuid().ToString("N")[..8], "", new StringBuilder());
                    if (tc.TryGetProperty("id", out var idEl) && idEl.ValueKind == JsonValueKind.String && !string.IsNullOrEmpty(idEl.GetString()))
                        entry.Id = idEl.GetString()!;
                    if (tc.TryGetProperty("function", out var fn))
                    {
                        if (fn.TryGetProperty("name", out var nm) && nm.ValueKind == JsonValueKind.String)
                            entry.Name += nm.GetString();
                        if (fn.TryGetProperty("arguments", out var ag) && ag.ValueKind == JsonValueKind.String)
                            entry.Args.Append(ag.GetString());
                    }
                    toolBuilders[idx] = entry;
                }
            }
        }

        await reasoning.FlushAsync();
        await text.FlushAsync();
        string rawContent = contentSb.ToString();
        string extractedReasoning = reasoningSb.ToString();
        // Extract <think>...</think> if model embedded reasoning in content
        string strippedContent = ThinkRegex.Replace(rawContent, match =>
        {
            if (extractedReasoning.Length == 0) extractedReasoning = match.Groups[1].Value.Trim();
            return string.Empty;
        }).Trim();

        var parsedCalls = new List<ParsedToolCall>();
        foreach (var (_, entry) in toolBuilders)
        {
            if (string.IsNullOrWhiteSpace(entry.Name)) continue;
            string argText = string.IsNullOrWhiteSpace(entry.Args.ToString()) ? "{}" : entry.Args.ToString();
            try
            {
                using var argDoc = JsonDocument.Parse(argText);
                parsedCalls.Add(new ParsedToolCall(entry.Id, entry.Name.Trim(), argDoc.RootElement.Clone()));
            }
            catch (JsonException)
            {
                parsedCalls.Add(new ParsedToolCall(entry.Id, entry.Name.Trim(),
                    JsonSerializer.SerializeToElement(new { _parse_error = true })));
            }
        }

        // Fallback parser: extract XML/JSON inline tool calls if native delta.tool_calls was empty
        if (parsedCalls.Count == 0 && !string.IsNullOrWhiteSpace(strippedContent))
        {
            parsedCalls.AddRange(ExtractFallbackToolCalls(strippedContent));
            strippedContent = CleanFallbackToolMarkup(strippedContent);
        }

        return new ModelTurnResponse(strippedContent, extractedReasoning.Trim(), parsedCalls, finishReason);
    }

    internal static List<ParsedToolCall> ExtractFallbackToolCalls(string text)
    {
        var results = new List<ParsedToolCall>();

        foreach (Match m in QwenToolCallRegex.Matches(text))
        {
            try
            {
                using var doc = JsonDocument.Parse(m.Groups[1].Value);
                var root = doc.RootElement;
                if (root.TryGetProperty("name", out var nameEl) && nameEl.ValueKind == JsonValueKind.String)
                {
                    JsonElement argsEl = root.TryGetProperty("arguments", out var a)
                        ? a.Clone()
                        : JsonDocument.Parse("{}").RootElement.Clone();
                    results.Add(new ParsedToolCall("fb_" + Guid.NewGuid().ToString("N")[..8], nameEl.GetString()!, argsEl));
                }
            }
            catch { }
        }

        foreach (Match m in KeToolRegex.Matches(text))
        {
            try
            {
                using var doc = JsonDocument.Parse(m.Groups[2].Value);
                results.Add(new ParsedToolCall("fb_" + Guid.NewGuid().ToString("N")[..8], m.Groups[1].Value.Trim(), doc.RootElement.Clone()));
            }
            catch { }
        }

        foreach (Match m in KeEditRegex.Matches(text))
        {
            var json = JsonSerializer.Serialize(new
            {
                path = m.Groups[1].Value.Trim(),
                search = m.Groups[2].Value.Trim('\r', '\n'),
                replace = m.Groups[3].Value.Trim('\r', '\n')
            });
            using var doc = JsonDocument.Parse(json);
            results.Add(new ParsedToolCall("fb_" + Guid.NewGuid().ToString("N")[..8], "edit_file", doc.RootElement.Clone()));
        }

        return results;
    }

    private static string CleanFallbackToolMarkup(string text)
    {
        string cleaned = QwenToolCallRegex.Replace(text, "");
        cleaned = KeToolRegex.Replace(cleaned, "");
        cleaned = KeEditRegex.Replace(cleaned, "");
        return cleaned.Trim();
    }

    internal static void CompactHistoryIfNeeded(JsonArray messages, int contextBudgetTokens)
    {
        int targetCharBudget = Math.Max(6000, contextBudgetTokens * 2); // conservative ~2 chars/token mixed CJK/code
        if (messages.ToJsonString().Length <= targetCharBudget) return;

        // Compact older tool results first (keep system [0], user [1], and last 4 messages intact)
        for (int i = 2; i < messages.Count - 4; i++)
        {
            if (messages[i] is JsonObject obj && obj["role"]?.GetValue<string>() == "tool")
            {
                string content = obj["content"]?.GetValue<string>() ?? "";
                if (content.Length > 260)
                {
                    string firstLine = content.Split('\n')[0];
                    obj["content"] = $"{firstLine}\n[旧工具输出已压缩，共 {content.Length} 字符；如需请重新读取]";
                }
            }
        }
    }
}
