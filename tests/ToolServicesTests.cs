using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace KnowledgeEmber
{
    internal static class ToolServicesTests
    {
        private static int assertions;
        private const string Transcript = "今天上午九点在东门广场集合。\n";

        [STAThread]
        private static int Main(string[] args)
        {
            if (args.Contains("--mock-idle"))
            {
                File.WriteAllText("idle.pid", Process.GetCurrentProcess().Id.ToString());
                Thread.Sleep(Timeout.Infinite);
                return 0;
            }
            if (args.Contains("--mock-args"))
            {
                File.WriteAllText("quoted-args.json", new JavaScriptSerializer().Serialize(args));
                return 0;
            }
            if (args.Contains("--watch-stdin")) return MockWeb(args);
            if (args.Any(value => value.StartsWith("--address=", StringComparison.Ordinal))) return MockWiki(args);
            if (args.Contains("--model")) return MockWhisper(args);

            try
            {
                string root = Path.Combine(Path.GetTempPath(), "KE-tool-tests",
                    "中文 空格 " + Guid.NewGuid().ToString("N"));
                Directory.CreateDirectory(root);
                CheckUrls();
                CheckStaticGuide(Path.Combine(root, "static-guide"));
                CheckQuotedPath(root);
                CheckLibrary(Path.Combine(root, "library"));
                CheckBadWeb(Path.Combine(root, "bad-ready"), "bad-ready");
                CheckBadWeb(Path.Combine(root, "early-exit"), "exit");
                CheckTranscription(Path.Combine(root, "transcription"));
                CheckSaveTranscript(Path.Combine(root, "保存结果"));
                CheckCodexConfig(Path.Combine(root, "codex-cfg"));
                Console.WriteLine("PASS " + assertions + " tool service assertions");
                Console.WriteLine("Evidence " + root);
                return 0;
            }
            catch (Exception error)
            {
                Console.Error.WriteLine(error);
                return 1;
            }
        }

        private static void CheckUrls()
        {
            Assert(OwnedTool.LoopbackUrl("http://127.0.0.1:54321/") == "http://127.0.0.1:54321/",
                "loopback root address is accepted");
            foreach (string value in new[]
            {
                "https://127.0.0.1:54321/", "http://example.com:54321/", "http://localhost:54321/",
                "http://127.0.0.1:54321/path", "http://user@127.0.0.1:54321/",
                "http://127.0.0.1:54321/?target=x", "http://127.0.0.1:54321/#fragment", "not a URL"
            })
                Expect<FormatException>(() => OwnedTool.LoopbackUrl(value), "reject unsafe tool URL " + value);
            string linked = ToolServices.LibraryUrl("http://127.0.0.1:50001/",
                "http://127.0.0.1:50002/", "http://127.0.0.1:50003/");
            Assert(linked == "http://127.0.0.1:50001/?wiki=http%3A%2F%2F127.0.0.1%3A50002%2F&chat=http%3A%2F%2F127.0.0.1%3A50003%2F",
                "library query encodes only supplied ready addresses");
            Assert(ToolServices.LibraryUrl("http://127.0.0.1:50001/", null, null) == "http://127.0.0.1:50001/?wiki=&chat=",
                "unavailable service links explicitly clear cached state");
            Assert(ToolServices.LibraryUrl("http://127.0.0.1:50001/", "", "") == "http://127.0.0.1:50001/?wiki=&chat=",
                "empty service states explicitly clear cached state");
            Assert(ToolServices.LibraryUrl("http://127.0.0.1:50001/", null, "http://127.0.0.1:50003/") ==
                "http://127.0.0.1:50001/?wiki=&chat=http%3A%2F%2F127.0.0.1%3A50003%2F",
                "a ready chat explicitly clears an unavailable wiki");
            string emptyChat = ToolServices.LibraryUrl("http://127.0.0.1:50001/", null, null);
            Assert(emptyChat + Uri.EscapeDataString(OwnedTool.LoopbackUrl("http://127.0.0.1:50003/")) ==
                "http://127.0.0.1:50001/?wiki=&chat=http%3A%2F%2F127.0.0.1%3A50003%2F",
                "late ready chat fills one authoritative chat field");
            Expect<FormatException>(() => ToolServices.LibraryUrl("http://127.0.0.1:50001/", "http://example.com/", null),
                "library rejects an external wiki address");
            Expect<FormatException>(() => ToolServices.LibraryUrl("http://127.0.0.1:50001/", null, "http://example.com/"),
                "library rejects an external chat address");

            string codingUrl = ToolServices.CodingUrl("http://127.0.0.1:50001/", "http://127.0.0.1:50003/");
            Assert(codingUrl == "http://127.0.0.1:50001/coding/?chat=http%3A%2F%2F127.0.0.1%3A50003%2F",
                "coding URL points to /coding/ with escaped loopback chat URL");
            Assert(ToolServices.CodingUrl("http://127.0.0.1:50001/", null) == "http://127.0.0.1:50001/coding/?chat=",
                "coding URL clears empty chat parameter");
            Expect<FormatException>(() => ToolServices.CodingUrl("http://127.0.0.1:50001/", "http://example.com/"),
                "coding URL rejects external chat URL");
        }

        private static void CheckStaticGuide(string root)
        {
            using (var tools = new ToolServices(root))
            {
                Assert(tools.StaticGuidePath() == null && !Directory.Exists(root),
                    "static lookup requires neither writable storage nor service startup");
                Seed(root, "guide.html", new byte[] { 1 });
                Seed(root, "core/index.html", new byte[0]);
                Assert(tools.StaticGuidePath() == Path.Combine(root, "guide.html"),
                    "missing or empty core falls back to the legacy guide");
                string core = Path.Combine(root, "core", "index.html");
                File.WriteAllText(core, "智识火种");
                Assert(tools.StaticGuidePath() == core && tools.LibraryDiagnostics == null &&
                    !Directory.Exists(Path.Combine(root, "logs")), "portable core works without web, wiki or AI");
            }
        }

        private static void CheckQuotedPath(string root)
        {
            string argument = root + "\\";
            using (OwnedTool run = OwnedTool.Start(root, "quote", Assembly.GetExecutingAssembly().Location,
                "--mock-args " + OwnedTool.QuotePath(argument), false))
            {
                run.WaitForExit(CancellationToken.None);
                Assert(run.ExitCode == 0, "quoted path helper process exits successfully");
            }
            string[] actual = new JavaScriptSerializer().Deserialize<string[]>(File.ReadAllText(Path.Combine(root, "quoted-args.json")));
            Assert(actual.Length == 2 && actual[1] == argument, "trailing backslash and Chinese path survive argv parsing");
        }

        private static void CheckLibrary(string root)
        {
            Prepare(root, "runtimes/windows-x64-ke-web/ke-web.exe");
            Prepare(root, "runtimes/windows-x64-kiwix/kiwix-serve.exe");
            Seed(root, "resources/wiki/wikipedia_zh_all_maxi_2026-08.zim", new byte[] { 1 });
            string url;
            int webPid;
            int wikiPid;
            using (var tools = new ToolServices(root))
            {
                using (var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(10)))
                {
                    url = tools.OpenLibrary(timeout.Token, "http://127.0.0.1:50003/");
                    string again = tools.OpenLibrary(timeout.Token, null);
                    Assert(new Uri(url).Port == new Uri(again).Port, "repeat library open reuses the web service");
                    Assert(again.Contains("wiki=") && again.EndsWith("&chat=") && !again.Contains("50003"),
                        "reopening after chat stops explicitly clears its old address");
                }
                webPid = ReadPid(root, "web.pid");
                wikiPid = ReadPid(root, "wiki.pid");
                Assert(!Exited(webPid) && !Exited(wikiPid), "web and wiki are live after readiness");
                Assert(File.ReadAllLines(Path.Combine(root, "web.starts")).Length == 1 &&
                    File.ReadAllLines(Path.Combine(root, "wiki.starts")).Length == 1, "repeat open starts one instance per service");
                Assert(url.Contains("wiki=") && url.Contains("chat="), "ready library includes wiki and chat links");
            }
            Assert(Exited(webPid) && Exited(wikiPid), "disposing library stops only owned web and wiki processes");
            Assert(File.Exists(Path.Combine(root, "web.eof")), "web receives stdin EOF before shutdown");
            Assert(!Listening(new Uri(url).Port), "owned web listener closes after dispose");
        }

        private static void CheckBadWeb(string root, string mode)
        {
            Prepare(root, "runtimes/windows-x64-ke-web/ke-web.exe");
            File.WriteAllText(Path.Combine(root, "mock-web-mode.txt"), mode);
            using (var tools = new ToolServices(root))
            using (var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(10)))
            {
                if (mode == "bad-ready")
                    Expect<FormatException>(() => tools.OpenLibrary(timeout.Token, null), "malformed ready address is rejected");
                else
                    Expect<InvalidOperationException>(() => tools.OpenLibrary(timeout.Token, null), "early web exit is diagnosed");
            }
            Assert(Exited(ReadPid(root, "web.pid")), "failed web startup leaves no owned process " + mode);
        }

        private static void CheckTranscription(string root)
        {
            string exe = Prepare(root, "runtimes/windows-x64-whisper/whisper-cli.exe");
            Seed(root, "models/ggml-small.bin", new byte[] { 1 });
            string source = Path.Combine(root, "原始 录音.wav");
            byte[] original = Encoding.ASCII.GetBytes("RIFF mock WAV payload");
            File.WriteAllBytes(source, original);
            string saved = Path.Combine(root, "已有结果.txt");
            File.WriteAllText(saved, "keep existing result", new UTF8Encoding(false));
            using (var tools = new ToolServices(root))
            {
                string text = tools.Transcribe(source, CancellationToken.None);
                Assert(text == Transcript, "successful mock transcription returns UTF-8 Chinese text");
                string[] arguments = new JavaScriptSerializer().Deserialize<string[]>(File.ReadAllText(Path.Combine(root, "whisper.args.json")));
                Assert(arguments.All(value => value.All(character => character < 128)), "whisper argv contains only ASCII relative paths");
                Assert(File.ReadAllBytes(source).SequenceEqual(original), "original Chinese WAV path remains unchanged");
                Assert(EmptyWork(root), "successful transcription removes its own temporary files");

                File.WriteAllText(Path.Combine(root, "mock-whisper-mode.txt"), "fail");
                Expect<InvalidOperationException>(() => tools.Transcribe(source, CancellationToken.None), "nonzero whisper exit is diagnosed");
                Assert(File.ReadAllText(saved) == "keep existing result" && EmptyWork(root),
                    "failed transcription preserves user result and removes partial output");
                File.WriteAllText(Path.Combine(root, "mock-whisper-mode.txt"), "no-output");
                Expect<IOException>(() => tools.Transcribe(source, CancellationToken.None), "successful exit without output is diagnosed");
                Assert(EmptyWork(root), "missing-output path removes its own temporary files");

                File.WriteAllText(Path.Combine(root, "mock-whisper-mode.txt"), "hang");
                using (OwnedTool unrelated = OwnedTool.Start(root, "unrelated-whisper", exe, "--mock-idle", false))
                using (var cancel = new CancellationTokenSource())
                {
                    WaitForFile(Path.Combine(root, "idle.pid"));
                    int idlePid = ReadPid(root, "idle.pid");
                    File.Delete(Path.Combine(root, "whisper.pid"));
                    Task<string> pending = Task.Run(() => tools.Transcribe(source, cancel.Token));
                    try
                    {
                        WaitForFile(Path.Combine(root, "whisper.pid"));
                        int whisperPid = ReadPid(root, "whisper.pid");
                        cancel.Cancel();
                        Expect<OperationCanceledException>(() => pending.GetAwaiter().GetResult(), "cancelling transcription returns cancellation");
                        Assert(Exited(whisperPid) && !Exited(idlePid), "cancellation stops its own whisper and preserves another same-name process");
                        Assert(EmptyWork(root) && File.ReadAllText(saved) == "keep existing result",
                            "cancelled transcription removes temporary files and preserves user output");
                    }
                    finally
                    {
                        cancel.Cancel();
                        try { pending.GetAwaiter().GetResult(); }
                        catch (OperationCanceledException) { }
                    }
                }
            }
        }

        private static void CheckSaveTranscript(string root)
        {
            Directory.CreateDirectory(root);
            string path = Path.Combine(root, "普通话 转写.txt");
            ToolServices.SaveTranscript(path, Transcript);
            Assert(File.ReadAllBytes(path).SequenceEqual(new UTF8Encoding(false).GetBytes(Transcript)),
                "new transcript saves complete UTF-8 text without BOM");
            ToolServices.SaveTranscript(path, "替换后的完整内容。\n", TranscriptSnapshot.Capture(path));
            Assert(File.ReadAllText(path, Encoding.UTF8) == "替换后的完整内容。\n",
                "existing transcript is atomically replaced with complete text");
            Assert(Directory.GetFiles(root, ".ke-transcript-*.tmp").Length == 0,
                "successful saves remove their own temporary files");
            TranscriptSnapshot confirmed = TranscriptSnapshot.Capture(path);
            TranscriptSaveException failure;
            using (var locked = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.None))
                failure = CaptureSaveFailure(() => ToolServices.SaveTranscript(path, "must not replace locked content", confirmed),
                    "locked destination reports publish failure");
            Assert(File.ReadAllText(path, Encoding.UTF8) == "替换后的完整内容。\n",
                "failed publication preserves the existing transcript");
            Assert(File.Exists(failure.TemporaryPath) && File.ReadAllText(failure.TemporaryPath) == "must not replace locked content",
                "failed publication retains the complete new transcript for recovery");
        }

        private static TranscriptSaveException CaptureSaveFailure(Action action, string message)
        {
            try { action(); }
            catch (TranscriptSaveException error) { Assert(true, message); return error; }
            throw new Exception(message);
        }

        private static int MockWeb(string[] args)
        {
            File.WriteAllText("web.pid", Process.GetCurrentProcess().Id.ToString());
            File.AppendAllText("web.starts", Process.GetCurrentProcess().Id + "\n");
            string mode = File.Exists("mock-web-mode.txt") ? File.ReadAllText("mock-web-mode.txt") : "ready";
            if (mode == "exit") { Console.Error.WriteLine("mock startup failure"); return 17; }
            var listener = new TcpListener(IPAddress.Loopback, 0);
            listener.Start();
            int port = ((IPEndPoint)listener.LocalEndpoint).Port;
            Task.Run(() => Respond(listener));
            Console.WriteLine(mode == "bad-ready" ? "{\"event\":\"ready\",\"url\":\"http://example.com/\"}" :
                "{\"event\":\"ready\",\"url\":\"http://127.0.0.1:" + port + "/\"}");
            Console.Out.Flush();
            Console.In.ReadToEnd();
            File.WriteAllText("web.eof", "EOF");
            listener.Stop();
            return 0;
        }

        private static int MockWiki(string[] args)
        {
            File.WriteAllText("wiki.pid", Process.GetCurrentProcess().Id.ToString());
            File.AppendAllText("wiki.starts", Process.GetCurrentProcess().Id + "\n");
            int port = Int32.Parse(args.Single(value => value.StartsWith("--port=", StringComparison.Ordinal)).Substring(7), CultureInfo.InvariantCulture);
            var listener = new TcpListener(IPAddress.Loopback, port);
            listener.Start();
            Respond(listener);
            return 0;
        }

        private static int MockWhisper(string[] args)
        {
            File.WriteAllText("whisper.pid", Process.GetCurrentProcess().Id.ToString());
            File.WriteAllText("whisper.args.json", new JavaScriptSerializer().Serialize(args));
            string source = args[Array.IndexOf(args, "--file") + 1];
            string output = args[Array.IndexOf(args, "--output-file") + 1] + ".txt";
            if (!File.Exists(source)) return 24;
            string mode = File.Exists("mock-whisper-mode.txt") ? File.ReadAllText("mock-whisper-mode.txt") : "ready";
            if (mode == "hang") { Thread.Sleep(Timeout.Infinite); return 0; }
            if (mode == "no-output") return 0;
            File.WriteAllText(output, mode == "fail" ? "partial output" : Transcript, new UTF8Encoding(false));
            if (mode == "fail") { Console.Error.WriteLine("mock transcription failure"); return 23; }
            return 0;
        }

        private static void Respond(TcpListener listener)
        {
            try
            {
                while (true)
                {
                    using (TcpClient client = listener.AcceptTcpClient())
                    using (NetworkStream stream = client.GetStream())
                    {
                        stream.ReadTimeout = 2000;
                        var reader = new StreamReader(stream, Encoding.ASCII, false, 1024, true);
                        string line;
                        do { line = reader.ReadLine(); } while (!String.IsNullOrEmpty(line));
                        byte[] response = Encoding.ASCII.GetBytes("HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK");
                        stream.Write(response, 0, response.Length);
                    }
                }
            }
            catch (SocketException) { }
            catch (ObjectDisposedException) { }
            catch (IOException) { }
        }

        private static string Prepare(string root, string relative)
        {
            string output = Path.Combine(root, relative.Replace('/', Path.DirectorySeparatorChar));
            Directory.CreateDirectory(Path.GetDirectoryName(output));
            File.Copy(Assembly.GetExecutingAssembly().Location, output);
            return output;
        }

        private static void CheckCodexConfig(string root)
        {
            Directory.CreateDirectory(root);
            string cfgPath = ToolServices.WriteCodexConfig(root, "http://127.0.0.1:54321/", "qwen-9b");
            Assert(File.Exists(cfgPath), "codex config.toml written under root/user/codex-home");
            string toml = File.ReadAllText(cfgPath, new UTF8Encoding(false, true));
            Assert(toml.Contains("model = \"qwen-9b\"") &&
                   toml.Contains("base_url = \"http://127.0.0.1:54321/v1\"") &&
                   toml.Contains("wire_api = \"responses\""),
                "codex config.toml configures local llama-server responses endpoint");
            Expect<FormatException>(() => ToolServices.WriteCodexConfig(root, "https://example.com/", "qwen-9b"),
                "codex config rejects non-loopback endpoint");
        }

        private static void Seed(string root, string relative, byte[] content)
        {
            string output = Path.Combine(root, relative.Replace('/', Path.DirectorySeparatorChar));
            Directory.CreateDirectory(Path.GetDirectoryName(output));
            File.WriteAllBytes(output, content);
        }

        private static bool EmptyWork(string root)
        {
            string work = Path.Combine(root, "work");
            return !Directory.Exists(work) || Directory.GetFileSystemEntries(work).Length == 0;
        }

        private static bool Listening(int port)
        {
            try { using (var client = new TcpClient()) { client.Connect(IPAddress.Loopback, port); return true; } }
            catch (SocketException) { return false; }
        }

        private static int ReadPid(string root, string name)
        {
            var elapsed = Stopwatch.StartNew();
            while (elapsed.Elapsed < TimeSpan.FromSeconds(10))
            {
                int pid;
                try
                {
                    if (Int32.TryParse(File.ReadAllText(Path.Combine(root, name)), out pid) && pid > 0)
                        return pid;
                }
                catch (IOException) { }
                Thread.Sleep(25);
            }
            throw new TimeoutException("Missing complete mock PID " + name);
        }

        private static void WaitForFile(string file)
        {
            var elapsed = Stopwatch.StartNew();
            while (!File.Exists(file) && elapsed.Elapsed < TimeSpan.FromSeconds(10)) Thread.Sleep(25);
            if (!File.Exists(file)) throw new TimeoutException("Missing mock marker " + file);
        }

        private static bool Exited(int pid)
        {
            try { using (Process process = Process.GetProcessById(pid)) return process.HasExited; }
            catch (ArgumentException) { return true; }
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
