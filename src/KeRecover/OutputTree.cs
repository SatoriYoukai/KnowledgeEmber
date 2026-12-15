using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;
using KnowledgeEmber.Verify;

namespace KnowledgeEmber.Recover
{
    // Only this class writes. The stage is a new sibling of the requested destination.
    // No replace, merge, recursive cleanup, fall-back copy or write to a source.
    internal sealed class OutputTree : IDisposable
    {
        private const uint OpenExisting = 3, CreateNew = 1, GenericWrite = 0x40000000;
        private const uint OpenReparsePoint = 0x00200000, BackupSemantics = 0x02000000;
        private const uint WriteThrough = 8, InvalidAttributes = 0xffffffff;
        private const int NotFound = 2, AlreadyExists = 183, NoMoreFiles = 18;
        private readonly string destination;
        private readonly List<SafeFileHandle> parents = new List<SafeFileHandle>();
        private SafeFileHandle stageLock;
        private int createdDirectories;
        internal readonly string Stage;
        internal bool Incomplete { get; private set; }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool CreateDirectory(string path, IntPtr security);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern SafeFileHandle CreateFile(string path, uint access, FileShare share,
            IntPtr security, uint disposition, uint flags, IntPtr template);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern uint GetFileAttributes(string path);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool MoveFileEx(string from, string to, uint flags);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool GetDiskFreeSpaceEx(string path, out ulong available, IntPtr total, IntPtr free);

        // Use native Unicode paths on .NET Framework, including paths beyond MAX_PATH.
        private static string Native(string name)
        {
            if (name.Length > 32760) throw new ArgumentException("输出路径过长。");
            return @"\\?\" + name;
        }

        private static SafeFileHandle PinFolder(string folder, bool inStage)
        {
            SafeFileHandle handle = CreateFile(Native(folder), 0,
                inStage ? FileShare.Read : FileShare.ReadWrite, IntPtr.Zero,
                OpenExisting, BackupSemantics | OpenReparsePoint, IntPtr.Zero);
            if (handle.IsInvalid)
            {
                int code = Marshal.GetLastWin32Error();
                handle.Dispose();
                throw new Win32Exception(code);
            }
            try
            {
                // Check the full name while the component is held without delete sharing.
                SafePath.CheckDirectory(folder);
                return handle;
            }
            catch { handle.Dispose(); throw; }
        }

        // Local() already rejected a drive root, device prefix, traversal and reserved names.
        internal OutputTree(string target)
        {
            destination = target;
            int split = target.LastIndexOf('\\');
            Stage = target.Substring(0, split + 1) + ".ke-recovery-" + Guid.NewGuid().ToString("N");
            try
            {
                if (split == 2) SafePath.CheckDirectory(target.Substring(0, 3));
                for (int i = target.IndexOf('\\', 3); i >= 0; i = target.IndexOf('\\', i + 1))
                    parents.Add(PinFolder(target.Substring(0, i), false));
                RequireNew();
            }
            catch { Dispose(); throw; }
        }

        private void RequireNew()
        {
            if (GetFileAttributes(Native(destination)) != InvalidAttributes)
                throw new ArgumentException("目标已存在，请指定尚不存在的新目录。");
            int code = Marshal.GetLastWin32Error();
            if (code != NotFound) throw new Win32Exception(code);
        }

        internal void Begin(long bytes)
        {
            ulong available;
            string parent = destination.Substring(0, destination.LastIndexOf('\\') + 1);
            if (!GetDiskFreeSpaceEx(Native(parent), out available, IntPtr.Zero, IntPtr.Zero))
                throw new Win32Exception(Marshal.GetLastWin32Error());
            if (available < (ulong)bytes)
                throw new IOException(String.Format("目标可用空间不足。至少需要 {0} 字节，可用 {1} 字节。", bytes, available));
            if (!CreateDirectory(Native(Stage), IntPtr.Zero))
                throw new Win32Exception(Marshal.GetLastWin32Error());
            Incomplete = true;
            stageLock = PinFolder(Stage, true);
        }

        internal void Write(string relative, Action<FileStream> populate)
        {
            string[] parts = relative.Split('/');
            string folder = Stage;
            var guards = new List<SafeFileHandle>();
            try
            {
                for (int i = 0; i < parts.Length - 1; ++i)
                {
                    folder += "\\" + parts[i];
                    if (CreateDirectory(Native(folder), IntPtr.Zero)) createdDirectories++;
                    else
                    {
                        int code = Marshal.GetLastWin32Error();
                        if (code != AlreadyExists) throw new Win32Exception(code);
                    }
                    guards.Add(PinFolder(folder, true));
                }
                string file = folder + "\\" + parts[parts.Length - 1];
                using (SafeFileHandle handle = CreateFile(Native(file), GenericWrite, FileShare.None,
                    IntPtr.Zero, CreateNew, OpenReparsePoint, IntPtr.Zero))
                {
                    if (handle.IsInvalid) throw new Win32Exception(Marshal.GetLastWin32Error());
                    using (var stream = new FileStream(handle, FileAccess.Write, 65536, false))
                    {
                        populate(stream);
                        stream.Flush(true);
                    }
                }
            }
            finally { foreach (SafeFileHandle guard in guards) guard.Dispose(); }
        }

        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        private struct FindData
        {
            public FileAttributes Attributes;
            public System.Runtime.InteropServices.ComTypes.FILETIME Creation, Access, Write;
            public uint LengthHigh, LengthLow, Reserved0, Reserved1;
            [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)] public string Name;
            [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 14)] public string Alternate;
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern IntPtr FindFirstFile(string pattern, out FindData item);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool FindNextFile(IntPtr search, out FindData item);
        [DllImport("kernel32.dll")]
        private static extern bool FindClose(IntPtr search);

        // Every expected file was separately opened and rehashed. Reject anything extra,
        // including unexpected empty folders, before exposing the completed name.
        private void CheckCounts(int expectedFiles)
        {
            var queue = new Stack<string>();
            queue.Push(Stage);
            int files = 0, directories = 0;
            while (queue.Count > 0)
            {
                string folder = queue.Pop();
                SafePath.CheckDirectory(folder);
                FindData item;
                IntPtr search = FindFirstFile(Native(folder + "\\*"), out item);
                if (search == new IntPtr(-1)) throw new Win32Exception(Marshal.GetLastWin32Error());
                try
                {
                    do
                    {
                        if (item.Name == "." || item.Name == "..") continue;
                        if ((item.Attributes & (FileAttributes.Device | FileAttributes.ReparsePoint)) != 0)
                            throw new ArgumentException("恢复目录内出现链接或设备。");
                        if ((item.Attributes & FileAttributes.Directory) != 0)
                        {
                            directories++;
                            queue.Push(folder + "\\" + item.Name);
                        }
                        else files++;
                    } while (FindNextFile(search, out item));
                    int code = Marshal.GetLastWin32Error();
                    if (code != NoMoreFiles) throw new Win32Exception(code);
                }
                finally { FindClose(search); }
            }
            if (files != expectedFiles || directories != createdDirectories)
                throw new InvalidDataException("恢复目录含额外或缺失的文件或目录。");
        }

        internal void Publish(int files)
        {
            CheckCounts(files);
            RequireNew();
            stageLock.Dispose();
            // Both paths are on the same filesystem. MoveFileEx without REPLACE_EXISTING
            // fails even if another process creates the destination after RequireNew().
            if (!MoveFileEx(Native(Stage), Native(destination), WriteThrough))
                throw new Win32Exception(Marshal.GetLastWin32Error());
            Incomplete = false;
        }

        public void Dispose()
        {
            if (stageLock != null) stageLock.Dispose();
            foreach (SafeFileHandle guard in parents) guard.Dispose();
        }
    }
}
