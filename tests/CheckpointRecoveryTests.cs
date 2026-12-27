// test_ke_web.py compiles this Main with the production sources in a new
// directory. Failures use real filesystem operations, without test endpoints.
using KnowledgeEmber.Coding;
using System.Diagnostics;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

static void Check(bool ok, string description)
{
    if (!ok) throw new Exception(description);
}

static void ExpectError(string code, Action action)
{
    try { action(); }
    catch (CheckpointException ex)
    {
        Check(ex.Code == code && !ex.Message.Contains(Directory.GetCurrentDirectory()), "wrong or unsafe error");
        return;
    }
    throw new Exception("Expected " + code);
}

var pathRegex = (Regex)typeof(CodingTools).GetField("LocalPathLine", BindingFlags.NonPublic | BindingFlags.Static)!.GetValue(null)!;
Check(pathRegex.MatchTimeout != Timeout.InfiniteTimeSpan && pathRegex.MatchTimeout == TimeSpan.FromMilliseconds(250),
    "unbounded path redaction");
Check(CodingTools.RedactPaths("ok\rC:\\my folder\\note.txt\rnext") == "ok\r[已隐藏本机路径]\rnext", "path exposed");
var display = CodingTools.DisplayArguments(JsonSerializer.SerializeToElement(new { path = @"C:\my folder\note.txt" }));
Check(display.GetProperty("redacted").GetBoolean(), "argument exposed");

var selector = new WorkspaceSandbox(Directory.GetCurrentDirectory());
string root = selector.SelectWorkspace("rollback");
var workspace = selector.Capture();
var tools = new CodingTools(workspace);
CheckpointManager Reopen() => new(selector.Capture());
string Folder(TurnCheckpointSession turn) => Path.Combine(workspace.CheckpointsRoot, turn.Id);
string originalPath = Path.Combine(root, "original.txt");
string created = Path.Combine(root, "new.txt");
byte[] original = Encoding.UTF8.GetBytes("\uFEFF原文\r\n");
void CheckRestored()
{
    Check(File.ReadAllBytes(originalPath).SequenceEqual(original), "original BOM/CRLF bytes lost");
    Check(!File.Exists(created), "new file survived rollback");
    Check(Reopen().ListCheckpoints().Count == 0, "unexpected checkpoint");
}

TurnCheckpointSession ChangeTwoFiles()
{
    var turn = Reopen().BeginTurn("modify and create");
    Check(tools.WriteFile("original.txt", "first", turn).ModifiedFiles, "first change");
    Check(tools.WriteFile("original.txt", "second", turn).ModifiedFiles, "second change");
    Check(tools.WriteFile("new.txt", "", turn).ModifiedFiles, "new empty file");
    Check(File.ReadAllText(originalPath) == "second" && File.Exists(created), "missing test writes");
    return turn;
}

File.WriteAllText(originalPath, "same");
var noOp = Reopen().BeginTurn("no-op");
var edit = JsonSerializer.SerializeToElement(new { search = "same", replace = "same" });
Check(!tools.WriteFile("original.txt", "same", noOp).ModifiedFiles, "identical write");
Check(!tools.EditFile("original.txt", edit, noOp).ModifiedFiles, "identical edit");
Check(!noOp.HasChanges && noOp.Commit() is null && !Directory.Exists(workspace.CheckpointsRoot), "empty snapshot");

var reverted = Reopen().BeginTurn("reverted");
tools.WriteFile("original.txt", "different", reverted);
tools.WriteFile("original.txt", "same", reverted);
Check(reverted.Commit() is null && !Directory.Exists(Folder(reverted)), "zero net change");

File.WriteAllBytes(originalPath, original);
foreach (string block in new[] { "backups/000.bak", "pending.1.json", "pending.seal" })
{
    var turn = Reopen().BeginTurn("blocked before write");
    // A directory in the place of the target makes the atomic rename fail.
    Directory.CreateDirectory(Path.Combine(Folder(turn), block));
    ExpectError("checkpoint_prepare_failed", () => tools.WriteFile("original.txt", "oops", turn));
    Check(!turn.HasChanges && turn.Commit() is null, "failed preparation left pending write");
    CheckRestored();
    Check(!Directory.EnumerateFiles(Folder(turn), "*", SearchOption.AllDirectories).Any(), "failed preparation left backup");
}

// Failure while extending the journal must also undo earlier writes.
var extension = Reopen().BeginTurn("failed extension");
tools.WriteFile("new.txt", "saved", extension);
Directory.CreateDirectory(Path.Combine(Folder(extension), "backups/001.bak"));
ExpectError("checkpoint_prepare_failed", () => tools.WriteFile("original.txt", "changed", extension));
CheckRestored();

var failed = ChangeTwoFiles();
Directory.CreateDirectory(Path.Combine(Folder(failed), "checkpoint.json"));
var stopwatch = Stopwatch.StartNew();
ExpectError("checkpoint_commit_failed_rolled_back", () => failed.Commit());
Check(stopwatch.ElapsedMilliseconds >= 2800, "persistent publication IOException did not exhaust retry delays");
CheckRestored();
Check(!Directory.EnumerateFiles(Folder(failed), "*", SearchOption.AllDirectories).Any(), "rollback left recovery files");

var obstructed = ChangeTwoFiles();
Directory.CreateDirectory(Path.Combine(Folder(obstructed), "checkpoint.json"));
File.Delete(originalPath);
Directory.CreateDirectory(originalPath);
ExpectError("checkpoint_recovery_required", () => obstructed.Commit());
Check(!File.Exists(created), "did not attempt remaining rollback");
Directory.Delete(originalPath);
var retry = Reopen().ListCheckpoints().Single();
Check(retry.Id == obstructed.Id && retry.RecoveryRequired, "missing WAL after failed rollback");
Reopen().RestoreCheckpoint(retry.Id);
CheckRestored();

// Reopen an interrupted transaction containing BOM/CRLF, LF and a new file.
string secondPath = Path.Combine(root, "second.txt");
byte[] second = Encoding.UTF8.GetBytes("second original\n");
File.WriteAllBytes(secondPath, second);
void RejectRecovery(TurnCheckpointSession turn, string description)
{
    string folder = Folder(turn);
    var retained = Directory.GetFiles(folder, "*", SearchOption.AllDirectories).ToDictionary(p => p, File.ReadAllBytes);
    var manager = Reopen();
    Check(manager.ListCheckpoints().Count == 0 && manager.DamagedCheckpoints.Contains(turn.Id),
        description + " not reported as damaged");
    try { manager.RestoreCheckpoint(turn.Id); throw new Exception(description + " accepted"); }
    catch (InvalidDataException) { }
    Check(retained.Count == Directory.GetFiles(folder, "*", SearchOption.AllDirectories).Length
        && retained.All(pair => File.ReadAllBytes(pair.Key).SequenceEqual(pair.Value)), description + " changed WAL");
}

// Windows File.Replace needs delete sharing. Hold real non-delete-sharing
// handles to the committed seal and A through the full retry window.
void BlockPublication(string destination, Action write)
{
    if (OperatingSystem.IsWindows())
    {
        using var guard = File.Open(destination, FileMode.Open, FileAccess.Read, FileShare.Read);
        using var rollbackGuard = File.Open(originalPath, FileMode.Open, FileAccess.Read, FileShare.Read);
        write();
        return;
    }
    // POSIX rename ignores file sharing. Block both destinations with directories.
    void Block(string path, Action action)
    {
        File.Move(path, path + ".held");
        Directory.CreateDirectory(path);
        try { action(); }
        finally
        {
            Directory.Delete(path);
            File.Move(path + ".held", path);
        }
    }
    Block(destination, () => Block(originalPath, write));
}

void FailedAppend(bool blockSeal)
{
    var turn = Reopen().BeginTurn("double I/O failure");
    tools.WriteFile("original.txt", "after A", turn);
    string folder = Folder(turn);
    string seal = Path.Combine(folder, "pending.seal");
    string first = Path.Combine(folder, "pending.1.json");
    string next = Path.Combine(folder, "pending.2.json");
    string extra = Path.Combine(folder, "backups", "001.bak");
    byte[] oldSeal = File.ReadAllBytes(seal), oldLog = File.ReadAllBytes(first);
    if (!blockSeal) Directory.CreateDirectory(next);
    BlockPublication(seal, () => ExpectError("checkpoint_recovery_required",
        () => tools.WriteFile("second.txt", "unpublished", turn)));
    if (!blockSeal) Directory.Delete(next);
    Check(File.ReadAllBytes(seal).SequenceEqual(oldSeal) && File.ReadAllBytes(first).SequenceEqual(oldLog),
        "append damaged committed pointer or journal");
    Check(File.ReadAllText(originalPath) == "after A" && File.ReadAllBytes(secondPath).SequenceEqual(second),
        "wrong workspace state after double failure");
    Check(File.Exists(next) == blockSeal && File.Exists(extra) == blockSeal, "unexpected append remnants");
    if (blockSeal)
    {
        byte[] append = File.ReadAllBytes(next);
        File.Delete(next);
        RejectRecovery(turn, "unexplained extra backup");
        File.WriteAllBytes(next, append);
        File.WriteAllText(secondPath, "external change");
        RejectRecovery(turn, "changed destination after aborted append");
        Check(File.ReadAllText(originalPath) == "after A" && File.ReadAllText(secondPath) == "external change",
            "changed destination overwritten");
        File.WriteAllBytes(secondPath, second);
        File.WriteAllText(extra, "bad");
        RejectRecovery(turn, "corrupt orphan backup");
        File.WriteAllBytes(extra, second);
        var forged = JsonSerializer.Deserialize<WriteAhead>(append)!;
        forged.Files[0] = forged.Files[0] with { Path = "different.txt" };
        forged = forged with { ManifestSha256 = forged.ComputeManifestSha256() };
        File.WriteAllBytes(next, JsonSerializer.SerializeToUtf8Bytes(forged));
        RejectRecovery(turn, "wrong prefix in orphan journal");
        File.WriteAllBytes(next, append);
    }
    var item = Reopen().ListCheckpoints().Single();
    Check(item.RecoveryRequired && item.Id == turn.Id && item.FileCount == 1 && item.Files.Single().Path == "original.txt",
        "lost committed generation after append failure");
    Reopen().RestoreCheckpoint(item.Id);
    CheckRestored();
    Check(File.ReadAllBytes(secondPath).SequenceEqual(second) && !Directory.Exists(folder),
        "double-fault recovery modified B or retained WAL");
}
FailedAppend(blockSeal: true);
FailedAppend(blockSeal: false);
Console.WriteLine("double I/O failures=2 restored=A untouched=B cleaned=true unsafe orphans rejected=4");

TurnCheckpointSession ChangeThreeFiles()
{
    var turn = Reopen().BeginTurn("three writes");
    tools.WriteFile("original.txt", "after A", turn);
    tools.WriteFile("second.txt", "after B", turn);
    tools.WriteFile("new.txt", "after C", turn);
    var orphan = Reopen().ListCheckpoints().Single();
    Check(orphan.Id == turn.Id && orphan.RecoveryRequired && orphan.FileCount == 3, "missing crash recovery");
    return turn;
}

void RecoverThree(TurnCheckpointSession turn)
{
    Reopen().RestoreCheckpoint(turn.Id);
    CheckRestored();
    Check(File.ReadAllBytes(secondPath).SequenceEqual(second) && !Directory.Exists(Folder(turn)), "incomplete recovery");
}

static void Rewrite(string folder, WriteAhead pending, bool updateManifest = true)
{
    if (updateManifest) pending = pending with { ManifestSha256 = pending.ComputeManifestSha256() };
    byte[] bytes = JsonSerializer.SerializeToUtf8Bytes(pending);
    File.WriteAllBytes(Path.Combine(folder, "pending.3.json"), bytes);
    var seal = new JournalSeal(3, Convert.ToHexString(SHA256.HashData(bytes)), pending.ManifestSha256,
        3, "pending.3.json", Path.GetFileName(folder));
    File.WriteAllBytes(Path.Combine(folder, "pending.seal"), JsonSerializer.SerializeToUtf8Bytes(seal));
}

int rejected = 0;
void RejectDamaged(Action<string, WriteAhead> damage, string description)
{
    var turn = ChangeThreeFiles();
    string folder = Folder(turn);
    string wal = Path.Combine(folder, "pending.3.json");
    string seal = Path.Combine(folder, "pending.seal");
    byte[] journalBytes = File.ReadAllBytes(wal);
    byte[] sealBytes = File.ReadAllBytes(seal);
    var pending = JsonSerializer.Deserialize<WriteAhead>(journalBytes)!;
    var sidecar = JsonSerializer.Deserialize<JournalSeal>(sealBytes)!;
    Check(pending.EntryCount == 3 && sidecar.EntryCount == 3 && sidecar.Generation == 3
        && sidecar.JournalFile == "pending.3.json" && sidecar.TransactionId == turn.Id
        && Directory.GetFiles(folder, "pending.*.json").Length == 1 && sidecar.ManifestSha256 == pending.ComputeManifestSha256()
        && sidecar.JournalSha256 == Convert.ToHexString(SHA256.HashData(journalBytes)), "bad initial seal");
    damage(folder, pending);
    RejectRecovery(turn, description);
    Check(File.ReadAllText(originalPath) == "after A" && File.ReadAllText(secondPath) == "after B"
        && File.ReadAllText(created) == "after C", description + " changed a destination");
    rejected++;

    // Return this fixture to its original sealed state to exercise retry as well.
    File.WriteAllBytes(wal, journalBytes);
    File.WriteAllBytes(seal, sealBytes);
    File.WriteAllBytes(Path.Combine(folder, "backups", "001.bak"), second);
    File.Delete(Path.Combine(folder, "backups", "extra.bak"));
    RecoverThree(turn);
}

var intact = ChangeThreeFiles();
byte[] foreignSeal = File.ReadAllBytes(Path.Combine(Folder(intact), "pending.seal"));
RecoverThree(intact);

RejectDamaged((folder, pending) =>
{
    pending.Files.RemoveAt(2); // C had no backup. Counting backups alone cannot detect omission.
    File.WriteAllBytes(Path.Combine(folder, "pending.3.json"), JsonSerializer.SerializeToUtf8Bytes(pending));
}, "omitted new file");
RejectDamaged((folder, _) =>
{
    string path = Path.Combine(folder, "pending.seal");
    byte[] seal = File.ReadAllBytes(path);
    int i = Array.IndexOf(seal, (byte)':', Array.IndexOf(seal, (byte)'S')) + 2;
    seal[i] = seal[i] == 'A' ? (byte)'B' : (byte)'A';
    File.WriteAllBytes(path, seal);
}, "one byte in seal");
RejectDamaged((folder, _) => File.WriteAllText(Path.Combine(folder, "pending.seal"), "{"), "truncated seal");
RejectDamaged((folder, _) => File.Delete(Path.Combine(folder, "pending.seal")), "missing seal");
RejectDamaged((folder, pending) =>
{
    pending.Files.Add(new OriginalFile("other.txt", false, null, null));
    File.WriteAllBytes(Path.Combine(folder, "pending.3.json"), JsonSerializer.SerializeToUtf8Bytes(pending));
}, "added entry");
RejectDamaged((folder, pending) =>
{
    pending.Files[1] = pending.Files[1] with { ExistedBefore = false };
    File.WriteAllBytes(Path.Combine(folder, "pending.3.json"), JsonSerializer.SerializeToUtf8Bytes(pending));
}, "changed original existence");
RejectDamaged((folder, pending) => File.WriteAllBytes(Path.Combine(folder, "pending.3.json"),
    JsonSerializer.SerializeToUtf8Bytes(pending with { EntryCount = 4 })), "changed entry count");
RejectDamaged((folder, _) => File.AppendAllText(Path.Combine(folder, "pending.3.json"), " "), "raw journal change");
RejectDamaged((folder, _) => File.WriteAllText(Path.Combine(folder, "backups", "001.bak"), "bad"), "corrupt backup");
RejectDamaged((folder, _) => File.Delete(Path.Combine(folder, "backups", "001.bak")), "missing backup");
RejectDamaged((folder, _) => File.WriteAllBytes(Path.Combine(folder, "pending.seal"), foreignSeal), "foreign seal");
Check(rejected == 11, "incomplete damage matrix");
Console.WriteLine($"damage rejected={rejected}/11 omissionRejected=true walLeft=true");
RejectDamaged((folder, _) => File.Delete(Path.Combine(folder, "pending.3.json")), "missing generation");
RejectDamaged((folder, _) => File.WriteAllText(Path.Combine(folder, "backups", "extra.bak"), "extra"), "extra backup");
RejectDamaged((folder, pending) =>
{
    pending.Files.Reverse();
    Rewrite(folder, pending, updateManifest: false);
}, "stale manifest with updated byte digest");
RejectDamaged((folder, pending) =>
{
    pending.Files[2] = pending.Files[2] with { Path = "ORIGINAL.txt" };
    Rewrite(folder, pending);
}, "duplicate path");
RejectDamaged((folder, pending) =>
{
    pending.Files[2] = pending.Files[2] with { BackupFile = "000.bak" };
    Rewrite(folder, pending);
}, "backup for nonexistent original");
RejectDamaged((folder, pending) =>
{
    pending.Files[1] = pending.Files[1] with { BeforeSha256 = new string('0', 64) };
    Rewrite(folder, pending);
}, "bad backup hash");

Console.WriteLine($"total damaged transactions rejected={rejected}");

// A sealed pending.json from the previous release remains recoverable.
var legacy = ChangeThreeFiles();
string legacyFolder = Folder(legacy);
string legacySeal = Path.Combine(legacyFolder, "pending.seal");
var current = JsonSerializer.Deserialize<JournalSeal>(File.ReadAllBytes(legacySeal))!;
File.Move(Path.Combine(legacyFolder, current.JournalFile!), Path.Combine(legacyFolder, "pending.json"));
File.WriteAllBytes(legacySeal, JsonSerializer.SerializeToUtf8Bytes(new
{
    current.EntryCount, current.JournalSha256, current.ManifestSha256
}));
RecoverThree(legacy);

var interrupted = ChangeThreeFiles();
File.Delete(secondPath);
Directory.CreateDirectory(secondPath); // Block B after the validated restore has already replaced A.
ExpectError("checkpoint_recovery_required", () => Reopen().RestoreCheckpoint(interrupted.Id));
Check(File.ReadAllBytes(originalPath).SequenceEqual(original) && !File.Exists(created), "did not restore other files");
Check(Reopen().ListCheckpoints().Single().RecoveryRequired && File.Exists(Path.Combine(Folder(interrupted), "pending.seal")),
    "failed restore lost sealed WAL");
Directory.Delete(secondPath);
RecoverThree(interrupted);

var onlyNew = Reopen().BeginTurn("only new");
tools.WriteFile("new.txt", "no backups directory", onlyNew);
Reopen().RestoreCheckpoint(onlyNew.Id);
CheckRestored();

var bytesOnly = Reopen().BeginTurn("byte changes");
string lineEndings = Path.Combine(root, "eol.txt");
File.WriteAllText(lineEndings, "a\r\n");
File.WriteAllText(Path.Combine(root, "revert.txt"), "x");
Check(tools.WriteFile("original.txt", "原文\r\n", bytesOnly).ModifiedFiles, "BOM removal");
Check(tools.WriteFile("eol.txt", "a\n", bytesOnly).ModifiedFiles, "EOL change");
Check(tools.WriteFile("new.txt", "", bytesOnly).ModifiedFiles, "empty creation");
tools.WriteFile("revert.txt", "y", bytesOnly);
tools.WriteFile("revert.txt", "x", bytesOnly);
var saved = bytesOnly.Commit()!;
Check(!Directory.EnumerateFiles(Folder(bytesOnly), "pending*.json").Any() && !File.Exists(Path.Combine(Folder(bytesOnly), "pending.seal")),
    "successful commit left a journal or seal");
Check(saved.FileCount == 3 && saved.Files.All(f => f.UnifiedDiff.Length > 0), "wrong net diff");
Check(!Reopen().ListCheckpoints().Single().RecoveryRequired, "stale recovery record");
File.WriteAllText(Path.Combine(root, "revert.txt"), "later");
Reopen().RestoreCheckpoint(saved.Id);
Check(File.ReadAllBytes(originalPath).SequenceEqual(original) && !File.Exists(created)
    && File.ReadAllText(lineEndings) == "a\r\n" && File.ReadAllText(Path.Combine(root, "revert.txt")) == "later", "net restore");
Console.WriteLine("checkpoint recovery passed");
