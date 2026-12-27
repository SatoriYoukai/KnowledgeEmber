using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using Microsoft.Win32.SafeHandles;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace KnowledgeEmber
{
    internal static class LauncherTests
    {
        private static int assertions;
        private static readonly HostMemory Host = new HostMemory(32768, 8192);

        private static LaunchProfile Choose(string root, bool cpuOnly, string model = "auto",
            string backend = "auto", bool enableVision = true, bool coding = false)
        {
            return Bundle.Choose(root, cpuOnly, model, backend, enableVision, coding, Host);
        }

        [STAThread]
        private static int Main(string[] args)
        {
            if (args.Contains("--offline"))
            {
                Console.WriteLine("mock runner has started");
                Console.WriteLine("inherited model option " + Environment.GetEnvironmentVariable("LLAMA_ARG_MODEL"));
                File.WriteAllText(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "mock.pid"),
                    Process.GetCurrentProcess().Id.ToString());
                if (File.Exists(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "mock-ready")))
                    return RunHealthyMock(args);
                Thread.Sleep(Timeout.Infinite);
                return 0;
            }

            try
            {
                string root = Path.Combine(Path.GetTempPath(), "KE-launcher-tests",
                    "中文 路径 " + Guid.NewGuid().ToString("N"));
                Directory.CreateDirectory(root);
                Seed(root, "runtimes/windows-x64-cpu/llama-server.exe");
                Seed(root, "runtimes/windows-x64-cuda/llama-server.exe");
                Seed(root, "models/spark-1.7b.gguf");
                Seed(root, "models/spark-4b.gguf");
                Seed(root, "models/qwen-9b.gguf");
                Seed(root, "models/qwen-9b-mmproj.gguf");

                LaunchProfile vision = Choose(root, false, "9b", "cuda", true);
                Assert(vision.Cuda && vision.Context == 8192 && vision.GpuLayers == 12 && vision.QuantizedKvCache &&
                    vision.EffectiveConfig.ContextSize == 8192 && vision.EffectiveConfig.KvQuant == "q8_0",
                    "manual 9B uses consumer 8192 context with unified EffectiveRuntimeConfig and Q8 KV protection");
                string visionArgs = ServerRun.BuildArguments(vision, 54321);
                Assert(visionArgs.Contains("--ctx-size 8192 -np 1 -ngl 12"), "consumer 8192 single-slot context");
                Assert(visionArgs.Contains("-ctk q8_0 -ctv q8_0"), "consumer 9B enables Q8 KV cache by default");
                Assert(visionArgs.Contains("--no-mmproj-offload"), "vision projector remains on CPU");
                Assert(visionArgs.Contains("--host 127.0.0.1 --port 54321"), "loopback address");
                Assert(visionArgs.Contains("\"" + vision.Model + "\""), "Chinese and spaced model path is quoted");

                LaunchProfile fourB = Choose(root, false, "4b", "cpu", false);
                string fourBArgs = ServerRun.BuildArguments(fourB, 54321);
                Assert(fourB.Context == 8192 && fourB.QuantizedKvCache &&
                    fourBArgs.Contains("--ctx-size 8192") && fourBArgs.Contains("-ctk q8_0 -ctv q8_0"),
                    "consumer 4B defaults to --ctx-size 8192 and Q8 KV cache protection");

                using (var tools = new ToolServices(root))
                {
                    const string endpoint = "http://127.0.0.1:54321/";
                    tools.SetModelBinding(vision.EffectiveConfig.WithEndpoint(endpoint));
                    Assert(tools.CurrentModel.ModelId == vision.Descriptor.Id && tools.CurrentModel.Generation == 1,
                        "launcher publishes the selected 9B identity");
                    tools.SetModelBinding(fourB.EffectiveConfig.WithEndpoint(endpoint));
                    Assert(tools.CurrentModel.ModelId == fourB.Descriptor.Id && tools.CurrentModel.Generation == 2 &&
                        tools.CurrentModel.Endpoint == endpoint, "a 4B switch at the same address changes the generation");
                    tools.SetModelBinding(null);
                    Assert(tools.CurrentModel.ModelId == null && tools.CurrentModel.Generation == 3,
                        "revoking a model clears its identity and advances the generation");
                }

                LaunchProfile text = Choose(root, false, "9b", "cpu", false);
                Assert(!text.Cuda && text.Projector == null, "manual text mode");
                Assert(!ServerRun.BuildArguments(text, 54321).Contains("--mmproj") &&
                    ServerRun.BuildArguments(text, 54321).Contains("--no-mmproj"),
                    "text mode disables auto-discovery of unvalidated projectors");
                LaunchProfile fallback = Choose(root, true, "27b", "cuda", true);
                Assert(!fallback.Cuda && fallback.Model.EndsWith("spark-1.7b.gguf") && fallback.Projector == null,
                    "CPU fallback ignores advanced model, backend and image choices");
                Assert(ServerRun.BuildArguments(fallback, 54321).Contains("-ngl 0 --reasoning off"),
                    "CPU fallback disables GPU and Spark reasoning");

                LaunchProfile codingCpu = Choose(root, true, "auto", "auto", true, true);
                Assert(codingCpu.CodingMode && codingCpu.Context == 16384 && codingCpu.EffectiveConfig.ContextSize == 16384,
                    "coding mode enlarges CPU context window in unified config");
                string codingCpuArgs = ServerRun.BuildArguments(codingCpu, 54321);
                Assert(codingCpuArgs.Contains("--ctx-size 16384") && codingCpuArgs.Contains("-ctk q8_0 -ctv q8_0"),
                    "coding mode enables quantized KV cache");

                Expect<FileNotFoundException>(() => Choose(root, false, "27b", "cpu", false),
                    "missing model fails explicitly");
                Expect<ArgumentException>(() => Choose(root, false, "9b", "invalid", false),
                    "unknown backend is rejected");

                string missingProjectorRoot = Path.Combine(root, "missing-projector");
                Seed(missingProjectorRoot, "runtimes/windows-x64-cpu/llama-server.exe");
                Seed(missingProjectorRoot, "models/qwen-9b.gguf");
                Expect<FileNotFoundException>(() => Choose(missingProjectorRoot, false, "9b", "cpu", true),
                    "missing selected projector fails explicitly");

                CheckRuntimeReceipts(Path.Combine(root, "runtime-admission"));
                CheckModelLocks(root);
                CheckQwen4(root);
                CheckQwen35Single35bIsolation(Path.Combine(root, "qwen35-single-35b"));
                CheckMultiModelDiscoveryAndIndependentSelection(Path.Combine(root, "multi-model-disk"));
                CheckV03ManifestLayout(Path.Combine(root, "v03-manifest-layout"));
                CheckEffectiveConfigAndServerStopTimeout(Path.Combine(root, "stop-timeout"));
                CheckRuntimeManifest(Path.Combine(root, "runtime-manifest"));
                CheckLiveModelBinding(Path.Combine(root, "live-model-binding"));
                CheckCloseWhileLoading(Path.Combine(root, "close-during-load"));
                CheckCloseWhileStopping(Path.Combine(root, "close-during-stop"));
                Console.WriteLine("PASS " + assertions + " launcher assertions");
                Console.WriteLine("Evidence " + root);
                return 0;
            }
            catch (Exception error)
            {
                Console.Error.WriteLine(error);
                return 1;
            }
        }

        private static string Fingerprint(string path, bool uppercase = false)
        {
            using (var stream = File.OpenRead(path))
            using (var hash = SHA256.Create())
            {
                string digest = BitConverter.ToString(hash.ComputeHash(stream)).Replace("-", "");
                return "\"bytes\":" + stream.Length + ",\"sha256\":\"" +
                    (uppercase ? digest : digest.ToLowerInvariant()) + "\"";
            }
        }

        private static void SeedRegisteredRuntime(string root, string path, int build = 13267,
            string receipt = "runtime-version.json")
        {
            Seed(root, path);
            string exe = Path.Combine(root, path);
            string folder = Path.GetDirectoryName(exe);
            Seed(folder, "llama.dll");
            File.WriteAllText(Path.Combine(folder, receipt), "{\"build\":" + build + "," +
                Fingerprint(exe) + ",\"companion_files\":[{\"path\":\"llama.dll\"," +
                Fingerprint(Path.Combine(folder, "llama.dll")) + "}]}");
        }

        // Non-running PE32+ test image: 512-byte headers and one 512-byte .data section.
        private static byte[] MinimalPe(ushort machine = 0x8664, ushort magic = 0x020B, ushort optionalSize = 240)
        {
            var bytes = new byte[1024];
            using (var writer = new BinaryWriter(new MemoryStream(bytes)))
            {
                writer.Write((ushort)0x5A4D);
                writer.BaseStream.Position = 0x3C;
                writer.Write(64);
                writer.Write(0x00004550);
                writer.Write(machine);
                bool legacy = optionalSize == 2 || optionalSize == 40;
                writer.Write((ushort)(legacy ? 0 : 1));
                writer.BaseStream.Position = 84;
                writer.Write(optionalSize);
                writer.Write((ushort)(legacy ? 0 : 0x22));
                writer.Write(magic);
                if (legacy) return bytes;
                writer.BaseStream.Position = 88 + 8;
                writer.Write(512);
                writer.BaseStream.Position = 88 + 24;
                writer.Write(0x140000000L);
                writer.Write(4096);
                writer.Write(512);
                writer.Write((ushort)6);
                writer.BaseStream.Position = 88 + 48;
                writer.Write((ushort)6);
                writer.BaseStream.Position = 88 + 56;
                writer.Write(8192);
                writer.Write(512);
                writer.BaseStream.Position = 88 + 68;
                writer.Write((ushort)3);
                writer.BaseStream.Position = 88 + 108;
                int table = 88 + (optionalSize == 112 ? 112 : 240);
                writer.Write(optionalSize == 112 ? 0 : 16);
                writer.BaseStream.Position = table;
                writer.Write(Encoding.ASCII.GetBytes(".data"));
                writer.BaseStream.Position = table + 8;
                writer.Write(512);
                writer.Write(4096);
                writer.Write(512);
                writer.Write(512);
                writer.BaseStream.Position = table + 36;
                writer.Write(0xC0000040u);
            }
            return bytes;
        }

        private static void CheckPeHeaders(string folder, string exe, string receipt, string companions)
        {
            // Refresh the receipt for each fixture. Rejection must come from
            // PE structure, not an outdated length or fingerprint.
            Func<byte[], int> inspect = bytes =>
            {
                File.WriteAllBytes(exe, bytes);
                File.WriteAllText(receipt, "{\"build\":13267," + Fingerprint(exe) + companions);
                return Bundle.InferLlamaBuild(folder);
            };
            Assert(inspect(MinimalPe()) == 13267 && inspect(MinimalPe(0xAA64)) == 13267 &&
                inspect(MinimalPe(optionalSize: 112)) == 13267,
                "x64 and ARM64 PE32+ accepted with raw data ending at EOF");
            Func<int, uint, byte[]> change = (offset, value) =>
            {
                byte[] bytes = MinimalPe();
                BitConverter.GetBytes(value).CopyTo(bytes, offset);
                return bytes;
            };
            byte[] badSecond = change(70, 2);
            badSecond[328 + 40 + 16] = 1;
            badSecond[328 + 40 + 21] = 4;  // Second section starts at EOF
            var mz = new byte[128];
            mz[0] = (byte)'M';
            mz[1] = (byte)'Z';
            byte[] overflow = MinimalPe(), insideDos = MinimalPe(), signature = MinimalPe(), dos = MinimalPe();
            for (int i = 60; i < 64; i++) overflow[i] = 0xFF;
            insideDos[60] = 63;
            signature[67] = 1;
            dos[0] = 0;
            int index = 0;
            foreach (var bad in new[] { mz.Take(64).ToArray(), mz, dos, overflow, insideDos, signature,
                MinimalPe().Take(63).ToArray(), MinimalPe().Take(89).ToArray(), MinimalPe().Take(127).ToArray(),
                MinimalPe(0x014C), MinimalPe(magic: 0x010B), MinimalPe(optionalSize: 1),
                MinimalPe(optionalSize: 2).Take(90).ToArray(),
                MinimalPe(optionalSize: 40).Take(128).ToArray(),
                MinimalPe(0xAA64, optionalSize: 40).Take(128).ToArray(),
                MinimalPe(optionalSize: 111), MinimalPe(optionalSize: 239), MinimalPe(optionalSize: 65535),
                change(70, 0), change(70, 6), change(88 + 108, 17),
                change(88 + 32, 256), change(88 + 36, 256), change(88 + 36, 768),
                change(88 + 60, 367), change(88 + 60, 1025), MinimalPe().Take(1023).ToArray(),
                change(328 + 16, UInt32.MaxValue), change(328 + 20, UInt32.MaxValue), badSecond })
                Assert(inspect(bad) == 0, "invalid PE rejected with matching receipt " + (++index));
        }

        private static void CheckRuntimeReceipts(string root)
        {
            const string runner = "runtimes/qwen4-windows-x64-cpu/llama-server.exe";
            const string model = "qwen4-35b-a3b-ud-q4km";
            Seed(root, "models/addon-35b/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf");
            Seed(root, "models/addon-35b/Qwen4-35B-A3B-UD-Q4_K_M-00002-of-00002.gguf");
            string exe = Path.Combine(root, runner);
            string folder = Path.GetDirectoryName(exe);
            string receipt = Path.Combine(folder, "runtime-version.json");
            Action select = () => Choose(root, false, model, "cpu", false);
            Seed(root, runner);
            Expect<FileNotFoundException>(select, "directory name and a real PE without a receipt are insufficient");
            SeedRegisteredRuntime(root, runner);
            string registered = File.ReadAllText(receipt);
            string dll = Path.Combine(folder, "llama.dll");
            File.WriteAllBytes(exe, new byte[] { 1 });
            Expect<FileNotFoundException>(select, "a one-byte launcher cannot pass with a valid receipt");
            File.WriteAllBytes(exe, new byte[128]);
            Expect<FileNotFoundException>(select, "a missing MZ header disqualifies a launcher");
            Seed(root, runner);
            string main = Fingerprint(exe);
            string header = "{\"build\":13267," + main;
            string companion = "{\"path\":\"llama.dll\"," + Fingerprint(dll) + "}";
            string list = ",\"companion_files\":[" + companion + "]}";
            CheckPeHeaders(folder, exe, receipt, list);
            Seed(root, runner);
            string legacyList = list.Replace("companion_files", "runtime_files");
            File.WriteAllText(receipt, "{\"build\":13267," + main.Split(',')[0] + list);
            Expect<FileNotFoundException>(select, "main SHA-256 required even with correct length and DLL list");
            File.WriteAllText(receipt, "{\"build\":13267," + main.Split(',')[1] + list);
            Expect<FileNotFoundException>(select, "main length required even with correct SHA-256 and DLL list");
            File.WriteAllText(receipt, header + "}");
            Expect<FileNotFoundException>(select, "a valid server receipt without a companion list is insufficient");
            File.WriteAllText(receipt, header + legacyList);
            Expect<FileNotFoundException>(select, "runtime_files alone cannot replace mandatory companion_files");
            File.WriteAllText(receipt, "{\"build\":13267,\"bytes\":0," + main.Split(',')[1] + list);
            Expect<FileNotFoundException>(select, "zero main executable bytes rejected");
            File.WriteAllText(receipt, "{\"build\":13267," + Fingerprint(exe, true) + list);
            Expect<FileNotFoundException>(select, "uppercase main SHA-256 rejected even when the digest matches");
            File.WriteAllText(receipt, header + list.Replace(Fingerprint(dll), Fingerprint(dll, true)));
            Expect<FileNotFoundException>(select, "uppercase companion SHA-256 rejected even when the digest matches");
            File.WriteAllBytes(dll, new byte[0]);
            File.WriteAllText(receipt, header + ",\"companion_files\":[{\"path\":\"llama.dll\"," + Fingerprint(dll) + "}]}");
            Expect<FileNotFoundException>(select, "zero companion bytes rejected even with the correct empty digest");
            Seed(folder, "llama.dll");
            File.WriteAllText(receipt, registered.Replace("\"build\":13267", "\"build\":13266"));
            Expect<FileNotFoundException>(select, "build below b13267 rejected even with valid fingerprints");
            int count = 0;
            foreach (string invalid in new[] { "", "[]", "{bad", "{\"build\":13267", "{build:13267}",
                "{\"build\":13267}", header + ",\"companion_files\":[]}",
                registered.Replace(":13267,", ":\"13267\","), registered.Replace(":13267,", ":13267.0,"),
                registered.Replace("\"build\"", "'build'"),
                registered.Replace("\"build\"", "build"), registered + "garbage",
                header + ",\"version\":\"b12211\"" + list, header + ",\"llama_build\":13266" + list,
                header + ",\"build\":13267" + list, registered.Replace("\"path\"", "\"path\":\"llama.dll\",\"path\""),
                registered.Replace("\"path\"", "\"p\\u0061th\":\"llama.dll\",\"path\""),
                registered.Replace("\"path\"", "'path'"), registered.Replace("\"path\"", "path"),
                registered.Replace("\"path\"", "\"bytes\":1024,\"path\""),
                registered.Replace(main, "\"bytes\":1," + main.Split(',')[1]),
                registered.Replace(main, main.Split(',')[0] + ",\"sha256\":\"" + new string('f', 64) + "\""),
                registered.Replace(":1024,", ":-1,"), registered.Replace(":1024,", ":1024.0,"),
                registered.Replace(":1024,", ":\"1024\","), registered.Replace(":1024,", ":1025,"),
                registered.Replace(companion, "{\"path\":\"llama.dll\",\"bytes\":1024}"),
                registered.Replace(companion, "{\"path\":\"llama.dll\"," + Fingerprint(dll).Split(',')[1] + "}"),
                registered.Replace(companion, companion + "," + companion.Replace("llama.dll", "LLAMA.DLL")),
                header + ",\"companion_files\":[]" + legacyList,
                header + ",\"companion_files\":[" + companion.Replace("llama.dll", "other.dll") + "]" + legacyList,
                header + ",\"companion_files\":[{\"path\":\"llama-server.exe\"," + main + "}]}",
                registered.Replace(companion, companion + "," + companion.Replace("llama.dll", "llama-server.exe")) })
            {
                File.WriteAllText(receipt, invalid);
                Expect<FileNotFoundException>(select, "invalid, outdated or mismatched runtime receipt " + (++count));
            }
            // Keep the actual DLL registered and add an otherwise hash-correct record
            // so the invalid-path checks cannot pass merely due to an omitted binary.
            Seed(Path.GetDirectoryName(folder), "outside.dll");
            foreach (string path in new[] { "../outside.dll", "..\\\\outside.dll", "./llama.dll", "test/../llama.dll",
                "llama.dll.", "llama.dll ", "D:llama.dll", "/llama.dll", "\\\\llama.dll", "llama.dll:ignored",
                "llama\\u0000.dll", "llama\\u007f.dll", "llama\\n.dll" })
            {
                File.WriteAllText(receipt, registered.Replace(companion, companion + "," + companion.Replace("llama.dll", path)));
                Expect<FileNotFoundException>(select, "invalid companion path " + path);
            }
            File.WriteAllText(receipt, "{\"schema\":1,\"runtime\":\"llama.cpp\",\"build\":13267," + main +
                ",\"archive_sha256\":\"" + new string('a', 64) + "\"" + list);
            Assert(Bundle.InferLlamaBuild(folder) == 13267 &&
                Choose(root, false, model, "cpu", false).Runtime == Path.GetFullPath(exe),
                "ke_builder._version schema 1 with lowercase hashes and companion_files accepted for Qwen4");
            File.WriteAllText(receipt, header + ",\"companion_files\":[" + companion + "]" + legacyList);
            Assert(Bundle.InferLlamaBuild(folder) == 13267, "identical companion lists accepted");
            File.WriteAllText(receipt, header + ",\n \"version\": \"b13267\", \"archive_sha256\":\"" +
                new string('a', 64) + "\"" + list);
            Assert(Bundle.InferLlamaBuild(folder) == 13267, "matching version alias and archive metadata accepted");
            File.WriteAllText(receipt, registered.Replace(companion,
                companion + ",{\"path\":\"llama-server.exe\"," + main + "}"));
            Assert(Bundle.InferLlamaBuild(folder) == 13267, "listed server matches top-level identity");
            File.WriteAllText(receipt, registered);
            LaunchProfile valid = Choose(root, false, model, "cpu", false);
            Assert(Bundle.InferLlamaBuild(folder) == 13267, "main and companion byte counts and digests accepted");
            File.Delete(dll);
            Expect<FileNotFoundException>(select, "missing companion rejected");
            File.WriteAllBytes(dll, Enumerable.Repeat((byte)1, 1024).ToArray());
            Expect<InvalidDataException>(() => Bundle.RequireRuntime(valid), "same-length DLL tampering rejected before spawn");
            Seed(folder, "llama.dll");
            Seed(folder, "extra.DLL");
            Expect<FileNotFoundException>(select, "unregistered DLL rejected");
            File.Delete(Path.Combine(folder, "extra.DLL"));
            Seed(folder, "tools/helper.EXE");
            Expect<FileNotFoundException>(select, "unregistered nested EXE rejected");
            string helper = companion.Replace("llama.dll", "tools/helper.EXE");
            File.WriteAllText(receipt, registered.Replace(companion, companion + "," + helper));
            Expect<FileNotFoundException>(select, "additional nested EXE rejected even when registered");
            File.Delete(Path.Combine(folder, "tools", "helper.EXE"));
            Seed(folder, "tools/backend.DLL");
            string backend = companion.Replace("llama.dll", "tools/backend.DLL");
            File.WriteAllText(receipt, registered.Replace(companion, companion + "," + backend));
            Assert(Bundle.InferLlamaBuild(folder) == 13267, "fully verified nested DLL accepted");
            File.Delete(Path.Combine(folder, "tools", "backend.DLL"));
            File.WriteAllText(receipt, registered);
            using (var stream = File.Open(exe, FileMode.Open, FileAccess.ReadWrite))
            {
                stream.Position = stream.Length - 1;
                int last = stream.ReadByte();
                stream.Position--;
                stream.WriteByte((byte)(last ^ 1));
            }
            Expect<InvalidDataException>(() => Bundle.RequireRuntime(valid), "same-length server tampering rejected before spawn");
            Seed(root, runner);
            string second = Path.Combine(folder, "llama-version.json");
            File.WriteAllText(second, registered.Replace(":13267,", ":14000,"));
            Expect<FileNotFoundException>(select, "multiple valid but contradictory receipts are rejected");
            File.Delete(second);
            File.WriteAllText(receipt, registered.Replace(":13267,", ":12211,"));
            Expect<InvalidDataException>(() => Bundle.RequireRuntime(valid), "changed receipt is rechecked before spawn");
            string tagged = "runtimes/windows-x64-llama-b15000-cpu/llama-server.exe";
            Seed(root, tagged);
            Expect<FileNotFoundException>(select, "numeric build tags in a directory name are not receipts");
            SeedRegisteredRuntime(root, "runtimes/windows-x64-cpu/llama-server.exe");
            Assert(Choose(root, false, model, "cpu", false).Runtime ==
                Path.GetFullPath(Path.Combine(root, "runtimes/windows-x64-cpu/llama-server.exe")),
                "upgraded generic CPU directory is accepted after executable and receipt checks");
            File.WriteAllText(Path.Combine(Path.GetDirectoryName(Path.Combine(root, tagged)), "runtime-receipt.json"),
                "{\"build\":15000}");
            Assert(!Choose(root, false, model, "cpu", false).Runtime.Contains("b15000"),
                "later build number without executable and library fingerprints is insufficient");
            SeedRegisteredRuntime(root, tagged, 15000, "runtime-receipt.json");
            Assert(Choose(root, false, model, "cpu", false).Runtime.Contains("b15000"),
                "a later compatible build with a strict runtime-receipt.json is accepted");

            string external = Path.Combine(root, "external");
            Seed(external, "helper.dll");
            string link = Path.Combine(folder, "linked");
            var createLink = new ProcessStartInfo(
                Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe"),
                "-NoProfile -NonInteractive -Command \"New-Item -ItemType Junction -Path $env:KE_LINK -Target $env:KE_TARGET -ErrorAction Stop | Out-Null\"")
            {
                UseShellExecute = false, CreateNoWindow = true
            };
            createLink.EnvironmentVariables["KE_LINK"] = link;
            createLink.EnvironmentVariables["KE_TARGET"] = external;
            using (Process child = Process.Start(createLink))
                Assert(child.WaitForExit(15000) && child.ExitCode == 0 &&
                    (File.GetAttributes(link) & FileAttributes.ReparsePoint) != 0, "runtime fixture has a junction");
            File.WriteAllText(receipt, registered.Replace(companion,
                companion + "," + companion.Replace("llama.dll", "linked/helper.dll")));
            Expect<InvalidDataException>(() => Bundle.RequireRuntime(valid),
                "an intermediate junction disqualifies even a hash-matching companion");
        }

        private static void CheckModelLocks(string root)
        {
            LaunchProfile standard = Choose(root, false, "9b", "cpu", true);
            Assert(standard.Descriptor.ExpectedBytes == 5680522464L &&
                standard.Descriptor.ExpectedProjectorBytes == 918166080L &&
                standard.Descriptor.FileProblem != null && standard.Descriptor.ProjectorProblem != null,
                "discovery marks size errors on both standard 9B and its projector");
            Bundle.CheckModelSizes(standard, p => p == standard.Model ? 5680522464L : 918166080L);
            Expect<InvalidDataException>(() => Bundle.CheckModelSizes(standard,
                p => p == standard.Model ? 5680522464L : 918166079L), "9B rejects a truncated projector");
            Expect<InvalidDataException>(() => ServerRun.Start(standard), "incomplete standard 9B rejected before spawn");
            LaunchProfile four = Choose(root, false, "4b", "cpu", false);
            Bundle.CheckModelSizes(four, p => 3543441312L);
            Expect<InvalidDataException>(() => Bundle.CheckModelSizes(four, p => 3543441313L),
                "Spark 4B rejects oversized weights");
            Expect<InvalidOperationException>(() => Bundle.Choose(root, true, "auto", "cpu", false,
                false, new HostMemory(1024, 0)), "low RAM still blocks an unsafe CPU launch");
            LaunchProfile small = Choose(root, true);
            Bundle.CheckModelSizes(small, Bundle.FileLength);
            Expect<InvalidDataException>(() => Bundle.CheckModelSizes(small, p => 1768720511L),
                "Spark 1.7B rejects a one-byte truncation");
        }

        private static void CheckQwen4(string root)
        {
            const string folder = "models/qwen4-35b-a3b/";
            const string first = folder + "Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf";
            const string second = folder + "Qwen4-35B-A3B-Q4_K_M-00002-of-00003.gguf";
            const string third = folder + "Qwen4-35B-A3B-Q4_K_M-00003-of-00003.gguf";
            const string projector = folder + "mmproj-Qwen4-35B-A3B-Q8_0.gguf";
            const string cpu = "runtimes/qwen4-windows-x64-cpu/llama-server.exe";
            const string cuda = "runtimes/qwen4-windows-x64-cuda/llama-server.exe";
            ExpectMissing(root, "cpu", false, first);
            Seed(root, first);
            ExpectMissing(root, "cpu", false, second);
            Seed(root, second);
            ExpectMissing(root, "cpu", false, third);
            File.WriteAllBytes(Path.Combine(root, third), new byte[0]);
            ExpectMissing(root, "cpu", false, third);
            Seed(root, third);

            // MAJOR-9: Qwen4 MUST refuse legacy b12211 (windows-x64-cpu / windows-x64-cuda) that lack the qwen4 pretokenizer!
            try
            {
                Choose(root, false, "35b", "cpu", false);
                throw new Exception("Qwen4 unexpectedly fell back to legacy b12211 windows-x64-cpu");
            }
            catch (FileNotFoundException compatErr)
            {
                Assert(compatErr.Message.Contains("Qwen4") && compatErr.Message.Contains("13267"),
                    "Qwen4 rejects legacy b12211 CPU runtime with clear >= b13267 diagnostic");
            }
            try
            {
                Choose(root, false, "35b", "cuda", false);
                throw new Exception("Qwen4 unexpectedly fell back to legacy b12211 windows-x64-cuda");
            }
            catch (FileNotFoundException compatErr)
            {
                Assert(compatErr.Message.Contains("Qwen4") && compatErr.Message.Contains("13267"),
                    "Qwen4 rejects legacy b12211 CUDA runtime with clear >= b13267 diagnostic");
            }

            // A generic directory qualifies with a complete registered runtime.
            string registeredRoot = Path.Combine(root, "registered-generic-b13267");
            SeedRegisteredRuntime(registeredRoot, "runtimes/windows-x64-llama/llama-server.exe");
            Seed(registeredRoot, "models/addon-35b/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf");
            Seed(registeredRoot, "models/addon-35b/Qwen4-35B-A3B-UD-Q4_K_M-00002-of-00002.gguf");
            LaunchProfile registered35 = Choose(registeredRoot, false, "qwen4-35b-a3b-ud-q4km", "cpu", false);
            Assert(registered35.Runtime.EndsWith(Path.Combine("windows-x64-llama", "llama-server.exe"), StringComparison.OrdinalIgnoreCase),
                "Qwen4 accepts explicitly registered >= b13267 runtime directory");

            // Unversioned generic directory without version metadata is rejected for Qwen4 but allowed for 9B.
            string unversionedRoot = Path.Combine(root, "unversioned-generic");
            Seed(unversionedRoot, "runtimes/windows-x64-llama/llama-server.exe");
            Seed(unversionedRoot, "models/qwen-9b.gguf");
            Seed(unversionedRoot, "models/addon-35b/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf");
            Seed(unversionedRoot, "models/addon-35b/Qwen4-35B-A3B-UD-Q4_K_M-00002-of-00002.gguf");
            LaunchProfile unified9b = Choose(unversionedRoot, false, "9b", "cpu", false);
            Assert(unified9b.Runtime.EndsWith(Path.Combine("windows-x64-llama", "llama-server.exe"), StringComparison.OrdinalIgnoreCase),
                "unversioned generic windows-x64-llama runtime remains usable for non-Qwen4 models");
            Expect<FileNotFoundException>(() => Choose(unversionedRoot, false, "qwen4-35b-a3b-ud-q4km", "cpu", false),
                "unversioned generic runtime without b13267 registration is rejected for Qwen4");

            // Legacy directories qualify only with a matching executable and receipt.
            SeedRegisteredRuntime(root, cpu);
            ExpectMissing(root, "cpu", true, projector);
            LaunchProfile text = Choose(root, false, "35b", "cpu", false);
            Assert(!text.Cuda && text.Runtime == Path.GetFullPath(Path.Combine(root, cpu)),
                "35B uses locked b13267 qwen4-windows-x64-cpu directory when present");
            Assert(text.Model == Path.GetFullPath(Path.Combine(root, first)) &&
                text.Projector == null && text.Label.Contains("addon-35b"), "35B text entry opens the first shard with addon-35b label");

            // Missing 35B shard provides clear addon-35b guidance.
            string missing35Root = Path.Combine(root, "missing-35b");
            Seed(missing35Root, "runtimes/windows-x64-llama-b13267-cpu/llama-server.exe");
            Seed(missing35Root, "models/qwen-9b.gguf");
            try
            {
                Choose(missing35Root, false, "35b", "cpu", false);
                throw new Exception("expected missing 35B addon error");
            }
            catch (FileNotFoundException addonErr)
            {
                Assert(addonErr.Message.Contains("addon-35b"), "missing 35B mentions addon-35b optional pack");
            }

            Assert(ServerRun.LogDirectory(text) == Path.Combine(root, "logs"),
                "nested shards keep logs out of the models tree");
            string args = ServerRun.BuildArguments(text, 54321);
            Assert(args.Contains("-m \"" + text.Model + "\"") && args.Contains("--offline") &&
                args.Contains("-ngl 0 --reasoning off") && !args.Contains("--mmproj") &&
                !args.Contains("00002-of-") && !args.Contains("00003-of-") &&
                args.Contains("-ctk q4_0 -ctv q4_0"),
                "35B text invocation is offline, CPU-only, passes quoted first shard and uses Q4 KV protection");

            SeedRegisteredRuntime(root, cuda);
            Seed(root, projector);
            LaunchProfile vision = Choose(root, false, "35b", "cuda", true);
            Assert(vision.Cuda && vision.Runtime == Path.GetFullPath(Path.Combine(root, cuda)) &&
                vision.Projector == Path.GetFullPath(Path.Combine(root, projector)), "35B CUDA and projector paths");
            args = ServerRun.BuildArguments(vision, 54321);
            Assert(args.Contains("--mmproj \"" + vision.Projector + "\" --no-mmproj-offload") &&
                args.Contains("-np 1") && args.Contains("--fit on") && !args.Contains("-ngl "),
                "35B leaves CUDA offload sizing to its own runner, with the projector on CPU");
            string cpuArgs = ServerRun.BuildArguments(text, 54321);
            Assert(cpuArgs.Contains("--no-mmproj") && cpuArgs.Contains("--load-mode mmap --lazy-mode on") &&
                cpuArgs.Contains("--no-repack") && cpuArgs.Contains("--no-warmup") && !cpuArgs.Contains("--fit on"),
                "35B text avoids a projector, full warmup and weight repacking");
            // Exercise 64-bit lengths without allocating or downloading any model weights.
            var sizes = new Dictionary<string, long> {
                { Path.GetFileName(first), 10948032L }, { Path.GetFileName(second), 27989660224L },
                { Path.GetFileName(third), 4897230240L }, { Path.GetFileName(projector), 614194208L }
            };
            int checkedCount = 0;
            Func<string, long> measure = path => { checkedCount++; return sizes[Path.GetFileName(path)]; };
            Bundle.CheckQwen4Sizes(text, measure);
            Assert(checkedCount == 3, "35B text requires all three exact sizes without the projector");
            checkedCount = 0;
            Bundle.CheckQwen4Sizes(vision, measure);
            Assert(checkedCount == 4, "35B vision also checks the exact length of the projector");
            foreach (string part in sizes.Keys.ToArray())
            {
                sizes[part]--;
                Expect<InvalidDataException>(() => Bundle.CheckQwen4Sizes(vision, measure),
                    "reject one-byte truncation of " + part);
                sizes[part]++;
            }
            Expect<InvalidDataException>(() => ServerRun.Start(text), "reject tiny nonempty 35B shards before spawn");
            Assert(Choose(root, false, "auto", "auto", true).Model != vision.Model,
                "automatic selection never picks the unbenchmarked 35B tier");
            Assert(Choose(root, true, "35b", "cuda", true).Model.EndsWith("spark-1.7b.gguf"),
                "CPU fallback stays on 1.7B after manual 35B selection");
            Seed(root, "models/qwen-27b.gguf");
            LaunchProfile old = Choose(root, false, "27b", "cpu", false);
            Assert(old.Model.EndsWith("qwen-27b.gguf") && !old.Runtime.Contains("qwen4-"),
                "legacy 27B remains available with its original runtime");
            Assert(!ServerRun.BuildArguments(old, 54321).Contains("--lazy-mode"),
                "legacy runners receive no 35B-MoE-only arguments");
        }

        private static void CheckQwen35Single35bIsolation(string root)
        {
            // MAJOR-8: Qwen3.5-35B single-file models must stay strictly separate from Qwen4:
            // text-only default even when enableVision=true, NEVER paired with Qwen4 Q8/F16 projectors,
            // NEVER mislabeled as Qwen4, and allowed on general llama.cpp runtimes.
            Seed(root, "runtimes/windows-x64-cpu/llama-server.exe");
            Seed(root, "models/addon-35b/Qwen3.5-35B-A3B-Q4_K_M.gguf");
            Seed(root, "models/addon-35b/Qwen3.5-35B-A3B-UD-IQ4_XS.gguf");
            // Plant decoy Qwen4 projectors in the same directory to verify zero false pairing!
            Seed(root, "models/addon-35b/mmproj-Qwen4-35B-A3B-Q8_0.gguf");
            Seed(root, "models/addon-35b/mmproj-Qwen4-35B-A3B-F16.gguf");

            LaunchProfile q35Q4 = Choose(root, false, "qwen35-35b-a3b-q4km", "cpu", true);
            Assert(q35Q4.Descriptor.Family == "Qwen3.5" && !q35Q4.Descriptor.IsQwen4 && !q35Q4.Descriptor.SupportsVision,
                "Qwen3.5-35B-A3B Q4_K_M descriptor is Qwen3.5 text-only, not Qwen4");
            Assert(q35Q4.Projector == null, "Qwen3.5-35B-A3B never pairs with decoy Qwen4 projectors even when enableVision=true");
            Assert(q35Q4.Label.Contains("Qwen3.5-35B") && !q35Q4.Label.Contains("Qwen4"),
                "Qwen3.5-35B-A3B label never falsely displays Qwen4");
            string q35Args = ServerRun.BuildArguments(q35Q4, 54321);
            Assert(q35Args.Contains("--no-mmproj") && !q35Args.Contains("--mmproj "),
                "Qwen3.5-35B-A3B launches cleanly in text-only mode");

            LaunchProfile q35Iq4 = Choose(root, false, "qwen35-35b-a3b-ud-iq4xs", "cpu", true);
            Assert(q35Iq4.Model.EndsWith("Qwen3.5-35B-A3B-UD-IQ4_XS.gguf") && q35Iq4.Projector == null &&
                !q35Iq4.Label.Contains("Qwen4"),
                "Qwen3.5-35B-A3B UD-IQ4_XS launches text-only without Qwen4 mislabeling");

            // Legacy "35b" slot also resolves cleanly to Qwen3.5 single-file when Qwen4 shards are absent.
            LaunchProfile viaSlot = Choose(root, false, "35b", "cpu", true);
            Assert(viaSlot.Model == q35Q4.Model && viaSlot.Projector == null && !viaSlot.Label.Contains("Qwen4"),
                "legacy 35b slot selects Qwen3.5-35B cleanly without searching for Qwen4 projector");

            // Exact byte size checks for Qwen3.5 single-file 35B models.
            Bundle.CheckModelSizes(q35Q4, p => 22016023168L);
            Expect<InvalidDataException>(() => Bundle.CheckModelSizes(q35Q4, p => 22016023167L),
                "Qwen3.5-35B Q4_K_M rejects 1-byte truncation");
            Bundle.CheckModelSizes(q35Iq4, p => 17486174848L);
            Expect<InvalidDataException>(() => Bundle.CheckModelSizes(q35Iq4, p => 17486174847L),
                "Qwen3.5-35B UD-IQ4_XS rejects 1-byte truncation");
        }

        private static void CheckMultiModelDiscoveryAndIndependentSelection(string root)
        {
            // MAJOR-10: When multiple 4B, 9B, and 35B models coexist on disk, every single model
            // must be discovered and independently selectable by asset ID and exposed in the UI dropdown.
            SeedRegisteredRuntime(root, "runtimes/windows-x64-llama-b13267-cpu/llama-server.exe");
            Seed(root, "models/spark-1.7b.gguf");
            Seed(root, "models/qwen35-4b-q4km.gguf");
            Seed(root, "models/qwen35-4b-mmproj-f16.gguf");
            Seed(root, "models/spark-4b.gguf");
            Seed(root, "models/gemma-4-e4b-it-q4km.gguf");
            Seed(root, "models/qwen-9b.gguf");
            Seed(root, "models/qwen-9b-mmproj.gguf");
            Seed(root, "models/qwen-9b-ud-q4kxl.gguf");
            Seed(root, "models/addon-35b/Qwen3.5-35B-A3B-Q4_K_M.gguf");
            Seed(root, "models/addon-35b/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf");
            Seed(root, "models/addon-35b/Qwen4-35B-A3B-UD-Q4_K_M-00002-of-00002.gguf");
            Seed(root, "models/addon-35b/mmproj-Qwen4-35B-A3B-F16.gguf");
            Seed(root, "models/qwen4-35b-a3b/Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf");
            Seed(root, "models/qwen4-35b-a3b/Qwen4-35B-A3B-Q4_K_M-00002-of-00003.gguf");
            Seed(root, "models/qwen4-35b-a3b/Qwen4-35B-A3B-Q4_K_M-00003-of-00003.gguf");
            Seed(root, "models/qwen4-35b-a3b/mmproj-Qwen4-35B-A3B-Q8_0.gguf");

            List<ModelDescriptor> discovered = Bundle.DiscoverModels(root);
            string[] expectedIds = new[]
            {
                "spark-x26-1.7b-q4km",
                "qwen35-4b-q4km",
                "spark-x26-4b-q4km",
                "gemma4-e4b-it-q4km",
                "qwen35-9b-q4km",
                "qwen35-9b-ud-q4kxl",
                "qwen35-35b-a3b-q4km",
                "qwen4-35b-a3b-ud-q4km",
                "qwen4-35b-a3b-q4km-legacy"
            };
            foreach (string id in expectedIds)
            {
                Assert(discovered.Any(d => d.Id == id), "DiscoverModels finds coexisting model " + id);
            }

            // Independently select Spark-4B and Gemma-4-E4B even though Qwen3.5-4B is also present.
            LaunchProfile pSpark4 = Choose(root, false, "spark-x26-4b-q4km", "cpu", true);
            Assert(pSpark4.Model.EndsWith("spark-4b.gguf") && pSpark4.Projector == null,
                "Spark-X2.6-4B independently selectable alongside Qwen3.5-4B");

            LaunchProfile pGemma4 = Choose(root, false, "gemma4-e4b-it-q4km", "cpu", true);
            Assert(pGemma4.Model.EndsWith("gemma-4-e4b-it-q4km.gguf") && pGemma4.Projector == null,
                "Gemma-4-E4B independently selectable alongside Qwen3.5-4B and Spark-4B");

            LaunchProfile p9bUd = Choose(root, false, "qwen35-9b-ud-q4kxl", "cpu", false);
            Assert(p9bUd.Model.EndsWith("qwen-9b-ud-q4kxl.gguf"),
                "Qwen3.5-9B UD-Q4_K_XL independently selectable alongside standard 9B");

            LaunchProfile udVision = Choose(root, false, "qwen35-9b-ud-q4kxl", "cpu", true);
            Assert(udVision.Projector == null && !udVision.Descriptor.SupportsVision &&
                ServerRun.BuildArguments(udVision, 54321).Contains("--no-mmproj"),
                "UD 9B never receives standard 9B's mmproj, including runner auto-discovery");
            Bundle.CheckModelSizes(udVision, p => 5966095584L);
            Expect<InvalidDataException>(() => Bundle.CheckModelSizes(udVision, p => 5966095583L),
                "UD 9B has an independent exact byte lock");

            // Dual Qwen4 layouts (2-shard v0.3 & 3-shard legacy) coexist and each pairs with its own projector.
            LaunchProfile pQ4V03 = Choose(root, false, "qwen4-35b-a3b-ud-q4km", "cpu", true);
            LaunchProfile pQ4Leg = Choose(root, false, "qwen4-35b-a3b-q4km-legacy", "cpu", true);
            Assert(pQ4V03.Projector.EndsWith("mmproj-Qwen4-35B-A3B-F16.gguf") &&
                pQ4Leg.Projector.EndsWith("mmproj-Qwen4-35B-A3B-Q8_0.gguf"),
                "coexisting v0.3 2-shard and legacy 3-shard Qwen4 each pair with their own projector");

            // Verify LauncherWindow dropdown dynamically exposes Auto + all discovered models.
            using (var form = new LauncherWindow(root, Host) { ShowInTaskbar = false, Opacity = 0 })
            {
                var comboField = typeof(LauncherWindow).GetField("modelChoice", BindingFlags.Instance | BindingFlags.NonPublic);
                var combo = (ComboBox)comboField.GetValue(form);
                Assert(combo.Items.Count == expectedIds.Length + 1,
                    "UI model dropdown includes Auto plus every discovered model");
                var firstItem = (ModelChoiceItem)combo.Items[0];
                Assert(firstItem.Key == "auto" && firstItem.IsAuto, "UI model dropdown keeps Auto as first item");
                var keys = new HashSet<string>(combo.Items.Cast<ModelChoiceItem>().Select(item => item.Key));
                foreach (string id in expectedIds)
                    Assert(keys.Contains(id), "UI model dropdown contains selectable entry " + id);
            }
        }

        private static void CheckV03ManifestLayout(string root)
        {
            const string b13267Cpu = "runtimes/windows-x64-llama-b13267-cpu/llama-server.exe";
            const string b13267Cuda = "runtimes/windows-x64-llama-b13267-cuda/llama-server.exe";
            const string model17 = "models/spark-1.7b.gguf";
            const string model4b = "models/qwen35-4b-q4km.gguf";
            const string proj4b = "models/qwen35-4b-mmproj-f16.gguf";
            const string model9b = "models/qwen-9b.gguf";
            const string proj9b = "models/qwen-9b-mmproj.gguf";
            const string addon1 = "models/addon-35b/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf";
            const string addon2 = "models/addon-35b/Qwen4-35B-A3B-UD-Q4_K_M-00002-of-00002.gguf";
            const string addonProj = "models/addon-35b/mmproj-Qwen4-35B-A3B-F16.gguf";

            SeedRegisteredRuntime(root, b13267Cpu);
            SeedRegisteredRuntime(root, b13267Cuda);
            Seed(root, model17);
            Seed(root, model4b);
            Seed(root, proj4b);
            Seed(root, model9b);
            Seed(root, proj9b);

            LaunchProfile p4 = Choose(root, false, "4b", "cpu", true);
            Assert(!p4.Cuda && p4.Runtime == Path.GetFullPath(Path.Combine(root, b13267Cpu)),
                "v03-manifest b13267 CPU runtime resolved automatically");
            Assert(p4.Model == Path.GetFullPath(Path.Combine(root, model4b)) &&
                p4.Projector == Path.GetFullPath(Path.Combine(root, proj4b)),
                "v03-manifest qwen35-4b-q4km pairs with qwen35-4b-mmproj-f16");

            LaunchProfile p9 = Choose(root, false, "9b", "cuda", true);
            Assert(p9.Cuda && p9.Runtime == Path.GetFullPath(Path.Combine(root, b13267Cuda)),
                "v03-manifest b13267 CUDA runtime resolved automatically");
            Assert(p9.Model == Path.GetFullPath(Path.Combine(root, model9b)) &&
                p9.Projector == Path.GetFullPath(Path.Combine(root, proj9b)),
                "v03-manifest qwen-9b pairs with qwen-9b-mmproj");

            // 2-shard addon-35b partial copy must diagnose missing shard 2
            Seed(root, addon1);
            ExpectMissing(root, "cpu", false, addon2);
            Seed(root, addon2);
            ExpectMissing(root, "cpu", true, addonProj);
            Seed(root, addonProj);

            LaunchProfile p35Text = Choose(root, false, "35b", "cpu", false);
            Assert(!p35Text.Cuda && p35Text.Runtime == Path.GetFullPath(Path.Combine(root, b13267Cpu)) &&
                p35Text.Model == Path.GetFullPath(Path.Combine(root, addon1)) && p35Text.Projector == null,
                "v03-manifest 2-shard addon-35b text mode uses b13267 CPU runner");

            LaunchProfile p35Vision = Choose(root, false, "35b", "cuda", true);
            Assert(p35Vision.Cuda && p35Vision.Runtime == Path.GetFullPath(Path.Combine(root, b13267Cuda)) &&
                p35Vision.Projector == Path.GetFullPath(Path.Combine(root, addonProj)),
                "v03-manifest 2-shard addon-35b vision mode pairs F16 mmproj with b13267 CUDA runner");

            var v03Sizes = new Dictionary<string, long> {
                { Path.GetFileName(addon1), 23664328800L },
                { Path.GetFileName(addon2), 11520258240L },
                { Path.GetFileName(addonProj), 899283200L }
            };
            int count = 0;
            Func<string, long> measure = path => { count++; return v03Sizes[Path.GetFileName(path)]; };
            Bundle.CheckQwen4Sizes(p35Text, measure);
            Assert(count == 2, "v03 2-shard 35B text checks both shard lengths");
            count = 0;
            Bundle.CheckQwen4Sizes(p35Vision, measure);
            Assert(count == 3, "v03 2-shard 35B vision checks both shards and F16 projector length");
            // Check 1-byte truncation of EVERY part (shard 1, shard 2, AND F16 projector)
            foreach (string part in v03Sizes.Keys.ToArray())
            {
                v03Sizes[part]--;
                Expect<InvalidDataException>(() => Bundle.CheckQwen4Sizes(p35Vision, measure),
                    "v03 2-shard 35B rejects 1-byte truncation of " + part);
                v03Sizes[part]++;
            }

            // Alternate canonical v0.3 filenames
            string altRoot = Path.Combine(root, "alt-v03-names");
            Seed(altRoot, "runtimes/windows-x64-llama-b14000-cpu/llama-server.exe");
            Seed(altRoot, "models/spark-x26-1.7b-q4km.gguf");
            Seed(altRoot, "models/spark-x26-4b-q4km.gguf");
            Seed(altRoot, "models/qwen35-9b-q4km.gguf");
            Seed(altRoot, "models/qwen35-9b-mmproj-f16.gguf");
            LaunchProfile alt17 = Choose(altRoot, true, "auto", "auto", false);
            Assert(alt17.Model.EndsWith("spark-x26-1.7b-q4km.gguf") &&
                alt17.Runtime.Contains("windows-x64-llama-b14000-cpu"),
                "wildcard windows-x64-llama-*-cpu and spark-x26-1.7b-q4km detected");
            LaunchProfile alt4 = Choose(altRoot, false, "4b", "cpu", false);
            Assert(alt4.Model.EndsWith("spark-x26-4b-q4km.gguf"), "spark-x26-4b-q4km detected for 4B slot");
            LaunchProfile alt9 = Choose(altRoot, false, "9b", "cpu", true);
            Assert(alt9.Model.EndsWith("qwen35-9b-q4km.gguf") &&
                alt9.Projector.EndsWith("qwen35-9b-mmproj-f16.gguf"),
                "qwen35-9b-q4km pairs with qwen35-9b-mmproj-f16");
        }

        private static void CheckRuntimeManifest(string root)
        {
            Seed(root, "runtimes/windows-x64-cpu/llama-server.exe");
            Seed(root, "models/spark-1.7b.gguf");
            Seed(root, "models/addon-35b/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf");
            string manifest = Path.Combine(root, "release-manifest.json");
            File.WriteAllText(manifest,
                "{\"runtime_config\":{\"default_ctx_size\":4096,\"kv_cache_quant\":\"q8_0\",\"models\":{" +
                "\"spark-x26-1.7b-q4km\":{\"ctx\":3072,\"cache_type_k\":\"q8_0\",\"cache_type_v\":\"q4_0\",\"carry_only\":true}}}," +
                "\"plan_inputs\":{\"addon_35b_status\":\"carry_only_unverified_on_host\"}}");
            ModelDescriptor addon = Bundle.DiscoverModels(root).Single(d => d.IsQwen4);
            Assert(addon.CarryOnly && addon.FileProblem.Contains("00002-of-"),
                "builder carry-only flag and missing second shard are visible during discovery");
            var profile = Choose(root, true);
            var cfg = profile.EffectiveConfig;
            Assert(profile.Descriptor.CarryOnly && cfg.CarryOnly &&
                profile.Description.Contains("仅随盘携带，未保证本机可运行") &&
                profile.Descriptor.Summary.Contains("仅随盘携带，未保证本机可运行"),
                "manual selection preserves an explicit carry-only warning in UI and effective config");
            Expect<FileNotFoundException>(() => Choose(root, false), "auto never chooses even intact carry-only weights");
            string args = ServerRun.BuildArguments(profile, 50003);
            Assert(cfg.ContextSize == 3072 && cfg.CacheTypeK == "q8_0" && cfg.CacheTypeV == "q4_0" &&
                args.Contains("--ctx-size 3072") && args.Contains("-ctk q8_0 -ctv q4_0"),
                "manifest per-model context and asymmetric KV types reach the runner");
            var live = cfg.WithEndpoint("http://127.0.0.1:50003/");
            string codex = File.ReadAllText(ToolServices.WriteCodexConfig(root,
                live.ModelEndpoint, live.ModelLabel, live.ContextSize));
            Assert(live.CarryOnly && live.CacheTypeV == "q4_0" && codex.Contains("model_context_window = 3072") &&
                codex.Contains("http://127.0.0.1:50003/v1"), "live endpoint and effective context reach Codex");
            File.WriteAllText(manifest, "{\"runtime_config\":{\"default_ctx_size\":32768,\"kv_cache_quant\":\"q4_0\"}," +
                "\"plan_inputs\":{\"addon_35b_status\":\"carry_only_unverified_on_host\"}}");
            var small = Bundle.DiscoverModels(root).Single(d => d.IsSpark);
            var low = Bundle.ComputeEffectiveConfig(small, false, false, 3072, 0);
            var high = Bundle.ComputeEffectiveConfig(small, false, false, 32768, 0);
            Assert(!small.CarryOnly && low.ContextSize == 4096 && low.DowngradeReason != null &&
                low.KvQuant == "q4_0" && high.ContextSize == 32768 && high.DowngradeReason == null,
                "builder global defaults respect host RAM, retain downgrade reason, and isolate addon status");
            File.WriteAllText(manifest,
                "{\"models\":[{\"id\":\"spark-x26-1.7b-q4km\",\"kv\":\"q4_0 --host 0.0.0.0\",\"ctx\":-1}]}");
            string safe = ServerRun.BuildArguments(Choose(root, true), 50003);
            Assert(safe.Contains("--ctx-size 4096") && !safe.Contains("0.0.0.0"),
                "invalid runtime recommendations cannot inject launch arguments");
        }

        private static int RunHealthyMock(string[] args)
        {
            int port = Int32.Parse(args[Array.IndexOf(args, "--port") + 1]);
            var listener = new TcpListener(IPAddress.Loopback, port);
            listener.Start();
            while (true)
            {
                using (TcpClient client = listener.AcceptTcpClient())
                using (NetworkStream stream = client.GetStream())
                {
                    stream.ReadTimeout = 2000;
                    var input = new StreamReader(stream);
                    if (!input.ReadLine().StartsWith("GET /health ", StringComparison.Ordinal)) return 21;
                    while (!String.IsNullOrEmpty(input.ReadLine())) { }
                    byte[] ok = System.Text.Encoding.ASCII.GetBytes(
                        "HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK");
                    stream.Write(ok, 0, ok.Length);
                }
            }
        }

        private static void CheckLiveModelBinding(string root)
        {
            Seed(root, "models/spark-1.7b.gguf");
            Seed(root, "runtimes/windows-x64-cpu/llama-server.exe");
            File.WriteAllText(Path.Combine(root, "runtimes/windows-x64-cpu/mock-ready"), "");
            const BindingFlags flags = BindingFlags.Instance | BindingFlags.NonPublic;
            MethodInfo start = typeof(LauncherWindow).GetMethod("StartAsync", flags);
            MethodInfo stop = typeof(LauncherWindow).GetMethod("StopFromWindowAsync", flags);
            string opened = null;
            Exception failure = null;
            using (var form = new LauncherWindow(root, Host, url => opened = url) { ShowInTaskbar = false, Opacity = 0 })
            using (var timeout = new System.Windows.Forms.Timer { Interval = 20000 })
            {
                var tools = (ToolServices)typeof(LauncherWindow).GetField("tools", flags).GetValue(form);
                timeout.Tick += delegate
                {
                    timeout.Stop();
                    failure = new TimeoutException("Model binding integration timed out");
                    form.Close();
                };
                form.Shown += async delegate
                {
                    timeout.Start();
                    try
                    {
                        long generation = 0;
                        Assert(tools.CurrentModel.Endpoint == null && tools.CurrentModel.ModelId == null &&
                            tools.CurrentModel.Generation == generation, "launch starts with no model binding");
                        foreach (int ctx in new[] { 2048, 16384 })
                        {
                            File.WriteAllText(Path.Combine(root, "release-manifest.json"),
                                "{\"runtime_config\":{\"default_ctx_size\":" + ctx + "}}");
                            opened = null;
                            await (Task)start.Invoke(form, new object[] { true });
                            ServerRun live = (ServerRun)typeof(LauncherWindow).GetField("server", flags).GetValue(form);
                            generation++;
                            Assert(live != null && opened == live.Url && tools.CurrentModel.Endpoint == live.Url &&
                                live.EffectiveConfig.ModelId == "spark-x26-1.7b-q4km" &&
                                tools.CurrentModel.ModelId == live.EffectiveConfig.ModelId &&
                                tools.CurrentModel.Generation == generation &&
                                live.EffectiveConfig.ContextSize == ctx && tools.CurrentModel.Context == ctx,
                                "healthy model publishes the current port and disk-selected context " + ctx);
                            var library = typeof(LauncherWindow).GetField("libraryPending", flags);
                            using (var queued = new CancellationTokenSource())
                            {
                                library.SetValue(form, queued);
                                try
                                {
                                    await (Task)stop.Invoke(form, null);
                                    Assert(queued.IsCancellationRequested,
                                        "a queued browser launch cannot publish the retired port");
                                }
                                finally { library.SetValue(form, null); }
                            }
                            generation++;
                            Assert(live.LastStopResult.ExitedCleanly && Exited(live.LastStopResult.ProcessId) &&
                                tools.CurrentModel.Endpoint == null && tools.CurrentModel.Context == 4096 &&
                                tools.CurrentModel.ModelId == null && tools.CurrentModel.Generation == generation,
                                "stopping the model clears the published endpoint and its context");
                        }
                    }
                    catch (Exception error) { failure = error; }
                    finally { timeout.Stop(); form.Close(); }
                };
                Application.Run(form);
                if (failure != null) throw failure;
            }
        }

        private static void CheckCloseWhileStopping(string root)
        {
            var shutdown = new ShutdownCoordinator();
            shutdown.Request();
            Assert(!shutdown.TryBegin(true) && shutdown.TryBegin(false) && !shutdown.TryBegin(false),
                "close waits for a pending model stop then starts exactly one shutdown");
            shutdown.Finish(false);
            Assert(!shutdown.Requested && !shutdown.Complete, "failed cleanup neither closes nor locks out a retry");
            shutdown.Request();
            Assert(shutdown.TryBegin(false), "a second close retries failed cleanup");
            shutdown.Finish(true);
            Assert(shutdown.Complete && !shutdown.TryBegin(false), "only successful stop results complete shutdown");

            Seed(root, "models/spark-1.7b.gguf");
            Seed(root, "runtimes/windows-x64-cpu/llama-server.exe");
            const BindingFlags flags = BindingFlags.Instance | BindingFlags.NonPublic;
            using (var child = ServerRun.Start(Choose(root, true)))
            using (var form = new LauncherWindow(root, Host) { ShowInTaskbar = false, Opacity = 0 })
            using (var timeout = new System.Windows.Forms.Timer { Interval = 8000 })
            {
                typeof(LauncherWindow).GetField("server", flags).SetValue(form, child);
                object stopLock = typeof(ServerRun).GetField("stopLock", flags).GetValue(child);
                MethodInfo stop = typeof(LauncherWindow).GetMethod("StopFromWindowAsync", flags);
                var state = (ShutdownCoordinator)typeof(LauncherWindow).GetField("shutdown", flags).GetValue(form);
                Task first = null;
                Task again = null;
                bool deferred = false;
                bool timedOut = false;
                timeout.Tick += delegate { timeout.Stop(); timedOut = true; form.Dispose(); };
                form.Shown += delegate
                {
                    timeout.Start();
                    // Keep the worker from completing until Close has run on this same UI turn.
                    lock (stopLock)
                    {
                        first = (Task)stop.Invoke(form, null);
                        again = (Task)stop.Invoke(form, null);
                        form.Close();
                        deferred = state.Requested && !state.Complete && !first.IsCompleted;
                    }
                };
                Application.Run(form);
                Assert(deferred && first == again, "duplicate stop requests share one in-flight task while closing");
                Assert(!timedOut && first.IsCompleted && !first.IsFaulted && state.Complete &&
                    child.LastStopResult.ExitedCleanly && Exited(child.LastStopResult.ProcessId),
                    "stop completion automatically resumes shutdown without deadlock or orphan process");
            }
        }

        private static void CheckEffectiveConfigAndServerStopTimeout(string root)
        {
            // MAJOR-11: EffectiveRuntimeConfig produces deterministic single-source context & KV settings
            Seed(root, "models/addon-35b/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf");
            Seed(root, "models/addon-35b/Qwen4-35B-A3B-UD-Q4_K_M-00002-of-00002.gguf");
            var desc35 = Bundle.DiscoverModels(root).Single(d => d.IsQwen4);
            EffectiveRuntimeConfig lowRam35 = Bundle.ComputeEffectiveConfig(desc35, false, false, 16384, 0);
            EffectiveRuntimeConfig highRam35 = Bundle.ComputeEffectiveConfig(desc35, false, false, 32768, 0);
            EffectiveRuntimeConfig coding35 = Bundle.ComputeEffectiveConfig(desc35, false, true, 32768, 0);
            Assert(lowRam35.ContextSize == 4096 && lowRam35.KvQuant == "q4_0" &&
                highRam35.ContextSize == 8192 && coding35.ContextSize == 16384,
                "EffectiveRuntimeConfig scales 35B context with RAM/coding mode and uses q4_0 KV");

            // MAJOR-13: ServerRun.Stop checks WaitForExit return value and reports timeout honestly
            string runner = Path.Combine(root, "runtimes", "windows-x64-cpu", "llama-server.exe");
            Seed(root, "models/spark-1.7b.gguf");
            Directory.CreateDirectory(Path.GetDirectoryName(runner));
            File.Copy(Assembly.GetExecutingAssembly().Location, runner);
            LaunchProfile profile = Choose(root, true);
            using (ServerRun run = ServerRun.Start(profile))
            {
                Assert(run.EffectiveConfig.ContextSize == profile.EffectiveConfig.ContextSize &&
                    run.EffectiveConfig.ModelEndpoint == run.Url,
                    "ServerRun exposes authoritative EffectiveConfig with live ModelEndpoint");
                // Probe WaitForExit returning false without killing yet
                StopResult timedOut = run.Stop(50, false);
                Assert(!timedOut.ExitedCleanly && timedOut.TimedOut && timedOut.ProcessId > 0 &&
                    timedOut.Diagnostic.Contains("超时") && !run.HasExited,
                    "ServerRun.Stop surfaces WaitForExit timeout without faking clean exit");
                // Now actually kill and confirm clean exit
                StopResult stopped = run.Stop();
                Assert(stopped.ExitedCleanly && !stopped.TimedOut && Exited(stopped.ProcessId),
                    "ServerRun.Stop confirms clean process exit after kill");
            }
        }

        private static void ExpectMissing(string root, string backend, bool vision, string expected)
        {
            try { Choose(root, false, "35b", backend, vision); }
            catch (FileNotFoundException error)
            {
                Assert(error.FileName == Path.GetFullPath(Path.Combine(root, expected)) &&
                    error.Message.Contains(error.FileName), "diagnose missing or empty " + expected);
                return;
            }
            throw new Exception("35B unexpectedly accepted missing or empty " + expected);
        }

        private static void CheckCloseWhileLoading(string root)
        {
            string runner = Path.Combine(root, "runtimes/windows-x64-cpu/llama-server.exe");
            Seed(root, "models/spark-1.7b.gguf");
            Directory.CreateDirectory(Path.GetDirectoryName(runner));
            File.Copy(Assembly.GetExecutingAssembly().Location, runner);
            string marker = Path.Combine(Path.GetDirectoryName(runner), "mock.pid");
            Exception uiError = null;
            Task startup = null;
            int runnerPid = 0;
            var elapsed = Stopwatch.StartNew();
            var form = new LauncherWindow(root, Host) { ShowInTaskbar = false, Opacity = 0 };
            var timer = new System.Windows.Forms.Timer { Interval = 25 };
            ThreadExceptionEventHandler capture = delegate(object sender, ThreadExceptionEventArgs error)
            {
                uiError = error.Exception;
                form.Close();
            };
            Application.ThreadException += capture;
            string inherited = Environment.GetEnvironmentVariable("LLAMA_ARG_MODEL");
            Environment.SetEnvironmentVariable("LLAMA_ARG_MODEL", "must-not-reach-the-runner");
            try
            {
                form.Shown += delegate
                {
                    startup = (Task)typeof(LauncherWindow).GetMethod("StartAsync",
                        BindingFlags.Instance | BindingFlags.NonPublic).Invoke(form, new object[] { true });
                    timer.Start();
                };
                timer.Tick += delegate
                {
                    if (File.Exists(marker))
                    {
                        try { Int32.TryParse(File.ReadAllText(marker), out runnerPid); }
                        catch (IOException) { }
                    }
                    if (runnerPid > 0 || elapsed.ElapsedMilliseconds > 30000)
                    {
                        timer.Stop();
                        elapsed.Restart();
                        if (runnerPid <= 0) uiError = new TimeoutException("mock runner did not start");
                        form.Close();
                    }
                };
                Application.Run(form);
            }
            finally
            {
                Environment.SetEnvironmentVariable("LLAMA_ARG_MODEL", inherited);
                timer.Dispose();
                Application.ThreadException -= capture;
                form.Dispose();
            }
            Assert(uiError == null, "closing while loading has no UI exception");
            Assert(startup != null && startup.IsCompleted, "window waits for startup worker cancellation");
            startup.GetAwaiter().GetResult();
            Assert(elapsed.ElapsedMilliseconds < 5000, "close completes promptly");
            Assert(runnerPid > 0 && Exited(runnerPid), "owned runner exits when the window closes");
            string log = File.ReadAllText(Directory.GetFiles(Path.Combine(root, "logs"), "*.log").Single());
            Assert(log.Contains("mock runner has started") && log.Contains("PID " + runnerPid),
                "runner output and PID are retained");
            Assert(!log.Contains("must-not-reach-the-runner"), "inherited llama model options are cleared");
        }

        private static bool Exited(int pid)
        {
            try { using (Process process = Process.GetProcessById(pid)) return process.HasExited; }
            catch (ArgumentException) { return true; }
        }

        private static void Seed(string root, string path)
        {
            string output = Path.Combine(root, path.Replace('/', Path.DirectorySeparatorChar));
            Directory.CreateDirectory(Path.GetDirectoryName(output));
            if (output.EndsWith("llama-server.exe", StringComparison.OrdinalIgnoreCase))
            {
                File.Copy(Assembly.GetExecutingAssembly().Location, output, true);
            }
            else if (output.EndsWith("spark-1.7b.gguf", StringComparison.OrdinalIgnoreCase))
            {
                // The process tests use the production file-size guard and a mock
                // executable. Never allocate a multi-GB file or fetch weights.
                using (var file = new FileStream(output, FileMode.Create, FileAccess.Write))
                {
                    int returned;
                    if (!DeviceIoControl(file.SafeFileHandle, 0x900c4, IntPtr.Zero, 0, IntPtr.Zero, 0,
                        out returned, IntPtr.Zero)) throw new System.ComponentModel.Win32Exception();
                    file.SetLength(1768720512L);
                }
            }
            else File.WriteAllBytes(output, new byte[1024]);
        }

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool DeviceIoControl(SafeFileHandle device, uint controlCode, IntPtr input,
            int inputSize, IntPtr output, int outputSize, out int bytesReturned, IntPtr overlapped);

        private static void Assert(bool result, string message)
        {
            if (!result) throw new Exception(message);
            assertions++;
            Console.WriteLine("PASS " + message);
        }

        private static void Expect<T>(Action action, string message) where T : Exception
        {
            try { action(); }
            catch (T) { Assert(true, message); return; }
            throw new Exception(message);
        }
    }
}
