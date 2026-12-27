// Run as a standalone SDK probe with ASP.NET Core and the SDK's two Roslyn references.
// Arguments: published ke-web.dll and the source directory src/KeWeb.
using System.Collections;
using System.Reflection;
using System.Text.RegularExpressions;
using Microsoft.CodeAnalysis;
using Microsoft.CodeAnalysis.CSharp;
using Microsoft.CodeAnalysis.CSharp.Syntax;
using Microsoft.CodeAnalysis.Operations;

var assembly = Assembly.Load(File.ReadAllBytes(args[0]));
var source = Path.GetFullPath(args[1]);
var root = Path.GetFullPath(Path.Combine(source, "..", ".."));
var rules = File.ReadAllBytes(Path.Combine(root, "config", "tier-a-rules.json"));
using (var resource = assembly.GetManifestResourceStream("KE.ReviewedRules")!)
{
    using var embedded = new MemoryStream();
    resource.CopyTo(embedded);
    if (!rules.AsSpan().SequenceEqual(embedded.ToArray())) throw new Exception("KE.ReviewedRules mismatch");
}

// Rebuild the exact six-line MSBuild receipt from the reviewed files. Do not
// use paths supplied by the assembly to decide what may be read.
string[] documents = ["core/KE.txt", "core/index.html", "core/locale-cn-card.html",
    "offgrid-power/index.html", "offgrid-power/OFFGRID-POWER.txt", "examples/powercalc/index.html"];
using (var resource = assembly.GetManifestResourceStream("KE.ReviewedCorpus")!)
{
    using var embedded = new MemoryStream();
    resource.CopyTo(embedded);
    var lines = documents.Select(name =>
    {
        var bytes = File.ReadAllBytes(Path.Combine(root, name));
        return $"{Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(bytes))} {bytes.Length} {name}\r\n";
    });
    var expected = System.Text.Encoding.UTF8.GetBytes(string.Concat(lines));
    if (!expected.AsSpan().SequenceEqual(embedded.ToArray())) throw new Exception("KE.ReviewedCorpus mismatch");
    Console.WriteLine($"KE.ReviewedCorpus={expected.Length} identical; documents={documents.Length}");
}

const BindingFlags Fields = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.DeclaredOnly;
const BindingFlags Static = Fields | BindingFlags.Static;
const BindingFlags Instance = Fields | BindingFlags.Instance;
int fields = 0, dynamicPatterns = 0;
foreach (var type in assembly.GetTypes())
foreach (var field in type.GetFields(Static).Where(f => typeof(Regex).IsAssignableFrom(f.FieldType)))
{
    var regex = (Regex)field.GetValue(null)!;
    if (regex.MatchTimeout <= TimeSpan.Zero) throw new Exception($"Infinite timeout: {type.Name}.{field.Name}");
    fields++;
}

// Policy records also hold per-instance Regex fields, including routes and bilingual pairs.
void CheckPatterns(object? item)
{
    if (item is null or string) return;
    if (item is Regex regex)
    {
        if (regex.MatchTimeout <= TimeSpan.Zero) throw new Exception("Infinite policy timeout");
        dynamicPatterns++;
    }
    else if (item is IDictionary map) CheckPatterns(map.Values);
    else if (item is IEnumerable sequence)
        foreach (var element in sequence) CheckPatterns(element);
    else if (item.GetType().Assembly == assembly || item is System.Runtime.CompilerServices.ITuple)
        foreach (var field in item.GetType().GetFields(Instance)) CheckPatterns(field.GetValue(item));
}
var index = assembly.GetType("KnowledgeEmber.Web.OfflineKnowledgeIndex", true)!;
var instance = Activator.CreateInstance(index, Instance, null, [root], null);
CheckPatterns(index.GetField("rules", Instance)!.GetValue(instance));
if (fields == 0 || dynamicPatterns == 0) throw new Exception("Missing published regexes or policy");

// Bind actual overloads, including aliases, nested arguments and target-typed new().
var usings = CSharpSyntaxTree.ParseText("""
    global using System;
    global using System.Collections.Generic;
    global using System.IO;
    global using System.Linq;
    global using System.Net.Http;
    global using System.Net.Http.Json;
    global using System.Threading;
    global using System.Threading.Tasks;
    global using Microsoft.AspNetCore.Builder;
    global using Microsoft.AspNetCore.Hosting;
    global using Microsoft.AspNetCore.Http;
    global using Microsoft.AspNetCore.Routing;
    global using Microsoft.Extensions.Configuration;
    global using Microsoft.Extensions.DependencyInjection;
    global using Microsoft.Extensions.Hosting;
    global using Microsoft.Extensions.Logging;
    """);
var options = new EnumerationOptions { RecurseSubdirectories = true, IgnoreInaccessible = false,
    AttributesToSkip = FileAttributes.ReparsePoint };
var trees = Directory.EnumerateFiles(source, "*.cs", options)
    .Where(path => !Path.GetRelativePath(source, path).Split(Path.DirectorySeparatorChar)
        .Any(segment => segment is "bin" or "obj"))
    .Select(path => CSharpSyntaxTree.ParseText(File.ReadAllText(path), path: path)).ToArray();
var references = ((string)AppContext.GetData("TRUSTED_PLATFORM_ASSEMBLIES")!)
    .Split(Path.PathSeparator).Select(path => MetadataReference.CreateFromFile(path));
var compilation = CSharpCompilation.Create("KeWebCheck", trees.Append(usings), references);
foreach (var error in compilation.GetDiagnostics().Where(d => d.Severity == DiagnosticSeverity.Error))
    throw new Exception(error.ToString());

bool Finite(IOperation value)
{
    if (value is IFieldReferenceOperation { Field: { IsStatic: true, IsReadOnly: true } field })
        return assembly.GetType(field.ContainingType.ToDisplayString())?.GetField(field.Name, Static)
            ?.GetValue(null) is TimeSpan t && t > TimeSpan.Zero;
    return value is IInvocationOperation call &&
        call.TargetMethod.Name is "FromSeconds" or "FromMilliseconds" &&
        call.Arguments.Skip(1).All(a => a.IsImplicit) &&
        call.Arguments[0].Value.ConstantValue is { HasValue: true } n &&
        Convert.ToDouble(n.Value) > 0;
}

int calls = 0, constructors = 0;
foreach (var tree in trees)
{
    var model = compilation.GetSemanticModel(tree);
    foreach (var node in tree.GetRoot().DescendantNodes().OfType<ExpressionSyntax>())
    {
        if (node is not (InvocationExpressionSyntax or BaseObjectCreationExpressionSyntax)) continue;
        if (model.GetSymbolInfo(node).Symbol is not IMethodSymbol method ||
            method.ContainingType?.ToDisplayString() != typeof(Regex).FullName) continue;
        if (method.MethodKind == MethodKind.Constructor) constructors++;
        else if (method.IsStatic && method.Name is not ("Escape" or "Unescape")) calls++;
        else continue;
        var arguments = model.GetOperation(node) switch
        {
            IInvocationOperation invocation => invocation.Arguments,
            IObjectCreationOperation creation => creation.Arguments,
            _ => throw new Exception($"Cannot inspect {node.GetLocation()}")
        };
        if (!arguments.Any(arg => arg.Parameter?.Type.ToDisplayString() == "System.TimeSpan" && Finite(arg.Value)))
            throw new Exception($"Missing finite timeout at {node.GetLocation().GetLineSpan()}: {node}");
    }
}
if (calls == 0 || constructors == 0) throw new Exception("Missing KeWeb source");
Console.WriteLine($"KE.ReviewedRules={rules.Length} identical; fields={fields}, policy={dynamicPatterns}, infinite=0; " +
    $"sources={trees.Length}, static={calls}, constructors={constructors}, unbounded=0");
