using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Win32.SafeHandles;

namespace KnowledgeEmber.Coding;

internal sealed class WorkspaceSandbox
{
    private static readonly HashSet<string> ReservedNames = new(StringComparer.OrdinalIgnoreCase)
    {
        "CON", "CONIN$", "CONOUT$", "PRN", "AUX", "NUL",
        "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
        "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9"
    };

    private static readonly string[] ImmutableKeDirs =
        ["models", "runtimes", "resources", "licenses", "build-records", "sources"];

    private readonly string keRoot;
    private readonly string defaultWorkspaceRoot;
    private string activeWorkspace;
    private readonly object sync = new();

    internal WorkspaceSandbox(string keRoot, string? initialWorkspace = null)
    {
        this.keRoot = Path.TrimEndingDirectorySeparator(Path.GetFullPath(keRoot));
        defaultWorkspaceRoot = Path.Combine(this.keRoot, "user", "workspace");
        Directory.CreateDirectory(defaultWorkspaceRoot);
        if (!string.IsNullOrWhiteSpace(initialWorkspace))
        {
            activeWorkspace = ValidateWorkspaceRoot(initialWorkspace);
        }
        else
        {
            string starter = Path.Combine(defaultWorkspaceRoot, "demo-python-cli");
            if (!Directory.Exists(starter))
                SeedStarterFiles(starter, "python-cli");
            activeWorkspace = starter;
        }
    }

    internal string KeRoot => keRoot;
    internal string DefaultWorkspaceRoot => defaultWorkspaceRoot;
    internal string ActiveWorkspace
    {
        get { lock (sync) return activeWorkspace; }
    }

    internal string TempWorkDir
    {
        get
        {
            string dir = Path.Combine(keRoot, "work", "coding-exec-temp");
            Directory.CreateDirectory(dir);
            return dir;
        }
    }

    internal string SelectWorkspace(string pathOrName)
    {
        if (string.IsNullOrWhiteSpace(pathOrName))
            throw new ArgumentException("工作区路径不能为空。");
        string candidate = Path.IsPathRooted(pathOrName.Trim())
            ? pathOrName.Trim()
            : Path.Combine(defaultWorkspaceRoot, pathOrName.Trim());
        string validated = ValidateWorkspaceRoot(candidate);
        Directory.CreateDirectory(validated);
        lock (sync) activeWorkspace = validated;
        return validated;
    }

    internal List<object> ListWorkspaces()
    {
        Directory.CreateDirectory(defaultWorkspaceRoot);
        string current = ActiveWorkspace;
        var list = new List<object>();
        foreach (string dir in Directory.GetDirectories(defaultWorkspaceRoot).OrderBy(d => d, StringComparer.OrdinalIgnoreCase))
        {
            string name = Path.GetFileName(dir);
            if (name.StartsWith('.')) continue;
            list.Add(new
            {
                name,
                path = dir,
                active = dir.Equals(current, StringComparison.OrdinalIgnoreCase)
            });
        }
        if (!list.Any() || !current.StartsWith(defaultWorkspaceRoot + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))
        {
            if (!current.StartsWith(defaultWorkspaceRoot + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))
            {
                list.Insert(0, new { name = Path.GetFileName(current) + " (自定义)", path = current, active = true });
            }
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
        lock (sync) activeWorkspace = dir;
        return dir;
    }

    private static void SeedStarterFiles(string dir, string templateId)
    {
        Directory.CreateDirectory(dir);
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
                WriteUtf8AtomicStatic(Path.Combine(dir, "build-and-test.cmd"),
"""
@echo off
setlocal
C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe -nologo -out:app.exe Program.cs || exit /b 1
app.exe || exit /b 1
""");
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
                    "# 离线 Python 示例工作区\n\n运行测试：`python -m unittest discover`\n");
                break;
        }
    }

    internal string ValidateWorkspaceRoot(string candidate)
    {
        string full = Path.TrimEndingDirectorySeparator(Path.GetFullPath(candidate));
        string? root = Path.GetPathRoot(full);
        if (string.IsNullOrEmpty(root) || full.Equals(Path.TrimEndingDirectorySeparator(root), StringComparison.OrdinalIgnoreCase))
            throw new ArgumentException("不能直接将磁盘根目录作为工作区。");
        string winDir = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
        if (!string.IsNullOrEmpty(winDir) && IsSameOrSubpath(full, winDir))
            throw new UnauthorizedAccessException("禁止将系统 Windows 目录作为工作区。");
        string progFiles = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
        if (!string.IsNullOrEmpty(progFiles) && IsSameOrSubpath(full, progFiles))
            throw new UnauthorizedAccessException("禁止将 Program Files 目录作为工作区。");
        if (full.Equals(keRoot, StringComparison.OrdinalIgnoreCase))
            throw new UnauthorizedAccessException("禁止将 KE 根目录直接作为可写工作区，请使用 user/workspace 子目录。");
        foreach (string imm in ImmutableKeDirs)
        {
            string immPath = Path.Combine(keRoot, imm);
            if (IsSameOrSubpath(full, immPath))
                throw new UnauthorizedAccessException($"禁止修改 KE 受保护的盘内目录：{imm}");
        }
        CheckNoReparsePoints(full);
        return full;
    }

    internal (string RelativePath, string FullPath) ResolveSafePath(string relativePath, bool allowMissingLeaf = false)
    {
        if (string.IsNullOrWhiteSpace(relativePath))
            throw new ArgumentException("路径不能为空。");
        string cleaned = relativePath.Trim().Replace('\\', '/').TrimStart('/');
        if (cleaned == "." || cleaned == "./")
            return (".", ActiveWorkspace);
        if (cleaned.Contains(':') || Path.IsPathRooted(relativePath.Trim()))
            throw new ArgumentException($"仅允许工作区内的相对路径：{relativePath}");
        string[] segments = cleaned.Split('/', StringSplitOptions.RemoveEmptyEntries);
        if (segments.Length == 0)
            return (".", ActiveWorkspace);
        foreach (string seg in segments)
        {
            if (seg == "." || seg == ".." || !ValidSegment(seg))
                throw new ArgumentException($"非法路径片段：{seg}");
        }
        if (segments[0].Equals(".ke-harness", StringComparison.OrdinalIgnoreCase))
            throw new UnauthorizedAccessException("禁止直接读写内部检查点目录 .ke-harness。");

        string root = ActiveWorkspace;
        Directory.CreateDirectory(root);
        CheckNoReparsePoints(root);
        string full = Path.GetFullPath(Path.Combine([root, .. segments]));
        if (!IsSameOrSubpath(full, root))
            throw new UnauthorizedAccessException("路径越界，超出工作区。");

        string current = root;
        for (int i = 0; i < segments.Length; i++)
        {
            current = Path.Combine(current, segments[i]);
            bool isLast = i == segments.Length - 1;
            if (File.Exists(current) || Directory.Exists(current))
            {
                if ((File.GetAttributes(current) & FileAttributes.ReparsePoint) != 0)
                    throw new UnauthorizedAccessException("工作区内禁止跟踪符号链接或目录联接。");
            }
            else if (!allowMissingLeaf || !isLast)
            {
                if (!allowMissingLeaf)
                    throw new FileNotFoundException($"路径不存在：{cleaned}", full);
            }
        }
        return (string.Join('/', segments), full);
    }

    internal static string ReadUtf8(string fullPath) =>
        RetryUsb(() => File.ReadAllText(fullPath, new UTF8Encoding(false)));

    internal static void WriteUtf8Atomic(string fullPath, string content) =>
        RetryUsb(() => WriteUtf8AtomicStatic(fullPath, content));

    internal static void WriteUtf8AtomicStatic(string fullPath, string content)
    {
        string? parent = Path.GetDirectoryName(fullPath);
        if (!string.IsNullOrEmpty(parent))
            Directory.CreateDirectory(parent);
        string tmp = Path.Combine(parent ?? ".", $".{Path.GetFileName(fullPath)}.{Guid.NewGuid():N}.ke-tmp");
        try
        {
            byte[] bytes = new UTF8Encoding(false).GetBytes(content);
            using (var fs = new FileStream(tmp, FileMode.CreateNew, FileAccess.Write, FileShare.None, 64 * 1024, FileOptions.WriteThrough))
            {
                fs.Write(bytes, 0, bytes.Length);
                fs.Flush(true);
            }
            if (File.Exists(fullPath))
                File.Replace(tmp, fullPath, null, ignoreMetadataErrors: true);
            else
                File.Move(tmp, fullPath);
        }
        finally
        {
            try { if (File.Exists(tmp)) File.Delete(tmp); } catch { }
        }
    }

    internal static T RetryUsb<T>(Func<T> action)
    {
        int[] delaysMs = [250, 750, 2000];
        for (int attempt = 0; ; attempt++)
        {
            try { return action(); }
            catch (IOException ex) when (attempt < delaysMs.Length && IsTransientUsbHResult(ex.HResult))
            {
                Thread.Sleep(delaysMs[attempt]);
            }
        }
    }

    internal static void RetryUsb(Action action) => RetryUsb<int>(() => { action(); return 0; });

    private static bool IsTransientUsbHResult(int hr)
    {
        int win32 = hr & 0xFFFF;
        return win32 is 21 or 55 or 64 or 433 or 1117;
    }

    private static void CheckNoReparsePoints(string path)
    {
        string? cur = path;
        while (!string.IsNullOrEmpty(cur))
        {
            if (Directory.Exists(cur) || File.Exists(cur))
            {
                if ((File.GetAttributes(cur) & FileAttributes.ReparsePoint) != 0)
                    throw new UnauthorizedAccessException($"路径包含符号链接或联接点：{cur}");
            }
            string? parent = Path.GetDirectoryName(cur);
            if (parent == cur) break;
            cur = parent;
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
