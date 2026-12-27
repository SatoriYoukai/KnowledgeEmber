using System.Globalization;
using System.Security.Cryptography;
using System.Text.Json;

namespace KnowledgeEmber.Web;

internal sealed partial class OfflineKnowledgeIndex
{
    private const string MapPath = "resources/maps/region-manifest.json";
    private const string MapReceipt = "build-records/map-receipt.json";

    private sealed record CorpusPin(long? Bytes, string Sha256)
    {
        internal bool Matches(byte[] data) =>
            (Bytes is null || Bytes == data.Length) && MatchesHash(Sha256, data);
    }

    private sealed record CorpusLocks(
        Dictionary<string, CorpusPin> Reviewed,
        Dictionary<string, CorpusPin>? Inventory,
        string? MapSha256)
    {
        internal bool InRelease(string path, byte[] data) =>
            Inventory is null || (Inventory.TryGetValue(path, out var pin) && pin.Matches(data));
    }

    private static bool MatchesHash(string sha256, byte[] bytes) =>
        Convert.ToHexString(SHA256.HashData(bytes)).Equals(sha256, StringComparison.OrdinalIgnoreCase);

    private CorpusLocks LoadCorpusLocks(BuildState state)
    {
        // The publishing binary supplies the static pins. Disk manifests may
        // further restrict admission but can never replace the embedded hashes.
        using var stream = typeof(OfflineKnowledgeIndex).Assembly.GetManifestResourceStream("KE.ReviewedCorpus")
            ?? throw new InvalidDataException();
        using var reader = new StreamReader(stream, StrictUtf8);
        var reviewed = new Dictionary<string, CorpusPin>(StringComparer.Ordinal);
        while (reader.ReadLine() is { } line)
        {
            string[] fields = line.Split(' ', 3);
            if (fields.Length != 3 || fields[0].Length != 64 || !fields[0].All(char.IsAsciiHexDigit)
                || !int.TryParse(fields[1], NumberStyles.None, CultureInfo.InvariantCulture, out int size)
                || size is <= 0 or > MaxTextBytes)
                throw new InvalidDataException();
            reviewed.Add(fields[2], new(size, fields[0]));
        }
        if (reviewed.Count != 6) throw new InvalidDataException();

        byte[]? sums = ReadFile(state, "SHA256SUMS", MaxFileBytes, optional: true);
        byte[]? release = ReadFile(state, "release-manifest.json", MaxFileBytes, optional: true);
        if (sums is null && release is null) return new(reviewed, null, null);
        if (sums is null) throw new InvalidDataException();

        var inventory = new Dictionary<string, CorpusPin>(StringComparer.Ordinal);
        var names = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        using var rows = new StringReader(Decode(sums));
        while (rows.ReadLine() is { } row)
        {
            if (row.Length <= 66 || row[64..66] != "  " || !row[..64].All(char.IsAsciiHexDigit))
                throw new InvalidDataException();
            string path = row[66..];
            if (path.Contains('\\') || path.Any(char.IsControl) || !names.Add(path)
                || path.Split('/').Any(part => part is "" or "." or ".."))
                throw new InvalidDataException();
            inventory.Add(path, new(null, row[..64]));
        }
        // Standalone static bundles can have just a checksum file.
        if (release is null) return new(reviewed, inventory, null);

        using var doc = ParseObject(release);
        var root = doc.RootElement;
        if (!MatchesHash(Required(root, "sha256sums_sha256", 64), sums)
            || !root.TryGetProperty("files", out var files) || files.ValueKind != JsonValueKind.Array
            || files.GetArrayLength() != inventory.Count)
            throw new InvalidDataException();
        foreach (var file in files.EnumerateArray())
        {
            string path = Required(file, "path", 32767);
            if (!inventory.TryGetValue(path, out var pin) || pin.Bytes is not null
                || !pin.Sha256.Equals(Required(file, "sha256", 64), StringComparison.OrdinalIgnoreCase)
                || !file.TryGetProperty("bytes", out var size) || size.ValueKind != JsonValueKind.Number
                || !size.TryGetInt64(out long length) || length < 0)
                throw new InvalidDataException();
            inventory[path] = pin with { Bytes = length };
        }
        return new(reviewed, inventory, GetStr(root, "map_sha256"));
    }

    private bool MapVerified(BuildState state, CorpusLocks locks, byte[] data)
    {
        // These checks establish local consistency only. Neither file can
        // supply any evidence text or metadata to retrieval or generation.
        byte[] receipt = ReadFile(state, MapReceipt)!;
        if (!locks.InRelease(MapReceipt, receipt) || (locks.Inventory is not null &&
            (locks.MapSha256 is null || !MatchesHash(locks.MapSha256, data))))
            return false;
        using var doc = ParseObject(receipt);
        var item = doc.RootElement;
        return (!item.TryGetProperty("manifest", out _) || GetStr(item, "manifest") == "region-manifest.json")
            && MatchesHash(Required(item, "sha256", 64), data);
    }

    private bool CanIndexMapNotice(BuildState state)
    {
        try
        {
            byte[]? pointer = ReadFile(state, MapPath, optional: true);
            if (pointer is null) return false;
            var locks = state.Corpus ?? throw new InvalidDataException();
            if (!locks.InRelease(MapPath, pointer) || !MapVerified(state, locks, pointer))
            {
                indexWarnings.Add("corpus_hash_mismatch:" + MapPath);
                return false;
            }
            using var doc = ParseObject(pointer);
            _ = Required(doc.RootElement, "name", 100);
            if (Required(doc.RootElement, "crs", 100) != "WGS-84") throw new InvalidDataException();
            return true;
        }
        catch (Exception e) when (IsInputError(e))
        {
            indexWarnings.Add("corpus_unverified:" + MapPath);
            return false;
        }
    }

    private byte[]? ReadReviewed(BuildState state, string path)
    {
        // Check the same bounded snapshot that will be decoded and indexed.
        // Never use a path supplied by the disk's inventory for a file open or warning.
        try
        {
            byte[]? data = ReadFile(state, path, optional: true);
            if (data is null) return null;
            var locks = state.Corpus ?? throw new InvalidDataException();
            if (locks.InRelease(path, data) && locks.Reviewed.TryGetValue(path, out var pin) && pin.Matches(data))
                return data;
            indexWarnings.Add("corpus_hash_mismatch:" + path);
        }
        catch (Exception e) when (IsInputError(e))
        {
            indexWarnings.Add("corpus_unverified:" + path);
        }
        return null;
    }
}
