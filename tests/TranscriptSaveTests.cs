using System;
using System.IO;
using System.Text;

namespace KnowledgeEmber
{
    internal static class TranscriptSaveTests
    {
        private const string Original = "original-A";
        private const string Concurrent = "parallel-B";
        private const string NewText = "新的完整转写结果。\n";
        private static int assertions;

        private static int Main()
        {
            try
            {
                string root = Path.Combine(Path.GetTempPath(), "ke-transcript-save-tests",
                    "中文 保存恢复 " + Guid.NewGuid().ToString("N"));
                CheckSnapshotReadOnly(Path.Combine(root, "snapshot"));
                CheckFreshSave(Path.Combine(root, "fresh"));
                CheckConfirmedReplacement(Path.Combine(root, "confirmed"));
                CheckUnconfirmedReplacement(Path.Combine(root, "unconfirmed"));
                CheckChangedAfterConfirmation(Path.Combine(root, "changed-before-save"));
                Check1176(Path.Combine(root, "error-1176"));
                Check1177(Path.Combine(root, "error-1177"));
                CheckRecoveryCollision(Path.Combine(root, "recovery-collision"));
                CheckRecoveryCopyFailure(Path.Combine(root, "recovery-copy-failure"));
                CheckRecoveryCopyCorruption(Path.Combine(root, "recovery-copy-corruption"));
                CheckBackupCleanupFailure(Path.Combine(root, "backup-cleanup-failure"));
                CheckTargetLockedDuringCleanup(Path.Combine(root, "target-lock-during-cleanup"));
                CheckDeletedBackupCleanupFailure(Path.Combine(root, "deleted-backup-cleanup-failure"));
                CheckConcurrentBackup(Path.Combine(root, "backup-conflict"));
                CheckConcurrentTarget(Path.Combine(root, "target-conflict"));
                Console.WriteLine("PASS " + assertions + " transcript save recovery assertions");
                Console.WriteLine("Evidence " + root);
                return 0;
            }
            catch (Exception error)
            {
                Console.Error.WriteLine(error);
                return 1;
            }
        }

        private static void CheckSnapshotReadOnly(string root)
        {
            string path = PrepareTarget(root);
            TranscriptSnapshot snapshot = TranscriptSnapshot.Capture(path);
            Assert(snapshot.Exists && snapshot.Path == Path.GetFullPath(path) && snapshot.Length == Encoding.UTF8.GetByteCount(Original),
                "snapshot records target identity, existence and byte length");
            using (var hash = System.Security.Cryptography.SHA256.Create())
            {
                string expected = BitConverter.ToString(hash.ComputeHash(Encoding.UTF8.GetBytes(Original))).Replace("-", "");
                Assert(String.Equals(snapshot.Sha256, expected, StringComparison.OrdinalIgnoreCase),
                    "snapshot records the actual SHA-256");
            }
            Assert(Directory.GetFileSystemEntries(root).Length == 1 && File.ReadAllText(path) == Original,
                "capturing an existing snapshot leaves the target and directory unchanged");
            string missing = Path.Combine(root, "missing-parent", "result.txt");
            Assert(!TranscriptSnapshot.Capture(missing).Exists && !Directory.Exists(Path.GetDirectoryName(missing)),
                "capturing a missing target creates no directory or file");
        }

        private static void CheckFreshSave(string root)
        {
            Directory.CreateDirectory(root);
            string path = Path.Combine(root, "转写 结果.txt");
            TranscriptSaveResult result = ToolServices.SaveTranscript(path, NewText);
            Assert(!result.NeedsAttention, "new target save completes without warning");
            HasText(path, NewText, "new target contains complete UTF-8 transcript");
            byte[] bytes = File.ReadAllBytes(path);
            Assert(bytes.Length < 3 || bytes[0] != 0xef || bytes[1] != 0xbb || bytes[2] != 0xbf,
                "new UTF-8 transcript has no BOM");
            Assert(Directory.GetFileSystemEntries(root).Length == 1, "new save leaves only its target file");
        }

        private static void CheckConfirmedReplacement(string root)
        {
            string path = PrepareTarget(root);
            TranscriptSaveResult result = ToolServices.SaveTranscript(path, NewText, TranscriptSnapshot.Capture(path));
            Assert(!result.NeedsAttention, "confirmed unchanged target is replaced without warning");
            HasText(path, NewText, "confirmed replacement publishes complete new text");
            Assert(!File.Exists(result.BackupPath), "confirmed successful replacement removes its own backup");
            Assert(!File.Exists(result.TemporaryPath), "confirmed successful replacement consumes the new temporary file");
            Assert(Directory.GetFileSystemEntries(root).Length == 1, "confirmed successful replacement leaves only its target file");
        }

        private static void CheckUnconfirmedReplacement(string root)
        {
            string path = PrepareTarget(root);
            ExpectFailure(() => ToolServices.SaveTranscript(path, NewText),
                "two-argument save refuses to replace an existing target");
            HasText(path, Original, "unconfirmed target remains unchanged");
        }

        private static void CheckChangedAfterConfirmation(string root)
        {
            string path = PrepareTarget(root);
            DateTime modified = File.GetLastWriteTimeUtc(path);
            TranscriptSnapshot confirmed = TranscriptSnapshot.Capture(path);
            File.WriteAllText(path, Concurrent, new UTF8Encoding(false));
            File.SetLastWriteTimeUtc(path, modified);
            Assert(new FileInfo(path).Length == Encoding.UTF8.GetByteCount(Original) && File.GetLastWriteTimeUtc(path) == modified,
                "conflict fixture keeps the original byte length and modification time");
            var operations = new CountReplaceOperations();
            ExpectFailure(() => ToolServices.SaveTranscript(path, NewText, confirmed, operations),
                "target change after confirmation rejects replacement");
            Assert(operations.ReplaceCalls == 0, "confirmation conflict is detected before Replace");
            HasText(path, Concurrent, "same-length changed target is preserved");
        }

        private static void Check1176(string root)
        {
            string path = PrepareTarget(root);
            var operations = new Error1176Operations();
            TranscriptSaveException error = ExpectFailure(
                () => ToolServices.SaveTranscript(path, NewText, TranscriptSnapshot.Capture(path), operations),
                "1176 replacement failure is reported");
            HasText(path, Original, "1176 keeps the original target under its existing name");
            HasText(error.TemporaryPath, NewText, "1176 retains the complete new temporary transcript");
            HasText(error.BackupPath, Original, "1176 retains an existing nonempty backup");
        }

        private static void Check1177(string root)
        {
            string path = PrepareTarget(root);
            var operations = new Error1177Operations();
            TranscriptSaveException error = ExpectFailure(
                () => ToolServices.SaveTranscript(path, NewText, TranscriptSnapshot.Capture(path), operations),
                "1177 still reports that saving the new transcript failed");
            HasText(path, Original, "1177 restores the original target from a verified copy");
            HasText(error.TemporaryPath, NewText, "1177 retains the complete new temporary transcript");
            HasText(error.BackupPath, Original, "1177 recovery preserves the original backup");
        }

        private static void CheckRecoveryCollision(string root)
        {
            string path = PrepareTarget(root);
            var operations = new RecoveryCollisionOperations();
            TranscriptSaveException error = ExpectFailure(
                () => ToolServices.SaveTranscript(path, NewText, TranscriptSnapshot.Capture(path), operations),
                "a target created immediately before recovery is reported");
            HasText(path, Concurrent, "recovery never overwrites a newly created target");
            HasText(error.TemporaryPath, NewText, "recovery collision retains the new transcript");
            HasText(error.BackupPath, Original, "recovery collision retains the original backup");
            HasText(error.RecoveryPath, Original, "recovery collision retains the verified recovery copy");
        }

        private static void CheckRecoveryCopyFailure(string root)
        {
            string path = PrepareTarget(root);
            var operations = new RecoveryCopyFailureOperations();
            TranscriptSaveException error = ExpectFailure(
                () => ToolServices.SaveTranscript(path, NewText, TranscriptSnapshot.Capture(path), operations),
                "recovery copy failure is reported");
            Assert(!File.Exists(path), "failed recovery copy does not publish an unverified target");
            HasText(error.TemporaryPath, NewText, "copy failure retains the new transcript");
            HasText(error.BackupPath, Original, "copy failure retains the original backup");
        }

        private static void CheckRecoveryCopyCorruption(string root)
        {
            string path = PrepareTarget(root);
            var operations = new RecoveryCopyCorruptionOperations();
            TranscriptSaveException error = ExpectFailure(
                () => ToolServices.SaveTranscript(path, NewText, TranscriptSnapshot.Capture(path), operations),
                "corrupted recovery copy is reported");
            Assert(!File.Exists(path) && !operations.MoveCalled,
                "corrupted recovery copy is rejected before target publication");
            HasText(error.BackupPath, Original, "corrupted copy leaves the original backup intact");
            HasText(error.TemporaryPath, NewText, "corrupted copy leaves the new transcript intact");
            HasText(error.RecoveryPath, "corrupt recovery copy", "corrupted recovery artifact remains available for inspection");
        }

        private static void CheckBackupCleanupFailure(string root)
        {
            string path = PrepareTarget(root);
            var operations = new BackupCleanupFailureOperations();
            TranscriptSaveResult result = ToolServices.SaveTranscript(path, NewText, TranscriptSnapshot.Capture(path), operations);
            Assert(result.NeedsAttention && !String.IsNullOrEmpty(result.Message),
                "backup cleanup failure returns a warning after successful publication");
            HasText(path, NewText, "backup cleanup failure keeps the successfully published new text");
            HasText(result.BackupPath, Original, "backup cleanup failure retains the original backup");
        }

        private static void CheckConcurrentBackup(string root)
        {
            string path = PrepareTarget(root);
            var operations = new ConcurrentBackupOperations();
            TranscriptSaveResult result = ToolServices.SaveTranscript(path, NewText, TranscriptSnapshot.Capture(path), operations);
            Assert(result.NeedsAttention, "changed replacement backup returns a post-publication conflict warning");
            HasText(path, NewText, "backup conflict does not roll back the current target");
            HasText(result.BackupPath, Concurrent, "backup conflict preserves the actual concurrent version");
            HasText(result.TemporaryPath, NewText, "backup conflict retains an independent complete copy of the new text");
        }

        private static void CheckTargetLockedDuringCleanup(string root)
        {
            string path = PrepareTarget(root);
            var operations = new WriteTargetDuringCleanupOperations();
            TranscriptSaveResult result = ToolServices.SaveTranscript(path, NewText, TranscriptSnapshot.Capture(path), operations);
            Assert(operations.WriteBlocked && result.NeedsAttention,
                "target read lock prevents writes during backup cleanup and reports the failure");
            HasText(path, NewText, "cleanup-time write attempt leaves the published target intact");
            HasText(result.BackupPath, Original, "cleanup-time write failure preserves the original backup");
            HasText(result.TemporaryPath, NewText, "cleanup-time write failure preserves the complete new text independently");
            File.WriteAllText(path, Concurrent, new UTF8Encoding(false));
            HasText(path, Concurrent, "target lock is released when SaveTranscript returns");
        }

        private static void CheckDeletedBackupCleanupFailure(string root)
        {
            string path = PrepareTarget(root);
            var operations = new DeletedBackupCleanupFailureOperations();
            TranscriptSaveResult result = ToolServices.SaveTranscript(path, NewText, TranscriptSnapshot.Capture(path), operations);
            Assert(result.NeedsAttention && !File.Exists(operations.DeletedPath),
                "cleanup error after deleting backup reports the actual missing backup state");
            HasText(path, NewText, "cleanup error after deletion keeps the complete published transcript");
            HasText(result.TemporaryPath, NewText, "cleanup error after deletion retains an independent new transcript");
            Assert(result.Message.IndexOf(operations.DeletedPath, StringComparison.OrdinalIgnoreCase) < 0,
                "reported existing-file paths exclude the deleted backup");
            Assert(!result.Message.Contains("备份原件已保留") && !result.Message.Contains("备份仍在"),
                "cleanup error after deletion makes no unconditional backup retention claim");
        }

        private static void CheckConcurrentTarget(string root)
        {
            string path = PrepareTarget(root);
            var operations = new ConcurrentTargetOperations();
            TranscriptSaveResult result = ToolServices.SaveTranscript(path, NewText, TranscriptSnapshot.Capture(path), operations);
            Assert(result.NeedsAttention, "post-replacement target change returns a conflict warning");
            HasText(path, Concurrent, "target conflict never rolls back the concurrent target");
            HasText(result.BackupPath, Original, "target conflict preserves the original backup");
            HasText(result.TemporaryPath, NewText, "target conflict retains the complete new transcript independently");
        }

        private static string PrepareTarget(string root)
        {
            Directory.CreateDirectory(root);
            string path = Path.Combine(root, "转写 结果.txt");
            File.WriteAllText(path, Original, new UTF8Encoding(false));
            return path;
        }

        private static TranscriptSaveException ExpectFailure(Action action, string message)
        {
            try { action(); }
            catch (TranscriptSaveException error) { Assert(true, message); return error; }
            throw new Exception(message);
        }

        private static void HasText(string path, string expected, string message)
        {
            Assert(path != null && File.Exists(path) && File.ReadAllText(path, new UTF8Encoding(false, true)) == expected,
                message);
        }

        private static void Assert(bool result, string message)
        {
            if (!result) throw new Exception(message);
            assertions++;
            Console.WriteLine("PASS " + message);
        }

        private sealed class FaultIOException : IOException
        {
            internal FaultIOException(int hresult) : base("injected file replacement failure")
            {
                HResult = hresult;
            }
        }

        private sealed class CountReplaceOperations : TranscriptSaveOperations
        {
            internal int ReplaceCalls;
            internal override void Replace(string source, string destination, string backup)
            {
                ReplaceCalls++;
                base.Replace(source, destination, backup);
            }
        }

        private sealed class Error1176Operations : TranscriptSaveOperations
        {
            internal override void Replace(string source, string destination, string backup)
            {
                File.Copy(destination, backup);
                throw new FaultIOException(unchecked((int)0x80070498));
            }
        }

        private class Error1177Operations : TranscriptSaveOperations
        {
            internal override void Replace(string source, string destination, string backup)
            {
                File.Move(destination, backup);
                throw new FaultIOException(unchecked((int)0x80070499));
            }
        }

        private sealed class RecoveryCollisionOperations : Error1177Operations
        {
            internal override void Move(string source, string destination)
            {
                File.WriteAllText(destination, Concurrent, new UTF8Encoding(false));
                base.Move(source, destination);
            }
        }

        private sealed class RecoveryCopyFailureOperations : Error1177Operations
        {
            internal override void Copy(string source, string destination)
            {
                throw new IOException("injected recovery copy failure");
            }
        }

        private sealed class RecoveryCopyCorruptionOperations : Error1177Operations
        {
            internal bool MoveCalled;
            internal override void Copy(string source, string destination)
            {
                File.WriteAllText(destination, "corrupt recovery copy", new UTF8Encoding(false));
            }
            internal override void Move(string source, string destination)
            {
                MoveCalled = true;
                base.Move(source, destination);
            }
        }

        private sealed class BackupCleanupFailureOperations : TranscriptSaveOperations
        {
            internal override void DeleteBackup(string path)
            {
                throw new IOException("injected backup cleanup failure");
            }
        }

        private sealed class ConcurrentBackupOperations : TranscriptSaveOperations
        {
            internal override void Replace(string source, string destination, string backup)
            {
                File.WriteAllText(destination, Concurrent, new UTF8Encoding(false));
                base.Replace(source, destination, backup);
            }
        }

        private sealed class WriteTargetDuringCleanupOperations : TranscriptSaveOperations
        {
            private string target;
            internal bool WriteBlocked;
            internal override void Replace(string source, string destination, string backup)
            {
                target = destination;
                base.Replace(source, destination, backup);
            }
            internal override void DeleteBackup(string path)
            {
                try { File.WriteAllText(target, Concurrent, new UTF8Encoding(false)); }
                catch (IOException) { WriteBlocked = true; throw; }
                base.DeleteBackup(path);
            }
        }

        private sealed class DeletedBackupCleanupFailureOperations : TranscriptSaveOperations
        {
            internal string DeletedPath;
            internal override void DeleteBackup(string path)
            {
                DeletedPath = path;
                base.DeleteBackup(path);
                throw new IOException("injected error after deleting backup");
            }
        }

        private sealed class ConcurrentTargetOperations : TranscriptSaveOperations
        {
            internal override void Replace(string source, string destination, string backup)
            {
                base.Replace(source, destination, backup);
                File.WriteAllText(destination, Concurrent, new UTF8Encoding(false));
            }
        }
    }
}
