using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Security.Cryptography;
using System.Text;

namespace KnowledgeEmber.Verify
{
    // This is an inventory filter, never a filesystem path. Only an Entry read
    // from the authenticated inventory may supply a filename to CheckFile.
    internal sealed class Selection
    {
        internal readonly string Label;
        private readonly string key, children;
        internal bool Core { get { return Label == "core"; } }
        internal bool ByPath { get { return key != null; } }

        internal Selection(string scope)
        {
            Label = scope;
            if (Core || scope == "all") return;
            if (scope == null || !scope.StartsWith("path:", StringComparison.Ordinal))
                throw new ArgumentException("检查范围应为 core、all 或 path:资源相对路径。");
            string relative = scope.Substring(5);
            try
            {
                if (String.IsNullOrWhiteSpace(relative) || relative.Length > 32760 ||
                    relative.IndexOf('\\') >= 0)
                    throw new ArgumentException();
                key = SafePath.EntryKey(relative);
            }
            catch (ArgumentException)
            {
                throw new ArgumentException("请使用清单中的相对路径，如 resources/manuals。用 / 分隔，不加盘符、首尾斜杠或 ..。");
            }
            children = key + "/";
        }

        internal bool Includes(Entry entry)
        {
            if (!ByPath) return !Core || entry.IsCore;
            string candidate = SafePath.EntryKey(entry.Name);
            return String.Equals(candidate, key, StringComparison.OrdinalIgnoreCase) ||
                candidate.StartsWith(children, StringComparison.OrdinalIgnoreCase);
        }
    }

    internal sealed class Scanner
    {
        private readonly byte[] buffer = new byte[256 * 1024];
        private readonly byte[] empty = new byte[0];
        private readonly Stopwatch progress = Stopwatch.StartNew();
        private int checkedFiles, errors;

        private bool CheckContent(Entry entry, FileStream file)
        {
            bool ok = true;
            long length = file.Length;
            if (length != entry.Bytes)
            {
                Console.WriteLine("长度不符  {0}  预期 {1} 字节，实际 {2} 字节", entry.Name, entry.Bytes, length);
                ok = false;
            }
            using (SHA256 whole = new SHA256Cng())
            using (SHA256 chunk = new SHA256Cng())
            {
                for (int index = 0; index < entry.Chunks.Count; ++index)
                {
                    long offset = (long)index * Inventory.ChunkBytes;
                    if (offset >= length)
                    {
                        Console.WriteLine("缺失分块  {0}  块 {1} 至 {2}", entry.Name, index, entry.Chunks.Count - 1);
                        return false;
                    }
                    int remaining = (int)Math.Min(Inventory.ChunkBytes, entry.Bytes - offset);
                    chunk.Initialize();
                    try
                    {
                        if (file.Position != offset) file.Position = offset;
                        while (remaining > 0)
                        {
                            int n = file.Read(buffer, 0, Math.Min(remaining, buffer.Length));
                            if (n == 0) break;
                            chunk.TransformBlock(buffer, 0, n, buffer, 0);
                            whole.TransformBlock(buffer, 0, n, buffer, 0);
                            remaining -= n;
                        }
                    }
                    catch (IOException)
                    {
                        Console.WriteLine("读取失败  {0}  块 {1}", entry.Name, index);
                        ok = false;
                        continue;
                    }
                    chunk.TransformFinalBlock(empty, 0, 0);
                    if (remaining != 0 || !Digest.Matches(chunk.Hash, entry.Chunks[index]))
                    {
                        Console.WriteLine("坏块  {0}  块 {1}，起始字节 {2}", entry.Name, index, offset);
                        ok = false;
                    }
                    if (progress.ElapsedMilliseconds >= 5000)
                    {
                        Console.WriteLine("已检查 {0} 项，正在检查 {1}  分块进度 {2}/{3}",
                            checkedFiles, entry.Name, index + 1, entry.Chunks.Count);
                        progress.Restart();
                    }
                }
                whole.TransformFinalBlock(empty, 0, 0);
                if (ok && !Digest.Matches(whole.Hash, entry.Hash))
                {
                    Console.WriteLine("整文件 SHA-256 不符  {0}", entry.Name);
                    ok = false;
                }
            }
            return ok;
        }

        private void CheckFile(string root, Entry entry)
        {
            bool ok = false;
            try
            {
                using (FileStream input = SafePath.Read(root + "\\" + entry.Name.Replace('/', '\\')))
                    ok = CheckContent(entry, input);
            }
            catch (Win32Exception error)
            {
                if (error.NativeErrorCode == 2 || error.NativeErrorCode == 3)
                    Console.WriteLine("缺件  {0}", entry.Name);
                else Console.WriteLine("读取失败  {0}  Windows 错误 {1}", entry.Name, error.NativeErrorCode);
            }
            catch (IOException) { Console.WriteLine("读取失败  {0}", entry.Name); }
            catch (UnauthorizedAccessException) { Console.WriteLine("无法访问  {0}", entry.Name); }
            catch (ArgumentException error) { throw new ArgumentException(entry.Name + "  " + error.Message); }
            ++checkedFiles;
            if (!ok) ++errors;
        }

        internal int Check(string root, string inventory, byte[] pin, Selection scope)
        {
            SafePath.Separate(root, inventory);
            using (FileStream stream = SafePath.Read(inventory))
            {
                long bytes;
                int count = Inventory.Validate(stream, pin, scope.Core, out bytes);
                if (scope.ByPath)
                {
                    // Count matches only after validating the entire manifest.
                    // Do not retain a second list of selected entries in memory.
                    count = 0;
                    bytes = 0;
                    Inventory.Read(stream, entry =>
                    {
                        if (scope.Includes(entry)) { count++; bytes += entry.Bytes; }
                    });
                    if (count == 0) throw new ArgumentException(
                        "分块清单中没有匹配项。请核对相对路径及本版收录内容，未检查任何文件。");
                }
                SafePath.CheckDirectory(root);
                if (scope.ByPath)
                {
                    Console.WriteLine("范围 {0}  只检查清单中指定的文件或目录内各级文件，其他文件未检查。", scope.Label);
                    Console.WriteLine("通过仅代表选中内容与清单一致，不保证模块依赖齐全或能运行。");
                }
                else Console.WriteLine(scope.Core
                    ? "范围 core  只检查小册 core/index.html 和 core/KE.txt，其他文件未检查。"
                    : "范围 all  检查分块清单内全部文件，清单外文件未检查。");
                Console.WriteLine("清单摘要已核对。共 {0} 项，{1} 字节。分块从 0 开始编号。", count, bytes);
                long selectedBytes = 0;
                Inventory.Read(stream, entry =>
                {
                    if (!scope.Includes(entry)) return;
                    selectedBytes += entry.Bytes;
                    CheckFile(root, entry);
                });
                if (checkedFiles != count || selectedBytes != bytes)
                    throw new InvalidDataException("多次读取的清单内容不一致。");
            }
            if (errors == 0)
            {
                Console.WriteLine("通过  {0}  已检查 {1} 项。", scope.Label, checkedFiles);
                return 0;
            }
            Console.WriteLine("未通过  {0}  已检查 {1} 项，异常 {2} 项。", scope.Label, checkedFiles, errors);
            Console.WriteLine("保留原件，可用同版第二副本和 KE-Recover.exe 或 ke_integrity.py recover 恢复到新目录。");
            return 1;
        }
    }

    internal static class Program
    {
        private const string Usage =
            "用法  KE-Verify.exe \"KE 目录\" \"盘外分块清单\" --sha256 64位可信摘要 --scope core|all|path:相对路径";

        private static string Ask(string prompt)
        {
            Console.WriteLine(prompt);
            string answer = Console.ReadLine();
            if (answer == null) throw new ArgumentException("输入已结束，检查取消。");
            answer = answer.Trim();
            if (answer.Length >= 2 && answer[0] == '"' && answer[answer.Length - 1] == '"')
                answer = answer.Substring(1, answer.Length - 2);
            return answer;
        }

        private static string[] Prompt()
        {
            Console.WriteLine("智识火种 · 离线只读验盘");
            Console.WriteLine("请关闭会更改盘内文件的程序。检查期间保持介质连接。");
            string root = Ask("1. 输入待验 KE 目录路径，可拖入文件夹。");
            string inventory = Ask("2. 输入独立保存的分块清单路径，例如 H:\\KE-check\\blocks.json。");
            string pin = Ask("3. 输入另存的分块清单 SHA-256，共 64 位。请核对纸质或可信记录。");
            string scope = Ask("4. 输入 1 只查小册，2 查全部清单项，3 只查一个文件或子目录。");
            if (scope == "1") scope = "core";
            else if (scope == "2") scope = "all";
            else if (scope == "3")
            {
                Console.WriteLine("例如输入 resources/manuals 检查手册及其子目录，或 core/KE.txt 只查一个文件。");
                scope = Ask("5. 从 KE 目录开始写相对路径，用 / 分隔，不写盘符，末尾不加 /。");
                if (!scope.StartsWith("path:", StringComparison.Ordinal)) scope = "path:" + scope;
            }
            return new[] { root, inventory, "--sha256", pin, "--scope", scope };
        }

        private static int Run(string[] args)
        {
            if (args.Length == 1 && (args[0] == "--help" || args[0] == "/?"))
            {
                Console.WriteLine(Usage);
                Console.WriteLine("core 只查两份小册文件，all 检查全部清单项。无参数进入中文交互。");
                Console.WriteLine("path:resources/manuals 查手册及其子目录，path:core/KE.txt 只查一个文件。");
                return 0;
            }
            if (args.Length != 6) throw new ArgumentException(Usage);
            string pin = null, scope = null;
            for (int i = 2; i < args.Length; i += 2)
            {
                if (args[i] == "--sha256" && pin == null) pin = args[i + 1];
                else if (args[i] == "--scope" && scope == null) scope = args[i + 1];
                else throw new ArgumentException(Usage);
            }
            var selection = new Selection(scope);
            byte[] digest = Digest.Parse(pin);
            return new Scanner().Check(SafePath.Local(args[0], true),
                SafePath.Local(args[1], false), digest, selection);
        }

        private static int Main(string[] args)
        {
            bool interactive = args.Length == 0;
            try
            {
                if (Console.IsOutputRedirected || Console.IsErrorRedirected)
                    Console.OutputEncoding = new UTF8Encoding(false);
                if (Console.IsInputRedirected) Console.InputEncoding = new UTF8Encoding(false, true);
                return Run(interactive ? Prompt() : args);
            }
            catch (Exception error)
            {
                Console.Error.WriteLine("已停止，未完成验盘。{0}", error.Message);
                return 2;
            }
            finally
            {
                if (interactive && !Console.IsInputRedirected)
                {
                    Console.WriteLine("按回车键关闭。");
                    Console.ReadLine();
                }
            }
        }
    }
}
