using System;
using System.IO;
using System.Threading;

namespace KnowledgeEmber
{
    // This harness exercises the launcher's real backend while GUI access is unavailable.
    internal static class RunLiveServer
    {
        private static int Main(string[] args)
        {
            if (args.Length != 5)
            {
                Console.Error.WriteLine("Arguments required: bundle model backend vision stop-file");
                return 2;
            }
            string stopFile = Path.GetFullPath(args[4]);
            if (File.Exists(stopFile))
            {
                Console.Error.WriteLine("Stop file already exists.");
                return 2;
            }
            try
            {
                LaunchProfile profile = Bundle.Choose(Path.GetFullPath(args[0]), false,
                    args[1], args[2], Boolean.Parse(args[3]));
                Console.WriteLine(profile.Description);
                using (var timeout = new CancellationTokenSource(TimeSpan.FromMinutes(60)))
                using (ServerRun server = ServerRun.Start(profile))
                {
                    Console.CancelKeyPress += delegate(object sender, ConsoleCancelEventArgs e)
                    {
                        e.Cancel = true;
                        timeout.Cancel();
                    };
                    Console.WriteLine(server.Details);
                    server.WaitUntilReady(timeout.Token);
                    Console.WriteLine("READY " + server.Url);
                    Console.Out.Flush();
                    while (!File.Exists(stopFile) && !timeout.IsCancellationRequested)
                    {
                        if (server.HasExited)
                            throw new InvalidOperationException(server.Tail());
                        Thread.Sleep(250);
                    }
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
