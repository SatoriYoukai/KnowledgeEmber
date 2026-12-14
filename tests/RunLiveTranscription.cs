using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;

namespace KnowledgeEmber
{
    // Exercises the real transcription and fresh-file saving core, independently of desktop input.
    internal static class RunLiveTranscription
    {
        private static int Main(string[] args)
        {
            Console.OutputEncoding = new UTF8Encoding(false);
            var json = new JavaScriptSerializer();
            if (args.Length != 3)
            {
                Console.Error.WriteLine(json.Serialize(new { error = "Arguments required: bundle-root input-wav fresh-output-txt" }));
                return 2;
            }
            var elapsed = Stopwatch.StartNew();
            ToolServices tools = null;
            string output = null;
            try
            {
                string root = Path.GetFullPath(args[0]);
                string input = Path.GetFullPath(args[1]);
                output = Path.GetFullPath(args[2]);
                if (File.Exists(output) || Directory.Exists(output))
                {
                    Console.Error.WriteLine(json.Serialize(new { error = "Output path already exists.", output = output }));
                    return 2;
                }
                using (var timeout = new CancellationTokenSource(TimeSpan.FromMinutes(30)))
                using (tools = new ToolServices(root))
                {
                    string text = tools.Transcribe(input, timeout.Token);
                    double transcriptionSeconds = elapsed.Elapsed.TotalSeconds;
                    TranscriptSaveResult saved = ToolServices.SaveTranscript(output, text);
                    if (saved.NeedsAttention) throw new IOException(saved.Message);
                    byte[] bytes = File.ReadAllBytes(output);
                    if (!bytes.SequenceEqual(new UTF8Encoding(false, true).GetBytes(text)))
                        throw new IOException("Saved UTF-8 bytes differ from the transcription text.");
                    Console.WriteLine(json.Serialize(new
                    {
                        bundleRoot = root,
                        inputWav = input,
                        outputTxt = output,
                        elapsedSeconds = elapsed.Elapsed.TotalSeconds,
                        transcriptionSeconds = transcriptionSeconds,
                        text = text,
                        utf8Bytes = bytes.Length,
                        utf8Base64 = Convert.ToBase64String(bytes),
                        TranscriptionDiagnostics = tools.TranscriptionDiagnostics
                    }));
                }
                return 0;
            }
            catch (Exception error)
            {
                Console.Error.WriteLine(json.Serialize(new
                {
                    error = error.ToString(),
                    elapsedSeconds = elapsed.Elapsed.TotalSeconds,
                    outputTxt = output,
                    TranscriptionDiagnostics = tools == null ? null : tools.TranscriptionDiagnostics
                }));
                return 1;
            }
        }
    }
}
