using System;
using System.Collections.Generic;
using System.Text;
using System.Web.Script.Serialization;
using KnowledgeEmber.Verify;

namespace KnowledgeEmber.Recover
{
    internal static class Program
    {
        private const string Usage =
            "用法  KE-Recover.exe \"第一份目录\" \"第二份目录\" \"全新目标目录\" \"分块清单\" --sha256 64位可信摘要 [--json]";

        private static string Ask(string question)
        {
            Console.WriteLine(question);
            string value = Console.ReadLine();
            if (value == null) throw new ArgumentException("输入结束，已取消。");
            value = value.Trim();
            if (value.Length >= 2 && value[0] == '"' && value[value.Length - 1] == '"')
                value = value.Substring(1, value.Length - 2);
            return value;
        }

        private static string[] Prompt()
        {
            Console.WriteLine("智识火种 · 双副本离线恢复");
            Console.WriteLine("请使用同一版本的两份副本。恢复期间勿拔盘或修改目录。");
            Console.WriteLine("两份来源只读。请预留完整副本的空间，预先建好目标的上层目录。");
            string first = Ask("1. 第一份来源目录，可拖入文件夹。");
            string second = Ask("2. 第二份独立来源目录。");
            string target = Ask("3. 全新目标目录，必须尚不存在。");
            string inventory = Ask("4. 两份来源之外的分块清单文件。");
            string pin = Ask("5. 另存的分块清单 SHA-256，共 64 位。请核对可信记录。");
            return new[] { first, second, target, inventory, "--sha256", pin };
        }

        private static int Main(string[] args)
        {
            bool interactive = args.Length == 0;
            if (Console.IsOutputRedirected || Console.IsErrorRedirected)
                Console.OutputEncoding = new UTF8Encoding(false);
            if (Console.IsInputRedirected) Console.InputEncoding = new UTF8Encoding(false, true);
            if (args.Length == 1 && (args[0] == "--help" || args[0] == "/?"))
            {
                Console.WriteLine(Usage);
                Console.WriteLine("无参数进入中文交互。只读来源，复读通过后才发布。退出码 0 成功，1 内容损坏，2 无法完成。");
                return 0;
            }
            var values = new List<string>(args);
            bool json = values.Remove("--json");
            var recovery = new Recovery(json);
            int code = 0;
            string error = null, target = null, pin = null;
            try
            {
                string[] input = interactive ? Prompt() : values.ToArray();
                if (input.Length != 6 || input[4] != "--sha256" || values.Contains("--json"))
                    throw new ArgumentException(Usage);
                byte[] expected = Digest.Parse(input[5]);
                pin = input[5].ToLowerInvariant();
                target = SafePath.Local(input[2], true);
                recovery.Run(SafePath.Local(input[0], true), SafePath.Local(input[1], true),
                    target, SafePath.Local(input[3], false), expected);
            }
            catch (Exception failure)
            {
                code = failure is Damage ? 1 : 2;
                error = failure.Message;
            }
            if (json)
            {
                Console.WriteLine(new JavaScriptSerializer().Serialize(new
                {
                    ok = code == 0, exit_code = code, target, manifest_sha256 = pin,
                    files = recovery.Files, bytes = recovery.Bytes, files_verified = recovery.Verified,
                    chunks_from_second = recovery.DonorBlocks, bytes_from_second = recovery.DonorBytes,
                    error, path = recovery.CurrentFile, chunk = recovery.CurrentBlock < 0 ? (int?)null : recovery.CurrentBlock,
                    incomplete_directory = recovery.Incomplete
                }));
            }
            else if (code == 0)
            {
                Console.WriteLine("恢复并复读通过  {0} 项，共 {1} 字节。第二份提供 {2} 块，{3} 字节。",
                    recovery.Verified, recovery.Bytes, recovery.DonorBlocks, recovery.DonorBytes);
                Console.WriteLine("新副本  " + target);
                Console.WriteLine("请保留两份原件。重新连接目标介质后，用独立的 KE-Verify.exe 做全量验盘。");
            }
            else
            {
                Console.Error.WriteLine("未完成恢复。{0}", error);
                if (recovery.CurrentFile != null) Console.Error.WriteLine("文件  " + recovery.CurrentFile);
                if (recovery.CurrentBlock >= 0) Console.Error.WriteLine("块 {0}，起始字节 {1}", recovery.CurrentBlock,
                    (long)recovery.CurrentBlock * Inventory.ChunkBytes);
                if (recovery.Incomplete != null)
                    Console.Error.WriteLine("以下临时目录未发布，请勿使用其中的文件。{0}", recovery.Incomplete);
            }
            if (interactive && !Console.IsInputRedirected)
            {
                Console.WriteLine("按回车键关闭。");
                Console.ReadLine();
            }
            return code;
        }
    }
}
