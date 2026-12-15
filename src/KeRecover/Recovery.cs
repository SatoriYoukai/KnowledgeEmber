using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Security.Cryptography;
using KnowledgeEmber.Verify;

namespace KnowledgeEmber.Recover
{
    internal sealed class Damage : Exception
    {
        internal Damage(string message) : base(message) { }
    }

    internal sealed class Recovery
    {
        private static readonly HashSet<string> Excluded = new HashSet<string>(
            new[] { "user", "logs", "work", "log", "user-data", ".staging", ".ke", ".git",
                "__pycache__", ".ssh", ".gnupg", ".aws", ".env" }, StringComparer.OrdinalIgnoreCase);
        private static readonly byte[] Empty = new byte[0];
        private readonly byte[] buffer = new byte[Inventory.ChunkBytes];
        private readonly Stopwatch clock = Stopwatch.StartNew();
        private readonly bool quiet;
        private int restored;
        internal int Files, Verified;
        internal long Bytes, DonorBlocks, DonorBytes;
        internal string Incomplete, CurrentFile;
        internal int CurrentBlock = -1;

        internal Recovery(bool quiet) { this.quiet = quiet; }

        private static void ValidateName(string relative)
        {
            string key = SafePath.EntryKey(relative);
            foreach (string part in key.Split('/'))
            {
                if (Excluded.Contains(part) || part.StartsWith(".env.", StringComparison.OrdinalIgnoreCase) ||
                    part.StartsWith(".ke-recovery-", StringComparison.OrdinalIgnoreCase))
                    throw new ArgumentException("拒绝恢复个人、缓存或临时路径。");
            }
        }

        private static string PathOf(string root, Entry entry)
        {
            return root + "\\" + entry.Name.Replace('/', '\\');
        }

        private static FileStream OpenSource(string path)
        {
            // SafePath throws ArgumentException for unsafe objects. That is fatal even
            // when another source could supply the whole file.
            try { return SafePath.Read(path); }
            catch (Win32Exception) { return null; }
            catch (IOException) { return null; }
            catch (UnauthorizedAccessException) { return null; }
        }

        private bool ReadBlock(FileStream stream, Entry entry, int index, int size, SHA256 hash)
        {
            if (stream == null) return false;
            try
            {
                long offset = (long)index * Inventory.ChunkBytes;
                if (stream.Position != offset) stream.Position = offset;
                int used = 0;
                while (used < size)
                {
                    int n = stream.Read(buffer, used, size - used);
                    if (n == 0) return false;
                    used += n;
                }
            }
            catch (IOException) { return false; }
            catch (UnauthorizedAccessException) { return false; }
            return Digest.Matches(hash.ComputeHash(buffer, 0, size), entry.Chunks[index]);
        }

        // On readback the only input is the newly written file. No fallback is
        // allowed there, otherwise a faulty target could appear to pass verification.
        private void Transfer(Entry entry, FileStream first, FileStream second, FileStream output)
        {
            bool verify = output == null;
            if (verify && first.Length != entry.Bytes)
                throw new Damage("复读时文件大小不符。");
            using (SHA256 whole = new SHA256Cng())
            using (SHA256 chunk = new SHA256Cng())
            {
                for (int i = 0; i < entry.Chunks.Count; ++i)
                {
                    CurrentBlock = i;
                    long offset = (long)i * Inventory.ChunkBytes;
                    int size = (int)Math.Min(Inventory.ChunkBytes, entry.Bytes - offset);
                    if (!ReadBlock(first, entry, i, size, chunk))
                    {
                        if (verify) throw new Damage("复读时分块缺失、无法读取或 SHA-256 不符。");
                        if (!ReadBlock(second, entry, i, size, chunk))
                            throw new Damage("两份来源均无法提供该分块。请保留原件并寻找同版完好副本。");
                        DonorBlocks++;
                        DonorBytes += size;
                    }
                    // Never put an unverified source block in a file, even in staging.
                    whole.TransformBlock(buffer, 0, size, buffer, 0);
                    if (!verify) output.Write(buffer, 0, size);
                    Progress(verify, entry, i + 1);
                }
                CurrentBlock = -1;
                whole.TransformFinalBlock(Empty, 0, 0);
                if (!Digest.Matches(whole.Hash, entry.Hash))
                    throw new Damage((verify ? "复读" : "重建") + "时整文件 SHA-256 不符。");
            }
        }

        private void Progress(bool verify, Entry entry, int blocks)
        {
            if (quiet || clock.ElapsedMilliseconds < 5000) return;
            Console.WriteLine("{0}  已完成 {1}/{2} 项。{3}  分块 {4}/{5}",
                verify ? "复读" : "重建", verify ? Verified : restored, Files, entry.Name, blocks, entry.Chunks.Count);
            clock.Restart();
        }

        internal void Run(string first, string second, string target, string inventory, byte[] pin)
        {
            string[] paths = { first, second, target, inventory };
            try
            {
                for (int i = 0; i < paths.Length; ++i)
                    for (int j = 0; j < i; ++j)
                        SafePath.Separate(paths[i], paths[j]);
            }
            catch (ArgumentException)
            {
                throw new ArgumentException("两份来源、新目标和独立清单须使用互不包含的分离路径。");
            }

            using (FileStream index = SafePath.Read(inventory))
            {
                Files = Inventory.Validate(index, pin, false, out Bytes);
                SafePath.CheckDirectory(first);
                SafePath.CheckDirectory(second);
                using (var tree = new OutputTree(target))
                {
                    int longest = Math.Max(Math.Max(first.Length, second.Length), Math.Max(target.Length, tree.Stage.Length));
                    Inventory.Read(index, entry =>
                    {
                        ValidateName(entry.Name);
                        if (longest + 1 + entry.Name.Length > 32760)
                            throw new ArgumentException("恢复路径过长。请选择较短的目录。");
                    });
                    if (!quiet)
                        Console.WriteLine("已核对分块清单，准备恢复 {0} 项，共 {1} 字节。块号从 0 开始。", Files, Bytes);
                    try
                    {
                        tree.Begin(Bytes);
                        Inventory.Read(index, entry =>
                        {
                            ValidateName(entry.Name);
                            CurrentFile = entry.Name;
                            using (FileStream a = OpenSource(PathOf(first, entry)))
                            using (FileStream b = OpenSource(PathOf(second, entry)))
                                tree.Write(entry.Name, output => Transfer(entry, a, b, output));
                            restored++;
                            CurrentFile = null;
                        });
                        if (!quiet) Console.WriteLine("已写入临时目录。正在重新打开并核对每一块和整文件。");
                        Inventory.Read(index, entry =>
                        {
                            ValidateName(entry.Name);
                            CurrentFile = entry.Name;
                            using (FileStream file = SafePath.Read(PathOf(tree.Stage, entry)))
                                Transfer(entry, file, null, null);
                            Verified++;
                            CurrentFile = null;
                        });
                        // This read handle has denied writers throughout. Recheck the pin
                        // before publication as an extra guard against media errors.
                        index.Position = 0;
                        using (SHA256 hash = new SHA256Cng())
                            if (restored != Files || Verified != Files || !Digest.Matches(hash.ComputeHash(index), pin))
                                throw new InvalidDataException("清单复核失败。");
                        tree.Publish(Files);
                    }
                    finally { if (tree.Incomplete) Incomplete = tree.Stage; }
                }
            }
        }
    }
}
