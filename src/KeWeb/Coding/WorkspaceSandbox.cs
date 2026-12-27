using System.Text;

namespace KnowledgeEmber.Coding;

internal sealed class WorkspaceSandbox
{
    private static readonly HashSet<string> ReservedNames = new(StringComparer.OrdinalIgnoreCase)
    {
        "CON", "CONIN$", "CONOUT$", "PRN", "AUX", "NUL",
        "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
        "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
        "COM¹", "COM²", "COM³", "LPT¹", "LPT²", "LPT³"
    };

    private static readonly string[] ImmutableKeDirs =
        ["models", "runtimes", "resources", "licenses", "build-records", "sources",
         "core", "config", "examples", "offgrid-power"];

    private readonly string keRoot;
    private readonly string defaultWorkspaceRoot;
    private string activeWorkspace;
    private string? lastCustomWorkspace;
    private int customSequence;
    private long workspaceVersion = 1;
    private readonly object sync = new();

    internal WorkspaceSandbox(string keRoot, string? initialWorkspace = null)
    {
        this.keRoot = Path.TrimEndingDirectorySeparator(Path.GetFullPath(keRoot));
        defaultWorkspaceRoot = Path.Combine(this.keRoot, "user", "workspace");
        CreateCheckedDirectory(defaultWorkspaceRoot);
        if (!string.IsNullOrWhiteSpace(initialWorkspace))
        {
            activeWorkspace = ValidateWorkspaceRoot(initialWorkspace);
            if (!IsSameOrSubpath(activeWorkspace, defaultWorkspaceRoot))
            {
                lastCustomWorkspace = activeWorkspace;
                customSequence++;
            }
        }
        else
        {
            string starter = Path.Combine(defaultWorkspaceRoot, "demo-python-cli");
            ValidateWorkspaceRoot(starter);
            if (!Directory.Exists(starter))
                SeedStarterFiles(starter, "python-cli");
            activeWorkspace = starter;
        }
    }

    internal string KeRoot => keRoot;
    internal string DefaultWorkspaceRoot => defaultWorkspaceRoot;
    internal long WorkspaceVersion { get { lock (sync) return workspaceVersion; } }
    internal string ActiveWorkspace
    {
        get
        {
            string current;
            lock (sync) current = activeWorkspace;
            return CheckedRoot(current);
        }
    }

    private static string CheckedRoot(string path)
    {
        // The workspace or checkpoint directory may have become a junction.
        CheckNoReparsePoints(Path.Combine(path, ".ke-harness", "checkpoints"));
        return path;
    }

    internal Context Capture() => new(this);

    // No reference to the selector survives construction. Every operation rechecks
    // the same absolute root, even if the active project has since changed.
    internal sealed class Context
    {
        private readonly string workspaceRoot;
        internal string KeRoot { get; }

        internal string WorkspaceId { get; }
        internal long WorkspaceVersion { get; }

        internal Context(WorkspaceSandbox sandbox)
        {
            KeRoot = sandbox.KeRoot;
            lock (sandbox.sync)
            {
                workspaceRoot = CheckedRoot(sandbox.activeWorkspace);
                WorkspaceId = sandbox.WorkspaceId(workspaceRoot);
                WorkspaceVersion = sandbox.workspaceVersion;
            }
        }

        internal string WorkspaceRoot => CheckedRoot(workspaceRoot);
        internal string CheckpointsRoot => Path.Combine(WorkspaceRoot, ".ke-harness", "checkpoints");

        internal string TempWorkDir
        {
            get
            {
                string dir = Path.Combine(KeRoot, "work", "coding-exec-temp");
                CreateCheckedDirectory(dir);
                return dir;
            }
        }

        internal (string RelativePath, string FullPath) ResolveSafePath(string relativePath, bool allowMissingLeaf = false)
        {
            if (string.IsNullOrWhiteSpace(relativePath))
                throw new ArgumentException("路径不能为空。");
            string cleaned = relativePath.Trim().Replace('\\', '/').TrimStart('/');
            if (cleaned == "." || cleaned == "./")
                return (".", WorkspaceRoot);
            if (cleaned.Contains(':') || Path.IsPathRooted(relativePath.Trim()))
                throw new ArgumentException($"仅允许工作区内的相对路径：{relativePath}");
            string[] segments = cleaned.Split('/', StringSplitOptions.RemoveEmptyEntries);
            if (segments.Length == 0)
                return (".", WorkspaceRoot);
            foreach (string seg in segments)
            {
                if (seg == "." || seg == ".." || !ValidSegment(seg))
                    throw new ArgumentException($"非法路径片段：{seg}");
            }
            if (segments[0].Equals(".ke-harness", StringComparison.OrdinalIgnoreCase))
                throw new UnauthorizedAccessException("禁止直接读写内部检查点目录 .ke-harness。");

            string root = WorkspaceRoot;
            CreateCheckedDirectory(root);
            string full = Path.GetFullPath(Path.Combine([root, .. segments]));
            if (!IsSameOrSubpath(full, root))
                throw new UnauthorizedAccessException("路径越界，超出工作区。");

            CheckNoReparsePoints(full);
            if (!allowMissingLeaf && !File.Exists(full) && !Directory.Exists(full))
                throw new FileNotFoundException($"路径不存在：{cleaned}", full);
            return (string.Join('/', segments), full);
        }
    }

    // The browser can reselect the last custom folder, but never needs its host path.
    // ':' cannot be part of a Windows directory name, so IDs cannot shadow a local project.
    internal string WorkspaceId(string path)
    {
        if (IsSameOrSubpath(path, defaultWorkspaceRoot))
            return Path.GetRelativePath(defaultWorkspaceRoot, path).Replace('\\', '/');
        lock (sync)
        {
            if (!path.Equals(lastCustomWorkspace, StringComparison.OrdinalIgnoreCase))
                throw new InvalidOperationException("自定义工作区已切换。");
            return $"自定义:{customSequence}";
        }
    }

    internal string SelectWorkspace(string pathOrName)
    {
        if (string.IsNullOrWhiteSpace(pathOrName))
            throw new ArgumentException("工作区路径不能为空。");
        string target = pathOrName.Trim();
        if (target.StartsWith("自定义:", StringComparison.Ordinal))
        {
            lock (sync)
            {
                if (lastCustomWorkspace is null || target != $"自定义:{customSequence}")
                    throw new ArgumentException("自定义工作区已切换。");
                target = lastCustomWorkspace;
            }
        }
        string candidate = Path.IsPathRooted(target) ? target : Path.Combine(defaultWorkspaceRoot, target);
        string validated = ValidateWorkspaceRoot(candidate);
        CreateCheckedDirectory(validated);
        lock (sync)
        {
            if (!IsSameOrSubpath(validated, defaultWorkspaceRoot) &&
                !validated.Equals(lastCustomWorkspace, StringComparison.OrdinalIgnoreCase))
            {
                lastCustomWorkspace = validated;
                customSequence++;
            }
            workspaceVersion = checked(workspaceVersion + 1);
            activeWorkspace = validated;
        }
        return validated;
    }

    internal List<object> ListWorkspaces()
    {
        CreateCheckedDirectory(defaultWorkspaceRoot);
        string current = ActiveWorkspace;
        var list = new List<object>();
        bool listed = false;
        foreach (string dir in Directory.GetDirectories(defaultWorkspaceRoot).OrderBy(d => d, StringComparer.OrdinalIgnoreCase))
        {
            string name = Path.GetFileName(dir);
            if (name.StartsWith('.') || (File.GetAttributes(dir) & FileAttributes.ReparsePoint) != 0) continue;
            bool active = dir.Equals(current, StringComparison.OrdinalIgnoreCase);
            list.Add(new { name, path = name, active });
            listed |= active;
        }
        if (!listed)
        {
            string id = WorkspaceId(current);
            list.Insert(0, new { name = id, path = id, active = true });
        }
        return list;
    }

    internal string CreateStarterProject(string templateId, string projectName)
    {
        string cleanName = string.IsNullOrWhiteSpace(projectName) ? $"project-{DateTime.Now:yyyyMMdd-HHmmss}" : projectName.Trim();
        foreach (string seg in cleanName.Split('/', '\\'))
        {
            if (!ValidSegment(seg) || seg == "." || seg == "..")
                throw new ArgumentException("项目名称包含不支持的字符。");
        }
        string dir = Path.Combine(defaultWorkspaceRoot, cleanName);
        ValidateWorkspaceRoot(dir);
        if (Directory.Exists(dir) && Directory.EnumerateFileSystemEntries(dir).Any())
            throw new InvalidOperationException($"目录已存在且非空：{cleanName}");
        SeedStarterFiles(dir, templateId);
        lock (sync)
        {
            workspaceVersion = checked(workspaceVersion + 1);
            activeWorkspace = dir;
        }
        return dir;
    }

    private static void SeedStarterFiles(string dir, string templateId)
    {
        CreateCheckedDirectory(dir);
        switch ((templateId ?? "python-cli").Trim().ToLowerInvariant())
        {
            case "web-tool":
                WriteUtf8AtomicStatic(Path.Combine(dir, "index.html"),
"""
<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <title>离线实用工具</title>
  <link rel="stylesheet" href="style.css">
  <script src="app.js" defer></script>
</head>
<body>
  <main>
    <h1>离线单位与配比计算器</h1>
    <p id="status">就绪</p>
  </main>
</body>
</html>
""");
                WriteUtf8AtomicStatic(Path.Combine(dir, "style.css"),
                    "body{font:16px/1.6 system-ui,sans-serif;max-width:44rem;margin:2rem auto;padding:0 1rem;background:#f7f5ee;color:#1b2e30}\n");
                WriteUtf8AtomicStatic(Path.Combine(dir, "app.js"),
                    "document.addEventListener('DOMContentLoaded', () => {\n  const el = document.getElementById('status');\n  if (el) el.textContent = '离线页面已加载，可在此扩展本地逻辑。';\n});\n");
                break;

            case "csharp-console":
                WriteUtf8AtomicStatic(Path.Combine(dir, "Program.cs"),
"""
using System;

namespace KeStarterApp
{
    internal static class Program
    {
        private static int Main(string[] args)
        {
            Console.WriteLine("Knowledge Ember C# 离线示例运行成功。");
            return 0;
        }
    }
}
""");
                WriteUtf8AtomicStatic(Path.Combine(dir, "build-and-test.cmd"), FrameworkBuildScript());
                break;

            default:
                WriteUtf8AtomicStatic(Path.Combine(dir, "app.py"),
"""
\"\"\"离线 Python 示例项目。\"\"\"

def format_summary(items: list[str]) -> str:
    cleaned = [item.strip() for item in items if item.strip()]
    return f"共 {len(cleaned)} 项: " + ", ".join(cleaned)


if __name__ == "__main__":
    print(format_summary(["急救包", "净水片", "收音机"]))
""");
                WriteUtf8AtomicStatic(Path.Combine(dir, "tests", "test_app.py"),
"""
import unittest
from app import format_summary


class AppTests(unittest.TestCase):
    def test_format_summary(self):
        self.assertEqual(format_summary([" a ", "", "b"]), "共 2 项: a, b")


if __name__ == "__main__":
    unittest.main()
""");
                WriteUtf8AtomicStatic(Path.Combine(dir, "README.md"),
                    "# 离线 Python 示例工作区\n\n运行测试：`python -B -m unittest discover`\n");
                break;
        }
    }

    private static string FrameworkBuildScript()
    {
        // Resolve the system directory when creating the project. Neither the
        // working directory, PATH nor an environment override can supply csc.
        const string header = "@echo off\r\nsetlocal DisableDelayedExpansion\r\n";
        string windows = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
        if (Path.IsPathFullyQualified(windows) && windows.IndexOfAny(['%', '"', '\r', '\n']) < 0)
        {
            foreach (string relative in new[]
            {
                @"Microsoft.NET\Framework64\v4.0.30319\csc.exe",
                @"Microsoft.NET\Framework\v4.0.30319\csc.exe"
            })
            {
                string compiler = Path.Combine(windows, relative);
                if (!File.Exists(compiler)) continue;
                CheckNoReparsePoints(compiler);
                return header + $"\"{compiler}\" -nologo -out:app.exe Program.cs || exit /b 1\r\n"
                    + @".\app.exe || exit /b 1" + "\r\n";
            }
        }
        return header + "echo System .NET Framework 4 compiler unavailable.\r\nexit /b 1\r\n";
    }

    internal string ValidateWorkspaceRoot(string candidate)
    {
        string full = Path.TrimEndingDirectorySeparator(Path.GetFullPath(candidate));
        string? root = Path.GetPathRoot(full);
        if (string.IsNullOrEmpty(root) || full.Equals(Path.TrimEndingDirectorySeparator(root), StringComparison.OrdinalIgnoreCase))
            throw new ArgumentException("不能直接将磁盘根目录作为工作区。");
        if (full.StartsWith(@"\\?\", StringComparison.Ordinal) || full.StartsWith(@"\\.\", StringComparison.Ordinal)
            || full[root.Length..].Split(Path.DirectorySeparatorChar).Any(seg => !ValidSegment(seg)))
            throw new ArgumentException("工作区路径无效。");
        string winDir = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
        if (!string.IsNullOrEmpty(winDir) && IsSameOrSubpath(full, winDir))
            throw new UnauthorizedAccessException("禁止将系统 Windows 目录作为工作区。");
        string progFiles = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
        if (!string.IsNullOrEmpty(progFiles) && IsSameOrSubpath(full, progFiles))
            throw new UnauthorizedAccessException("禁止将 Program Files 目录作为工作区。");
        if (IsSameOrSubpath(keRoot, full))
            throw new UnauthorizedAccessException("禁止将 KE 根目录或其上级作为可写工作区，请使用 user/workspace 子目录。");
        foreach (string imm in ImmutableKeDirs)
        {
            string immPath = Path.Combine(keRoot, imm);
            if (IsSameOrSubpath(full, immPath))
                throw new UnauthorizedAccessException($"禁止修改 KE 受保护的盘内目录：{imm}");
        }
        CheckNoReparsePoints(Path.Combine(full, ".ke-harness", "checkpoints"));
        return full;
    }

    internal static string ReadUtf8(string fullPath) =>
        RetryUsb(() =>
        {
            CheckNoReparsePoints(fullPath);
            return File.ReadAllText(fullPath, new UTF8Encoding(false));
        });

    internal static byte[] ReadBytes(string fullPath) =>
        RetryUsb(() =>
        {
            CheckNoReparsePoints(fullPath);
            return File.ReadAllBytes(fullPath);
        });

    // File.Exists hides access and I/O failures. Those must never be recorded
    // as a new file, since undo would then delete the original.
    internal static byte[]? ReadOptionalBytes(string fullPath)
    {
        try { return ReadBytes(fullPath); }
        catch (FileNotFoundException) { return null; }
        catch (DirectoryNotFoundException) { return null; }
    }

    internal static void WriteUtf8Atomic(string fullPath, string content, bool retryAllIo = false) =>
        RetryUsb(() => WriteUtf8AtomicStatic(fullPath, content), retryAllIo);

    internal static void WriteUtf8AtomicStatic(string fullPath, string content) =>
        WriteAtomic(fullPath, file => file.Write(Encoding.UTF8.GetBytes(content)));

    internal static void WriteBytesAtomic(string fullPath, byte[] bytes) =>
        RetryUsb(() => WriteAtomic(fullPath, file => file.Write(bytes)));

    // A journal generation is immutable, including if another writer races creation.
    internal static void CreateBytesAtomic(string fullPath, byte[] bytes) =>
        RetryUsb(() => WriteAtomic(fullPath, file => file.Write(bytes), replaceExisting: false));

    private static void WriteAtomic(string fullPath, Action<FileStream> write, bool replaceExisting = true)
    {
        string? parent = Path.GetDirectoryName(fullPath);
        if (!string.IsNullOrEmpty(parent))
            CreateCheckedDirectory(parent);
        CheckNoReparsePoints(fullPath);
        string tmp = Path.Combine(parent ?? ".", $".{Path.GetFileName(fullPath)}.{Guid.NewGuid():N}.ke-tmp");
        try
        {
            using (var fs = new FileStream(tmp, FileMode.CreateNew, FileAccess.Write, FileShare.None, 64 * 1024, FileOptions.WriteThrough))
            {
                write(fs);
                fs.Flush(true);
            }
            if (replaceExisting && File.Exists(fullPath))
                File.Replace(tmp, fullPath, null, ignoreMetadataErrors: true);
            else
                File.Move(tmp, fullPath);
        }
        finally
        {
            try { if (File.Exists(tmp)) File.Delete(tmp); } catch { }
        }
    }

    internal static T RetryUsb<T>(Func<T> action, bool retryAllIo = false)
    {
        int[] delaysMs = [50, 250, 750, 2000];
        for (int attempt = 0; ; attempt++)
        {
            try { return action(); }
            catch (IOException ex) when (attempt < delaysMs.Length && (retryAllIo || IsTransientUsbHResult(ex.HResult)))
            {
                Thread.Sleep(delaysMs[attempt]);
            }
        }
    }

    internal static void RetryUsb(Action action, bool retryAllIo = false) =>
        RetryUsb<int>(() => { action(); return 0; }, retryAllIo);

    private static bool IsTransientUsbHResult(int hr)
    {
        int win32 = hr & 0xFFFF;
        return win32 is 21 or 32 or 33 or 55 or 64 or 433 or 1117 or 1175;
    }

    private static void CreateCheckedDirectory(string path)
    {
        CheckNoReparsePoints(path);
        Directory.CreateDirectory(path);
        CheckNoReparsePoints(path);
    }

    internal static void CheckNoReparsePoints(string path)
    {
        // Inspect parents first. File.Exists would hide a dangling link and
        // could traverse a parent junction before we get to inspect it.
        string full = Path.GetFullPath(path);
        string current = Path.GetPathRoot(full)!;
        foreach (string part in full[current.Length..].Split(Path.DirectorySeparatorChar))
        {
            current = Path.Combine(current, part);
            try
            {
                if ((File.GetAttributes(current) & FileAttributes.ReparsePoint) != 0)
                    throw new UnauthorizedAccessException("工作区禁止使用符号链接或目录联接。");
            }
            catch (FileNotFoundException) { return; }
            catch (DirectoryNotFoundException) { return; }
        }
    }

    private static bool IsSameOrSubpath(string candidate, string parent)
    {
        string c = Path.TrimEndingDirectorySeparator(Path.GetFullPath(candidate));
        string p = Path.TrimEndingDirectorySeparator(Path.GetFullPath(parent));
        return c.Equals(p, StringComparison.OrdinalIgnoreCase)
            || c.StartsWith(p + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase);
    }

    private static bool ValidSegment(string segment) =>
        segment.Length > 0 && !segment.EndsWith('.') && !segment.EndsWith(' ')
        && !segment.Any(c => char.IsControl(c) || "\\:<>\"|?*".Contains(c))
        && !ReservedNames.Contains(segment.Split('.')[0].TrimEnd(' '));
}
