using System;
using System.IO;
using System.Threading;

namespace KnowledgeEmber
{
    // Real library-service integration, independently of native desktop input access.
    internal static class RunLiveTools
    {
        private static int Main(string[] args)
        {
            if (args.Length != 2)
            {
                Console.Error.WriteLine("Arguments required: bundle stop-file");
                return 2;
            }
            string stopFile = Path.GetFullPath(args[1]);
            if (File.Exists(stopFile))
            {
                Console.Error.WriteLine("Stop file already exists.");
                return 2;
            }
            try
            {
                using (var timeout = new CancellationTokenSource(TimeSpan.FromMinutes(60)))
                using (var tools = new ToolServices(Path.GetFullPath(args[0])))
                {
                    string url = tools.OpenLibrary(timeout.Token, null);
                    Console.WriteLine(tools.LibraryDiagnostics);
                    Console.WriteLine("READY " + url);
                    Console.Out.Flush();
                    while (!File.Exists(stopFile) && !timeout.IsCancellationRequested)
                        Thread.Sleep(250);
                }
                Console.WriteLine("STOPPED");
                return 0;
            }
            catch (Exception error)
            {
                Console.Error.WriteLine(error);
                return 1;
            }
        }
    }
}
