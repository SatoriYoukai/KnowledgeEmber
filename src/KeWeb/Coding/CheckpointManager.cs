using System.Globalization;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace KnowledgeEmber.Coding;

internal sealed record CheckpointFileEntry(string Path, bool ExistedBefore, string? BackupFile,
    string UnifiedDiff, string? BeforeSha256 = null);

internal sealed record CheckpointSummary(string Id, string CreatedAtUtc, string PromptSummary, int FileCount,
    List<CheckpointFileEntry> Files, bool RecoveryRequired = false);

// Durable undo information is independent of prompt text, diff generation and
// the availability of the modified files. The directory name supplies the ID.
internal sealed record OriginalFile(string Path, bool ExistedBefore, string? BackupFile, string? BeforeSha256)
{
    internal CheckpointFileEntry WithDiff(string diff) => new(Path, ExistedBefore, BackupFile, diff, BeforeSha256);
}

// The sidecar detects truncation, missing entries and damaged bytes. Neither
// digest authenticates a writer who can replace both files. That would require
// a trusted key or digest held independently of the checkpoint directory.
internal sealed record WriteAhead(string CreatedAtUtc, int EntryCount, List<OriginalFile> Files, string ManifestSha256)
{
    internal string ComputeManifestSha256() =>
        Convert.ToHexString(SHA256.HashData(JsonSerializer.SerializeToUtf8Bytes(new
        {
            CreatedAtUtc, EntryCount,
            Files = Files.Select(f => new { f.Path, f.ExistedBefore, f.BackupFile, f.BeforeSha256 })
        })));
}

// Only the previous release used a three-field seal and pending.json.
// Omitting default fields lets us verify that legacy encoding byte-for-byte.
internal sealed record JournalSeal(int EntryCount, string JournalSha256, string ManifestSha256,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingDefault)] int Generation = 0,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] string? JournalFile = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] string? TransactionId = null);

internal sealed class CheckpointException(string code, string message) : IOException(message)
{
    internal string Code { get; } = code;
    internal static CheckpointException RecoveryRequired() =>
        new("checkpoint_recovery_required", "回滚未完成。请检查存储和文件权限，然后从检查点列表恢复待恢复记录。");
}

internal sealed class CheckpointManager
{
    private const string LegacyJournal = "pending.json";
    private static string Journal(int generation) => $"pending.{generation.ToString(CultureInfo.InvariantCulture)}.json";
    internal const string Seal = "pending.seal";
    private static readonly JsonSerializerOptions JournalOptions = new()
    {
        AllowDuplicateProperties = false,
        RespectRequiredConstructorParameters = true,
        UnmappedMemberHandling = JsonUnmappedMemberHandling.Disallow
    };
    private static readonly JsonSerializerOptions JsonOptions = new() { PropertyNameCaseInsensitive = true };
    private readonly WorkspaceSandbox.Context workspace;

    internal CheckpointManager(WorkspaceSandbox.Context workspace)
    {
        this.workspace = workspace;
    }

    internal TurnCheckpointSession BeginTurn(string promptSummary) =>
        new(workspace, promptSummary);

    internal List<string> DamagedCheckpoints { get; } = [];

    internal List<CheckpointSummary> ListCheckpoints(int maxCount = 20)
    {
        DamagedCheckpoints.Clear();
        var results = new List<CheckpointSummary>();
        if (!Directory.Exists(workspace.CheckpointsRoot)) return results;
        foreach (string dir in Directory.GetDirectories(workspace.CheckpointsRoot).OrderByDescending(d => d, StringComparer.Ordinal))
        {
            try { results.Add(ReadSummary(dir, out _)); }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException or InvalidDataException)
            {
                DamagedCheckpoints.Add(Path.GetFileName(dir));
            }
            if (results.Count >= maxCount) break;
        }
        return results;
    }

    internal static void WriteJournal(string dir, string createdAtUtc, List<OriginalFile> files)
    {
        var pending = new WriteAhead(createdAtUtc, files.Count, files, "");
        pending = pending with { ManifestSha256 = pending.ComputeManifestSha256() };
        byte[] raw = JsonSerializer.SerializeToUtf8Bytes(pending);
        // Each snapshot adds exactly one file. Until the atomic pointer swap
        // succeeds the previous generation, its backups and seal are untouched.
        int generation = pending.EntryCount;
        string name = Journal(generation);
        var seal = new JournalSeal(generation, Convert.ToHexString(SHA256.HashData(raw)),
            pending.ManifestSha256, generation, name, Path.GetFileName(dir));
        try
        {
            WorkspaceSandbox.CreateBytesAtomic(Path.Combine(dir, name), raw);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            // No new log was published. Retire only our own just-created backup.
            if (files[^1].BackupFile is string backup)
                TryRemove(Path.Combine(dir, "backups", backup));
            throw;
        }
        WorkspaceSandbox.WriteBytesAtomic(Path.Combine(dir, Seal), JsonSerializer.SerializeToUtf8Bytes(seal));
        if (generation > 1) TryRemove(Path.Combine(dir, Journal(generation - 1)));
    }

    private static void TryRemove(string path)
    {
        try
        {
            WorkspaceSandbox.CheckNoReparsePoints(path);
            File.Delete(path);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { }
    }

    private static WriteAhead ParseJournal(byte[] raw, int count)
    {
        var pending = JsonSerializer.Deserialize<WriteAhead>(raw, JournalOptions);
        if (pending?.Files is not { Count: > 0 } || pending.Files.Any(f => f is null)
            || pending.EntryCount != pending.Files.Count || pending.EntryCount != count
            || pending.ManifestSha256 != pending.ComputeManifestSha256()
            || !DateTime.TryParseExact(pending.CreatedAtUtc, "O", CultureInfo.InvariantCulture, DateTimeStyles.RoundtripKind,
                out var created) || created.Kind != DateTimeKind.Utc)
            throw new InvalidDataException("恢复记录清单损坏。");

        for (int i = 0; i < pending.Files.Count; i++)
        {
            var file = pending.Files[i];
            if (file.ExistedBefore)
            {
                if (file.BackupFile != $"{i:D3}.bak" || file.BeforeSha256 is null)
                    throw new InvalidDataException("恢复记录备份信息不完整。");
            }
            else if (file.BackupFile is not null || file.BeforeSha256 is not null)
                throw new InvalidDataException("新建文件不应有备份。");
        }
        return pending;
    }

    private static IEnumerable<int> Generations(string dir)
    {
        foreach (string path in Directory.EnumerateFiles(dir, "pending.*.json"))
        {
            string name = Path.GetFileName(path);
            if (name == LegacyJournal) continue;
            if (name.Length <= 13 || !int.TryParse(name.AsSpan(8, name.Length - 13), NumberStyles.None,
                CultureInfo.InvariantCulture, out int n) || n < 1 || name != Journal(n))
                throw new InvalidDataException("未知的恢复记录代号。");
            yield return n;
        }
    }

    private WriteAhead ReadJournal(string dir, out string? stagedBackup)
    {
        stagedBackup = null;
        byte[] pointer = WorkspaceSandbox.ReadBytes(Path.Combine(dir, Seal));
        var seal = JsonSerializer.Deserialize<JournalSeal>(pointer, JournalOptions);
        if (seal is null || seal.EntryCount <= 0 || !pointer.AsSpan().SequenceEqual(JsonSerializer.SerializeToUtf8Bytes(seal)))
            throw new InvalidDataException("恢复记录密封损坏。");

        bool legacy = seal.Generation == 0 && seal.JournalFile is null && seal.TransactionId is null;
        if (!legacy && (seal.Generation != seal.EntryCount || seal.JournalFile != Journal(seal.Generation)
            || seal.TransactionId != Path.GetFileName(dir) || File.Exists(Path.Combine(dir, LegacyJournal))))
            throw new InvalidDataException("恢复记录密封与事务不匹配。");

        byte[] raw = WorkspaceSandbox.ReadBytes(Path.Combine(dir, legacy ? LegacyJournal : Journal(seal.Generation)));
        if (seal.JournalSha256 != Convert.ToHexString(SHA256.HashData(raw)))
            throw new InvalidDataException("恢复记录与密封文件不一致。");
        var pending = ParseJournal(raw, seal.EntryCount);
        if (pending.ManifestSha256 != seal.ManifestSha256)
            throw new InvalidDataException("恢复记录清单与密封文件不一致。");

        var expected = pending.Files.Where(f => f.ExistedBefore).Select(f => f.BackupFile!).ToHashSet(StringComparer.Ordinal);
        foreach (int n in Generations(dir))
        {
            if (n <= seal.Generation) continue; // Old generations may survive best-effort retirement.
            if (legacy || n != seal.Generation + 1)
                throw new InvalidDataException("恢复记录存在不连续的预写代号。");

            // The only allowed orphan is one complete append with an unchanged
            // prefix and a provably untouched destination. Never replay the tail.
            byte[] nextRaw = WorkspaceSandbox.ReadBytes(Path.Combine(dir, Journal(n)));
            var next = ParseJournal(nextRaw, n);
            var tail = next.Files[^1];
            if (next.CreatedAtUtc != pending.CreatedAtUtc || !next.Files.Take(pending.EntryCount).SequenceEqual(pending.Files)
                || !nextRaw.AsSpan().SequenceEqual(JsonSerializer.SerializeToUtf8Bytes(next))
                || pending.Files.Any(f => string.Equals(f.Path, tail.Path, StringComparison.OrdinalIgnoreCase)))
                throw new InvalidDataException("预写记录并非当前事务的有效追加。");

            var (relative, target) = workspace.ResolveSafePath(tail.Path, allowMissingLeaf: true);
            byte[]? before = null;
            if (tail.BackupFile is string name)
            {
                before = WorkspaceSandbox.ReadBytes(Path.Combine(dir, "backups", name));
                if (tail.BeforeSha256 != Convert.ToHexString(SHA256.HashData(before)))
                    throw new InvalidDataException("预写记录备份损坏。");
                expected.Add(name);
                stagedBackup = name;
            }
            if (relative == "." || relative != tail.Path || !SameBytes(before, WorkspaceSandbox.ReadOptionalBytes(target)))
                throw new InvalidDataException("无法确认预写目标未被修改。");
        }

        string folder = Path.Combine(dir, "backups");
        WorkspaceSandbox.CheckNoReparsePoints(folder);
        string[] actual;
        try { actual = Directory.GetFileSystemEntries(folder); }
        catch (DirectoryNotFoundException) when (expected.Count == 0 && !File.Exists(folder)) { actual = []; }
        if (actual.Length != expected.Count || actual.Any(p => !expected.Contains(Path.GetFileName(p))))
            throw new InvalidDataException("备份文件与恢复记录不一致。");
        return pending;
    }

    private CheckpointSummary ReadSummary(string dir, out string? stagedBackup, Dictionary<string, byte[]?>? originals = null)
    {
        stagedBackup = null;
        string id = Path.GetFileName(dir);
        // Commit is authoritative if both records survived a crash.
        try
        {
            var summary = JsonSerializer.Deserialize<CheckpointSummary>(
                WorkspaceSandbox.ReadBytes(Path.Combine(dir, "checkpoint.json")), JsonOptions);
            if (summary?.Id == id && summary.Files is { Count: > 0 } && summary.FileCount == summary.Files.Count
                && !summary.RecoveryRequired && summary.Files.All(f => f is not null))
                return summary;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException) { }

        try
        {
            var pending = ReadJournal(dir, out stagedBackup);
            var recovery = new CheckpointSummary(id, pending.CreatedAtUtc, "待恢复的未提交修改", pending.EntryCount,
                pending.Files.Select(f => f.WithDiff("仅保存了写入前的恢复信息。")).ToList(), RecoveryRequired: true);
            ReadBackups(dir, recovery, originals);
            return recovery;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException or ArgumentException)
        {
            throw new InvalidDataException("无法核验恢复记录或备份。", ex);
        }
    }

    private void ReadBackups(string cpDir, CheckpointSummary summary, Dictionary<string, byte[]?>? originals)
    {
        var paths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var entry in summary.Files)
        {
            var (relative, _) = workspace.ResolveSafePath(entry.Path, allowMissingLeaf: true);
            if (relative == "." || relative != entry.Path || !paths.Add(relative))
                throw new InvalidDataException("检查点路径无效或重复。");
            byte[]? bytes = null;
            if (entry.ExistedBefore)
            {
                string? name = entry.BackupFile;
                if (string.IsNullOrWhiteSpace(name) || name != Path.GetFileName(name) || name.Contains(':'))
                    throw new InvalidDataException("检查点备份路径无效。");
                bytes = WorkspaceSandbox.ReadBytes(Path.Combine(cpDir, "backups", name));
                if (entry.BeforeSha256 != null && entry.BeforeSha256 != Convert.ToHexString(SHA256.HashData(bytes)))
                    throw new InvalidDataException("检查点备份校验失败。");
            }
            originals?.Add(relative, bytes);
        }
    }

    internal CheckpointSummary RestoreCheckpoint(string checkpointId)
    {
        if (string.IsNullOrWhiteSpace(checkpointId) || checkpointId.Contains("..") || checkpointId.EndsWith('.')
            || checkpointId.EndsWith(' ') || checkpointId.IndexOfAny(['/', '\\', ':']) >= 0)
            throw new ArgumentException("无效的检查点编号。");
        string cpDir = Path.Combine(workspace.CheckpointsRoot, checkpointId);
        // Validate the entire WAL and keep the exact bytes checked by ReadSummary.
        // Older committed checkpoints can predate the backup hash field.
        var originals = new Dictionary<string, byte[]?>(StringComparer.OrdinalIgnoreCase);
        var summary = ReadSummary(cpDir, out string? stagedBackup, originals);
        if (!summary.RecoveryRequired) ReadBackups(cpDir, summary, originals);
        RestoreBytes(workspace, originals);
        if (summary.RecoveryRequired)
            Cleanup(cpDir, summary.Files.Select(f => f.BackupFile).Append(stagedBackup));
        return summary;
    }

    internal static void RestoreBytes(WorkspaceSandbox.Context workspace, IDictionary<string, byte[]?> originals)
    {
        bool failed = false;
        foreach (var (path, bytes) in originals)
        {
            try
            {
                var (_, target) = workspace.ResolveSafePath(path, allowMissingLeaf: true);
                if (SameBytes(bytes, WorkspaceSandbox.ReadOptionalBytes(target))) continue;
                if (bytes is null)
                    WorkspaceSandbox.RetryUsb(() => File.Delete(target));
                else
                    WorkspaceSandbox.WriteBytesAtomic(target, bytes);
                if (!SameBytes(bytes, WorkspaceSandbox.ReadOptionalBytes(target))) failed = true;
            }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
            {
                // One locked target must not prevent recovery of the others.
                failed = true;
            }
        }
        if (failed) throw CheckpointException.RecoveryRequired();
    }

    internal static bool SameBytes(byte[]? before, byte[]? after) =>
        before is null ? after is null : after is not null && before.AsSpan().SequenceEqual(after);

    // Only remove our own files. In particular do not recurse through a changed
    // checkpoint directory. Keep backups if the WAL could not be retired.
    internal static void Cleanup(string dir, IEnumerable<string?> backups, bool committed = false)
    {
        try
        {
            string seal = Path.Combine(dir, Seal);
            WorkspaceSandbox.CheckNoReparsePoints(seal);
            if (!Directory.Exists(dir)) return;
            if (!Directory.Exists(seal)) WorkspaceSandbox.RetryUsb(() => File.Delete(seal));
            foreach (string name in Generations(dir).Select(Journal).Append(LegacyJournal))
            {
                string journal = Path.Combine(dir, name);
                WorkspaceSandbox.CheckNoReparsePoints(journal);
                if (!Directory.Exists(journal)) WorkspaceSandbox.RetryUsb(() => File.Delete(journal));
            }
            foreach (string? name in backups)
            {
                if (name == null) continue;
                string file = Path.Combine(dir, "backups", name);
                WorkspaceSandbox.CheckNoReparsePoints(file);
                File.Delete(file);
            }
            if (committed) return;
            string folder = Path.Combine(dir, "backups");
            WorkspaceSandbox.CheckNoReparsePoints(folder);
            if (Directory.Exists(folder)) Directory.Delete(folder);
            if (Directory.Exists(dir)) Directory.Delete(dir);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or InvalidDataException)
        {
            // The committed record or verified original files already exist.
        }
    }

    internal static string Text(byte[]? bytes)
    {
        if (bytes is null) return string.Empty;
        using var reader = new StreamReader(new MemoryStream(bytes), Encoding.UTF8);
        return reader.ReadToEnd();
    }

    internal static string DescribeChange(string relativePath, byte[]? before, byte[]? after)
    {
        string diff = ComputeUnifiedDiff(relativePath, Text(before), Text(after));
        if (diff.Length != 0) return diff;
        if (before is null) return "新建空文件。";
        if (after is null) return "已删除文件。";
        return "原始字节已变化（编码标记或换行符等），规范化文本相同。";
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
    private readonly WorkspaceSandbox.Context workspace;
    private readonly string checkpointDir;
    private readonly string id;
    private readonly string promptSummary;
    private readonly string createdAtUtc = DateTime.UtcNow.ToString("O", CultureInfo.InvariantCulture);
    private readonly List<OriginalFile> files = [];
    private readonly Dictionary<string, byte[]?> touched = new(StringComparer.OrdinalIgnoreCase);
    private bool finished;

    internal TurnCheckpointSession(WorkspaceSandbox.Context workspace, string promptSummary)
    {
        this.workspace = workspace;
        id = $"{DateTime.UtcNow:yyyyMMdd-HHmmss-fff}-{Guid.NewGuid():N}";
        checkpointDir = Path.Combine(workspace.CheckpointsRoot, id);
        this.promptSummary = promptSummary.Length > 120 ? promptSummary[..120] + "..." : promptSummary;
    }

    internal string Id => id;
    internal bool HasChanges => !finished && touched.Count > 0;

    internal void SnapshotBeforeWrite(string relativePath, string fullPath, byte[]? before)
    {
        if (finished) throw new InvalidOperationException("检查点已关闭。");
        var (_, expected) = workspace.ResolveSafePath(relativePath, allowMissingLeaf: true);
        if (!string.Equals(fullPath, expected, StringComparison.Ordinal))
            throw new InvalidOperationException("检查点与工作区不匹配。");
        if (touched.ContainsKey(relativePath)) return;

        string? name = before is null ? null : $"{touched.Count:D3}.bak";
        string? hash = before is null ? null : Convert.ToHexString(SHA256.HashData(before));
        files.Add(new(relativePath, before is not null, name, hash));
        try
        {
            if (before is not null)
                WorkspaceSandbox.CreateBytesAtomic(Path.Combine(checkpointDir, "backups", name!), before);
            CheckpointManager.WriteJournal(checkpointDir, createdAtUtc, files);
            // Only a durable journal and seal authorize a workspace write. If extending
            // the WAL fails, rollback covers just the earlier authorized files.
            touched.Add(relativePath, before);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            Rollback();
            throw new CheckpointException("checkpoint_prepare_failed", "无法保存写前恢复记录。已停止写入并撤销本次修改。");
        }
    }

    private void Rollback()
    {
        finished = true;
        CheckpointManager.RestoreBytes(workspace, touched);
        CheckpointManager.Cleanup(checkpointDir, files.Select(f => f.BackupFile));
    }

    internal CheckpointSummary? Commit()
    {
        if (!HasChanges) return null;
        finished = true;
        var entries = new List<CheckpointFileEntry>();
        var discarded = new List<string?>();
        foreach (var original in files)
        {
            string diff;
            try
            {
                var (_, full) = workspace.ResolveSafePath(original.Path, allowMissingLeaf: true);
                byte[]? before = touched[original.Path];
                byte[]? after = WorkspaceSandbox.ReadOptionalBytes(full);
                if (CheckpointManager.SameBytes(before, after))
                {
                    discarded.Add(original.BackupFile);
                    continue;
                }
                diff = CheckpointManager.DescribeChange(original.Path, before, after);
            }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
            {
                // A locked output file should not prevent publishing its recovery record.
                diff = "无法读取修改后的内容。";
            }
            entries.Add(original.WithDiff(diff));
        }
        if (entries.Count == 0)
        {
            CheckpointManager.Cleanup(checkpointDir, discarded);
            return null;
        }

        var summary = new CheckpointSummary(id, createdAtUtc, promptSummary, entries.Count, entries);
        try
        {
            string json = JsonSerializer.Serialize(summary);
            WorkspaceSandbox.WriteUtf8Atomic(Path.Combine(checkpointDir, "checkpoint.json"), json, retryAllIo: true);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            Rollback();
            throw new CheckpointException("checkpoint_commit_failed_rolled_back", "检查点提交失败。本次任务的文件修改已全部回滚并逐字节核验。");
        }
        CheckpointManager.Cleanup(checkpointDir, discarded, committed: true);
        return summary;
    }
}
