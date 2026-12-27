using System.Text.Json;
using System.Text.Json.Nodes;
using KnowledgeEmber.Web;

namespace KnowledgeEmber.Coding;

internal sealed record AgentRunRequest(
    string Endpoint,
    string Task,
    string Mode = "agent",
    string VerifyCommand = "",
    int MaxSteps = 10,
    bool AutoVerify = true,
    int? ContextLimit = null);

internal sealed class CodingAgentLoop
{
    private readonly WorkspaceSandbox.Context workspace;
    private readonly CheckpointManager checkpoints;
    private readonly CodingTools tools;
    private static readonly HttpClient Http = LocalHttpClientFactory.CreateLocalClient(TimeSpan.FromMinutes(10));

    internal CodingAgentLoop(WorkspaceSandbox.Context workspace)
    {
        this.workspace = workspace;
        checkpoints = new CheckpointManager(workspace);
        tools = new CodingTools(workspace);
    }

    internal async Task RunAsync(AgentRunRequest request, Func<string, object, Task> emit, CancellationToken ct)
    {
        if (string.IsNullOrWhiteSpace(request.Task))
            throw new ArgumentException("请输入编程任务描述。");

        string mode = (request.Mode ?? "agent").Trim().ToLowerInvariant();
        if (mode is not ("agent" or "edit" or "ask"))
            throw new ArgumentException("不支持的编程模式。");
        bool allowEdit = mode is "agent" or "edit";
        bool allowShell = mode == "agent";
        int maxSteps = Math.Clamp(request.MaxSteps, 1, 20);

        var probe = await ToolProtocol.ProbeEndpointAsync(Http, request.Endpoint, ct, request.ContextLimit);
        if (!probe.Reachable)
            throw new HttpRequestException("本机模型不可用。");

        int nCtx = probe.ContextLength;
        int repoMapChars = nCtx >= 12288 ? 6000 : (nCtx >= 6144 ? 3200 : 1800);
        int maxOutTokens = Math.Min(nCtx / 4, nCtx >= 8192 ? 2048 : 1024);
        string repoMap = RepoMapBuilder.Build(workspace.WorkspaceRoot, repoMapChars);

        await emit("status", new
        {
            endpoint = probe.Endpoint,
            model = probe.ModelAlias,
            contextLength = nCtx,
            mode
        });

        var toolSchemas = ToolProtocol.BuildToolSchemas(allowEdit, allowShell);
        string systemPrompt = BuildSystemPrompt(mode, repoMap, allowEdit, allowShell);

        var messages = new JsonArray
        {
            new JsonObject { ["role"] = "system", ["content"] = systemPrompt },
            new JsonObject { ["role"] = "user", ["content"] = request.Task.Trim() }
        };

        var turnCheckpoint = allowEdit ? checkpoints.BeginTurn(request.Task.Trim()) : null;
        bool useNativeTools = true;
        bool verifiedPassed = false;
        bool ranVerifyAfterLastEdit = false;
        string finalSummary = string.Empty;

        CheckpointSummary? savedCheckpoint = null;
        try
        {
            for (int step = 1; step <= maxSteps; step++)
            {
                ct.ThrowIfCancellationRequested();
                await emit("step_start", new { step, maxSteps });

                ToolProtocol.CompactHistoryIfNeeded(messages, nCtx - maxOutTokens);

                // Both attempts use the same separate display channels. Each
                // response owns its redaction buffers and drains them on exit.
                async Task<ModelTurnResponse> CompleteAsync()
                {
                    try
                    {
                        return await ToolProtocol.CompleteTurnAsync(
                            Http, probe.Endpoint, messages, toolSchemas, maxOutTokens, useNativeTools,
                            delta => emit("text_delta", new { step, delta }),
                            delta => emit("reasoning_delta", new { step, delta }),
                            ct);
                    }
                    catch (System.Text.RegularExpressions.RegexMatchTimeoutException)
                    {
                        throw new InvalidOperationException("模型输出解析超时。");
                    }
                }

                ModelTurnResponse turn;
                try
                {
                    turn = await CompleteAsync();
                }
                catch (HttpRequestException ex) when (useNativeTools && step == 1 &&
                    ex.StatusCode == System.Net.HttpStatusCode.BadRequest)
                {
                    useNativeTools = false;
                    turn = await CompleteAsync();
                }

                ct.ThrowIfCancellationRequested();
                if (turn.ToolCalls.Count == 0)
                {
                    // Auto-verify before finishing if files were edited in Agent mode
                    if (allowShell && request.AutoVerify && turnCheckpoint is { HasChanges: true } && !ranVerifyAfterLastEdit && step < maxSteps)
                    {
                        string command = CodingTools.RedactPaths(request.VerifyCommand);
                        await emit("tool_call", new { id = "auto_verify", name = "verify_workspace", arguments = new { command } });
                        var vRes = await tools.VerifyWorkspaceAsync(request.VerifyCommand, line => _ = emit("exec_output", new { line }), ct);
                        ranVerifyAfterLastEdit = true;
                        await emit("verify_result", new { command, passed = vRes.Ok, error = vRes.Error, output = vRes.Output });

                        if (!vRes.Ok)
                        {
                            messages.Add(new JsonObject { ["role"] = "assistant", ["content"] = turn.Content });
                            messages.Add(new JsonObject
                            {
                                ["role"] = "user",
                                ["content"] = $"[自动测试验证未通过]\n{vRes.Output}\n请分析错误并使用 edit_file / write_file 修复问题，然后再次验证。"
                            });
                            continue;
                        }
                        verifiedPassed = true;
                    }

                    finalSummary = turn.Content;
                    break;
                }

                // Record assistant message + tool calls
                var assistantMsg = new JsonObject
                {
                    ["role"] = "assistant",
                    ["content"] = string.IsNullOrEmpty(turn.Content) ? null : turn.Content
                };
                var tcArray = new JsonArray();
                foreach (var tc in turn.ToolCalls)
                {
                    tcArray.Add(new JsonObject
                    {
                        ["id"] = tc.Id,
                        ["type"] = "function",
                        ["function"] = new JsonObject
                        {
                            ["name"] = tc.Name,
                            ["arguments"] = tc.Arguments.GetRawText()
                        }
                    });
                }
                if (useNativeTools) assistantMsg["tool_calls"] = tcArray;
                else assistantMsg["content"] = string.IsNullOrEmpty(turn.Content) ? tcArray.ToJsonString() : turn.Content;
                messages.Add(assistantMsg);

                foreach (var tc in turn.ToolCalls)
                {
                    ct.ThrowIfCancellationRequested();
                    string id = CodingTools.RedactPaths(tc.Id);
                    string name = CodingTools.RedactPaths(tc.Name);
                    await emit("tool_call", new { id, name, arguments = CodingTools.DisplayArguments(tc.Arguments) });

                    ct.ThrowIfCancellationRequested();
                    ToolExecutionResult execResult;
                    if (tc.Arguments.ValueKind == JsonValueKind.Object && tc.Arguments.TryGetProperty("_parse_error", out _))
                    {
                        execResult = new ToolExecutionResult(false, "工具参数解析失败，请提供合法 JSON。", false);
                    }
                    else
                    {
                        execResult = await tools.ExecuteAsync(
                            tc.Name, tc.Arguments, turnCheckpoint, allowEdit, allowShell,
                            line => _ = emit("exec_output", new { line }), ct);
                    }

                    if (execResult.ModifiedFiles) ranVerifyAfterLastEdit = false;

                    await emit("tool_result", new
                    {
                        id,
                        name,
                        ok = execResult.Ok,
                        error = execResult.Error,
                        output = execResult.Output,
                        modifiedFiles = execResult.ModifiedFiles,
                        diff = execResult.Diff
                    });

                    if (useNativeTools)
                    {
                        messages.Add(new JsonObject
                        {
                            ["role"] = "tool",
                            ["tool_call_id"] = tc.Id,
                            ["name"] = tc.Name,
                            ["content"] = execResult.Output
                        });
                    }
                    else
                    {
                        messages.Add(new JsonObject
                        {
                            ["role"] = "user",
                            ["content"] = $"[Tool Result: {tc.Name} ({(execResult.Ok ? "OK" : "ERROR")})]\n{execResult.Output}"
                        });
                    }
                }
            }
        }
        finally
        {
            // The model, caller and run may all have gone away. Save recovery
            // data independently, before the endpoint reports any failure.
            // Commit owns net-byte filtering and verified rollback. Never turn a
            // failed publication into a successful or cancelled task event.
            if (turnCheckpoint is not null)
            {
                savedCheckpoint = await Task.Run(turnCheckpoint.Commit, CancellationToken.None);
                if (savedCheckpoint is not null)
                    await emit("checkpoint", new { savedCheckpoint.Id, savedCheckpoint.FileCount });
            }
        }

        ct.ThrowIfCancellationRequested();
        await emit("done", new
        {
            summary = CodingTools.RedactPaths(finalSummary),
            checkpointId = savedCheckpoint?.Id,
            modifiedFiles = savedCheckpoint?.Files.Select(f => f.Path).ToArray() ?? [],
            verified = verifiedPassed
        });
    }

    private static string BuildSystemPrompt(string mode, string repoMap, bool allowEdit, bool allowShell)
    {
        string role = mode switch
        {
            "ask" => "只读代码架构分析助手（禁止修改任何文件）。",
            "edit" => "安全代码编辑助手（允许读取和修改工作区文件，不执行终端命令）。",
            _ => "自主离线编程工程代理 KE Coding Harness。"
        };

        string actionRules = allowEdit
            ? "改码前先 read_file 确认上下文；局部修改优先用 edit_file（提供唯一上下文 search 块）；新建或整文件替换用 write_file。"
            : "只读模式：仅使用 list_files / read_file / search_files 调查并给出基于实测代码行号的回答。";

        string verifyRule = allowShell
            ? "修改后若项目有测试或可验证脚本，应主动调用 verify_workspace 或 run_command 运行验证并根据报错修复。"
            : "";

        return $$"""
你是 {{role}}
请仅使用相对于当前工作区的路径。
规则：
1. 只陈述你通过工具实际读取过的文件路径、符号与命令输出，绝不编造未看到的文件或结果。
2. {{actionRules}}
3. {{verifyRule}}
4. 若不支持原生 tool_calls，也可用 <ke_tool name="tool_name">{"path":"..."}</ke_tool> 调用工具；完成后用简洁中文总结改动与验证结果。

{{repoMap}}
""";
    }
}
