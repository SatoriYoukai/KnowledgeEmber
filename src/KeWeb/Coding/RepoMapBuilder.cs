using System.Text;

namespace KnowledgeEmber.Coding;

internal static class RepoMapBuilder
{
    private static readonly HashSet<string> SkipDirs = new(StringComparer.OrdinalIgnoreCase)
    {
        ".git", ".ke-harness", "node_modules", "bin", "obj", "__pycache__", ".venv", "venv", "dist", "build"
    };

    private static readonly HashSet<string> BinaryExt = new(StringComparer.OrdinalIgnoreCase)
    {
        ".exe", ".dll", ".pdb", ".so", ".dylib", ".zip", ".tar", ".gz", ".7z", ".gguf", ".bin", ".png", ".jpg",
        ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".wav", ".mp3", ".mp4", ".pmtiles", ".pbf", ".wasm", ".zim"
    };

    internal static string Build(string workspaceRoot, int maxChars = 3600)
    {
        if (!Directory.Exists(workspaceRoot)) return "(empty workspace)";
        var sb = new StringBuilder();
        var files = new List<string>();
        CollectFiles(workspaceRoot, workspaceRoot, files, 0, 5);
        files.Sort(StringComparer.OrdinalIgnoreCase);

        if (files.Count == 0) return "(workspace has no files yet)";
        sb.AppendLine($"Workspace files ({files.Count}):");

        foreach (string full in files)
        {
            string rel = Path.GetRelativePath(workspaceRoot, full).Replace('\\', '/');
            string ext = Path.GetExtension(full);
            var info = new FileInfo(full);
            if (BinaryExt.Contains(ext) || info.Length > 512 * 1024)
            {
                if (!AppendBounded(sb, $"  {rel} ({info.Length} bytes)", maxChars)) break;
                continue;
            }
            string[] lines;
            try { lines = File.ReadAllLines(full); }
            catch { continue; }
            var symbols = ExtractSymbols(lines, ext);
            string line = symbols.Count > 0
                ? $"  {rel} ({lines.Length}L) -> {string.Join("; ", symbols)}"
                : $"  {rel} ({lines.Length}L)";
            if (!AppendBounded(sb, line, maxChars))
            {
                sb.AppendLine("  ... (more files; use list_files / search_files)");
                break;
            }
        }
        return sb.ToString().TrimEnd();
    }

    private static void CollectFiles(string root, string dir, List<string> acc, int depth, int maxDepth)
    {
        if (acc.Count >= 400 || depth > maxDepth) return;
        foreach (string file in Directory.EnumerateFiles(dir))
        {
            if (file.EndsWith(".ke-tmp", StringComparison.OrdinalIgnoreCase)) continue;
            acc.Add(file);
            if (acc.Count >= 400) return;
        }
        foreach (string sub in Directory.EnumerateDirectories(dir))
        {
            string name = Path.GetFileName(sub);
            if (name.StartsWith('.') || SkipDirs.Contains(name)) continue;
            if ((File.GetAttributes(sub) & FileAttributes.ReparsePoint) != 0) continue;
            CollectFiles(root, sub, acc, depth + 1, maxDepth);
        }
    }

    private static List<string> ExtractSymbols(string[] lines, string ext)
    {
        var list = new List<string>();
        foreach (string raw in lines)
        {
            string s = raw.Trim();
            if (string.IsNullOrEmpty(s) || s.StartsWith("//") || s.StartsWith('#')) continue;
            bool match = ext.Equals(".py", StringComparison.OrdinalIgnoreCase)
                ? (s.StartsWith("def ") || s.StartsWith("async def ") || s.StartsWith("class "))
                : (s.StartsWith("function ") || s.StartsWith("async function ") || s.StartsWith("export ")
                   || s.StartsWith("class ") || s.StartsWith("interface ") || s.StartsWith("struct ")
                   || s.StartsWith("public ") || s.StartsWith("internal ") || s.StartsWith("def ") || s.StartsWith("fn "));
            if (match)
            {
                string sig = s.Length > 70 ? s[..70] + "..." : s;
                sig = sig.TrimEnd('{', ':', ' ');
                list.Add(sig);
                if (list.Count >= 6) break;
            }
        }
        return list;
    }

    private static bool AppendBounded(StringBuilder sb, string line, int maxChars)
    {
        if (sb.Length + line.Length + 60 > maxChars) return false;
        sb.AppendLine(line);
        return true;
    }
}
