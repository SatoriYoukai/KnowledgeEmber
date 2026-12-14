using System.Text;
using System.Text.Json;

namespace KnowledgeEmber.Coding;

internal sealed record CheckpointFileEntry(string Path, bool ExistedBefore, string? BackupFile, string UnifiedDiff);

internal sealed record CheckpointSummary(string Id, string CreatedAtUtc, string PromptSummary, int FileCount, List<CheckpointFileEntry> Files);

internal sealed class CheckpointManager
{
    private readonly WorkspaceSandbox sandbox;

    internal CheckpointManager(WorkspaceSandbox sandbox)
    {
        this.sandbox = sandbox;
    }

    private string CheckpointsRoot => Path.Combine(sandbox.ActiveWorkspace, ".ke-harness", "checkpoints");

    internal TurnCheckpointSession BeginTurn(string promptSummary) =>
        new(sandbox.ActiveWorkspace, CheckpointsRoot, promptSummary);

    internal List<CheckpointSummary> ListCheckpoints(int maxCount = 20)
    {
        var results = new List<CheckpointSummary>();
        if (!Directory.Exists(CheckpointsRoot)) return results;
        foreach (string dir in Directory.GetDirectories(CheckpointsRoot).OrderByDescending(d => d, StringComparer.Ordinal))
        {
            string metaPath = Path.Combine(dir, "checkpoint.json");
            if (!File.Exists(metaPath)) continue;
            try
            {
                var summary = JsonSerializer.Deserialize<CheckpointSummary>(File.ReadAllText(metaPath, Encoding.UTF8),
                    new JsonSerializerOptions { PropertyNameCaseInsensitive = true });
                if (summary is not null) results.Add(summary);
            }
            catch { }
            if (results.Count >= maxCount) break;
        }
        return results;
    }

    internal CheckpointSummary RestoreCheckpoint(string checkpointId)
    {
        if (string.IsNullOrWhiteSpace(checkpointId) || checkpointId.Contains("..") || checkpointId.IndexOfAny(['/', '\\', ':']) >= 0)
            throw new ArgumentException("无效的检查点编号。");
        string cpDir = Path.Combine(CheckpointsRoot, checkpointId);
        string metaPath = Path.Combine(cpDir, "checkpoint.json");
        if (!File.Exists(metaPath))
            throw new FileNotFoundException($"找不到检查点：{checkpointId}");

        var summary = JsonSerializer.Deserialize<CheckpointSummary>(File.ReadAllText(metaPath, Encoding.UTF8),
            new JsonSerializerOptions { PropertyNameCaseInsensitive = true })
            ?? throw new InvalidDataException("检查点清单损坏。");

        foreach (var entry in summary.Files)
        {
            var (_, targetFull) = sandbox.ResolveSafePath(entry.Path, allowMissingLeaf: true);
            if (!entry.ExistedBefore)
            {
                if (File.Exists(targetFull)) File.Delete(targetFull);
            }
            else if (!string.IsNullOrEmpty(entry.BackupFile))
            {
                string backupFull = Path.Combine(cpDir, "backups", entry.BackupFile);
                if (!File.Exists(backupFull))
                    throw new FileNotFoundException($"检查点备份缺失：{entry.BackupFile}");
                string beforeText = WorkspaceSandbox.ReadUtf8(backupFull);
                WorkspaceSandbox.WriteUtf8Atomic(targetFull, beforeText);
            }
        }
        return summary;
    }

    internal static string ComputeUnifiedDiff(string relativePath, string before, string after, int context = 3)
    {
        string[] a = NormalizeLines(before);
        string[] b = NormalizeLines(after);
        if (a.SequenceEqual(b)) return string.Empty;

        int prefix = 0;
        while (prefix < a.Length && prefix < b.Length && a[prefix] == b[prefix]) prefix++;
        int suffix = 0;
        while (suffix < (a.Length - prefix) && suffix < (b.Length - prefix)
            && a[a.Length - 1 - suffix] == b[b.Length - 1 - suffix]) suffix++;

        int aStart = Math.Max(0, prefix - context);
        int bStart = aStart;
        int aEnd = Math.Min(a.Length, a.Length - suffix + context);
        int bEnd = Math.Min(b.Length, b.Length - suffix + context);

        var sb = new StringBuilder();
        sb.AppendLine($"--- a/{relativePath}");
        sb.AppendLine($"+++ b/{relativePath}");
        sb.AppendLine($"@@ -{aStart + 1},{aEnd - aStart} +{bStart + 1},{bEnd - bStart} @@");

        int midAEnd = a.Length - suffix;
        int midBEnd = b.Length - suffix;
        for (int i = aStart; i < prefix; i++) sb.AppendLine(" " + a[i]);
        for (int i = prefix; i < midAEnd; i++) sb.AppendLine("-" + a[i]);
        for (int i = prefix; i < midBEnd; i++) sb.AppendLine("+" + b[i]);
        for (int i = midAEnd; i < aEnd; i++) sb.AppendLine(" " + a[i]);
        return sb.ToString().TrimEnd();
    }

    private static string[] NormalizeLines(string text) =>
        string.IsNullOrEmpty(text) ? [] : text.Replace("\r\n", "\n").Split('\n');
}

internal sealed class TurnCheckpointSession
{
    private readonly string workspaceRoot;
    private readonly string checkpointDir;
    private readonly string id;
    private readonly string promptSummary;
    private readonly Dictionary<string, (bool Existed, string? BackupRel, string BeforeText)> touched = new(StringComparer.OrdinalIgnoreCase);

    internal TurnCheckpointSession(string workspaceRoot, string checkpointsRoot, string promptSummary)
    {
        this.workspaceRoot = workspaceRoot;
        id = $"{DateTime.UtcNow:yyyyMMdd-HHmmss-fff}-{Guid.NewGuid().ToString("N")[..6]}";
        checkpointDir = Path.Combine(checkpointsRoot, id);
        this.promptSummary = promptSummary.Length > 120 ? promptSummary[..120] + "..." : promptSummary;
    }

    internal string Id => id;
    internal bool HasChanges => touched.Count > 0;

    internal void SnapshotBeforeWrite(string relativePath, string fullPath)
    {
        if (touched.ContainsKey(relativePath)) return;
        bool existed = File.Exists(fullPath);
        string before = existed ? WorkspaceSandbox.ReadUtf8(fullPath) : string.Empty;
        string? backupRel = null;
        if (existed)
        {
            Directory.CreateDirectory(Path.Combine(checkpointDir, "backups"));
            backupRel = $"{touched.Count:D3}_{Path.GetFileName(relativePath)}.bak";
            WorkspaceSandbox.WriteUtf8Atomic(Path.Combine(checkpointDir, "backups", backupRel), before);
        }
        touched[relativePath] = (existed, backupRel, before);
    }

    internal CheckpointSummary? Commit()
    {
        if (touched.Count == 0) return null;
        Directory.CreateDirectory(checkpointDir);
        var entries = new List<CheckpointFileEntry>();
        foreach (var kv in touched)
        {
            string full = Path.GetFullPath(Path.Combine([workspaceRoot, .. kv.Key.Split('/')]));
            string after = File.Exists(full) ? WorkspaceSandbox.ReadUtf8(full) : string.Empty;
            string diff = CheckpointManager.ComputeUnifiedDiff(kv.Key, kv.Value.BeforeText, after);
            entries.Add(new CheckpointFileEntry(kv.Key, kv.Value.Existed, kv.Value.BackupRel, diff));
        }
        var summary = new CheckpointSummary(id, DateTime.UtcNow.ToString("O"), promptSummary, entries.Count, entries);
        string json = JsonSerializer.Serialize(summary, new JsonSerializerOptions { WriteIndented = true });
        WorkspaceSandbox.WriteUtf8Atomic(Path.Combine(checkpointDir, "checkpoint.json"), json);
        return summary;
    }
}
