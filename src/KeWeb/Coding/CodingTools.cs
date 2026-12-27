using System.Diagnostics;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace KnowledgeEmber.Coding;

internal sealed record ToolExecutionResult(bool Ok, string Output, bool ModifiedFiles, string? Diff = null)
{
    internal string? Error => Ok ? null : "tool_failed";
    public string Output { get; } = CodingTools.RedactPaths(Output);
    public string? Diff { get; } = Diff is null ? null : CodingTools.RedactPaths(Diff);
}

internal sealed class CodingTools
{
    // Compiler and child-process diagnostics can include spaces and quotes in local
    // paths. Omit the entire affected line instead of leaking a suffix after a space.
    private static readonly Regex LocalPathLine = new(
        @"^[^\r\n]*(?:[a-zA-Z]:\\|(?:^|[^a-zA-Z\r\n])[a-zA-Z]:/|\\\\[^\\\r\n]+\\|(?:^|[ \t'""(=])/+[^\s/]+/)[^\r\n]*",
        RegexOptions.Multiline | RegexOptions.NonBacktracking, TimeSpan.FromMilliseconds(250));

    internal static string RedactPaths(string text)
    {
        // Multiline ^ only recognizes LF. Handle bare CR too, retaining CRLF.
        static string Filter(string block) => LocalPathLine.Replace(block, "[已隐藏本机路径]");
        try
        {
            return text.Contains('\r') ? string.Join('\r', text.Split('\r').Select(Filter)) : Filter(text);
        }
        catch (RegexMatchTimeoutException) { return "[已隐藏本机路径]"; }
    }

    // RedactPaths masks entire lines, including paths containing spaces. Keep
    // the unfinished line: even its final letter can start a drive prefix.
    internal sealed class PathDeltaBuffer(Func<string, Task>? sink) : IAsyncDisposable
    {
        private readonly StringBuilder tail = new();

        internal async Task AppendAsync(string chunk)
        {
            if (chunk.Length == 0 || sink is null) return;

            int end = chunk.LastIndexOfAny(['\r', '\n']) + 1;
            if (end > 0)
            {
                tail.Append(chunk, 0, end);
                await FlushAsync();
            }
            tail.Append(chunk, end, chunk.Length - end);
        }

        internal Task FlushAsync()
        {
            if (tail.Length == 0 || sink is null) return Task.CompletedTask;
            string safe = RedactPaths(tail.ToString());
            tail.Clear();
            return sink(safe);
        }

        public ValueTask DisposeAsync() => new(FlushAsync());
    }

    internal static JsonElement DisplayArguments(JsonElement arguments)
    {
        try
        {
            if (!LocalPathLine.IsMatch(arguments.GetRawText())) return arguments;
        }
        catch (RegexMatchTimeoutException) { /* Unable to rule out a local path. */ }
        return JsonSerializer.SerializeToElement(new { redacted = true });
    }

    private static readonly HashSet<string> SkipDirs = new(StringComparer.OrdinalIgnoreCase)
    {
        ".git", ".ke-harness", "node_modules", "bin", "obj", "__pycache__", ".venv", "venv"
    };

    private readonly WorkspaceSandbox.Context workspace;

    internal CodingTools(WorkspaceSandbox.Context workspace)
    {
        this.workspace = workspace;
    }

    internal async Task<ToolExecutionResult> ExecuteAsync(
        string toolName,
        JsonElement args,
        TurnCheckpointSession? checkpoint,
        bool allowEdit,
        bool allowShell,
        Action<string>? onCommandOutput,
        CancellationToken ct)
    {
        try
        {
            return toolName switch
            {
                "list_files" => ListFiles(GetString(args, "path", "."), GetInt(args, "max_depth", 3)),
                "read_file" => ReadFile(GetString(args, "path"), GetInt(args, "start_line", 1), GetInt(args, "end_line", 200)),
                "search_files" => SearchFiles(GetString(args, "query"), GetString(args, "path", "."), GetString(args, "file_pattern", "*"), GetBool(args, "is_regex", false)),
                "write_file" => allowEdit
                    ? WriteFile(GetString(args, "path"), GetString(args, "content"), checkpoint)
                    : new ToolExecutionResult(false, "当前处于只读分析模式（Ask），禁止写入文件。", false),
                "edit_file" => allowEdit
                    ? EditFile(GetString(args, "path"), args, checkpoint)
                    : new ToolExecutionResult(false, "当前处于只读分析模式（Ask），禁止修改文件。", false),
                "run_command" => allowShell
                    ? await RunCommandAsync(GetString(args, "command"), GetInt(args, "timeout_sec", 30), onCommandOutput, ct)
                    : new ToolExecutionResult(false, "当前模式禁止执行终端命令，请切换到 Agent 全自动模式。", false),
                "verify_workspace" => allowShell
                    ? await VerifyWorkspaceAsync(GetString(args, "command", ""), onCommandOutput, ct)
                    : new ToolExecutionResult(false, "当前模式禁止执行测试验证命令，请切换到 Agent 全自动模式。", false),
                _ => new ToolExecutionResult(false, "不支持此工具。", false)
            };
        }
        catch (CheckpointException) { throw; }
        catch (Exception ex) when (ex is ArgumentException or UnauthorizedAccessException or IOException
            or InvalidDataException or InvalidOperationException or RegexMatchTimeoutException or System.ComponentModel.Win32Exception)
        {
            return new ToolExecutionResult(false, "工具执行失败，请检查参数、工作区相对路径和权限。", false);
        }
    }

    internal ToolExecutionResult ListFiles(string path = ".", int maxDepth = 3)
    {
        maxDepth = Math.Clamp(maxDepth, 1, 6);
        var (rel, full) = workspace.ResolveSafePath(string.IsNullOrWhiteSpace(path) ? "." : path, allowMissingLeaf: false);
        if (!Directory.Exists(full))
            return new ToolExecutionResult(false, $"目录不存在：{rel}", false);
        var sb = new StringBuilder();
        WalkTree(full, rel == "." ? "" : rel, 1, maxDepth, sb, 0);
        string text = sb.ToString().TrimEnd();
        return new ToolExecutionResult(true, string.IsNullOrEmpty(text) ? "(空目录)" : text, false);
    }

    private static int WalkTree(string dir, string relPrefix, int depth, int maxDepth, StringBuilder sb, int count)
    {
        if (count >= 300 || depth > maxDepth) return count;
        foreach (string entry in Directory.EnumerateFileSystemEntries(dir).OrderBy(p => p, StringComparer.OrdinalIgnoreCase))
        {
            if (count >= 300) { sb.AppendLine("... (已达 300 项显示上限)"); break; }
            string name = Path.GetFileName(entry);
            if (name.StartsWith('.') || SkipDirs.Contains(name)) continue;
            if ((File.GetAttributes(entry) & FileAttributes.ReparsePoint) != 0) continue;
            string rel = string.IsNullOrEmpty(relPrefix) ? name : $"{relPrefix}/{name}";
            if (Directory.Exists(entry))
            {
                sb.AppendLine($"[dir]  {rel}/");
                count++;
                count = WalkTree(entry, rel, depth + 1, maxDepth, sb, count);
            }
            else
            {
                var info = new FileInfo(entry);
                sb.AppendLine($"[file] {rel} ({info.Length} B)");
                count++;
            }
        }
        return count;
    }

    internal ToolExecutionResult ReadFile(string path, int startLine = 1, int endLine = 200)
    {
        if (string.IsNullOrWhiteSpace(path))
            return new ToolExecutionResult(false, "read_file 缺少 path 参数。", false);
        var (rel, full) = workspace.ResolveSafePath(path, allowMissingLeaf: false);
        if (!File.Exists(full))
            return new ToolExecutionResult(false, $"文件不存在：{rel}", false);
        var info = new FileInfo(full);
        if (info.Length > 2 * 1024 * 1024)
            return new ToolExecutionResult(false, $"文件过大（{info.Length} 字节），请使用 search_files 定位具体位置。", false);
        string text = WorkspaceSandbox.ReadUtf8(full);
        string[] lines = text.Replace("\r\n", "\n").Split('\n');
        int start = Math.Clamp(startLine, 1, Math.Max(1, lines.Length));
        int maxSpan = Math.Min(start + 249, Math.Max(start, endLine <= 0 ? start + 199 : endLine));
        int end = Math.Clamp(maxSpan, start, lines.Length);

        var sb = new StringBuilder();
        sb.AppendLine($"File: {rel} (Lines {start}-{end} of {lines.Length})");
        for (int i = start - 1; i < end; i++)
        {
            string line = lines[i].Length > 400 ? lines[i][..400] + " ...[truncated]" : lines[i];
            sb.AppendLine($"{i + 1,5} | {line}");
        }
        if (end < lines.Length)
            sb.AppendLine($"[提示: 还有 {lines.Length - end} 行，可用 start_line={end + 1} 继续读取]");
        return new ToolExecutionResult(true, sb.ToString().TrimEnd(), false);
    }

    internal ToolExecutionResult SearchFiles(string query, string path = ".", string filePattern = "*", bool isRegex = false)
    {
        if (string.IsNullOrEmpty(query))
            return new ToolExecutionResult(false, "search_files 缺少 query 参数。", false);
        var (rel, full) = workspace.ResolveSafePath(string.IsNullOrWhiteSpace(path) ? "." : path, allowMissingLeaf: false);
        Regex? regex = isRegex ? new Regex(query, RegexOptions.IgnoreCase | RegexOptions.CultureInvariant, TimeSpan.FromSeconds(1)) : null;
        var matches = new List<string>();
        var files = File.Exists(full) ? [full] : Directory.EnumerateFiles(full, filePattern == "" ? "*" : filePattern, SearchOption.AllDirectories);

        foreach (string file in files)
        {
            if (matches.Count >= 60) break;
            string relative = Path.GetRelativePath(workspace.WorkspaceRoot, file).Replace('\\', '/');
            if (relative.Split('/').Any(seg => seg.StartsWith('.') || SkipDirs.Contains(seg))) continue;
            if ((File.GetAttributes(file) & FileAttributes.ReparsePoint) != 0) continue;
            if (new FileInfo(file).Length > 1024 * 1024) continue;
            string[] lines;
            try { lines = WorkspaceSandbox.ReadUtf8(file).Replace("\r\n", "\n").Split('\n'); }
            catch { continue; }
            for (int i = 0; i < lines.Length; i++)
            {
                bool hit = regex is not null
                    ? regex.IsMatch(lines[i])
                    : lines[i].Contains(query, StringComparison.OrdinalIgnoreCase);
                if (hit)
                {
                    string snippet = lines[i].Trim();
                    if (snippet.Length > 180) snippet = snippet[..180] + "...";
                    matches.Add($"{relative}:{i + 1}: {snippet}");
                    if (matches.Count >= 60) break;
                }
            }
        }
        return new ToolExecutionResult(true, matches.Count == 0 ? "未找到匹配的结果。" : string.Join('\n', matches), false);
    }

    internal ToolExecutionResult WriteFile(string path, string content, TurnCheckpointSession? checkpoint)
    {
        if (string.IsNullOrWhiteSpace(path))
            return new ToolExecutionResult(false, "write_file 缺少 path 参数。", false);
        var (rel, full) = workspace.ResolveSafePath(path, allowMissingLeaf: true);
        byte[]? before = WorkspaceSandbox.ReadOptionalBytes(full);
        byte[] after = Encoding.UTF8.GetBytes(content);
        if (CheckpointManager.SameBytes(before, after))
            return new ToolExecutionResult(true, $"文件 {rel} 内容未发生变化。", false);
        Save(rel, full, before, after, checkpoint);
        string diff = CheckpointManager.DescribeChange(rel, before, after);
        string sanity = QuickSanityNote(rel, content);
        string note = $"已写入 {rel}（{content.Replace("\r\n", "\n").Split('\n').Length} 行）。\n{diff}";
        if (!string.IsNullOrEmpty(sanity)) note += "\n" + sanity;
        return new ToolExecutionResult(true, note, true, diff);
    }

    private static void Save(string rel, string full, byte[]? before, byte[] after, TurnCheckpointSession? checkpoint)
    {
        if (checkpoint is null) throw new InvalidOperationException("文件修改必须有检查点。");
        checkpoint.SnapshotBeforeWrite(rel, full, before);
        WorkspaceSandbox.WriteBytesAtomic(full, after);
    }

    internal ToolExecutionResult EditFile(string path, JsonElement args, TurnCheckpointSession? checkpoint)
    {
        if (string.IsNullOrWhiteSpace(path))
            return new ToolExecutionResult(false, "edit_file 缺少 path 参数。", false);
        var (rel, full) = workspace.ResolveSafePath(path, allowMissingLeaf: false);
        if (!File.Exists(full))
            return new ToolExecutionResult(false, $"edit_file 目标不存在：{rel}（如需新建请使用 write_file）", false);

        var pairs = new List<(string Search, string Replace)>();
        if (args.TryGetProperty("edits", out var editsArr) && editsArr.ValueKind == JsonValueKind.Array)
        {
            foreach (var item in editsArr.EnumerateArray())
                pairs.Add((GetString(item, "search"), GetString(item, "replace")));
        }
        else
        {
            pairs.Add((GetString(args, "search"), GetString(args, "replace")));
        }
        if (pairs.Count == 0 || pairs.All(p => string.IsNullOrEmpty(p.Search)))
            return new ToolExecutionResult(false, "edit_file 缺少 search 匹配文本。", false);

        byte[] before = WorkspaceSandbox.ReadBytes(full);
        string updated = CheckpointManager.Text(before);
        string matchMode = "exact";
        foreach (var (search, replace) in pairs)
        {
            var (ok, next, mode, err) = ApplyProgressiveEdit(updated, search, replace);
            if (!ok) return new ToolExecutionResult(false, err, false);
            updated = next;
            matchMode = mode;
        }

        byte[] after = Encoding.UTF8.GetBytes(updated);
        if (CheckpointManager.SameBytes(before, after))
            return new ToolExecutionResult(true, $"文件 {rel} 内容未发生变化。", false);
        Save(rel, full, before, after, checkpoint);
        string diff = CheckpointManager.DescribeChange(rel, before, after);
        return new ToolExecutionResult(true, $"已修改 {rel}（匹配模式：{matchMode}）。\n{diff}", true, diff);
    }

    /// <summary>4-stage progressive matcher: exact -> newline-normalized -> rstrip-line -> indent-agnostic unique block.</summary>
    internal static (bool Ok, string Content, string Mode, string Error) ApplyProgressiveEdit(string source, string search, string replace)
    {
        if (string.IsNullOrEmpty(search))
            return (false, source, "", "search 不能为空。");

        // Stage 1: Exact substring match
        int first = source.IndexOf(search, StringComparison.Ordinal);
        if (first >= 0)
        {
            int second = source.IndexOf(search, first + 1, StringComparison.Ordinal);
            if (second >= 0)
                return (false, source, "", $"找到多处完全相同的匹配片段（分别在位置 {CountLine(source, first)} 与 {CountLine(source, second)} 行），请增加 2 行上下文使其唯一。");
            return (true, string.Concat(source.AsSpan(0, first), replace, source.AsSpan(first + search.Length)), "exact", "");
        }

        // Preserve original line ending
        string eol = source.Contains("\r\n", StringComparison.Ordinal) ? "\r\n" : "\n";
        string normSource = source.Replace("\r\n", "\n");
        string normSearch = search.Replace("\r\n", "\n");
        string normReplace = replace.Replace("\r\n", "\n");

        // Stage 2: Line-ending normalized
        int nFirst = normSource.IndexOf(normSearch, StringComparison.Ordinal);
        if (nFirst >= 0)
        {
            int nSecond = normSource.IndexOf(normSearch, nFirst + 1, StringComparison.Ordinal);
            if (nSecond >= 0)
                return (false, source, "", "CRLF/LF 归一化后找到多处匹配，请提供更多上下文。");
            string result = string.Concat(normSource.AsSpan(0, nFirst), normReplace, normSource.AsSpan(nFirst + normSearch.Length));
            return (true, eol == "\r\n" ? result.Replace("\n", "\r\n") : result, "newline-normalized", "");
        }

        // Line-by-line matching for stages 3 & 4
        string[] srcLines = normSource.Split('\n');
        string[] patLines = normSearch.Split('\n');
        string[] repLines = normReplace.Split('\n');
        if (patLines.Length == 0)
            return (false, source, "", "未找到匹配的文本块。");

        // Stage 3: Right-trim whitespace per line
        var rstripHits = new List<int>();
        for (int i = 0; i <= srcLines.Length - patLines.Length; i++)
        {
            bool allMatch = true;
            for (int j = 0; j < patLines.Length; j++)
            {
                if (!srcLines[i + j].TrimEnd().Equals(patLines[j].TrimEnd(), StringComparison.Ordinal))
                {
                    allMatch = false;
                    break;
                }
            }
            if (allMatch) rstripHits.Add(i);
        }
        if (rstripHits.Count == 1)
        {
            int idx = rstripHits[0];
            var combined = new List<string>(srcLines.Length - patLines.Length + repLines.Length);
            combined.AddRange(srcLines[..idx]);
            combined.AddRange(repLines);
            combined.AddRange(srcLines[(idx + patLines.Length)..]);
            return (true, string.Join(eol, combined), "trailing-ws-trimmed", "");
        }
        if (rstripHits.Count > 1)
            return (false, source, "", $"忽略行尾空白后找到 {rstripHits.Count} 处匹配（第 {string.Join(", ", rstripHits.Select(h => h + 1))} 行），请补充上下文。");

        // Stage 4: Leading-indentation-trimmed block match with relative indent preservation
        var indentHits = new List<int>();
        for (int i = 0; i <= srcLines.Length - patLines.Length; i++)
        {
            bool allMatch = true;
            for (int j = 0; j < patLines.Length; j++)
            {
                if (!srcLines[i + j].Trim().Equals(patLines[j].Trim(), StringComparison.Ordinal))
                {
                    allMatch = false;
                    break;
                }
            }
            if (allMatch) indentHits.Add(i);
        }
        if (indentHits.Count == 1)
        {
            int idx = indentHits[0];
            int srcIndent = LeadingSpaces(srcLines[idx]);
            int patIndent = LeadingSpaces(patLines[0]);
            int delta = srcIndent - patIndent;
            var shiftedRep = repLines.Select(line => ShiftIndent(line, delta));
            var combined = new List<string>(srcLines.Length - patLines.Length + repLines.Length);
            combined.AddRange(srcLines[..idx]);
            combined.AddRange(shiftedRep);
            combined.AddRange(srcLines[(idx + patLines.Length)..]);
            return (true, string.Join(eol, combined), "indent-rebased", "");
        }
        if (indentHits.Count > 1)
            return (false, source, "", $"忽略缩进后找到 {indentHits.Count} 处匹配（第 {string.Join(", ", indentHits.Select(h => h + 1))} 行），请补充上下文。");

        return (false, source, "", "在目标文件中未找到与 search 匹配的片段，请先 read_file 核对准确代码行。");
    }

    internal async Task<ToolExecutionResult> RunCommandAsync(
        string command,
        int timeoutSec,
        Action<string>? onOutput,
        CancellationToken ct)
    {
        if (string.IsNullOrWhiteSpace(command))
            return new ToolExecutionResult(false, "run_command 缺少 command 参数。", false);
        timeoutSec = Math.Clamp(timeoutSec, 2, 120);
        string workDir = workspace.WorkspaceRoot;
        Directory.CreateDirectory(workDir);
        string tempDir = workspace.TempWorkDir;

        var psi = new ProcessStartInfo
        {
            FileName = "cmd.exe",
            Arguments = $"/d /s /c \"{command}\"",
            WorkingDirectory = workDir,
            UseShellExecute = false,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8,
            CreateNoWindow = true
        };

        // Keep child processes off C:\ temp/caches and disable proxy leakage
        psi.Environment["TEMP"] = tempDir;
        psi.Environment["TMP"] = tempDir;
        psi.Environment["TMPDIR"] = tempDir;
        psi.Environment["PYTHONUTF8"] = "1";
        psi.Environment["PYTHONIOENCODING"] = "utf-8";
        psi.Environment["PYTHONPYCACHEPREFIX"] = Path.Combine(tempDir, "pycache");
        psi.Environment["PIP_CACHE_DIR"] = Path.Combine(tempDir, "pip-cache");
        psi.Environment["DOTNET_CLI_HOME"] = Path.Combine(tempDir, "dotnet-home");
        psi.Environment["DOTNET_CLI_TELEMETRY_OPTOUT"] = "1";
        psi.Environment["NUGET_HTTP_CACHE_PATH"] = Path.Combine(tempDir, "nuget-http");
        psi.Environment["NPM_CONFIG_CACHE"] = Path.Combine(tempDir, "npm-cache");
        psi.Environment["CODEX_HOME"] = Path.Combine(workspace.KeRoot, "user", "codex-home");
        psi.Environment.Remove("HTTP_PROXY");
        psi.Environment.Remove("HTTPS_PROXY");
        psi.Environment.Remove("ALL_PROXY");
        Directory.CreateDirectory(psi.Environment["PYTHONPYCACHEPREFIX"]!);

        using var process = new Process { StartInfo = psi };
        var buffer = new StringBuilder();
        var bufLock = new object();

        void AppendLine(string? line, bool isErr)
        {
            if (line is null) return;
            string formatted = RedactPaths(isErr ? $"[err] {line}" : line);
            lock (bufLock)
            {
                if (buffer.Length < 256 * 1024) buffer.AppendLine(formatted);
            }
            onOutput?.Invoke(formatted);
        }

        process.OutputDataReceived += (_, e) => AppendLine(e.Data, false);
        process.ErrorDataReceived += (_, e) => AppendLine(e.Data, true);

        if (!process.Start())
            return new ToolExecutionResult(false, "无法启动命令进程。", false);
        try { process.StandardInput.Close(); } catch { }
        process.BeginOutputReadLine();
        process.BeginErrorReadLine();

        using var timeoutCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeoutCts.CancelAfter(TimeSpan.FromSeconds(timeoutSec));
        bool timedOut = false;
        try
        {
            await process.WaitForExitAsync(timeoutCts.Token);
            process.WaitForExit(); // Flush async OutputDataReceived / ErrorDataReceived streams before reading buffer
        }
        catch (OperationCanceledException)
        {
            timedOut = !ct.IsCancellationRequested;
            try { process.Kill(entireProcessTree: true); } catch { }
            if (ct.IsCancellationRequested) throw;
        }

        string raw;
        lock (bufLock) raw = buffer.ToString().TrimEnd();
        string bounded = TruncateOutput(raw, 4000);
        if (timedOut)
            return new ToolExecutionResult(false, $"命令超时（>{timeoutSec}s）已终止。\n{bounded}", false);
        return new ToolExecutionResult(process.ExitCode == 0,
            $"ExitCode: {process.ExitCode}\n{(string.IsNullOrEmpty(bounded) ? "(无输出)" : bounded)}", false);
    }

    internal async Task<ToolExecutionResult> VerifyWorkspaceAsync(string explicitCommand, Action<string>? onOutput, CancellationToken ct)
    {
        string cmd = explicitCommand.Trim();
        if (string.IsNullOrEmpty(cmd))
        {
            string ws = workspace.WorkspaceRoot;
            if (File.Exists(Path.Combine(ws, "build-and-test.cmd")))
                cmd = "cmd.exe /c build-and-test.cmd";
            else if (Directory.EnumerateFiles(ws, "test_*.py", SearchOption.AllDirectories).Any())
                cmd = "python -B -m unittest discover -v";
            else if (Directory.EnumerateFiles(ws, "*.test.js", SearchOption.AllDirectories).Any()
                     || Directory.EnumerateFiles(ws, "*.test.mjs", SearchOption.AllDirectories).Any())
                cmd = "node --test";
            else
                return new ToolExecutionResult(true, "未检测到默认测试入口，可手动填写验证命令（如 python -B -m unittest）。", false);
        }
        return await RunCommandAsync(cmd, 60, onOutput, ct);
    }

    private static string QuickSanityNote(string rel, string content)
    {
        string ext = Path.GetExtension(rel).ToLowerInvariant();
        if (ext == ".json")
        {
            try { using var document = JsonDocument.Parse(content); }
            catch (JsonException) { return "[警告] JSON 语法检查未通过。"; }
        }
        return string.Empty;
    }

    private static int CountLine(string text, int index)
    {
        int lines = 1;
        for (int i = 0; i < index && i < text.Length; i++)
            if (text[i] == '\n') lines++;
        return lines;
    }

    private static int LeadingSpaces(string line)
    {
        int n = 0;
        while (n < line.Length && (line[n] == ' ' || line[n] == '\t'))
            n += line[n] == '\t' ? 4 : 1;
        return n;
    }

    private static string ShiftIndent(string line, int delta)
    {
        if (string.IsNullOrWhiteSpace(line) || delta == 0) return line;
        if (delta > 0) return new string(' ', delta) + line;
        int remove = -delta;
        int idx = 0;
        while (idx < line.Length && remove > 0 && (line[idx] == ' ' || line[idx] == '\t'))
        {
            remove -= line[idx] == '\t' ? 4 : 1;
            idx++;
        }
        return line[idx..];
    }

    private static string TruncateOutput(string text, int maxChars)
    {
        if (text.Length <= maxChars) return text;
        int head = maxChars * 45 / 100;
        int tail = maxChars * 45 / 100;
        int omittedLines = text[head..^tail].Count(c => c == '\n');
        return $"{text[..head]}\n... [中间省略约 {omittedLines} 行，共 {text.Length} 字符] ...\n{text[^tail..]}";
    }

    private static string GetString(JsonElement obj, string prop, string fallback = "") =>
        obj.ValueKind == JsonValueKind.Object && obj.TryGetProperty(prop, out var val) && val.ValueKind == JsonValueKind.String
            ? val.GetString() ?? fallback
            : fallback;

    private static int GetInt(JsonElement obj, string prop, int fallback) =>
        obj.ValueKind == JsonValueKind.Object && obj.TryGetProperty(prop, out var val) && val.TryGetInt32(out int num)
            ? num
            : fallback;

    private static bool GetBool(JsonElement obj, string prop, bool fallback) =>
        obj.ValueKind == JsonValueKind.Object && obj.TryGetProperty(prop, out var val) && (val.ValueKind is JsonValueKind.True or JsonValueKind.False)
            ? val.GetBoolean()
            : fallback;
}
