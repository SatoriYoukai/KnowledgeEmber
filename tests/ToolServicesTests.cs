using System;
using System.Collections.Generic;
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
        private static readonly byte[] ZimHeader = { 0x5A, 0x49, 0x4D, 0x04 };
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

            string root = null;
            try
            {
                root = Directory.CreateDirectory(Path.Combine(Path.GetTempPath(), "KE-tool-tests",
                    "中文 空格 " + Guid.NewGuid().ToString("N"))).FullName;
                CheckUrls();
                CheckStaticGuide(Path.Combine(root, "static-guide"));
                CheckQuotedPath(root);
                CheckLibrary(Path.Combine(root, "library"));
                CheckWikiMultiZimDiscovery(Path.Combine(root, "wiki-multi-zim"));
                CheckWikiCatalog(Path.Combine(root, "wiki-catalog"));
                CheckWikiPagination(Path.Combine(root, "wiki-pagination"));
                CheckConcurrentLazyStartAndRetryAfterFailure(Path.Combine(root, "concurrent-retry"));
                CheckLanShareAndAsyncStop(Path.Combine(root, "lan-share"));
                CheckModelLifecycle(Path.Combine(root, "model-lifecycle"));
                CheckModelTransitionDuringStartup(Path.Combine(root, "model-transition"));
                CheckStopDuringPublication(Path.Combine(root, "stop-publishing"));
                CheckCancelledWaiter(Path.Combine(root, "cancel-waiter"));
                CheckUnshareable(Path.Combine(root, "lan-failure"));
                CheckNestedZimsAndCommandLimit(Path.Combine(root, "nested-zim"));
                CheckOwnedToolStopTimeout(Path.Combine(root, "stop-timeout"));
                CheckBadWeb(Path.Combine(root, "bad-ready"), "bad-ready");
                CheckBadWeb(Path.Combine(root, "early-exit"), "exit");
                CheckBadWeb(Path.Combine(root, "wrong-ready-version"), "wrong-ready-version");
                CheckTranscription(Path.Combine(root, "transcription"));
                CheckSaveTranscript(Path.Combine(root, "保存结果"));
                CheckCodexConfig(Path.Combine(root, "codex-cfg"));
                Console.WriteLine("PASS " + assertions + " tool service assertions");
                return 0;
            }
            catch (Exception error)
            {
                Console.Error.WriteLine(error);
                return 1;
            }
            finally
            {
                if (root != null) CleanupTestRoot(root);
            }
        }

        private static void CleanupTestRoot(string root)
        {
            // A mock process may still be releasing its executable or log file.
            for (int attempt = 0; attempt < 3; attempt++)
            {
                try
                {
                    if ((File.GetAttributes(root) & FileAttributes.ReparsePoint) != 0) return;
                    Directory.Delete(root, true);
                    return;
                }
                catch (DirectoryNotFoundException) { return; }
                catch (FileNotFoundException) { return; }
                catch (Exception error)
                {
                    if (attempt == 2 || !(error is IOException || error is UnauthorizedAccessException))
                    {
                        Console.Error.WriteLine("Warning: could not remove test directory " + root);
                        return;
                    }
                    Thread.Sleep(100);
                }
            }
        }

        private static void CheckUrls()
        {
            Assert(OwnedTool.LoopbackUrl("http://127.0.0.1:54321/") == "http://127.0.0.1:54321/",
                "loopback root address is accepted");
            foreach (string value in new[]
            {
                "https://127.0.0.1:54321/", "http://example.com:54321/", "http://localhost:54321/",
                "http://127.0.0.1:0/", "http://127.0.0.1:65536/", "http://127.0.0.1/",
                "http://127.0.0.1:54321/path", "http://user@127.0.0.1:54321/",
                "http://127.0.0.1:54321/?target=x", "http://127.0.0.1:54321/#fragment", "not a URL"
            })
                Expect<FormatException>(() => OwnedTool.LoopbackUrl(value), "reject unsafe tool URL " + value);
            Assert(OwnedTool.LoopbackUrl("http://127.0.0.1:80/") == "http://127.0.0.1:80/",
                "explicit default port survives normalization");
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
            Seed(root, "resources/wiki/wikipedia_zh_all_maxi_2026-08.zim", ZimHeader);
            string url;
            string wikiUrl;
            int webPid;
            int wikiPid;
            using (var tools = new ToolServices(root))
            {
                // Both readers keep their original URLs across model changes.
                using (var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(40)))
                {
                    Encoding original = Console.InputEncoding;
                    url = tools.OpenLibrary(timeout.Token, "http://127.0.0.1:50003/", 12288);
                    Assert(Console.InputEncoding.CodePage == original.CodePage &&
                        Console.InputEncoding.GetPreamble().SequenceEqual(original.GetPreamble()),
                        "reader startup restores console encoding and preamble on CP " + original.CodePage);
                    Assert(!tools.IsWikiRunning && !File.Exists(Path.Combine(root, "wiki.pid")),
                        "OpenLibrary opens ke-web immediately without blocking on kiwix-serve");
                    string[] webArgs = new JavaScriptSerializer().Deserialize<string[]>(File.ReadAllText(Path.Combine(root, "web.args.json")));
                    Assert(webArgs.Contains("--llama-url") && webArgs.Contains("http://127.0.0.1:50003/") &&
                        webArgs.Contains("--ctx") && webArgs[Array.IndexOf(webArgs, "--ctx") + 1] == "12288",
                        "normal ke-web uses the effective model endpoint and context");
                    int firstPid = ReadPid(root, "web.pid");
                    Assert(url == tools.OpenLibrary(timeout.Token),
                        "repeat library open with the same endpoint reuses the web service");
                    string again = tools.OpenLibrary(timeout.Token, null);
                    CheckBinding(root, firstPid, null, 4096);
                    Assert(File.ReadAllBytes(Path.Combine(root, firstPid + ".binding.json"))[0] == (byte)'{',
                        "first stdin frame starts with JSON without a UTF-8 BOM");
                    Assert(again.Contains("wiki=&chat=") && !again.Contains("50003"),
                        "reopening after chat stops explicitly clears its old address and keeps wiki lazy");

                    wikiUrl = tools.OpenWiki(timeout.Token);
                    string wikiAgain = tools.OpenWiki(timeout.Token);
                    Assert(wikiUrl == wikiAgain && tools.IsWikiRunning, "lazy OpenWiki starts and reuses one kiwix instance");
                    int unboundPid = ReadPid(root, "web.pid");
                    string withWiki = tools.OpenLibrary(timeout.Token, "http://127.0.0.1:50004/");
                    CheckBinding(root, unboundPid, "http://127.0.0.1:50004/", 4096);
                    Assert(withWiki.Contains("wiki=" + Uri.EscapeDataString(wikiUrl)) && withWiki.Contains("chat="),
                        "after lazy wiki starts, OpenLibrary exposes both wiki and chat links");
                }
                webPid = ReadPid(root, "web.pid");
                wikiPid = ReadPid(root, "wiki.pid");
                Assert(!Exited(webPid) && !Exited(wikiPid), "web and wiki are live after lazy readiness");
                Assert(File.ReadAllLines(Path.Combine(root, "web.starts")).Length == 1 &&
                    File.ReadAllLines(Path.Combine(root, "wiki.starts")).Length == 1, "model changes preserve reader processes");
                tools.SetModelBinding(null);
                CheckBinding(root, webPid, null, 4096);
                Assert(!Exited(wikiPid), "clearing model bindings leaves independent Kiwix running");
            }
            Assert(Exited(webPid) && Exited(wikiPid), "disposing library stops only owned web and wiki processes");
            Assert(File.Exists(Path.Combine(root, "web.eof")), "web receives stdin EOF before shutdown");
            Assert(!Listening(new Uri(url).Port), "owned web listener closes after dispose");
        }

        private static void CheckWikiMultiZimDiscovery(string root)
        {
            // MAJOR-12: Auto-discover mini, nopic, maxi and multi-ZIM libraries across resources/wiki and resources/zim.
            string miniRoot = Path.Combine(root, "mini-only");
            Prepare(miniRoot, "runtimes/windows-x64-kiwix/kiwix-serve.exe");
            Seed(miniRoot, "resources/wiki/wikipedia_zh_top_mini_2026-12.zim", ZimHeader);
            using (var tools = new ToolServices(miniRoot))
            using (var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(10)))
            {
                string url = tools.OpenWiki(timeout.Token);
                Assert(url.StartsWith("http://127.0.0.1:", StringComparison.Ordinal) && tools.IsWikiRunning,
                    "Kiwix starts cleanly with wikipedia_zh_top_mini_2026-12.zim");
                string[] wikiArgs = new JavaScriptSerializer().Deserialize<string[]>(File.ReadAllText(Path.Combine(miniRoot, "wiki.args.json")));
                Assert(wikiArgs.Any(a => a.EndsWith("wikipedia_zh_top_mini_2026-12.zim", StringComparison.OrdinalIgnoreCase)),
                    "kiwix-serve receives discovered mini ZIM argument");
            }

            string nopicRoot = Path.Combine(root, "nopic-and-multi");
            Prepare(nopicRoot, "runtimes/windows-x64-kiwix/kiwix-serve.exe");
            Seed(nopicRoot, "resources/wiki/wikipedia_zh_all_nopic_2026-07.zim", ZimHeader);
            Seed(nopicRoot, "resources/wiki/wikimed_zh_all_2026-10.zim", ZimHeader);
            Seed(nopicRoot, "resources/zim/engineering_en_2026-11.zim", ZimHeader);
            Seed(nopicRoot, "resources/wiki/empty_broken.zim", new byte[0]); // 0-byte must be ignored

            List<string> discovered = ToolServices.DiscoverZimFiles(nopicRoot);
            Assert(discovered.Count == 3, "DiscoverZimFiles finds all 3 non-empty ZIMs and skips 0-byte ZIM");
            Assert(Path.GetFileName(discovered[0]) == "wikipedia_zh_all_nopic_2026-07.zim",
                "Chinese Wikipedia nopic is prioritized first as primary entry");

            using (var tools = new ToolServices(nopicRoot))
            using (var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(10)))
            {
                tools.OpenWiki(timeout.Token);
                ToolServicesSnapshot snap = tools.GetSnapshot();
                Assert(snap.WikiRunning && snap.MountedZims.SequenceEqual(discovered) &&
                    snap.UnconfirmedZims.Count == 0 && snap.MountedZims.IsReadOnly && snap.UnconfirmedZims.IsReadOnly,
                    "OPDS confirms all three mounted books in candidate order");
                Assert(File.ReadAllLines(Path.Combine(nopicRoot, "wiki.requests")).SequenceEqual(
                    new[] { "/", "/catalog/v2/entries?count=-1" }), "the root probe precedes the full catalog request");
                string[] wikiArgs = new JavaScriptSerializer().Deserialize<string[]>(File.ReadAllText(Path.Combine(nopicRoot, "wiki.args.json")));
                var zimArgs = wikiArgs.Where(a => a.EndsWith(".zim", StringComparison.OrdinalIgnoreCase)).ToList();
                Assert(zimArgs.Count == 3 &&
                    zimArgs[0].EndsWith("wikipedia_zh_all_nopic_2026-07.zim", StringComparison.OrdinalIgnoreCase) &&
                    zimArgs.Any(a => a.EndsWith("wikimed_zh_all_2026-10.zim", StringComparison.OrdinalIgnoreCase)) &&
                    zimArgs.Any(a => a.EndsWith("engineering_en_2026-11.zim", StringComparison.OrdinalIgnoreCase)) &&
                    !zimArgs.Any(a => a.Contains("empty_broken")),
                    "kiwix-serve receives all valid candidate libraries across resources/wiki and resources/zim");
            }
        }

        private static void CheckWikiPagination(string root)
        {
            foreach (string mode in new[] { "pages", "no-next", "cross-origin", "cycle", "page-failed",
                "bad-total", "changed-total", "duplicate", "page-limit" })
            {
                string folder = Path.Combine(root, mode);
                Prepare(folder, "runtimes/windows-x64-kiwix/kiwix-serve.exe");
                for (int i = 0; i < 58; i++)
                    Seed(folder, "resources/wiki/" + Book(i) + ".zim", ZimHeader);
                File.WriteAllText(Path.Combine(folder, "mock-wiki-mode.txt"), "paging-" + mode);
                using (var tools = new ToolServices(folder))
                using (var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(20)))
                {
                    tools.OpenWiki(timeout.Token);
                    ToolServicesSnapshot snap = tools.GetSnapshot();
                    string[] requests = File.ReadAllLines(Path.Combine(folder, "wiki.requests"));
                    int pages = mode == "pages" ? 6 : mode == "page-limit" ? 64 :
                        mode == "page-failed" || mode == "changed-total" || mode == "duplicate" ? 2 : 1;
                    Assert(requests.Length == pages + 1 && requests[0] == "/" &&
                        requests[1] == "/catalog/v2/entries?count=-1" &&
                        requests.Skip(2).Select((p, i) => p == "/catalog/v2/entries?start=" + (10 * (i + 1))).All(ok => ok),
                        "only visit distinct same-origin next pages up to the cap " + mode);
                    int count = mode == "pages" ? 58 : mode == "changed-total" ? 20 : 10;
                    Assert(snap.WikiRunning && snap.MountedZims.Count == count &&
                        snap.UnconfirmedZims.Count == 58 - count &&
                        snap.MountedZims.SequenceEqual(Enumerable.Range(0, count)
                            .Select(i => @"resources\wiki\" + Book(i) + ".zim")),
                        "only read and confirmed entries are mounted " + mode);
                    Assert(snap.WikiDiagnostics.Contains("kiwix_catalog_truncated") == (mode != "pages"),
                        "distinguish complete, truncated and invalid catalogs " + mode);
                    if (mode == "no-next")
                        Assert(snap.WikiDiagnostics.Contains("10 / 58"), "display the incomplete total");
                }
            }
        }

        private static string Book(int i)
        {
            return "book_" + i.ToString("D2", CultureInfo.InvariantCulture);
        }

        private static string PagedFeed(string mode, string path, string feed, ref string status)
        {
            int start = path.EndsWith("?count=-1", StringComparison.Ordinal) ? 0 :
                Int32.Parse(path.Substring(path.IndexOf('=') + 1), CultureInfo.InvariantCulture);
            if (mode == "page-failed" && start > 0) { status = "503 Unavailable"; return ""; }
            string total = mode == "bad-total" ? "-1" : mode == "changed-total" && start > 0 ? "20" :
                mode == "duplicate" ? "20" : mode == "page-limit" || mode == "cycle" || mode == "cross-origin" ? "10" : "58";
            var xml = new StringBuilder(feed);
            xml.Append("<s:totalResults xmlns:s='http://a9.com/-/spec/opensearch/1.1/'>")
                .Append(total).Append("</s:totalResults>");
            int offset = mode == "duplicate" || mode == "page-limit" ? 0 : start;
            for (int i = offset; i < Math.Min(58, offset + 10); i++)
                xml.Append("<entry><id>urn:book:").Append(Book(i)).Append("</id><k:name>")
                    .Append(Book(i)).Append("</k:name></entry>");
            string next = null;
            if (mode == "cross-origin") next = "http://127.0.0.1:1/catalog/elsewhere";
            else if (mode == "cycle") next = "?count=-1";
            else if (mode == "page-limit" || (mode == "pages" && start + 10 < 58) ||
                (start == 0 && (mode == "duplicate" || mode == "changed-total" || mode == "page-failed")))
                next = "?start=" + (start + 10).ToString(CultureInfo.InvariantCulture);
            if (next != null) xml.Append("<link rel='next' href='").Append(next).Append("'/>");
            return xml.Append("</feed>").ToString();
        }

        private static void CheckWikiCatalog(string root)
        {
            foreach (string mode in new[] { "partial", "empty", "failed", "uncounted", "legacy", "redirect", "invalid", "ambiguous" })
            {
                string folder = Path.Combine(root, mode);
                Prepare(folder, "runtimes/windows-x64-kiwix/kiwix-serve.exe");
                Seed(folder, "resources/wiki/devdocs/manual en_2026-11.zim", ZimHeader);
                Seed(folder, "resources/wiki/wikipedia_zh_all_mini_2026-10.zim", ZimHeader);
                Seed(folder, "resources/zim/wikipedia_zh_all_mini_2026-12.zim", ZimHeader);
                File.WriteAllText(Path.Combine(folder, "mock-wiki-mode.txt"), mode);
                using (var tools = new ToolServices(folder))
                using (var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(15)))
                {
                    tools.OpenWiki(timeout.Token);
                    ToolServicesSnapshot snap = tools.GetSnapshot();
                    string[] requests = File.ReadAllLines(Path.Combine(folder, "wiki.requests"));
                    Assert(snap.WikiRunning && requests[0] == "/" && requests[1] == "/catalog/v2/entries?count=-1",
                        "only a healthy loopback service is queried for mounts " + mode);
                    if (mode == "partial" || mode == "uncounted" || mode == "legacy")
                    {
                        Assert(snap.MountedZims.SequenceEqual(new[] { @"resources\wiki\devdocs\manual en_2026-11.zim" }) &&
                            snap.UnconfirmedZims.Count == 2 && snap.UnconfirmedZims.All(path => path.Contains("wikipedia_zh")),
                            "only one matching content link confirms a book " + mode);
                    }
                    else
                    {
                        string code = mode == "empty" || mode == "ambiguous" ? "kiwix_catalog_empty" : "kiwix_catalog_unavailable";
                        Assert(snap.MountedZims.Count == 0 && snap.UnconfirmedZims.Count == 3 && snap.WikiDiagnostics.Contains(code),
                            "an unusable catalog cannot promote candidates to mounted books " + mode);
                    }
                    Assert(snap.UnconfirmedZims.All(path => snap.WikiDiagnostics.Contains("zim_unconfirmed:" + path)),
                        "each unconfirmed candidate has a distinct diagnostic " + mode);
                    if (mode == "legacy" || mode == "redirect" || mode == "failed")
                        Assert(requests.SequenceEqual(new[] { "/", "/catalog/v2/entries?count=-1",
                            "/catalog/v2/entries", "/catalog/root.xml" }), "fallback uses only known local OPDS routes " + mode);
                    else if (mode == "uncounted") Assert(requests.Length == 3 && requests[2] == "/catalog/v2/entries",
                        "an older v2 endpoint can omit the count parameter");
                    else if (mode == "empty") Assert(requests.Length == 2, "a valid empty feed cannot be overwritten by fallback");
                }
            }
        }

        private static void CheckConcurrentLazyStartAndRetryAfterFailure(string root)
        {
            // MINOR-8: Concurrent OpenLibrary / OpenCodingWorkbench / OpenWiki share a single startup task,
            // and failure cleans stale handles so subsequent retry on the SAME ToolServices instance succeeds.
            Prepare(root, "runtimes/windows-x64-ke-web/ke-web.exe");
            Prepare(root, "runtimes/windows-x64-kiwix/kiwix-serve.exe");
            Seed(root, "resources/wiki/wikipedia_zh_top_mini_2026-12.zim", ZimHeader);

            File.WriteAllText(Path.Combine(root, "mock-web-mode.txt"), "exit");
            using (var tools = new ToolServices(root))
            using (var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(30)))
            {
                // 1. First attempt fails; stale handle/task must be cleared.
                Expect<InvalidOperationException>(() => tools.OpenLibrary(timeout.Token, null),
                    "initial web failure propagates cleanly");
                Assert(!tools.GetSnapshot().WebRunning, "failed web startup leaves snapshot not running");

                // 2. Restore healthy mode and fire 4 concurrent callers on the SAME ToolServices instance.
                File.WriteAllText(Path.Combine(root, "mock-web-mode.txt"), "slow-ready");
                File.Delete(Path.Combine(root, "web.starts"));
                tools.SetModelBinding("http://127.0.0.1:50009/", 8192);
                var webTasks = new Task<string>[4];
                for (int i = 0; i < 4; i++)
                {
                    int idx = i;
                    webTasks[i] = Task.Run(() => idx % 2 == 0
                        ? tools.OpenLibrary(timeout.Token)
                        : tools.OpenCodingWorkbench(timeout.Token));
                }
                Task.WaitAll(webTasks);
                int firstPort = new Uri(webTasks[0].Result).Port;
                Assert(webTasks.All(t => new Uri(t.Result).Port == firstPort),
                    "concurrent OpenLibrary/OpenCodingWorkbench callers all receive the same live web port");
                Assert(File.ReadAllLines(Path.Combine(root, "web.starts")).Length == 1,
                    "concurrent lazy web startup spawns exactly one ke-web process after prior failure");

                // 3. Fire 4 concurrent OpenWiki callers.
                var wikiTasks = new Task<string>[4];
                for (int i = 0; i < 4; i++)
                    wikiTasks[i] = Task.Run(() => tools.OpenWiki(timeout.Token));
                Task.WaitAll(wikiTasks);
                Assert(wikiTasks.All(t => t.Result == wikiTasks[0].Result),
                    "concurrent OpenWiki callers all share the same kiwix URL");
                Assert(File.ReadAllLines(Path.Combine(root, "wiki.starts")).Length == 1,
                    "concurrent lazy wiki startup spawns exactly one kiwix process");
                ToolServicesSnapshot snap = tools.GetSnapshot();
                Assert(snap.WebRunning && snap.WikiRunning && snap.WebUrl != null && snap.WikiUrl != null,
                    "immutable ToolServicesSnapshot reflects both live web and wiki services");
            }
            Assert(Exited(ReadPid(root, "web.pid")) && Exited(ReadPid(root, "wiki.pid")),
                "concurrently started web and wiki processes exit cleanly on dispose");
        }

        private static void CheckLanShareAndAsyncStop(string root)
        {
            Prepare(root, "runtimes/windows-x64-ke-web/ke-web.exe");
            int lanPid;
            string qrUrl;
            using (var tools = new ToolServices(root))
            {
                using (var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(10)))
                {
                    tools.SetModelBinding("http://127.0.0.1:50003/", 2048);
                    qrUrl = tools.StartLanShare(timeout.Token);
                    Assert(tools.IsLanShareRunning && qrUrl.EndsWith("/lan/", StringComparison.Ordinal),
                        "StartLanShare launches ke-web in --lan-readonly mode and returns /lan/ QR URL");
                    Assert(tools.StartLanShare(timeout.Token) == qrUrl,
                        "repeat StartLanShare reuses the active LAN read-only service");
                }
                lanPid = ReadPid(root, "web.pid");
                string[] lanArgs = new JavaScriptSerializer().Deserialize<string[]>(File.ReadAllText(Path.Combine(root, "web.args.json")));
                Assert(lanArgs.Contains("--lan-readonly") && lanArgs.Contains("--llama-url") &&
                    lanArgs.Contains("--ctx") && lanArgs[Array.IndexOf(lanArgs, "--ctx") + 1] == "2048",
                    "LAN share passes --lan-readonly, local --llama-url and effective --ctx");
                Assert(!Exited(lanPid), "LAN share process is running");
                StopResult stopRes = tools.StopLanShareAsync().GetAwaiter().GetResult();
                Assert(stopRes.ExitedCleanly && !stopRes.TimedOut && !tools.IsLanShareRunning && Exited(lanPid),
                    "StopLanShareAsync stops owned LAN share process asynchronously and confirms exit");
            }
        }

        private static void CheckModelLifecycle(string root)
        {
            Prepare(root, "runtimes/windows-x64-ke-web/ke-web.exe");
            int webPid, lanPid;
            string web, lan;
            using (var tools = new ToolServices(root))
            using (var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(20)))
            {
                web = tools.OpenLibrary(timeout.Token);
                webPid = ReadPid(root, "web.pid");
                lan = tools.StartLanShare(timeout.Token);
                lanPid = ReadPid(root, "web.pid");
                Assert(webPid != lanPid, "Web and LAN have independent readers");
                CheckBinding(root, webPid, null, 4096, null, 0);
                CheckBinding(root, lanPid, null, 4096, null, 0);
                long generation = 0;
                var first = new EffectiveRuntimeConfig("first", "first", 2048, null, null,
                    "http://127.0.0.1:50101/", null, false);
                var second = new EffectiveRuntimeConfig("second", "second", 16384, null, null,
                    "http://127.0.0.1:50102/", null, false);
                foreach (var cfg in new[] { first, second, first.WithEndpoint(second.ModelEndpoint), null })
                {
                    tools.SetModelBinding(cfg);
                    string endpoint = cfg == null ? null : cfg.ModelEndpoint;
                    int context = cfg == null ? 4096 : cfg.ContextSize;
                    string modelId = cfg == null ? null : cfg.ModelId;
                    generation++;
                    Assert(tools.CurrentModel.Generation == generation && tools.CurrentModel.ModelId == modelId,
                        "one new generation per publication, including same endpoint and revocation");
                    CheckBinding(root, webPid, endpoint, context, modelId, generation);
                    CheckBinding(root, lanPid, endpoint, context, modelId, generation);
                    string query = "?chat=" + Uri.EscapeDataString(endpoint ?? "");
                    Assert(tools.OpenCodingWorkbench(timeout.Token).EndsWith(query, StringComparison.Ordinal) &&
                        tools.StartLanShare(timeout.Token) == lan &&
                        tools.OpenLibrary(timeout.Token) == web + Uri.EscapeDataString(endpoint ?? ""),
                        "current chat link and stable LAN/Web ports match the live pair");
                }
                Assert(File.ReadAllLines(Path.Combine(root, "web.starts")).Length == 2,
                    "all changes were applied to the original readers");
            }
            Assert(Exited(webPid) && Exited(lanPid) && !Listening(new Uri(web).Port) && !Listening(new Uri(lan).Port),
                "disposing both readers after model switches releases every listener");
        }

        private static void CheckModelTransitionDuringStartup(string root)
        {
            Prepare(root, "runtimes/windows-x64-ke-web/ke-web.exe");
            using (var tools = new ToolServices(root))
            using (var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(20)))
            {
                string mode = Path.Combine(root, "mock-web-mode.txt");
                File.WriteAllText(mode, "slow-ready");
                Task<string> opening = Task.Run(() => tools.OpenLibrary(timeout.Token));
                int webPid = ReadPid(root, "web.pid");
                tools.SetModelBinding("http://127.0.0.1:50103/", 8192);
                opening.GetAwaiter().GetResult();
                CheckBinding(root, webPid, "http://127.0.0.1:50103/", 8192);
                Expect<FormatException>(() => tools.SetModelBinding("http://example.com:80/", 2048),
                    "reject a non-local endpoint before updating any reader");
                Expect<ArgumentOutOfRangeException>(() => tools.SetModelBinding(null, 511),
                    "invalid context cannot replace an active binding");
                CheckBinding(root, webPid, "http://127.0.0.1:50103/", 8192, "manual", 1);
                var first = new EffectiveRuntimeConfig("actual-model", "label", 8192, null, null,
                    "http://127.0.0.1:50103/", null, false);
                foreach (string fault in new[] { "bad-ack", "wrong-version", "wrong-model", "wrong-event" })
                {
                    tools.SetModelBinding(first);
                    File.WriteAllText(mode, fault);
                    tools.StartLanShare(timeout.Token);
                    int lanPid = ReadPid(root, "web.pid");
                    CheckBinding(root, lanPid, first.ModelEndpoint, first.ContextSize, first.ModelId,
                        tools.CurrentModel.Generation);
                    tools.SetModelBinding(null);
                    Assert(Exited(lanPid) && !tools.GetSnapshot().LanShareRunning,
                        "incorrect " + fault + " acknowledgement shuts down the affected reader");
                    CheckBinding(root, webPid, null, 4096, null, tools.CurrentModel.Generation);
                }
            }
        }

        private static void CheckStopDuringPublication(string root)
        {
            string exe = Prepare(root, "runtimes/mock/slow.exe");
            using (var tools = new ToolServices(root))
            using (var entered = new ManualResetEventSlim())
            using (var release = new ManualResetEventSlim())
            using (var caller = new CancellationTokenSource())
            {
                var slot = new ToolServices.ServiceSlot("slow");
                Func<CancellationToken, OwnedTool> launch = token =>
                    OwnedTool.Start(root, slot.Name, exe, "--mock-idle", false);
                Task<OwnedTool> startup = Task.Run(() => tools.EnsureService(slot, launch, caller.Token,
                    (tool, token) =>
                    {
                        // Hold a real child immediately before publication. Deliberately
                        // ignore cancellation to exercise the atomic generation check.
                        entered.Set();
                        if (!release.Wait(TimeSpan.FromSeconds(15))) throw new TimeoutException();
                    }));
                try
                {
                    Assert(entered.Wait(TimeSpan.FromSeconds(10)), "startup reaches the publication barrier");
                    int pid = ReadPid(root, "idle.pid");
                    long generation = slot.Generation;
                    Task<StopResult> stopping = tools.StopSlotAsync(slot);
                    caller.Cancel();
                    Assert(slot.Generation > generation && slot.StartingCts.IsCancellationRequested &&
                        slot.Stopping && slot.Current == null && !stopping.IsCompleted && !Exited(pid),
                        "stop invalidates the generation and cannot report success before startup settles");
                    Assert(Object.ReferenceEquals(stopping, tools.StopSlotAsync(slot)),
                        "simultaneous stops share the same pending task");
                    Expect<OperationCanceledException>(() => tools.EnsureService(slot, launch, CancellationToken.None),
                        "a new waiter cannot reuse a cancelled generation");
                    release.Set();
                    Expect<OperationCanceledException>(() => startup.GetAwaiter().GetResult(),
                        "cancelled starter never returns its obsolete process");
                    Assert(stopping.Wait(TimeSpan.FromSeconds(10)) && stopping.Result.ExitedCleanly &&
                        Exited(pid) && slot.Current == null && slot.Starting == null &&
                        slot.PendingCleanup == null && !slot.Stopping,
                        "stop waits for rejected publication and verifies cleanup of the orphan");
                    OwnedTool retry = tools.EnsureService(slot, launch, CancellationToken.None);
                    Assert(slot.Generation > generation && slot.Current == retry && !retry.HasExited,
                        "a fresh generation can start after cleanup");
                }
                finally
                {
                    release.Set();
                    tools.StopSlotAsync(slot).GetAwaiter().GetResult();
                }
            }
        }

        private static void CheckCancelledWaiter(string root)
        {
            string exe = Prepare(root, "runtimes/mock/shared.exe");
            using (var tools = new ToolServices(root))
            using (var entered = new ManualResetEventSlim())
            using (var release = new ManualResetEventSlim())
            using (var caller = new CancellationTokenSource())
            {
                var slot = new ToolServices.ServiceSlot("shared");
                Func<CancellationToken, OwnedTool> launch = token =>
                    OwnedTool.Start(root, slot.Name, exe, "--mock-idle", false);
                Task<OwnedTool> first = Task.Run(() => tools.EnsureService(slot, launch, caller.Token,
                    (tool, token) =>
                    {
                        entered.Set();
                        if (!release.Wait(TimeSpan.FromSeconds(15))) throw new TimeoutException();
                    }));
                try
                {
                    Assert(entered.Wait(TimeSpan.FromSeconds(10)), "shared startup reaches its barrier");
                    Task<OwnedTool> second = Task.Run(() => tools.EnsureService(slot, launch, CancellationToken.None));
                    Assert(SpinWait.SpinUntil(() => { lock (slot.Sync) { return slot.WaiterCount == 2; } }, 5000),
                        "two callers share one generation");
                    caller.Cancel();
                    Expect<OperationCanceledException>(() => first.GetAwaiter().GetResult(),
                        "one waiter can cancel independently");
                    Assert(!slot.StartingCts.IsCancellationRequested && !slot.Stopping,
                        "a remaining waiter keeps the shared startup alive");
                    release.Set();
                    Assert(second.Wait(TimeSpan.FromSeconds(10)) && second.Result == slot.Current &&
                        !second.Result.HasExited, "a surviving waiter receives the published process");
                }
                finally
                {
                    release.Set();
                    tools.StopSlotAsync(slot).GetAwaiter().GetResult();
                }
            }
        }

        private static void CheckUnshareable(string root)
        {
            Prepare(root, "runtimes/windows-x64-ke-web/ke-web.exe");
            using (var tools = new ToolServices(root))
            using (var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(20)))
            {
                foreach (string mode in new[] { "unshareable", "no-share-status" })
                {
                    File.WriteAllText(Path.Combine(root, "mock-web-mode.txt"), mode);
                    Expect<InvalidOperationException>(() => tools.StartLanShare(timeout.Token),
                        "LAN ready must explicitly confirm shareability " + mode);
                    Assert(!tools.IsLanShareRunning && tools.LanShareUrl == null &&
                        Exited(ReadPid(root, "web.pid")) && tools.LanShareDiagnostics.Contains("共享不可用") &&
                        (mode != "unshareable" || tools.LanShareDiagnostics.Contains("mock_unavailable")),
                        "LAN failure keeps a diagnostic and cleans up before returning");
                }
            }
        }

        private static void CheckNestedZimsAndCommandLimit(string root)
        {
            string[] allowed = new[] { "resources/wiki/main.zim", "resources/wiki/devdocs/csharp.zim",
                "resources/wiki/tier-b/repair.ZIM", "resources/zim/more.zim", "resources/zim/a/b/c/d/deep.zim" };
            foreach (string path in allowed) Seed(root, path, ZimHeader);
            Seed(root, "resources/zim/a/b/c/d/e/too-deep.zim", ZimHeader);
            Seed(root, "resources/wiki/fake.zim", Encoding.ASCII.GetBytes("plain text"));
            Seed(root, "resources/wiki/empty.zim", new byte[0]);
            Seed(root, "resources/wiki/short.zim", new byte[] { 0x5a, 0x49, 0x4d });
            Seed(root, "resources/wiki/wrong-version.zim", new byte[] { 0x5a, 0x49, 0x4d, 0x05 });
            Seed(root, "untrusted/hidden.zim", ZimHeader);

            // A directory junction works on NTFS without developer mode or elevated
            // privileges. Pass paths as environment values, never as shell syntax.
            string link = Path.Combine(root, "resources", "wiki", "linked");
            var createLink = new ProcessStartInfo(
                Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe"),
                "-NoProfile -NonInteractive -Command \"New-Item -ItemType Junction -Path $env:KE_LINK -Target $env:KE_TARGET -ErrorAction Stop | Out-Null\"")
            {
                UseShellExecute = false, CreateNoWindow = true
            };
            createLink.EnvironmentVariables["KE_LINK"] = link;
            createLink.EnvironmentVariables["KE_TARGET"] = Path.Combine(root, "untrusted");
            using (Process child = Process.Start(createLink))
            {
                Assert(child.WaitForExit(15000) && child.ExitCode == 0 &&
                    (File.GetAttributes(link) & FileAttributes.ReparsePoint) != 0,
                    "fixture has an actual Windows reparse point");
            }
            var diagnostics = new List<string>();
            List<string> found = ToolServices.DiscoverZimFiles(root, diagnostics);
            Assert(found.Count == allowed.Length && allowed.All(path => found.Contains(path.Replace('/', '\\'))),
                "nested devdocs, tier-b, wiki and zim are discovered to depth four only");
            Assert(diagnostics.Count(line => line.Contains("文件头无效")) == 4 &&
                diagnostics.Any(line => line.Contains("重解析点") && line.Contains("linked")) &&
                diagnostics.Any(line => line.Contains("扫描深度")),
                "fake, empty, short, wrong ZIM version, linked directory and excessive depth are diagnosed");

            string exe = Path.Combine(root, "kiwix serve.exe");
            diagnostics.Clear();
            List<string> candidateZims;
            var many = Enumerable.Range(0, 1800).Select(i => "resources\\wiki\\item " +
                i.ToString("D4", CultureInfo.InvariantCulture) + ".zim").Reverse().ToList();
            many.Add("resources\\wiki\\wikipedia_zh_all_maxi.zim");
            string args = ToolServices.BuildWikiArguments(exe, 50000, many, out candidateZims, diagnostics);
            int overhead = OwnedTool.QuotePath(exe).Length + 2;
            Assert(overhead + args.Length <= ToolServices.WikiCommandLimit &&
                candidateZims.Count < many.Count && candidateZims[0].Contains("wikipedia_zh_all_maxi") &&
                candidateZims[1].EndsWith("item 0000.zim", StringComparison.Ordinal) &&
                diagnostics.Any(line => line.Contains("截断")),
                "long Kiwix commands truncate with an explicit warning and retain high-priority libraries");
            many.Reverse();
            List<string> candidatesAgain;
            Assert(ToolServices.BuildWikiArguments(exe, 50000, many, out candidatesAgain, diagnostics) == args &&
                candidateZims.SequenceEqual(candidatesAgain), "truncation does not depend on directory enumeration order");

            diagnostics.Clear();
            string prefix = ToolServices.BuildWikiArguments(exe, 50000, new string[0], out candidateZims, diagnostics);
            string exact = new string('x', ToolServices.WikiCommandLimit - overhead - prefix.Length - 3);
            string atLimit = ToolServices.BuildWikiArguments(exe, 50000, new[] { exact }, out candidateZims, diagnostics);
            Assert(overhead + atLimit.Length == ToolServices.WikiCommandLimit && candidateZims.Count == 1 &&
                diagnostics.Count == 0, "exact bound includes executable, quoting, spaces and terminal NUL");
            ToolServices.BuildWikiArguments(exe, 50000, new[] { exact + "x" }, out candidateZims, diagnostics);
            Assert(candidateZims.Count == 0 && diagnostics.Count == 1, "one extra UTF-16 unit forces truncation");
        }

        private static void CheckOwnedToolStopTimeout(string root)
        {
            // MAJOR-13: OwnedTool.Stop explicitly checks WaitForExit return value and diagnoses timeout.
            string exe = Prepare(root, "runtimes/windows-x64-whisper/whisper-cli.exe");
            using (OwnedTool idle = OwnedTool.Start(root, "idle-stop-test", exe, "--mock-idle", false))
            {
                WaitForFile(Path.Combine(root, "idle.pid"));
                int pid = ReadPid(root, "idle.pid");
                StopResult timedOut = idle.Stop(20, 40, false);
                Assert(!timedOut.ExitedCleanly && timedOut.TimedOut && timedOut.ProcessId == pid &&
                    timedOut.Diagnostic.Contains("超时") && !idle.HasExited,
                    "OwnedTool.Stop reports WaitForExit timeout honestly without faking clean exit");
                StopResult killed = idle.Stop();
                Assert(killed.ExitedCleanly && !killed.TimedOut && Exited(pid),
                    "OwnedTool.Stop kills and confirms clean exit afterwards");
            }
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
                    Expect<InvalidOperationException>(() => tools.OpenLibrary(timeout.Token, null),
                        "early exit or mismatched initial binding is rejected: " + mode);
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

        private static void CheckBinding(string root, int pid, string endpoint, int context,
            string modelId = null, long generation = -1)
        {
            var binding = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(
                File.ReadAllText(Path.Combine(root, pid + ".binding.json")));
            if (generation >= 0)
                Assert(Object.Equals(binding["model_id"], modelId) &&
                    Convert.ToInt64(binding["generation"], CultureInfo.InvariantCulture) == generation,
                    "reader has the published model identity and version " + generation);
            Assert(!Exited(pid) && Object.Equals(binding["url"], endpoint) && Object.Equals(binding["ctx"], context),
                "live reader " + pid + " acknowledged " + (endpoint ?? "unbound") + " ctx " + context);
        }

        private static int MockWeb(string[] args)
        {
            File.WriteAllText("web.pid", Process.GetCurrentProcess().Id.ToString());
            File.AppendAllText("web.starts", Process.GetCurrentProcess().Id + "\n");
            File.WriteAllText("web.args.json", new JavaScriptSerializer().Serialize(args));
            string mode = File.Exists("mock-web-mode.txt") ? File.ReadAllText("mock-web-mode.txt") : "ready";
            if (mode == "exit") { Console.Error.WriteLine("mock startup failure"); return 17; }
            if (mode == "slow-ready") Thread.Sleep(200);
            var listener = new TcpListener(IPAddress.Loopback, 0);
            listener.Start();
            int port = ((IPEndPoint)listener.LocalEndpoint).Port;
            Task.Run(() => Respond(listener));
            var ready = new Dictionary<string, object>();
            ready["event"] = "ready";
            ready["url"] = mode == "bad-ready" ? "http://example.com/" : "http://127.0.0.1:" + port + "/";
            if (args.Contains("--lan-readonly") && mode != "no-share-status")
            {
                ready["shareable"] = mode != "unshareable";
                if (mode == "unshareable") ready["unavailable_reason"] = "mock_unavailable";
            }
            var json = new JavaScriptSerializer();
            string bindingPath = Process.GetCurrentProcess().Id + ".binding.json";
            string endpoint = args.Contains("--llama-url") ? args[Array.IndexOf(args, "--llama-url") + 1] : null;
            int context = Int32.Parse(args[Array.IndexOf(args, "--ctx") + 1], CultureInfo.InvariantCulture);
            string modelId = args.Contains("--model-id") ? args[Array.IndexOf(args, "--model-id") + 1] : null;
            long generation = Int64.Parse(args[Array.IndexOf(args, "--generation") + 1], CultureInfo.InvariantCulture);
            ready["model_id"] = modelId;
            ready["generation"] = mode == "wrong-ready-version" ? generation - 1 : generation;
            ready["effective_ctx"] = context;
            File.WriteAllText(bindingPath, json.Serialize(new { url = endpoint, ctx = context,
                model_id = modelId, generation = generation }));
            Console.WriteLine(json.Serialize(ready));
            Console.Out.Flush();
            // Observe the actual UTF-8 input, with no BOM detection or console code-page conversion.
            var utf8 = new UTF8Encoding(false, true);
            using (var input = new StreamReader(Console.OpenStandardInput(), utf8, false))
            {
                string line;
                while ((line = input.ReadLine()) != null)
                {
                    if (line.Length == 0 || line[0] != '{') return 18;
                    var command = json.Deserialize<Dictionary<string, object>>(line);
                    if (!Object.Equals(command["event"], "model")) return 19;
                    File.WriteAllBytes(bindingPath, utf8.GetBytes(line));
                    string id = mode == "bad-ack" ? "stale" : (string)command["id"];
                    generation = Convert.ToInt64(command["generation"], CultureInfo.InvariantCulture);
                    string kind = command["url"] == null ? "model-unbound" : "model-bound";
                    Console.WriteLine(json.Serialize(new {
                        @event = mode == "wrong-event" ? "model-bound" : kind, id = id,
                        model_id = mode == "wrong-model" ? "stale" : command["model_id"],
                        generation = mode == "wrong-version" ? generation - 1 : generation
                    }));
                    Console.Out.Flush();
                }
            }
            File.WriteAllText("web.eof", "EOF");
            listener.Stop();
            return 0;
        }

        private static int MockWiki(string[] args)
        {
            File.WriteAllText("wiki.pid", Process.GetCurrentProcess().Id.ToString());
            File.AppendAllText("wiki.starts", Process.GetCurrentProcess().Id + "\n");
            File.WriteAllText("wiki.args.json", new JavaScriptSerializer().Serialize(args));
            int port = Int32.Parse(args.Single(value => value.StartsWith("--port=", StringComparison.Ordinal)).Substring(7), CultureInfo.InvariantCulture);
            var listener = new TcpListener(IPAddress.Loopback, port);
            listener.Start();
            Respond(listener, File.Exists("mock-wiki-mode.txt") ? File.ReadAllText("mock-wiki-mode.txt") : "complete");
            return 0;
        }

        private static string MockCatalog(string mode, string path, out string status)
        {
            status = "200 OK";
            const string feed = "<feed xmlns='http://www.w3.org/2005/Atom' xmlns:k='http://kiwix.org/OPDS'>";
            if (mode.StartsWith("paging-", StringComparison.Ordinal))
                return PagedFeed(mode.Substring(7), path, feed, ref status);
            if (mode == "failed") { status = "500 Server Error"; return "error"; }
            if (mode == "uncounted" && path.Contains("?")) { status = "400 Bad Request"; return "bad count"; }
            if (mode == "legacy" && path != "/catalog/root.xml") { status = "404 Not Found"; return "missing"; }
            if (mode == "redirect" && path != "/untrusted") { status = "302 Found\r\nLocation: /untrusted"; return ""; }
            if (mode == "empty") return feed + "</feed>";
            if (mode == "invalid") return "<!DOCTYPE feed [<!ENTITY book 'manual en_2026-11'>]>" +
                feed + "<entry><name>&book;</name></entry></feed>";
            if (mode == "ambiguous") return feed + "<entry><name>wikipedia_zh_all_mini</name></entry>" +
                "<entry><name>manual en</name><link href='/content/manual%20en_2025-01/'/></entry></feed>";
            if (mode != "complete")
                return feed + "<entry><id>urn:uuid:other</id><link type='text/html' href='/content/manual%20en_2026-11/'/>" +
                    "</entry><entry><name>not-a-candidate</name></entry></feed>";
            return feed +
                "<entry><id>urn:uuid:example</id><k:name>wikipedia_zh_all_nopic</k:name></entry>" +
                "<entry><link type='text/html' href='/content/engineering_en_2026-11/'/></entry>" +
                "<entry><id>wikimed_zh_all_2026-10</id></entry>" +
                "<entry><k:name>wikipedia_zh_top_mini</k:name></entry>" +
                "<entry><k:name>wikipedia_zh_all_maxi</k:name></entry></feed>";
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

        private static void Respond(TcpListener listener, string wikiMode = null)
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
                        string[] request = (reader.ReadLine() ?? "").Split(' ');
                        if (request.Length < 2) continue;
                        string path = request[1];
                        string line;
                        do { line = reader.ReadLine(); } while (!String.IsNullOrEmpty(line));
                        string status = "200 OK", body = "OK";
                        if (wikiMode != null)
                        {
                            File.AppendAllText("wiki.requests", path + "\n");
                            if (path != "/") body = MockCatalog(wikiMode, path, out status);
                        }
                        byte[] response = Encoding.UTF8.GetBytes("HTTP/1.1 " + status + "\r\nContent-Length: " +
                            Encoding.UTF8.GetByteCount(body).ToString(CultureInfo.InvariantCulture) +
                            "\r\nContent-Type: application/atom+xml; charset=utf-8\r\nConnection: close\r\n\r\n" + body);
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
            string cfgPath = ToolServices.WriteCodexConfig(root, "http://127.0.0.1:54321/", "qwen-9b", 12288);
            Assert(File.Exists(cfgPath), "codex config.toml written under root/user/codex-home");
            string toml = File.ReadAllText(cfgPath, new UTF8Encoding(false, true));
            Assert(toml.Contains("model = \"qwen-9b\"") &&
                   toml.Contains("base_url = \"http://127.0.0.1:54321/v1\"") &&
                   toml.Contains("model_context_window = 12288") &&
                   toml.Contains("wire_api = \"responses\""),
                "codex config.toml writes actual effective model_context_window instead of hardcoded 16384");

            string cfg8k = ToolServices.WriteCodexConfig(root, "http://127.0.0.1:54322/", "qwen35-4b-q4km", 8192);
            string toml8k = File.ReadAllText(cfg8k, new UTF8Encoding(false, true));
            Assert(toml8k.Contains("model_context_window = 8192") && !toml8k.Contains("model_context_window = 16384"),
                "codex config.toml reflects 8192 effective context accurately");

            Expect<ArgumentOutOfRangeException>(() => ToolServices.WriteCodexConfig(root, "http://127.0.0.1:54321/", "qwen-9b", 512),
                "codex config rejects absurdly small context window");
            Expect<FormatException>(() => ToolServices.WriteCodexConfig(root, "https://example.com/", "qwen-9b", 8192),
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
