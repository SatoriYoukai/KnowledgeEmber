using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Unicode;
using System.Text.RegularExpressions;

namespace KnowledgeEmber.Web;

internal static class BundleCapabilities
{
    private static readonly TimeSpan RegexLimit = TimeSpan.FromMilliseconds(250);

    internal static JsonDocument? ReadJson(string root, string path, int maxBytes,
        long? expectedLength = null, string? expectedHash = null)
    {
        try
        {
            using var file = BundleFiles.OpenChecked(root, path);
            long length = file.Length;
            if (length < 2 || length > maxBytes || (expectedLength != null && length != expectedLength)) return null;
            // Hash and parse the same checked bytes. TextDecoder strips a leading BOM
            // after verification and rejects malformed UTF-8 even in unused fields.
            var bytes = new byte[(int)length];
            file.ReadExactly(bytes);
            if (expectedHash != null && Convert.ToHexStringLower(SHA256.HashData(bytes)) != expectedHash) return null;
            if (!Utf8.IsValid(bytes)) return null;
            int start = bytes.AsSpan().StartsWith("\uFEFF"u8) ? 3 : 0;
            var doc = JsonDocument.Parse(bytes.AsMemory(start), new() { AllowDuplicateProperties = false, MaxDepth = 32 });
            if (doc.RootElement.ValueKind == JsonValueKind.Object) return doc;
            doc.Dispose();
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException) { }
        return null;
    }

    private static bool Present(string root, string path, long? expected = null)
    {
        try
        {
            using var file = BundleFiles.OpenChecked(root, path);
            return file.Length > 0 && (expected is null || expected == file.Length);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { return false; }
    }

    // Mirror map-ui.js isValidRegionManifest before advertising the interactive map.
    // Open each referenced file separately. Metadata alone never establishes availability.
    internal static bool HasRegionMap(string root)
    {
        using var doc = ReadJson(root, "resources/maps/region-manifest.json", 256 * 1024);
        if (doc is null) return false;
        try { return CheckRegion(root, doc.RootElement); }
        catch (InvalidOperationException) { return false; } // invalid escaped Unicode
    }

    private static JsonElement Field(JsonElement obj, string name) =>
        obj.ValueKind == JsonValueKind.Object && obj.TryGetProperty(name, out var field) ? field : default;

    private static string? Text(JsonElement value) =>
        value.ValueKind == JsonValueKind.String ? value.GetString() : null;

    // ECMAScript trim includes the BOM but not the Unicode next-line control.
    private static string TrimLabel(string s)
    {
        static bool Space(char c) => c == '\uFEFF' || (c != '\u0085' && char.IsWhiteSpace(c));
        int start = 0, end = s.Length;
        while (start < end && Space(s[start])) start++;
        while (end > start && Space(s[end - 1])) end--;
        return s[start..end];
    }

    private static bool Nonempty(JsonElement value) =>
        Text(value) is string s && TrimLabel(s).Length != 0;

    private static bool IsId(string? value) =>
        value != null && Regex.IsMatch(value, @"\A[a-z0-9][a-z0-9_-]{0,47}\z", RegexOptions.None, RegexLimit);

    private static double Number(JsonElement value) =>
        value.ValueKind == JsonValueKind.Number && value.TryGetDouble(out double n) && double.IsFinite(n)
            ? n : double.NaN;

    private static bool SafeCount(double n) => n >= 0 && n <= 9007199254740991 && double.IsInteger(n);

    private static bool Zoom(double n) => n >= 0 && n <= 24;

    private static bool IsArray(JsonElement value, int size) =>
        value.ValueKind == JsonValueKind.Array && value.GetArrayLength() == size;

    private static bool ValidDate(string? value)
    {
        if (value is null || !Regex.IsMatch(value, @"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\z", RegexOptions.None, RegexLimit)) return false;
        // ISO year 0000 is a leap year in JavaScript's proleptic Gregorian calendar.
        if (value.StartsWith("0000-", StringComparison.Ordinal)) value = "2000" + value[4..];
        return DateOnly.TryParseExact(value, "yyyy-MM-dd", System.Globalization.CultureInfo.InvariantCulture,
            System.Globalization.DateTimeStyles.None, out _);
    }

    private static bool ValidLabels(JsonElement item) =>
        (!item.TryGetProperty("aliases", out var aliases) ||
            (aliases.ValueKind == JsonValueKind.Array && aliases.EnumerateArray().All(Nonempty))) &&
        (!item.TryGetProperty("zoom", out var zoom) || Zoom(Number(zoom))) &&
        (!item.TryGetProperty("note", out var note) || Text(note) != null) &&
        (!item.TryGetProperty("coord_precision", out var precision) || Nonempty(precision));

    // map-ui.js validPoi: water tanks are not drinking water and shelters require evidence.
    private static bool ValidPoi(JsonElement item)
    {
        if (!Nonempty(Field(item, "name")) || !ValidLabels(item) ||
            (item.TryGetProperty("category", out var category) && !Nonempty(category)) ||
            (item.TryGetProperty("category_label", out var label) && !Nonempty(label))) return false;

        static string AsTag(JsonElement tag) => tag.ValueKind switch
        {
            JsonValueKind.Array => string.Join(",", tag.EnumerateArray().Select(AsTag)),
            JsonValueKind.String => tag.GetString()!,
            _ => ""
        };
        string tags = AsTag(Field(Field(item, "osm_tags"), "emergency"));
        if (Text(category) != "fire_water_tank" && tags.Split(';').Any(tag =>
                TrimLabel(tag).Equals("water_tank", StringComparison.OrdinalIgnoreCase))) return false;
        if (Text(category) != "emergency_shelter") return true;

        var proof = Field(item, "verification");
        static bool Evidence(JsonElement value) => Text(value) is string s &&
            TrimLabel(s).ToLowerInvariant() is not ("" or "待核" or "待核验" or "未核验" or "不详" or "未知"
                or "unknown" or "pending" or "n/a" or "-");
        return Text(Field(proof, "status")) == "verified" && Evidence(Field(proof, "authority")) &&
            Evidence(Field(proof, "record_id")) && ValidDate(Text(Field(proof, "verified_date")));
    }

    private static bool CheckRegion(string root, JsonElement map)
    {
        string? batch = Text(Field(map, "batch_id")), region = Text(Field(map, "region_id"));
        double count = Number(Field(map, "poi_count"));
        var date = Field(map, "snapshot_date");
        if (Text(Field(map, "crs")) != "WGS-84" || !IsId(region) || !Nonempty(Field(map, "name")) ||
            Field(map, "dry_run").ValueKind is not (JsonValueKind.Undefined or JsonValueKind.False) ||
            batch is null || !Regex.IsMatch(batch, @"\A[a-z0-9][a-z0-9_-]{0,63}\z", RegexOptions.None, RegexLimit) || !SafeCount(count) ||
            (date.ValueKind is not (JsonValueKind.Null or JsonValueKind.Undefined) && !ValidDate(Text(date))))
            return false;

        var bbox = Field(map, "bbox");
        if (!IsArray(bbox, 4)) return false;
        double west = Number(bbox[0]), south = Number(bbox[1]), east = Number(bbox[2]), north = Number(bbox[3]);
        bool Inside(double x, double y) => west <= x && x <= east && south <= y && y <= north;
        bool InBounds(JsonElement p) => IsArray(p, 2) && Inside(Number(p[0]), Number(p[1]));
        if (!(west >= -180 && west < east && east <= 180 && south >= -85.0511 && south < north && north <= 85.0511)
            || !InBounds(Field(map, "center"))) return false;
        foreach (string key in new[] { "default_zoom", "zoom", "minzoom", "maxzoom" })
            if (map.TryGetProperty(key, out var level) && !Zoom(Number(level))) return false;
        if (Number(Field(map, "minzoom")) > Number(Field(map, "maxzoom"))) return false;
        if (map.TryGetProperty("zooms", out var zooms) &&
            (!IsArray(zooms, 2) || !zooms.EnumerateArray().All(z => Zoom(Number(z)) && double.IsInteger(Number(z))) ||
             Number(zooms[0]) > Number(zooms[1]))) return false;

        var presets = Field(map, "presets");
        if (presets.ValueKind != JsonValueKind.Array || presets.GetArrayLength() == 0) return false;
        var ids = new HashSet<string>(StringComparer.Ordinal);
        int overviews = 0;
        foreach (var item in presets.EnumerateArray())
        {
            string? id = Text(Field(item, "id"));
            if (!IsId(id) || !ids.Add(id!) || !Nonempty(Field(item, "label")) ||
                !InBounds(Field(item, "center")) || !ValidLabels(item))
                return false;
            if (item.TryGetProperty("is_overview", out var overview) &&
                (overview.ValueKind is not (JsonValueKind.True or JsonValueKind.False) ||
                 (overview.GetBoolean() && ++overviews > 1))) return false;
        }

        bool hasUnit = map.TryGetProperty("delivery_unit", out var unit);
        bool batched = Text(Field(map, "archive"))?.Contains('/') == true;
        if (!hasUnit && (batched || Field(map, "poi_index").ValueKind != JsonValueKind.Null)) return false;
        string prefix = batched ? $"batches/{batch}/" : "";
        bool HasPart(string property, string key, string extension, string expectedName)
        {
            var item = Field(map, property);
            var meta = Field(unit, key);
            if (key == "poi_index" && item.ValueKind == JsonValueKind.Null)
                return count == 0 && meta.ValueKind == JsonValueKind.Undefined;
            if (key == "boundary" && !hasUnit && item.ValueKind == JsonValueKind.Undefined) return true;
            string? name = Text(item);
            if (name is null || !name.EndsWith(extension, StringComparison.Ordinal) || name.Contains("..") ||
                !Regex.IsMatch(name, @"\A(?:batches/[a-z0-9][a-z0-9_-]{0,63}/)?[a-z0-9][a-z0-9._-]{0,127}\z", RegexOptions.None, RegexLimit) ||
                name[..(name.LastIndexOf('/') + 1)] != prefix || (batched && name != prefix + expectedName))
                return false;
            long? length = null;
            if (hasUnit)
            {
                double size = Number(Field(meta, "bytes"));
                if (Text(Field(meta, "file")) != name || Text(Field(meta, "batch_id")) != batch ||
                    Text(Field(meta, "region_id")) != region || !SafeCount(size) || size < 1 ||
                    !Regex.IsMatch(Text(Field(meta, "sha256")) ?? "", @"\A[a-f0-9]{64}\z", RegexOptions.None, RegexLimit) ||
                    (key == "poi_index" && meta.TryGetProperty("count", out var n) && Number(n) != count))
                    return false;
                length = (long)size;
            }
            string path = "resources/maps/" + name;
            if (key != "poi_index") return Present(root, path, length);

            using var doc = ReadJson(root, path, 16 * 1024 * 1024, length, Text(Field(meta, "sha256")));
            if (doc is null) return false;
            var data = doc.RootElement;
            var items = Field(data, "items");
            return Text(Field(data, "crs")) == "WGS-84" && Text(Field(data, "region_id")) == region &&
                Text(Field(data, "batch_id")) == batch && Number(Field(data, "count")) == count &&
                items.ValueKind == JsonValueKind.Array && items.GetArrayLength() == count &&
                items.EnumerateArray().All(p => ValidPoi(p) && Inside(Number(Field(p, "lng")), Number(Field(p, "lat"))));
        }
        return HasPart("archive", "archive", ".pmtiles", region + ".pmtiles")
            && HasPart("boundary_file", "boundary", ".geojson", region + "-region.geojson")
            && HasPart("poi_index", "poi_index", ".json", "poi-index.json");
    }

    internal static async Task WriteAsync(HttpContext context, Options options, ModelBinding binding,
        Task<OfflineKnowledgeIndex> snapshot)
    {
        if (!HttpMethods.IsGet(context.Request.Method))
        {
            context.Response.StatusCode = 405;
            context.Response.Headers.Allow = "GET";
            return;
        }
        int manuals = 0;
        try { manuals = (await snapshot.WaitAsync(TimeSpan.FromSeconds(10), context.RequestAborted)).VerifiedOriginalsCount; }
        catch (Exception ex) when (ex is TimeoutException || snapshot.IsFaulted || snapshot.IsCanceled) { }
        var model = binding.Current;
        string root = options.Root;
        context.Response.Headers.CacheControl = "no-store";
        await context.Response.WriteAsJsonAsync(new
        {
            transcription = Present(root, "runtimes/windows-x64-whisper/whisper-cli.exe") &&
                            Present(root, "models/ggml-small.bin"),
            region_map = HasRegionMap(root),
            manuals,
            kiwix = Present(root, "runtimes/windows-x64-kiwix/kiwix-serve.exe"),
            ocr = Present(root, "resources/ocr/index.html") && Present(root, "resources/ocr/vendor/tesseract.min.js")
                && Present(root, "resources/ocr/lang/chi_sim.traineddata.gz") && Present(root, "resources/ocr/lang/eng.traineddata.gz"),
            chat_bound = model.Url is not null,
            model_id = model.ModelId,
            generation = model.Generation,
            effective_ctx = model.Context,
            max_tokens = model.MaxTokens,
            reader_only = options.ReaderOnly,
            lan_readonly = options.LanReadOnly
        }, context.RequestAborted);
    }
}
