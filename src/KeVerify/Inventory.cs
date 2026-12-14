using System;
using System.Collections.Generic;
using System.IO;
using System.Security.Cryptography;
using System.Text;

namespace KnowledgeEmber.Verify
{
    internal static class Digest
    {
        internal static int Digit(int ch)
        {
            if (ch >= '0' && ch <= '9') return ch - '0';
            if (ch >= 'a' && ch <= 'f') return ch - 'a' + 10;
            if (ch >= 'A' && ch <= 'F') return ch - 'A' + 10;
            throw new ArgumentException("请检查 SHA-256 或清单中的十六进制字符。");
        }

        internal static byte[] Parse(string value)
        {
            if (value == null || value.Length != 64)
                throw new ArgumentException("需要独立保存的 64 位十六进制 SHA-256。");
            byte[] result = new byte[32];
            for (int i = 0; i < result.Length; i++)
                result[i] = (byte)(Digit(value[2 * i]) * 16 + Digit(value[2 * i + 1]));
            return result;
        }

        internal static bool Matches(byte[] left, byte[] right)
        {
            if (left == null || right == null || left.Length != right.Length) return false;
            int diff = 0;
            for (int i = 0; i < left.Length; i++) diff |= left[i] ^ right[i];
            return diff == 0;
        }
    }

    internal sealed class Entry
    {
        internal string Name;
        internal long Bytes = -1;
        internal byte[] Hash;
        internal List<byte[]> Chunks;

        internal bool IsCore
        {
            get
            {
                return String.Equals(Name, "core/index.html", StringComparison.OrdinalIgnoreCase) ||
                    String.Equals(Name, "core/KE.txt", StringComparison.OrdinalIgnoreCase);
            }
        }
    }

    // A fixed-schema, streaming JSON reader. Only the current entry's hashes are resident.
    // Reject duplicate keys, permissive JSON extensions and ambiguity about numeric types.
    internal sealed class Inventory
    {
        internal const long MaxBytes = 460000000000L;
        internal const int ChunkBytes = 8 * 1024 * 1024;
        private const long MaxChunks = (MaxBytes + ChunkBytes - 1) / ChunkBytes;
        private const int MaxMetadata = 64 * 1024 * 1024;
        private static readonly byte[] EmptyHash =
            Digest.Parse("e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
        private static readonly Encoding Utf8 = new UTF8Encoding(false, true);
        private readonly TextReader reader;
        private Inventory(TextReader reader) { this.reader = reader; }

        private static void Require(bool condition)
        {
            if (!condition) throw new ArgumentException("分块清单格式错误、字段缺失或条目冲突。");
        }

        private int Peek()
        {
            int c;
            while ((c = reader.Peek()) == ' ' || c == '\t' || c == '\n' || c == '\r') reader.Read();
            return c;
        }

        private bool Take(char c)
        {
            if (Peek() != c) return false;
            reader.Read();
            return true;
        }

        private string Text(int max)
        {
            Require(Take('"'));
            StringBuilder text = new StringBuilder();
            while (true)
            {
                int c = reader.Read();
                if (c == '"') break;
                Require(c >= 32 && text.Length < max);
                if (c == '\\')
                {
                    c = reader.Read();
                    if (c == 'u')
                    {
                        c = 0;
                        for (int i = 0; i < 4; ++i) c = c * 16 + Digest.Digit(reader.Read());
                        Require(c >= 32);
                    }
                    else Require(c == '\\' || c == '/' || c == '"');
                }
                text.Append((char)c);
            }
            string value = text.ToString();
            Utf8.GetByteCount(value); // Reject unpaired UTF-16 escapes.
            return value;
        }

        private long Number()
        {
            int c = Peek();
            Require(c >= '0' && c <= '9');
            if (c == '0') { reader.Read(); return 0; }
            long n = 0;
            while ((c = reader.Peek()) >= '0' && c <= '9')
            {
                n = 10 * n + reader.Read() - '0';
                if (n > MaxBytes) throw new ArgumentException("清单数值超过 KE 容量上限。");
            }
            return n;
        }

        private void Fields(Action<string> field)
        {
            Require(Take('{'));
            HashSet<string> keys = new HashSet<string>(StringComparer.Ordinal);
            do
            {
                string name = Text(16);
                Require(keys.Add(name) && Take(':'));
                field(name);
            } while (Take(','));
            Require(Take('}'));
        }

        private void Items(Action item)
        {
            Require(Take('['));
            if (Take(']')) return;
            do { item(); } while (Take(','));
            Require(Take(']'));
        }

        private Entry Record()
        {
            Entry entry = new Entry();
            Fields(key =>
            {
                switch (key)
                {
                    case "path": entry.Name = Text(32760); break;
                    case "bytes": entry.Bytes = Number(); break;
                    case "sha256": entry.Hash = Digest.Parse(Text(64)); break;
                    case "chunks":
                        entry.Chunks = new List<byte[]>();
                        Items(() =>
                        {
                            Require(entry.Chunks.Count < MaxChunks);
                            entry.Chunks.Add(Digest.Parse(Text(64)));
                        });
                        break;
                    default: throw new ArgumentException("分块清单含未知文件字段。");
                }
            });
            Require(entry.Name != null && entry.Bytes >= 0 && entry.Hash != null && entry.Chunks != null);
            Require(entry.Chunks.Count == (entry.Bytes + ChunkBytes - 1) / ChunkBytes);
            Require(entry.Bytes != 0 || Digest.Matches(entry.Hash, EmptyHash));
            return entry;
        }

        private void Document(Action<Entry> receive)
        {
            bool format = false, chunkSize = false;
            int count = 0;
            long total = 0;
            Fields(key =>
            {
                switch (key)
                {
                    case "format": format = Text(32) == "ke-integrity-v1"; break;
                    case "chunk_bytes": chunkSize = Number() == ChunkBytes; break;
                    case "files":
                        Items(() =>
                        {
                            Entry entry = Record();
                            count++;
                            total += entry.Bytes;
                            if (total > MaxBytes) throw new ArgumentException("清单总量超过 KE 容量上限。");
                            receive(entry);
                        });
                        break;
                    default: throw new ArgumentException("未知分块清单字段。");
                }
            });
            Require(format && chunkSize && count > 0 && Peek() == -1);
        }

        internal static void Read(FileStream stream, Action<Entry> receive)
        {
            stream.Position = 0;
            using (StreamReader text = new StreamReader(stream, Utf8, false, 32768, true))
                new Inventory(text).Document(receive);
        }

        // Verify the raw trusted digest and the entire schema before opening any payload file.
        // Keep this handle open without write/delete sharing across both passes.
        internal static int Validate(FileStream stream, byte[] pin, bool core, out long bytes)
        {
            if (stream.Length > MaxMetadata) throw new ArgumentException("分块清单超过 64 MiB。");
            using (SHA256 hash = new SHA256Cng())
            {
                if (!Digest.Matches(hash.ComputeHash(stream), pin))
                    throw new ArgumentException("分块清单与独立保存的 SHA-256 不符，已停止。");
            }
            HashSet<string> paths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            int count = 0;
            long size = 0;
            Read(stream, entry =>
            {
                Require(paths.Add(SafePath.EntryKey(entry.Name)));
                if (!core || entry.IsCore) { count++; size += entry.Bytes; }
            });
            foreach (string name in paths)
            {
                for (int i = name.IndexOf('/'); i >= 0; i = name.IndexOf('/', i + 1))
                    Require(!paths.Contains(name.Substring(0, i)));
            }
            if (core && count != 2)
                throw new ArgumentException("小册检查需要清单同时收录 core/index.html 和 core/KE.txt。");
            bytes = size;
            return count;
        }
    }
}
