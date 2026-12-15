using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace KnowledgeEmber
{
    internal static class LauncherTests
    {
        private static int assertions;

        [STAThread]
        private static int Main(string[] args)
        {
            if (args.Contains("--offline"))
            {
                File.WriteAllText(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "mock.pid"),
                    Process.GetCurrentProcess().Id.ToString());
                Console.WriteLine("mock runner has started");
                Console.WriteLine("inherited model option " + Environment.GetEnvironmentVariable("LLAMA_ARG_MODEL"));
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

                LaunchProfile vision = Bundle.Choose(root, false, "9b", "cuda", true);
                Assert(vision.Cuda && vision.Context == 2048 && vision.GpuLayers == 12,
                    "manual 9B uses the trial CUDA profile");
                string visionArgs = ServerRun.BuildArguments(vision, 54321);
                Assert(visionArgs.Contains("-c 2048 -np 1 -ngl 12"), "short single-slot context");
                Assert(visionArgs.Contains("--no-mmproj-offload"), "vision projector remains on CPU");
                Assert(visionArgs.Contains("--host 127.0.0.1 --port 54321"), "loopback address");
                Assert(visionArgs.Contains("\"" + vision.Model + "\""), "Chinese and spaced model path is quoted");

                LaunchProfile text = Bundle.Choose(root, false, "9b", "cpu", false);
                Assert(!text.Cuda && text.Projector == null, "manual text mode");
                Assert(!ServerRun.BuildArguments(text, 54321).Contains("--mmproj"), "text mode has no projector");
                LaunchProfile fallback = Bundle.Choose(root, true, "27b", "cuda", true);
                Assert(!fallback.Cuda && fallback.Model.EndsWith("spark-1.7b.gguf") && fallback.Projector == null,
                    "CPU fallback ignores advanced model, backend and image choices");
                Assert(ServerRun.BuildArguments(fallback, 54321).Contains("-ngl 0 --reasoning off"),
                    "CPU fallback disables GPU and Spark reasoning");

                LaunchProfile codingCpu = Bundle.Choose(root, true, "auto", "auto", true, true);
                Assert(codingCpu.CodingMode && codingCpu.Context == 16384,
                    "coding mode enlarges CPU context window");
                string codingCpuArgs = ServerRun.BuildArguments(codingCpu, 54321);
                Assert(codingCpuArgs.Contains("-c 16384") && codingCpuArgs.Contains("-ctk q8_0 -ctv q8_0"),
                    "coding mode enables quantized KV cache");

                Expect<FileNotFoundException>(() => Bundle.Choose(root, false, "27b", "cpu", false),
                    "missing model fails explicitly");
                Expect<ArgumentException>(() => Bundle.Choose(root, false, "9b", "invalid", false),
                    "unknown backend is rejected");

                string missingProjectorRoot = Path.Combine(root, "missing-projector");
                Seed(missingProjectorRoot, "runtimes/windows-x64-cpu/llama-server.exe");
                Seed(missingProjectorRoot, "models/qwen-9b.gguf");
                Expect<FileNotFoundException>(() => Bundle.Choose(missingProjectorRoot, false, "9b", "cpu", true),
                    "missing selected projector fails explicitly");

                CheckQwen4(root);
                CheckCloseWhileLoading(Path.Combine(root, "close-during-load"));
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
            // Old CPU and CUDA binaries exist in this fixture. Neither can load Qwen4.
            ExpectMissing(root, "cpu", false, cpu);
            ExpectMissing(root, "cuda", false, cuda);
            Seed(root, cpu);
            ExpectMissing(root, "cpu", true, projector);
            LaunchProfile text = Bundle.Choose(root, false, "35b", "auto", false);
            Assert(!text.Cuda && text.Runtime == Path.GetFullPath(Path.Combine(root, cpu)),
                "35B auto backend uses its CPU bundle when only legacy CUDA is installed");
            Assert(text.Model == Path.GetFullPath(Path.Combine(root, first)) &&
                text.Projector == null && text.Label.Contains("试用"), "35B text entry opens the first shard");
            Assert(ServerRun.LogDirectory(text) == Path.Combine(root, "logs"),
                "nested shards keep logs out of the models tree");
            string args = ServerRun.BuildArguments(text, 54321);
            Assert(args.Contains("-m \"" + text.Model + "\"") && args.Contains("--offline") &&
                args.Contains("-ngl 0 --reasoning off") && !args.Contains("--mmproj") &&
                !args.Contains("00002-of-") && !args.Contains("00003-of-"),
                "35B text invocation is offline, CPU-only and passes only the quoted first shard");

            Seed(root, cuda);
            Seed(root, projector);
            LaunchProfile vision = Bundle.Choose(root, false, "35b", "cuda", true);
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
            var sizes = new System.Collections.Generic.Dictionary<string, long> {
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
            Assert(Bundle.Choose(root, false, "auto", "auto", true).Model != vision.Model,
                "automatic selection never picks the unbenchmarked 35B tier");
            Assert(Bundle.Choose(root, true, "35b", "cuda", true).Model.EndsWith("spark-1.7b.gguf"),
                "CPU fallback stays on 1.7B after manual 35B selection");
            Seed(root, "models/qwen-27b.gguf");
            LaunchProfile old = Bundle.Choose(root, false, "27b", "cpu", false);
            Assert(old.Model.EndsWith("qwen-27b.gguf") && !old.Runtime.Contains("qwen4-"),
                "legacy 27B remains available with its original runtime");
            Assert(!ServerRun.BuildArguments(old, 54321).Contains("--lazy-mode"),
                "legacy runners receive no Qwen4-only arguments");
        }

        private static void ExpectMissing(string root, string backend, bool vision, string expected)
        {
            try { Bundle.Choose(root, false, "35b", backend, vision); }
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
            var form = new LauncherWindow(root) { ShowInTaskbar = false, Opacity = 0 };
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
                    // The marker can exist before its writer has flushed the PID.
                    if (File.Exists(marker))
                    {
                        try { Int32.TryParse(File.ReadAllText(marker), out runnerPid); }
                        catch (IOException) { }
                    }
                    if (runnerPid > 0 || elapsed.ElapsedMilliseconds > 5000)
                    {
                        timer.Stop();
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
            File.WriteAllBytes(output, new byte[] { 1 });
        }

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
