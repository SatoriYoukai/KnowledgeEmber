using System.Text;
using KnowledgeEmber.Web;

namespace KnowledgeEmber.Coding;

internal static class CodingCliRunner
{
    internal static async Task<int> RunAsync(string[] args)
    {
        Console.InputEncoding = Encoding.UTF8;
        Console.OutputEncoding = Encoding.UTF8;

        string? keRoot = null;
        string? workspace = null;
        string endpoint = "";
        string? task = null;
        string mode = "agent";
        string verifyCmd = "";
        int maxSteps = 10;

        for (int i = 0; i < args.Length; i++)
        {
            switch (args[i])
            {
                case "--cli" or "code":
                    break;
                case "--root" when i + 1 < args.Length:
                    keRoot = Path.GetFullPath(args[++i]);
                    break;
                case "--workspace" or "-w" when i + 1 < args.Length:
                    workspace = Path.GetFullPath(args[++i]);
                    break;
                case "--endpoint" or "-e" when i + 1 < args.Length:
                    if (!ToolProtocol.TryNormalizeLoopbackEndpoint(args[++i], out endpoint, out string endpointError))
                        throw new ArgumentException(endpointError);
                    break;
                case "--task" or "-t" when i + 1 < args.Length:
                    task = args[++i];
                    break;
                case "--mode" or "-m" when i + 1 < args.Length:
                    mode = args[++i];
                    break;
                case "--verify-cmd" when i + 1 < args.Length:
                    verifyCmd = args[++i];
                    break;
                case "--max-steps" when i + 1 < args.Length:
                    if (!int.TryParse(args[++i], out maxSteps) || maxSteps < 1 || maxSteps > 20)
                        throw new ArgumentException("--max-steps 须在 1 到 20 之间。");
                    break;
                case "--help" or "-h":
                    PrintHelp();
                    return 0;
                default:
                    throw new ArgumentException("无法识别 CLI 参数，请检查 --help。");
            }
        }

        if (!string.IsNullOrWhiteSpace(task) && endpoint.Length == 0)
        {
            Console.Error.WriteLine("model_unavailable 请用 --endpoint 指定本机模型服务地址。");
            return 1;
        }
        string resolvedRoot = keRoot ?? Path.GetFullPath(Path.Combine(AppContext.BaseDirectory, "..", ".."));
        if (!Directory.Exists(resolvedRoot))
            resolvedRoot = Directory.GetCurrentDirectory();

        var sandbox = new WorkspaceSandbox(resolvedRoot, workspace);
        var context = sandbox.Capture();
        var checkpoints = new CheckpointManager(context);
        var tools = new CodingTools(context);
        var agent = new CodingAgentLoop(context);

        if (!string.IsNullOrWhiteSpace(task))
            return await ExecuteTaskAsync(agent, endpoint, task, mode, verifyCmd, maxSteps, CancellationToken.None);

        Console.WriteLine($"=== 智识火种 KE Coding CLI ===");
        Console.WriteLine($"工作区：{context.WorkspaceRoot}");
        Console.WriteLine($"模型端点：{endpoint}（可用 /endpoint http://127.0.0.1:端口 修改）");
        Console.WriteLine($"当前模式：{mode} | 输入 /help 查看命令，输入 /exit 退出\n");

        while (true)
        {
            Console.Write("KE-Code> ");
            string? line = Console.ReadLine();
            if (line is null) break;
            line = line.Trim();
            if (string.IsNullOrEmpty(line)) continue;

            if (line.Equals("/exit", StringComparison.OrdinalIgnoreCase) || line.Equals("/quit", StringComparison.OrdinalIgnoreCase))
                break;
            if (line.Equals("/help", StringComparison.OrdinalIgnoreCase))
            {
                PrintReplHelp();
                continue;
            }
            if (line.Equals("/status", StringComparison.OrdinalIgnoreCase))
            {
                using var probeClient = LocalHttpClientFactory.CreateLocalClient(TimeSpan.FromSeconds(5));
                var info = await ToolProtocol.ProbeEndpointAsync(probeClient, endpoint, CancellationToken.None);
                Console.WriteLine($"端点：{info.Detail}");
                Console.WriteLine($"工作区：{context.WorkspaceRoot} | 模式：{mode}");
                continue;
            }
            if (line.StartsWith("/endpoint ", StringComparison.OrdinalIgnoreCase))
            {
                if (!ToolProtocol.TryNormalizeLoopbackEndpoint(line[10..], out string nextEndpoint, out string error))
                {
                    Console.WriteLine(error);
                    continue;
                }
                endpoint = nextEndpoint;
                Console.WriteLine($"已设置端点：{endpoint}");
                continue;
            }
            if (line.StartsWith("/mode ", StringComparison.OrdinalIgnoreCase))
            {
                string next = line[6..].Trim().ToLowerInvariant();
                if (next is "agent" or "edit" or "ask") { mode = next; Console.WriteLine($"已切换模式：{mode}"); }
                else Console.WriteLine("模式仅支持 agent / edit / ask");
                continue;
            }
            if (line.Equals("/files", StringComparison.OrdinalIgnoreCase))
            {
                Console.WriteLine(tools.ListFiles(".", 4).Output);
                continue;
            }
            if (line.Equals("/checkpoints", StringComparison.OrdinalIgnoreCase))
            {
                var cps = checkpoints.ListCheckpoints(10);
                if (cps.Count == 0) Console.WriteLine("暂无检查点。");
                else foreach (var cp in cps) Console.WriteLine($"  {cp.Id} ({cp.FileCount} 文件) - {cp.PromptSummary}");
                continue;
            }
            if (line.StartsWith("/undo", StringComparison.OrdinalIgnoreCase))
            {
                string targetId = line.Length > 5 ? line[5..].Trim() : (checkpoints.ListCheckpoints(1).FirstOrDefault()?.Id ?? "");
                if (string.IsNullOrEmpty(targetId)) { Console.WriteLine("没有可回滚的检查点。"); continue; }
                var restored = checkpoints.RestoreCheckpoint(targetId);
                Console.WriteLine($"已回滚检查点 {restored.Id}（恢复 {restored.FileCount} 个文件）。");
                continue;
            }
            if (line.StartsWith("/verify", StringComparison.OrdinalIgnoreCase))
            {
                string cmd = line.Length > 7 ? line[7..].Trim() : verifyCmd;
                var v = await tools.VerifyWorkspaceAsync(cmd, l => Console.WriteLine("  " + l), CancellationToken.None);
                Console.WriteLine(v.Ok ? "验证通过。" : "验证失败：\n" + v.Output);
                continue;
            }

            await ExecuteTaskAsync(agent, endpoint, line, mode, verifyCmd, maxSteps, CancellationToken.None);
            Console.WriteLine();
        }
        return 0;
    }

    private static async Task<int> ExecuteTaskAsync(
        CodingAgentLoop agent,
        string endpoint,
        string task,
        string mode,
        string verifyCmd,
        int maxSteps,
        CancellationToken ct)
    {
        bool ok = true;
        bool inText = false;
        try
        {
            await agent.RunAsync(new AgentRunRequest(endpoint, task, mode, verifyCmd, maxSteps), async (ev, data) =>
            {
                string json = System.Text.Json.JsonSerializer.Serialize(data);
                using var doc = System.Text.Json.JsonDocument.Parse(json);
                var r = doc.RootElement;
                switch (ev)
                {
                    case "status":
                        Console.WriteLine($"[连接] {r.GetProperty("model").GetString()} (n_ctx={r.GetProperty("contextLength").GetInt32()}) | 模式={r.GetProperty("mode").GetString()}");
                        break;
                    case "step_start":
                        if (inText) { Console.WriteLine(); inText = false; }
                        Console.WriteLine($"\n--- 第 {r.GetProperty("step").GetInt32()}/{r.GetProperty("maxSteps").GetInt32()} 步 ---");
                        break;
                    case "text_delta":
                        Console.Write(r.GetProperty("delta").GetString());
                        inText = true;
                        break;
                    case "tool_call":
                        if (inText) { Console.WriteLine(); inText = false; }
                        Console.WriteLine($"[工具调用] {r.GetProperty("name").GetString()} {r.GetProperty("arguments").GetRawText()}");
                        break;
                    case "tool_result":
                    {
                        bool tOk = r.GetProperty("ok").GetBoolean();
                        string output = r.GetProperty("output").GetString() ?? "";
                        string preview = output.Length > 360 ? output[..360] + "\n... [更多输出已省略]" : output;
                        Console.WriteLine($"[工具结果:{(tOk ? "成功" : "失败")}] {preview}");
                        break;
                    }
                    case "verify_result":
                        Console.WriteLine($"[自动验证:{(r.GetProperty("passed").GetBoolean() ? "通过" : "失败")}]\n{r.GetProperty("output").GetString()}");
                        break;
                    case "checkpoint":
                        Console.WriteLine($"[检查点已保存] {r.GetProperty("Id").GetString()}");
                        break;
                    case "done":
                        if (inText) { Console.WriteLine(); inText = false; }
                        Console.WriteLine($"\n[完成] 校验={(r.GetProperty("verified").GetBoolean() ? "通过" : "未触发/待手检")}");
                        break;
                }
                await Task.CompletedTask;
            }, ct);
        }
        catch (CheckpointException ex)
        {
            Console.Error.WriteLine($"{ex.Code} {ex.Message}");
            ok = false;
        }
        catch (HttpRequestException)
        {
            Console.Error.WriteLine("model_error 请核对 --endpoint 及本机模型运行状态。");
            ok = false;
        }
        catch (Exception)
        {
            Console.Error.WriteLine("internal_error 请检查任务参数及工作区权限。");
            ok = false;
        }
        return ok ? 0 : 1;
    }

    private static void PrintHelp()
    {
        Console.WriteLine("用法：ke-web.exe --cli [--root KE根目录] [--workspace 工作区目录] [--endpoint http://127.0.0.1:端口] [--task \"任务\"] [--mode agent|edit|ask] [--verify-cmd \"命令\"]");
        Console.WriteLine("使用 --task 时需要指定 --endpoint。交互模式可用 /endpoint 设置。");
    }

    private static void PrintReplHelp()
    {
        Console.WriteLine("可用命令：/status  /files  /mode <agent|edit|ask>  /endpoint <url>  /verify [cmd]  /checkpoints  /undo [id]  /exit");
    }
}
