using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using Microsoft.Win32.SafeHandles;

namespace KnowledgeEmber.Verify
{
    // Read handles only. Inspect each component before descending into it.
    internal static class SafePath
    {
        private const uint OpenReparsePoint = 0x00200000;
        private const uint BackupSemantics = 0x02000000;
        private const uint GenericRead = 0x80000000;
        private const uint OpenExisting = 3;
        private static readonly char[] Invalid = Path.GetInvalidFileNameChars();
        private static readonly Regex Reserved = new Regex(
            @"\A(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])\z",
            RegexOptions.CultureInvariant | RegexOptions.IgnoreCase);
        private static readonly HashSet<string> Mutable = new HashSet<string>(
            new[] { "user", "logs", "work", "user-data", "log", ".staging" },
            StringComparer.OrdinalIgnoreCase);

        [StructLayout(LayoutKind.Sequential)]
        private struct HandleInfo
        {
            public FileAttributes Attributes;
            public System.Runtime.InteropServices.ComTypes.FILETIME Creation, Access, Write;
            public uint Volume, LengthHigh, LengthLow, Links, IndexHigh, IndexLow;
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern SafeFileHandle CreateFile(string name, uint access, FileShare sharing,
            IntPtr security, uint disposition, uint flags, IntPtr template);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool GetFileInformationByHandle(SafeFileHandle file, out HandleInfo info);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern uint GetFinalPathNameByHandle(SafeFileHandle file, StringBuilder path,
            uint capacity, uint flags);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
        private static extern uint GetDriveType(string drive);

        private static void Part(string part)
        {
            if (part.Length == 0 || part.Length > 255 || part.IndexOfAny(Invalid) >= 0 ||
                part.EndsWith(".", StringComparison.Ordinal) || part.EndsWith(" ", StringComparison.Ordinal) ||
                Reserved.IsMatch(part.Split('.')[0].TrimEnd(' ')))
                throw new ArgumentException("拒绝不安全的路径分量。");
        }

        internal static string EntryKey(string name)
        {
            string[] parts = name.Split('/');
            foreach (string part in parts) Part(part);
            if (Mutable.Contains(parts[0])) throw new ArgumentException("清单包含个人或可变目录。");
            return name.Normalize(NormalizationForm.FormC);
        }

        internal static string Local(string value, bool directory)
        {
            if (String.IsNullOrWhiteSpace(value)) throw new ArgumentException("路径不能为空。");
            string name = value.Replace('/', '\\');
            if (name.StartsWith("\\", StringComparison.Ordinal))
                throw new ArgumentException("请提供本地盘符路径，不支持网络或设备路径。");
            if (directory && name.EndsWith("\\", StringComparison.Ordinal))
                name = name.Substring(0, name.Length - 1);
            if (directory && name == ".") name = Environment.CurrentDirectory;
            if (name.StartsWith(".\\", StringComparison.Ordinal)) name = name.Substring(2);
            if (name.Length < 2 || name[1] != ':')
                name = Environment.CurrentDirectory.TrimEnd('\\') + "\\" + name;
            if (!Regex.IsMatch(name, @"\A[A-Za-z]:\\.") || name.Length > 32760)
                throw new ArgumentException("请指定本地专用目录或清单文件。");
            foreach (string part in name.Substring(3).Split('\\')) Part(part);
            uint drive = GetDriveType(name.Substring(0, 3));
            if (drive != 2 && drive != 3 && drive != 5 && drive != 6)
                throw new ArgumentException("仅支持可访问的本地盘。");
            return name;
        }

        internal static void Separate(string root, string inventory)
        {
            if (String.Equals(root, inventory, StringComparison.OrdinalIgnoreCase) ||
                inventory.StartsWith(root + "\\", StringComparison.OrdinalIgnoreCase) ||
                root.StartsWith(inventory + "\\", StringComparison.OrdinalIgnoreCase))
                throw new ArgumentException("请从待验目录之外读取独立保存的分块清单。");
        }

        private static SafeFileHandle OpenComponent(string name, bool directory)
        {
            // OPEN_REPARSE_POINT inspects a junction or symlink itself, not its target.
            SafeFileHandle handle = CreateFile(name, directory ? 0 : GenericRead,
                directory ? FileShare.ReadWrite : FileShare.Read, IntPtr.Zero, OpenExisting,
                OpenReparsePoint | BackupSemantics, IntPtr.Zero);
            if (handle.IsInvalid)
            {
                int error = Marshal.GetLastWin32Error();
                handle.Dispose();
                throw new Win32Exception(error);
            }
            try
            {
                HandleInfo info;
                if (!GetFileInformationByHandle(handle, out info))
                    throw new Win32Exception(Marshal.GetLastWin32Error());
                if ((info.Attributes & (FileAttributes.ReparsePoint | FileAttributes.Device)) != 0)
                    throw new ArgumentException("拒绝链接、重解析点或设备。");
                if (((info.Attributes & FileAttributes.Directory) != 0) != directory)
                    throw new ArgumentException("路径中的文件和目录类型冲突。");
                if (!directory && info.Links != 1)
                    throw new ArgumentException("拒绝硬链接或链接数未知的文件。");

                // Disallow 8.3 aliases and other redirects, including a substituted drive.
                StringBuilder actual = new StringBuilder(name.Length + 2);
                uint length = GetFinalPathNameByHandle(handle, actual, (uint)actual.Capacity, 0);
                if (length == 0) throw new Win32Exception(Marshal.GetLastWin32Error());
                if (length != name.Length || !String.Equals(actual.ToString(), name, StringComparison.OrdinalIgnoreCase))
                    throw new ArgumentException("拒绝别名或被重定向的路径。");
                return handle;
            }
            catch
            {
                handle.Dispose();
                throw;
            }
        }

        private static SafeFileHandle Open(string path, bool directory)
        {
            if (path.Length > 32760) throw new ArgumentException("路径过长。");
            string name = @"\\?\" + path.Substring(0, 2);
            string[] parts = path.Substring(3).Split('\\');
            List<SafeFileHandle> parents = new List<SafeFileHandle>();
            try
            {
                // Keep each checked ancestor open without delete sharing until the leaf is open.
                for (int i = 0; i < parts.Length - 1; ++i)
                {
                    name += "\\" + parts[i];
                    parents.Add(OpenComponent(name, true));
                }
                return OpenComponent(name + "\\" + parts[parts.Length - 1], directory);
            }
            finally
            {
                foreach (SafeFileHandle parent in parents) parent.Dispose();
            }
        }

        internal static void CheckDirectory(string path)
        {
            using (Open(path, true)) { }
        }

        // Keep the checked directory pinned while listing its immediate children.
        // Callers must only enter approved subdirectories, never recurse by wildcard.
        internal static IDisposable HoldDirectory(string path)
        {
            return Open(path, true);
        }

        internal static FileStream Read(string path)
        {
            SafeFileHandle handle = Open(path, false);
            try { return new FileStream(handle, FileAccess.Read, 65536, false); }
            catch { handle.Dispose(); throw; }
        }
    }
}
