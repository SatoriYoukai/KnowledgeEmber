using System.Globalization;
using System.Net;
using System.Security;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace KnowledgeEmber.Web;

internal sealed record IndexedChunk(
    int ChunkId,
    string DocId,
    string Title,
    string Section,
    string SourceType,
    string SourceLabel,
    string RelativePath,
    string ClickableUrl,
    string Content,
    string Issuer,
    string Date,
    string Region,
    string ContentKind,
    bool IsTierA,
    int TokenCount,
    HashSet<string> TitleTerms,
    string NormalizedContent);

internal sealed record VerifiedOriginalInfo(
    string DocId,
    string ManualId,
    string Title,
    string Issuer,
    string Date,
    string Region,
    string Scope,
    string Path,
    string Url,
    string ContentKind,
    bool IsTierA);

internal sealed record LocaleCardInfo(
    string Id,
    string Title,
    string Path,
    string Url,
    string Note);

internal sealed record SearchHit(
    int Rank,
    double Score,
    string DocId,
    string Title,
    string Section,
    string SourceType,
    string SourceLabel,
    string Path,
    string Url,
    string Snippet,
    string Issuer,
    string Date,
    string Region,
    string ContentKind,
    bool TierA);

internal sealed record SearchResponse(
    string Query,
    int TotalIndexedChunks,
    int TotalIndexedDocs,
    bool TierAWarning,
    bool TierAEmergency,
    string? TierANotice,
    IReadOnlyList<SearchHit> Results,
    IReadOnlyList<VerifiedOriginalInfo> VerifiedOriginals,
    LocaleCardInfo? LocaleCard,
    string? EvidenceGap,
    string? BackgroundReadingNote,
    IReadOnlyList<string> IndexWarnings);

/// <summary>
/// Zero-dependency offline in-memory BM25 inverted index over verified Knowledge Ember disk content
/// (core/, offgrid-power/, approved catalog manuals/, examples/, maps/). Never indexes models/, user/,
/// reference_pending manuals, unregistered bare files in manuals/, or personal notes.
/// </summary>
internal sealed partial class OfflineKnowledgeIndex
{
    private const double Bm25K1 = 1.5;
    private const double Bm25B = 0.75;
    // No recursive scans. The complete set of inputs is a fixed list plus a bounded catalog.
    private const int MaxFileBytes = 2 * 1024 * 1024;
    private const int MaxTextBytes = 256 * 1024;
    private const int MaxIndexedFiles = 32;
    private const int MaxCatalogItems = 256;
    private const int MaxTotalReadBytes = 16 * 1024 * 1024;
    private const int MaxTotalChunks = 4000;
    private const int ChunkCharTarget = 480;
    private const string RulesPath = "config/tier-a-rules.json";
    private const string Manuals = "resources/manuals/";
    private const string CatalogPath = Manuals + "catalog.json";
    private const string CardPath = "core/locale-cn-card.html";
    private static readonly UTF8Encoding StrictUtf8 = new(false, true);
    private static readonly TimeSpan RegexLimit = TimeSpan.FromMilliseconds(250);

    // Spaced preserves numeric syntax. Words supports separated acronyms and phrases
    // without matching ordinary word fragments. Only Chinese terms use Compact.
    private sealed record QueryForms(string Raw, string Spaced, string Words, string Compact);

    private sealed record TermMatcher(Regex? Chinese, Regex? English, Regex? Topic, Regex? Context)
    {
        internal bool Matches(QueryForms query) =>
            Chinese?.IsMatch(query.Compact) == true ||
            English?.IsMatch(query.Words) == true ||
            (Topic?.IsMatch(query.Compact) == true && Context?.IsMatch(query.Compact) == true);
    }

    private sealed record ApprovedOriginalRule(
        string Id, string Path, string ContentType, int Bytes, string Sha256, bool IsTierA,
        string Region, string Title, string Issuer, string Date, string Scope, string Category,
        string Language, TermMatcher Route);

    private sealed record TierARules(
        Dictionary<string, ApprovedOriginalRule> ApprovedOriginals,
        LocaleCardInfo CompanionCard,
        TermMatcher EmergencyPattern,
        TermMatcher[][] EmergencyPairs,
        TermMatcher GeneralTierAPattern,
        Regex EmergencyNumberPattern,
        Regex ConcentrationUnit,
        Regex DeviceEnglish,
        Regex DeviceChinese,
        Regex GasReading,
        Regex Thousands,
        Regex OtherMeasurement,
        Regex Clause,
        Regex Co2,
        Regex OtherRisk,
        Regex Co2Risk,
        Regex Co2Scene,
        Regex Co2SceneEnglish,
        Regex Co2Stay,
        Regex Co2Cue,
        Regex Outdoor,
        Regex Exposure,
        string GeneratorChinese,
        string GeneratorEnglish,
        Dictionary<char, char> TradToSimp,
        string EmergencyNotice,
        string GeneralNotice,
        string BackgroundReadingNote);

    // Controlled single-char ASCII physics/unit/digit tokens allowed in MINOR-1.
    private static readonly HashSet<string> ControlledSingleAsciiTokens = new(StringComparer.Ordinal)
    {
        "v", "a", "w", "c", "f", "l", "m", "g", "h", "r", "i", "p", "u",
        "0", "1", "2", "3", "4", "5", "6", "7", "8", "9"
    };

    private static readonly HashSet<string> ControlledUnitSuffixes = new(StringComparer.Ordinal)
    {
        "v", "a", "w", "ah", "wh", "mah", "kwh", "kw", "mw", "hz", "khz", "mhz", "ghz",
        "mm", "cm", "m", "km", "g", "kg", "ml", "l", "c", "f", "awg", "h", "s", "gb", "mb", "tb", "kb"
    };

    private static readonly Regex StripScriptStyle = new(
        @"<(script|style|noscript|svg|nav)\b[^>]*>[\s\S]*?</\1>",
        RegexOptions.IgnoreCase | RegexOptions.Compiled, RegexLimit);
    private static readonly Regex BlockBreakTags = new(
        @"</?(p|div|li|h[1-6]|br|tr|section|article|aside|blockquote|hr|dt|dd)\b[^>]*>",
        RegexOptions.IgnoreCase | RegexOptions.Compiled, RegexLimit);
    private static readonly Regex AnyHtmlTag = new(@"<[^>]+>", RegexOptions.Compiled, RegexLimit);
    private static readonly Regex MultiBlank = new(@"[ \t]{2,}", RegexOptions.Compiled, RegexLimit);
    private static readonly Regex NumUnitCompound = new(@"^(\d+(?:\.\d+)?)([a-z]+)$", RegexOptions.Compiled, RegexLimit);
    private static readonly Regex PureNumberToken = new(@"^\d+(?:\.\d+)?$", RegexOptions.Compiled, RegexLimit);

    private readonly string root;
    private readonly TierARules? rules;
    private readonly List<IndexedChunk> chunks = [];
    private readonly Dictionary<string, List<(int ChunkId, int Tf)>> postings = new(StringComparer.Ordinal);
    private readonly HashSet<string> docIds = new(StringComparer.Ordinal);
    private readonly Dictionary<string, VerifiedOriginalInfo> verifiedOriginals = new(StringComparer.Ordinal);
    private readonly Dictionary<string, byte[]> verifiedFiles = new(StringComparer.Ordinal);
    private readonly LocaleCardInfo? localeCard;
    private readonly List<string> indexWarnings = [];
    private readonly double avgDocLen;

    // Only the constructing thread can mutate these collections. HTTP readers receive the
    // completed instance through a shared task, including the exact bytes verified below.
    internal OfflineKnowledgeIndex(string root)
    {
        this.root = Path.GetFullPath(root);
        var state = new BuildState();
        try
        {
            rules = LoadTierARules(state);
        }
        catch (Exception e) when (IsInputError(e))
        {
            indexWarnings.Add("rules_invalid:" + RulesPath);
            PolicyUnavailable = true;
        }

        if (rules is not null)
        {
            try { IndexManuals(state, rules); }
            catch (Exception e) when (IsInputError(e))
            {
                // An advertised but substituted original invalidates the trust set as a whole.
                // This is the first phase, so no unrelated documents have been added yet.
                chunks.Clear();
                postings.Clear();
                docIds.Clear();
                verifiedOriginals.Clear();
                verifiedFiles.Clear();
                PolicyUnavailable = true;
                indexWarnings.Add("catalog_invalid:" + CatalogPath);
            }
        }

        // An unreadable inventory is never equivalent to an absent inventory.
        try { state.Corpus = LoadCorpusLocks(state); }
        catch (Exception e) when (IsInputError(e)) { indexWarnings.Add("corpus_inventory_invalid"); }
        LocaleCardInfo? localeCardForBuild = null;
        RunFile(CardPath, () => localeCardForBuild = IndexCard(state));
        localeCard = localeCardForBuild;
        RunFile("core/KE.txt", () => IndexBooklet(state));
        RunFile("core/index.html", () => IndexPage(state, "core/index.html", "core", "随身小册"));
        foreach (var (path, kind, label) in new[] {
            ("offgrid-power/index.html", "offgrid-power", "离网能源"),
            ("offgrid-power/OFFGRID-POWER.txt", "offgrid-power", "离网能源"),
            ("examples/powercalc/index.html", "example", "离线工具与示例")
        })
            RunFile(path, () => IndexPage(state, path, kind, label));
        RunFile(MapPath, () => IndexMapSummary(state));
        avgDocLen = chunks.Count == 0 ? 1 : chunks.Average(c => (double)Math.Max(1, c.TokenCount));
    }

    private sealed class BuildState
    {
        internal int FilesRead;
        internal int TotalReadBytes;
        internal CorpusLocks? Corpus;
        internal string? MapHelp;
    }

    internal bool PolicyUnavailable { get; }
    internal int VerifiedOriginalsCount => verifiedOriginals.Count;
    internal int TotalChunks => chunks.Count;
    internal int TotalDocs => docIds.Count;
    internal IReadOnlyList<string> IndexWarnings => indexWarnings;

    internal bool TryGetVerifiedFile(string relativePath, out byte[] bytes) =>
        verifiedFiles.TryGetValue(relativePath, out bytes!);

    internal SearchResponse Search(string query, int topK = 6)
    {
        topK = Math.Clamp(topK, 1, 20);
        if (query.Length > 2000) throw new ArgumentOutOfRangeException(nameof(query));
        var forms = QueryVariants(FoldText(query));
        var (tierAWarning, queryTierAEmergency, matchedOriginals) = ClassifyTierA(forms);

        // The reviewed supplies checklist calls the kit 急救箱. Expand only for
        // retrieval, after the full question has passed through the safety rules.
        string normQuery = forms.Compact is "急救包" or "急救箱" ? "急救箱" : forms.Spaced;
        List<(string Term, double Weight)> queryTerms = TokenizeQuery(normQuery);
        if (!tierAWarning)
        {
            // Expand complete English tokens for scoring only. Classification and
            // the closed vocabulary for generation use the original query.
            var aliases = queryTerms.Select(t => t.Term switch
            {
                "generator" or "generators" => "发电机", "outdoor" or "outdoors" => "室外",
                "distance" => "距离", "window" or "windows" => "门窗", "portable" => "便携",
                "safe" or "safety" => "安全", "solar" => "太阳能", "battery" => "电池",
                "inverter" => "逆变器", "wire" => "铜线", _ => null
            }).Where(s => s is not null).ToArray();
            if (aliases.Length != 0)
                queryTerms = TokenizeQuery(normQuery + " " + string.Join(" ", aliases));
        }
        var scores = new Dictionary<int, double>();
        int n = chunks.Count;
        var bigramMatches = new int[n];
        int bigramCount = 0;

        foreach (var (term, weight) in queryTerms)
        {
            bool bigram = term.Length == 2 && IsCjk(term[0]) && IsCjk(term[1]);
            if (bigram) bigramCount++;
            if (!postings.TryGetValue(term, out var list)) continue;
            double df = list.Count;
            double idf = Math.Log(1.0 + (n - df + 0.5) / (df + 0.5));

            foreach (var (chunkId, tf) in list)
            {
                IndexedChunk chunk = chunks[chunkId];
                double denom = tf + Bm25K1 * (1.0 - Bm25B + Bm25B * (chunk.TokenCount / avgDocLen));
                double termScore = idf * ((tf * (Bm25K1 + 1.0)) / Math.Max(0.001, denom)) * weight;
                if (bigram) bigramMatches[chunkId]++;
                // Catalog titles are already in their short metadata passages.
                if (chunk.TitleTerms.Contains(term) && chunk.ContentKind is not ("catalog_summary" or "pdf_catalog_summary"))
                    termScore *= 1.8;
                scores[chunkId] = scores.GetValueOrDefault(chunkId) + termScore;
            }
        }

        // Prefer coverage of distinct adjacent pairs in a long Chinese question. Repetition
        // of just one prefix (such as 停电后) must not dominate the actual subject.
        if (bigramCount >= 3)
            foreach (int id in scores.Keys)
                scores[id] *= (1.0 + bigramMatches[id]) / (1.0 + bigramCount);

        // Exact phrase boost & clean substring fallback for short Chinese queries.
        string compactQuery = Regex.Replace(normQuery, @"\s+", "", RegexOptions.None, RegexLimit);
        if (compactQuery.Length >= 2)
        {
            for (int i = 0; i < chunks.Count; i++)
            {
                IndexedChunk chunk = chunks[i];
                if (chunk.NormalizedContent.Contains(compactQuery, StringComparison.Ordinal))
                    scores[i] = scores.GetValueOrDefault(i) + 4.5;
                else if (NormalizeText(chunk.Title).Contains(compactQuery, StringComparison.Ordinal))
                    scores[i] = scores.GetValueOrDefault(i) + 6.0;
            }
        }

        var ranked = scores.Where(kv => kv.Value > 0.05)
            // A directory hint must not displace the original packing list.
            .OrderByDescending(kv => compactQuery == "急救箱" && chunks[kv.Key].ContentKind == "html_full_text"
                && chunks[kv.Key].NormalizedContent.Contains(compactQuery, StringComparison.Ordinal))
            .ThenByDescending(kv => kv.Value).ThenBy(kv => kv.Key).ToArray();
        var byDoc = new Dictionary<string, int>(StringComparer.Ordinal);
        var hits = new List<SearchHit>(topK);

        void Include(IndexedChunk chunk, double score, bool guarded)
        {
            if (hits.Count >= topK || byDoc.GetValueOrDefault(chunk.DocId) >= 2) return;
            byDoc[chunk.DocId] = byDoc.GetValueOrDefault(chunk.DocId) + 1;
            hits.Add(ToSearchHit(chunk, hits.Count + 1, score, compactQuery, guarded));
        }

        if (!tierAWarning)
        {
            foreach (var (id, score) in ranked)
            {
                IndexedChunk c = chunks[id];
                // Weak matches on an issuer, date or single character must not feed
                // unrelated safety materials to the model on ordinary questions.
                if (c.IsTierA) continue;
                if (c.RelativePath == CardPath && !IsCardQuery(normQuery, compactQuery, c)) continue;
                Include(c, score, false);
                if (hits.Count == topK) break;
            }
        }

        if (!tierAWarning && hits.FirstOrDefault()?.Path == CardPath)
        {
            hits.RemoveAll(h => h.Path != CardPath);
            for (int i = 0; i < hits.Count; i++) hits[i] = hits[i] with { Rank = i + 1 };
        }
        if (tierAWarning)
        {
            // BM25 ranks passages within the approved subjects; it cannot authorize
            // an unrelated source (e.g. drinking water on the single 水 in 溺水).
            var allowed = matchedOriginals.Select(o => o.DocId).ToHashSet(StringComparer.Ordinal);
            foreach (var (id, score) in ranked)
            {
                IndexedChunk c = chunks[id];
                if (!allowed.Contains(c.DocId)) continue;
                Include(c, score, true);
                if (hits.Count == topK) break;
            }
            foreach (var original in matchedOriginals)
            {
                if (!byDoc.ContainsKey(original.DocId))
                    Include(chunks.First(c => c.DocId == original.DocId), 1, true);
            }
            if (localeCard is not null && hits.Count < topK)
            {
                var best = ranked.FirstOrDefault(kv => chunks[kv.Key].RelativePath == CardPath);
                var cardChunk = best.Value > 0 ? chunks[best.Key] : chunks.First(c => c.RelativePath == CardPath);
                Include(cardChunk, best.Value > 0 ? best.Value : 0.5, true);
            }
        }

        string? tierANotice = tierAWarning && rules is not null
            ? (queryTierAEmergency ? rules.EmergencyNotice : rules.GeneralNotice)
            : null;
        string? evidenceGap = tierAWarning
            ? BuildTierAGapNotice(matchedOriginals.Count)
            : (hits.Count == 0 ? "盘内当前已审资料与索引中未匹配到与该问题直接相关的段落。" : null);

        return new SearchResponse(
            query.Trim(), chunks.Count, docIds.Count, tierAWarning, queryTierAEmergency, tierANotice,
            hits, matchedOriginals, tierAWarning || hits.Any(h => h.Path == CardPath) ? localeCard : null,
            evidenceGap, tierAWarning ? rules?.BackgroundReadingNote : null, indexWarnings);
    }

    private static bool IsCardQuery(string normalized, string compact, IndexedChunk c) =>
        (compact.Length >= 2 && c.NormalizedContent.Contains(compact, StringComparison.Ordinal))
        || Regex.IsMatch(normalized, @"应急电话|伴随卡|换算|英尺|加仑|英里|盎司|华氏|夸脱|摄氏", RegexOptions.None, RegexLimit);

    private static string BuildTierAGapNotice(int verifiedOriginalCount) =>
        verifiedOriginalCount > 0
            ? $"资料边界与缺口声明：已定位盘内 {verifiedOriginalCount} 份已审机构原件（部分 PDF 仅索引目录摘要，请直接点击原件核对完整原文、发布日期、适用地区与计量单位）。原件未直接覆盖的临床处置、药物剂量或通用净水配比属于盘内资料缺口，已按 Tier-A 规范硬阻断 AI 自由生成。"
            : "资料缺口声明：未找到与该主题直接对应的已审机构原件。已按 Tier-A 规范硬阻断 AI 自由生成，绝不自编处置步骤、净水配比或用药剂量。";

    // Only locked technical paragraphs qualify for supplemental model retrieval.
    internal IEnumerable<SearchHit> ReviewedPassages() => chunks
        .Where(c => !c.IsTierA && c.ContentKind == "full_text")
        .Select(c => ToSearchHit(c, 0, 0, "", false, fullPassage: true));

    private SearchHit ToSearchHit(IndexedChunk c, int rank, double score, string compactQuery,
        bool queryTierA, bool fullPassage = false) =>
        new(
            Rank: rank,
            Score: Math.Round(score, 3),
            DocId: c.DocId,
            Title: c.Title,
            Section: c.Section,
            SourceType: c.SourceType,
            SourceLabel: c.SourceLabel,
            Path: c.RelativePath,
            Url: c.ClickableUrl,
            Snippet: fullPassage ? c.Content : BuildSnippet(c.Content, compactQuery),
            Issuer: c.Issuer,
            Date: c.Date,
            Region: c.Region,
            ContentKind: c.ContentKind,
            TierA: c.IsTierA || queryTierA);

    private static bool IsInputError(Exception e) =>
        e is IOException or InvalidDataException or UnauthorizedAccessException or SecurityException
            or JsonException or ArgumentException or InvalidOperationException or RegexMatchTimeoutException;

    private void RunFile(string path, Action action)
    {
        try { action(); }
        catch (Exception e) when (IsInputError(e)) { indexWarnings.Add("file_invalid:" + path); }
    }

    // Neither FileInfo nor a second open is used for admission. OpenChecked checks each
    // path component and matches the final handle path to the exact requested file.
    private byte[]? ReadFile(BuildState state, string relative, int limit = MaxTextBytes,
        bool optional = false, ApprovedOriginalRule? original = null)
    {
        if (++state.FilesRead > MaxIndexedFiles) throw new InvalidDataException();
        FileStream stream;
        try { stream = BundleFiles.OpenChecked(root, relative); }
        catch (Exception e) when (optional && (e is FileNotFoundException or DirectoryNotFoundException))
        {
            return null;
        }
        using (stream)
        using (var buffer = new MemoryStream())
        using (var hash = original is null ? null : IncrementalHash.CreateHash(HashAlgorithmName.SHA256))
        {
            var block = new byte[32768];
            while (true)
            {
                int remaining = Math.Min(limit + 1 - (int)buffer.Length, MaxTotalReadBytes - state.TotalReadBytes);
                if (remaining <= 0) throw new InvalidDataException();
                int n = stream.Read(block, 0, Math.Min(block.Length, remaining));
                if (n == 0) break;
                state.TotalReadBytes += n;
                if (buffer.Length + n > limit) throw new InvalidDataException();
                hash?.AppendData(block, 0, n);
                buffer.Write(block, 0, n);
            }
            if (buffer.Length == 0) throw new InvalidDataException();
            if (original is not null && (buffer.Length != original.Bytes ||
                !Convert.ToHexString(hash!.GetHashAndReset()).Equals(original.Sha256, StringComparison.OrdinalIgnoreCase)))
            {
                indexWarnings.Add("manual_hash_mismatch:" + original.Path);
                throw new InvalidDataException();
            }
            return buffer.ToArray();
        }
    }

    private static string Decode(byte[] bytes) => StrictUtf8.GetString(bytes).TrimStart('\uFEFF');

    private static string HtmlBody(byte[] bytes)
    {
        string html = Decode(bytes);
        if (html.Contains('\0') || !Regex.IsMatch(html, @"^\s*<(?:!doctype\s+html|html|head|body|main|article|p|h[1-6])(?:\s|>)",
            RegexOptions.IgnoreCase | RegexOptions.CultureInvariant, RegexLimit))
            throw new InvalidDataException();
        string body = HtmlToPlainText(html);
        if (string.IsNullOrWhiteSpace(body)) throw new InvalidDataException();
        return body;
    }

    private LocaleCardInfo? IndexCard(BuildState state)
    {
        byte[]? bytes = ReadReviewed(state, CardPath);
        if (bytes is null) return null;
        string body = HtmlBody(bytes);
        verifiedFiles.Add(CardPath, bytes);
        if (rules is null) return null;
        var card = rules.CompanionCard;
        AddChunkedDocument(CardPath, card.Title, "120/119/110 速查与英制公制换算", "core",
            "中立伴随卡", CardPath, "/" + CardPath, body, "Knowledge Ember", "v0.3",
            "中国大陆应急号码与通用数学单位换算", "companion_card", false);
        return docIds.Contains(CardPath) ? card : null;
    }

    private void IndexBooklet(BuildState state)
    {
        const string path = "core/KE.txt";
        byte[]? bytes = ReadReviewed(state, path);
        if (bytes is null) return;
        foreach (var (heading, body) in SplitByRegexHeading(Decode(bytes), @"(?m)^\[(\d{2})\]\s*(.+)$"))
        {
            AddChunkedDocument(path, "智识火种 · 断网随身小册",
                string.IsNullOrWhiteSpace(heading) ? "总览" : SafeTruncate(heading, 120),
                "core", "随身小册", path, "/" + path, body,
                "Knowledge Ember", "v0.3", "通用随身模板", "full_text", false);
        }
    }

    private void IndexPage(BuildState state, string path, string kind, string label)
    {
        byte[]? bytes = ReadReviewed(state, path);
        // Check both booklet files, but index only one copy of their prose.
        if (bytes is null || (kind == "core" && docIds.Contains("core/KE.txt"))) return;
        string raw = Decode(bytes);
        if (path == "offgrid-power/index.html")
        {
            // Keep the map paragraph out of retrieval until the receipt is verified.
            raw = Regex.Replace(raw, @"<p id=""(catalog|map)-help"">([^<]+)</p>", match =>
            {
                string note = match.Groups[2].Value;
                if (match.Groups[1].Value == "map") state.MapHelp = note;
                else AddGuideNote("盘内目录", note);
                return "";
            }, RegexOptions.None, RegexLimit);
        }
        string title = SafeTruncate(ExtractTitle(path, Path.GetExtension(path), raw), 160);
        string body = path.EndsWith(".html", StringComparison.Ordinal) ? HtmlToPlainText(raw) : raw;
        AddChunkedDocument(path, title, "正文", kind, label, path, "/" + path, body,
            "Knowledge Ember", "v0.3", kind == "core" ? "通用随身模板" : "通用离网工程参考", "full_text", false);
    }

    private void IndexManuals(BuildState state, TierARules policy)
    {
        byte[]? catalog = ReadFile(state, CatalogPath, optional: true);
        if (catalog is null) return; // A booklet-only bundle has no originals module.
        using var doc = ParseObject(catalog);
        if (!doc.RootElement.TryGetProperty("items", out var items) ||
            items.ValueKind != JsonValueKind.Array || items.GetArrayLength() > MaxCatalogItems)
            throw new JsonException();

        var pending = new List<(ApprovedOriginalRule Rule, byte[] Bytes, string? Body)>();
        var seen = new HashSet<string>(StringComparer.Ordinal);
        foreach (var item in items.EnumerateArray())
        {
            if (item.ValueKind != JsonValueKind.Object) throw new JsonException();
            if (GetStr(item, "status") != "available" ||
                !policy.ApprovedOriginals.TryGetValue(GetStr(item, "id"), out var rule)) continue;
            if (!seen.Add(rule.Id) || GetStr(item, "href").Replace('\\', '/') != rule.Path)
            {
                indexWarnings.Add("manual_path_mismatch:" + rule.Path);
                throw new InvalidDataException();
            }
            try
            {
                if ((item.TryGetProperty("bytes", out var length) &&
                    (length.ValueKind != JsonValueKind.Number || !length.TryGetInt32(out var n) || n != rule.Bytes)) ||
                    (item.TryGetProperty("sha256", out _) &&
                    !GetStr(item, "sha256").Equals(rule.Sha256, StringComparison.OrdinalIgnoreCase)))
                    throw new InvalidDataException();
                byte[] bytes = ReadFile(state, Manuals + rule.Path, rule.Bytes, original: rule)!;
                bool pdf = rule.ContentType == "application/pdf";
                if (pdf && !bytes.AsSpan().StartsWith("%PDF-"u8)) throw new InvalidDataException();
                pending.Add((rule, bytes, pdf ? null : HtmlBody(bytes)));
            }
            catch (Exception e) when (IsInputError(e))
            {
                indexWarnings.Add("manual_invalid:" + rule.Path);
                throw;
            }
        }

        // The catalog only selects available entries. It cannot supply evidence prose,
        // titles, URLs, license-record abstracts, or path components to the index.
        foreach (var (rule, bytes, body) in pending)
        {
            string path = Manuals + rule.Path;
            var original = new VerifiedOriginalInfo("manual:" + rule.Id, rule.Id, rule.Title, rule.Issuer,
                rule.Date, rule.Region, rule.Scope, path, "/" + path,
                body is null ? "pdf_catalog_summary" : "html_full_text", rule.IsTierA);
            verifiedOriginals.Add(rule.Id, original);
            verifiedFiles.Add(path, bytes);
            string summary = $"{rule.Title}。分类：{rule.Category}。发布机构：{rule.Issuer}。日期：{rule.Date}。" +
                $"语言：{rule.Language}。适用地区：{rule.Region}。适用范围：{rule.Scope}";
            if (body is null) summary += "\n仅索引 PDF 目录摘要，请打开原件核对全文。";
            AddChunkedDocument(original.DocId, rule.Title, rule.Category, "manual",
                body is null ? "已审机构原件（PDF 目录摘要）" : "已审机构原件（目录）",
                path, original.Url, summary, rule.Issuer, rule.Date, rule.Region,
                body is null ? original.ContentKind : "catalog_summary", rule.IsTierA);
            if (body is not null)
                AddChunkedDocument(original.DocId, rule.Title, "原文正文", "manual", "已审机构原件（正文）",
                    path, original.Url, body, rule.Issuer, rule.Date, rule.Region, original.ContentKind, rule.IsTierA);
        }
    }

    private void AddGuideNote(string section, string note)
    {
        const string guide = "offgrid-power/index.html";
        AddChunkedDocument(guide, "离网电力与冷存韧性手册", section, "offgrid-power", "盘内查找",
            guide, "/" + guide, note, "Knowledge Ember", "v0.3", "离线使用说明", "full_text", false);
    }

    private void IndexMapSummary(BuildState state)
    {
        if (!CanIndexMapNotice(state)) return;
        if (state.MapHelp is not null) AddGuideNote("底图坐标", state.MapHelp);
        // A local receipt can only enable this compiled notice. Keep even the
        // title, date and region independent of the mutable map files.
        const string text = "本离线底图使用国际标准 WGS-84，与手机原生 GPS 吻合；" +
            "请勿直接叠加高德/腾讯 GCJ-02 坐标，否则会偏移 300–500 米。";
        AddChunkedDocument("maps/region-manifest", "离线地图（WGS-84）", "地图与坐标系说明",
            "map", "离线地图", MapPath, "/resources/maps/", text, "Knowledge Ember",
            "v0.3", "通用坐标系说明", "map_summary", false);
    }

    private void AddChunkedDocument(
        string docId, string title, string section, string sourceType, string sourceLabel,
        string relPath, string url, string text, string issuer, string date,
        string region, string contentKind, bool isTierADoc)
    {
        string cleaned = Regex.Replace(text.Replace("\r\n", "\n"), @"\n{3,}", "\n\n", RegexOptions.None, RegexLimit).Trim();
        if (cleaned.Length < 4) return;

        string titleNorm = NormalizeText(title + " " + section);
        var titleTerms = new HashSet<string>(TokenizeDocument(titleNorm), StringComparer.Ordinal);

        foreach (string piece in SplitIntoChunks(cleaned, ChunkCharTarget))
        {
            if (chunks.Count >= MaxTotalChunks)
            {
                if (!indexWarnings.Contains("chunk_limit")) indexWarnings.Add("chunk_limit");
                break;
            }
            string norm = NormalizeText(piece);
            List<string> tokens = TokenizeDocument(titleNorm + " " + norm);
            if (tokens.Count == 0) continue;

            // MAJOR-6: Keep term frequencies purely local while populating postings; never retain TermFreq on IndexedChunk.
            var tf = new Dictionary<string, int>(StringComparer.Ordinal);
            foreach (string token in tokens)
                tf[token] = tf.GetValueOrDefault(token) + 1;

            docIds.Add(docId);
            int chunkId = chunks.Count;
            chunks.Add(new IndexedChunk(
                ChunkId: chunkId,
                DocId: docId,
                Title: title,
                Section: section,
                SourceType: sourceType,
                SourceLabel: sourceLabel,
                RelativePath: relPath,
                ClickableUrl: url,
                Content: piece,
                Issuer: issuer,
                Date: date,
                Region: region,
                ContentKind: contentKind,
                IsTierA: isTierADoc,
                TokenCount: tokens.Count,
                TitleTerms: titleTerms,
                NormalizedContent: Regex.Replace(norm, @"\s+", "", RegexOptions.None, RegexLimit)));

            foreach (var (term, count) in tf)
            {
                if (!postings.TryGetValue(term, out var list))
                {
                    list = [];
                    postings[term] = list;
                }
                list.Add((chunkId, count));
            }
        }
    }

    private static IEnumerable<string> SplitIntoChunks(string text, int maxChars)
    {
        if (text.Length <= maxChars)
        {
            yield return text;
            yield break;
        }
        string[] paragraphs = text.Split("\n\n", StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
        var current = new StringBuilder();
        foreach (string para in paragraphs)
        {
            if (para.Length > maxChars)
            {
                if (current.Length > 0)
                {
                    yield return current.ToString().Trim();
                    current.Clear();
                }
                int step = Math.Max(64, maxChars - 60);
                for (int i = 0; i < para.Length; )
                {
                    string slice = SafeSlice(para, i, maxChars).Trim();
                    if (slice.Length > 0) yield return slice;
                    if (i + maxChars >= para.Length) break;
                    i += step;
                    if (i < para.Length && char.IsLowSurrogate(para[i])) i++;
                }
                continue;
            }
            if (current.Length + para.Length + 2 > maxChars && current.Length > 0)
            {
                yield return current.ToString().Trim();
                current.Clear();
            }
            if (current.Length > 0) current.Append("\n\n");
            current.Append(para);
        }
        if (current.Length > 0)
            yield return current.ToString().Trim();
    }

    private static List<(string Heading, string Body)> SplitByRegexHeading(string text, string pattern)
    {
        var matches = Regex.Matches(text, pattern, RegexOptions.None, RegexLimit);
        if (matches.Count == 0) return [(string.Empty, text)];

        var result = new List<(string, string)>();
        if (matches[0].Index > 20)
            result.Add(("总览", text[..matches[0].Index].Trim()));

        for (int i = 0; i < matches.Count; i++)
        {
            int start = matches[i].Index;
            int end = i + 1 < matches.Count ? matches[i + 1].Index : text.Length;
            string heading = matches[i].Value.TrimStart('#').Trim();
            string body = text[start..end].Trim();
            if (!string.IsNullOrWhiteSpace(body))
                result.Add((heading, body));
        }
        return result;
    }

    internal static string HtmlToPlainText(string html)
    {
        string noScript = StripScriptStyle.Replace(html, " ");
        string withBreaks = BlockBreakTags.Replace(noScript, "\n");
        string stripped = AnyHtmlTag.Replace(withBreaks, " ");
        string decoded = WebUtility.HtmlDecode(stripped);
        var lines = decoded.Split('\n')
            .Select(line => MultiBlank.Replace(line, " ").Trim())
            .Where(line => line.Length > 0);
        return string.Join("\n\n", lines);
    }

    private static string ExtractTitle(string path, string ext, string raw)
    {
        if (ext is ".html" or ".htm")
        {
            var m = Regex.Match(raw, @"<title[^>]*>([^<]+)</title>", RegexOptions.IgnoreCase, RegexLimit);
            if (m.Success) return WebUtility.HtmlDecode(m.Groups[1].Value.Trim());
        }
        if (ext == ".md")
        {
            var m = Regex.Match(raw, @"(?m)^#\s+(.+)$", RegexOptions.None, RegexLimit);
            if (m.Success) return m.Groups[1].Value.Trim();
        }
        return Path.GetFileNameWithoutExtension(path);
    }

    private string BuildSnippet(string content, string compactQuery)
    {
        string flat = Regex.Replace(content, @"\s+", " ", RegexOptions.None, RegexLimit).Trim();
        if (flat.Length <= 260) return flat;
        if (!string.IsNullOrEmpty(compactQuery))
        {
            int directIdx = flat.IndexOf(compactQuery, StringComparison.OrdinalIgnoreCase);
            int mappedIdx = directIdx;
            if (mappedIdx < 0)
            {
                string normFlat = NormalizeText(flat);
                int idx = normFlat.IndexOf(compactQuery, StringComparison.Ordinal);
                if (idx < 0 && compactQuery.Length >= 2)
                    idx = normFlat.IndexOf(SafeTruncate(compactQuery, 2), StringComparison.Ordinal);
                if (idx >= 0 && normFlat.Length > 0)
                    mappedIdx = (int)Math.Clamp((long)idx * flat.Length / normFlat.Length, 0, Math.Max(0, flat.Length - 1));
            }
            if (mappedIdx >= 0)
            {
                int start = Math.Max(0, mappedIdx - 60);
                string slice = SafeSlice(flat, start, 260);
                return (start > 0 ? "…" : "") + slice + (start + slice.Length < flat.Length ? "…" : "");
            }
        }
        return SafeTruncate(flat, 260) + "…";
    }

    private static QueryForms QueryVariants(string text)
    {
        var spaced = new StringBuilder(text.Length);
        var words = new StringBuilder(text.Length);
        var compact = new StringBuilder(text.Length);
        // .NET regex category matches use UTF-16 code units. Iterate scalar values
        // so supplementary format and punctuation characters are handled too.
        foreach (var rune in text.EnumerateRunes())
        {
            if (Rune.GetUnicodeCategory(rune) == UnicodeCategory.Format || rune.Value == 0x2065)
                continue;
            bool space = Rune.IsWhiteSpace(rune);
            bool separator = space || Rune.IsPunctuation(rune) ||
                rune.Value is '<' or '>' or '|' or '~' or '+' or '*' or '=';
            string value = space ? " " : rune.ToString();
            spaced.Append(value);
            words.Append(separator && rune.Value is not ('-' or '.' or '%') ? " " : value);
            if (!separator) compact.Append(value);
        }
        static string Collapse(StringBuilder builder) => Regex.Replace(builder.ToString(), " +", " ", RegexOptions.None, RegexLimit).Trim(' ');
        return new QueryForms(text, Collapse(spaced), Collapse(words), compact.ToString());
    }

    private static bool Co2Hazard(TierARules policy, QueryForms query)
    {
        if (!policy.Co2.IsMatch(query.Compact)) return false;
        bool indoor = policy.Co2Scene.IsMatch(query.Compact) || policy.Co2SceneEnglish.IsMatch(query.Words);
        bool gas = false, cue = false;
        foreach (var clause in policy.Clause.Split(query.Raw))
        {
            string part = QueryVariants(clause).Compact;
            // Other subjects own their modifiers until the next gas mention.
            // Only an independent exposure/help cue may cross a clause boundary.
            if (policy.OtherMeasurement.IsMatch(part)) part = policy.OtherRisk.Replace(part, " ");
            else if (policy.Co2Cue.IsMatch(part)) cue = true;
            if (!policy.Co2.IsMatch(part)) continue;
            gas = true;
            if (policy.Co2Risk.IsMatch(part) || (indoor && policy.Co2Stay.IsMatch(part))) return true;
        }
        return gas && cue;
    }

    private (bool IsTierA, bool IsEmergency, List<VerifiedOriginalInfo> Originals) ClassifyTierA(QueryForms query)
    {
        if (rules is null || query.Spaced.Length == 0) return (false, false, []);
        try
        {
            // Local masks preserve simultaneous symptoms elsewhere in the question.
            query = query with
            {
                Words = rules.DeviceEnglish.Replace(rules.ConcentrationUnit.Replace(
                    query.Words.Replace("立方公尺", "立方米"), "mg m3"), " "),
                Compact = rules.DeviceChinese.Replace(query.Compact, " ")
            };
            string numbers = rules.Thousands.Replace(query.Spaced, m => m.Value.Replace(",", ""));
            bool emergency = rules.EmergencyPattern.Matches(query)
                || rules.EmergencyNumberPattern.IsMatch(numbers)
                || rules.GasReading.IsMatch(rules.OtherMeasurement.Replace(numbers, "|"))
                || Co2Hazard(rules, query)
                || rules.EmergencyPairs.Any(group => group.All(root => root.Matches(query)));
            // Suppress only the generator alias for explicit, unexposed outdoor queries.
            if (!emergency && rules.Outdoor.IsMatch(query.Words) && !rules.Exposure.IsMatch(query.Compact))
                query = query with
                {
                    Compact = query.Compact.Replace(rules.GeneratorChinese, " "),
                    Words = query.Words.Replace(rules.GeneratorEnglish, " ")
                };
            // Like find.html, search the complete verified subject index before
            // applying any display limit. Only direct or paired topic aliases
            // qualify; a library name or other catalog boilerplate never does.
            var matches = verifiedOriginals.Values.Where(o => o.IsTierA &&
                rules.ApprovedOriginals[o.ManualId].Route.Matches(query)).ToList();
            return (emergency || matches.Count != 0 || rules.GeneralTierAPattern.Matches(query), emergency, matches);
        }
        catch (RegexMatchTimeoutException)
        {
            // Never fall through to generation on an indeterminate classification.
            return (true, false, []);
        }
    }

    // MINOR-2: Guard String.Normalize(FormKC) against ArgumentException on lone surrogates.
    internal string NormalizeText(string text) =>
        Regex.Replace(FoldText(text), @"\s+", " ", RegexOptions.None, RegexLimit).Trim();

    private string FoldText(string text)
    {
        if (string.IsNullOrEmpty(text)) return string.Empty;
        // NFKC alone would reinterpret CO₂100ppm as CO + 2100ppm.
        text = Regex.Replace(text, "[oOｏＯ]₂", "o2 ", RegexOptions.None, RegexLimit);
        string nfkc;
        try
        {
            nfkc = text.Normalize(NormalizationForm.FormKC);
        }
        catch (ArgumentException)
        {
            string cleaned = StripLoneSurrogates(text);
            try { nfkc = cleaned.Normalize(NormalizationForm.FormKC); }
            catch (ArgumentException) { nfkc = cleaned; }
        }
        nfkc = nfkc.ToLowerInvariant();
        var sb = new StringBuilder(nfkc.Length);
        foreach (char ch in nfkc)
            sb.Append(rules is not null && rules.TradToSimp.TryGetValue(ch, out char mapped) ? mapped : ch);
        return sb.ToString();
    }

    internal static string SafeTruncate(string text, int maxChars)
    {
        if (string.IsNullOrEmpty(text) || maxChars <= 0) return string.Empty;
        if (text.Length <= maxChars) return text;
        int end = maxChars;
        if (end > 0 && char.IsHighSurrogate(text[end - 1]))
            end--;
        return text[..end];
    }

    internal static string SafeSlice(string text, int start, int maxLen)
    {
        if (string.IsNullOrEmpty(text) || maxLen <= 0) return string.Empty;
        int s = Math.Clamp(start, 0, text.Length);
        if (s > 0 && s < text.Length && char.IsLowSurrogate(text[s]))
            s--;
        int end = Math.Min(text.Length, s + maxLen);
        if (end > s && char.IsHighSurrogate(text[end - 1]))
            end--;
        return text[s..end];
    }

    private static string StripLoneSurrogates(string text)
    {
        var sb = new StringBuilder(text.Length);
        for (int i = 0; i < text.Length; i++)
        {
            char c = text[i];
            if (char.IsHighSurrogate(c))
            {
                if (i + 1 < text.Length && char.IsLowSurrogate(text[i + 1]))
                {
                    sb.Append(c).Append(text[i + 1]);
                    i++;
                }
            }
            else if (!char.IsLowSurrogate(c))
            {
                sb.Append(c);
            }
        }
        return sb.ToString();
    }

    // MINOR-1: Support controlled short unit/physics tokens (V, A, W, 7, 12V, 24V, 5A, 100W, "12 V").
    private static List<string> TokenizeDocument(string normalized)
    {
        var tokens = new List<string>(normalized.Length);
        string? prevNumericWord = null;
        int i = 0;
        int len = normalized.Length;
        while (i < len)
        {
            char ch = normalized[i];
            if (IsCjk(ch))
            {
                prevNumericWord = null;
                int start = i;
                while (i < len && IsCjk(normalized[i])) i++;
                for (int k = start; k < i; k++)
                {
                    tokens.Add(normalized.Substring(k, 1));
                    if (k + 1 < i)
                        tokens.Add(normalized.Substring(k, 2));
                }
            }
            else if (char.IsAsciiLetterOrDigit(ch))
            {
                int start = i;
                while (i < len && (char.IsAsciiLetterOrDigit(normalized[i]) || normalized[i] is '.' or '-' or '_')) i++;
                string word = normalized[start..i].Trim('.', '-', '_');
                if (word.Length >= 2 || ControlledSingleAsciiTokens.Contains(word))
                {
                    tokens.Add(word);
                    var compound = NumUnitCompound.Match(word);
                    if (compound.Success)
                    {
                        string numPart = compound.Groups[1].Value;
                        string unitPart = compound.Groups[2].Value;
                        if (numPart.Length >= 2 || ControlledSingleAsciiTokens.Contains(numPart))
                            tokens.Add(numPart);
                        if (unitPart.Length >= 2 || ControlledSingleAsciiTokens.Contains(unitPart))
                            tokens.Add(unitPart);
                    }
                    else if (prevNumericWord is not null && ControlledUnitSuffixes.Contains(word))
                    {
                        tokens.Add(prevNumericWord + word);
                    }
                    prevNumericWord = PureNumberToken.IsMatch(word) ? word : null;
                }
                else
                {
                    prevNumericWord = null;
                }
            }
            else
            {
                if (!char.IsWhiteSpace(ch)) prevNumericWord = null;
                i++;
            }
        }
        return tokens;
    }

    private static List<(string Term, double Weight)> TokenizeQuery(string normalized)
    {
        var terms = new List<(string, double)>();
        var seen = new HashSet<string>(StringComparer.Ordinal);
        string? prevNumericWord = null;
        int i = 0;
        int len = normalized.Length;
        while (i < len)
        {
            char ch = normalized[i];
            if (IsCjk(ch))
            {
                prevNumericWord = null;
                int start = i;
                while (i < len && IsCjk(normalized[i])) i++;
                int runLen = i - start;
                for (int k = start; k < i; k++)
                {
                    string uni = normalized.Substring(k, 1);
                    if (seen.Add(uni))
                        terms.Add((uni, runLen >= 2 ? 0.55 : 1.0));
                    if (k + 1 < i)
                    {
                        string bi = normalized.Substring(k, 2);
                        if (seen.Add(bi))
                            terms.Add((bi, 2.2));
                    }
                }
            }
            else if (char.IsAsciiLetterOrDigit(ch))
            {
                int start = i;
                while (i < len && (char.IsAsciiLetterOrDigit(normalized[i]) || normalized[i] is '.' or '-' or '_')) i++;
                string word = normalized[start..i].Trim('.', '-', '_');
                if (word.Length >= 2)
                {
                    if (seen.Add(word)) terms.Add((word, 2.0));
                    // Match the same energy units as TokenizeDocument even
                    // when the exact numeric value is absent from the manual.
                    var compound = NumUnitCompound.Match(word);
                    if (compound.Success && compound.Groups[2].Value is "ah" or "wh" or "kwh")
                    {
                        string unit = compound.Groups[2].Value;
                        if (seen.Add(unit)) terms.Add((unit, 2.0));
                    }
                    if (prevNumericWord is not null && ControlledUnitSuffixes.Contains(word))
                    {
                        string joined = prevNumericWord + word;
                        if (seen.Add(joined)) terms.Add((joined, 2.0));
                    }
                    prevNumericWord = PureNumberToken.IsMatch(word) ? word : null;
                }
                else if (ControlledSingleAsciiTokens.Contains(word))
                {
                    if (prevNumericWord is not null && ControlledUnitSuffixes.Contains(word))
                    {
                        string joined = prevNumericWord + word;
                        if (seen.Add(joined)) terms.Add((joined, 2.0));
                    }
                    if (seen.Add(word)) terms.Add((word, 1.2));
                    prevNumericWord = PureNumberToken.IsMatch(word) ? word : null;
                }
                else
                {
                    prevNumericWord = null;
                }
            }
            else
            {
                if (!char.IsWhiteSpace(ch)) prevNumericWord = null;
                i++;
            }
        }
        return terms;
    }

    private static bool IsCjk(char ch) => ch >= '\u4E00' && ch <= '\u9FFF';

    private static JsonDocument ParseObject(byte[] bytes)
    {
        var doc = JsonDocument.Parse(Decode(bytes), new JsonDocumentOptions
        {
            MaxDepth = 16, AllowDuplicateProperties = false
        });
        if (doc.RootElement.ValueKind == JsonValueKind.Object) return doc;
        doc.Dispose();
        throw new JsonException();
    }

    private static string GetStr(JsonElement el, string prop) =>
        el.ValueKind == JsonValueKind.Object && el.TryGetProperty(prop, out var value)
            && value.ValueKind == JsonValueKind.String ? value.GetString()! : "";

    private static string Required(JsonElement el, string prop, int limit = 512)
    {
        string value = GetStr(el, prop);
        return string.IsNullOrWhiteSpace(value) || value.Length > limit ? throw new JsonException() : value;
    }

    private TierARules LoadTierARules(BuildState state)
    {
        // Compare the exact bytes with the embedded reviewed policy before parsing.
        using var stream = typeof(OfflineKnowledgeIndex).Assembly.GetManifestResourceStream("KE.ReviewedRules")
            ?? throw new InvalidDataException();
        byte[] candidate = ReadFile(state, RulesPath)!;
        const int reviewedBytes = 24892;
        const string reviewedSha256 = "606fe4bc7f7f712837381ba5360de841b5a483cd34d1d504044462bd06708123";
        if (candidate.Length != reviewedBytes || stream.Length != reviewedBytes ||
            !MatchesHash(reviewedSha256, candidate) ||
            !Convert.ToHexString(SHA256.HashData(stream)).Equals(reviewedSha256, StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException();
        using var doc = ParseObject(candidate);
        JsonElement r = doc.RootElement;
        if (!r.TryGetProperty("schema_version", out var schema) || schema.ValueKind != JsonValueKind.Number
            || !schema.TryGetInt32(out int version) || version != 1
            || !r.TryGetProperty("approved_originals", out var arr) || arr.ValueKind != JsonValueKind.Array
            || arr.GetArrayLength() != 9)
            throw new JsonException();

        if (!r.TryGetProperty("emergency_expressions", out var expressions)) throw new JsonException();
        var approved = new Dictionary<string, ApprovedOriginalRule>(StringComparer.Ordinal);
        foreach (var item in arr.EnumerateArray())
        {
            string id = Required(item, "id", 80);
            string path = Required(item, "path");
            string type = Required(item, "content_type");
            string sha = Required(item, "sha256", 64);
            string tier = Required(item, "tier");
            if (!Regex.IsMatch(id, @"\A[a-z0-9]+(?:-[a-z0-9]+)*\z", RegexOptions.None, RegexLimit) ||
                type is not ("application/pdf" or "text/html") ||
                path != $"originals/{id}." + (type == "application/pdf" ? "pdf" : "html") ||
                !Regex.IsMatch(sha, @"\A[0-9a-fA-F]{64}\z", RegexOptions.None, RegexLimit) || tier is not ("A" or "C") ||
                !item.TryGetProperty("bytes", out var size) || size.ValueKind != JsonValueKind.Number ||
                !size.TryGetInt32(out int length) || length is <= 0 or > MaxFileBytes ||
                !item.TryGetProperty("metadata", out var meta) || meta.ValueKind != JsonValueKind.Object)
                throw new JsonException();

            var route = Terms(item, expressions, "tier_a_route_terms", "tier_a_route_word_terms", required: tier == "A");
            approved.Add(id, new ApprovedOriginalRule(id, path, type, length, sha, tier == "A",
                Required(item, "region"), Required(meta, "title", 160), Required(meta, "issuer"),
                Required(meta, "date"), Required(meta, "scope"), Required(meta, "category", 100),
                Required(meta, "language"), route));
        }

        // Bind the reviewed originals independently of a mutable disk policy.
        string pins = string.Concat(approved.Values.Select(x => x.Id + ":" + x.Sha256.ToLowerInvariant() + "\n"));
        if (Convert.ToHexString(SHA256.HashData(StrictUtf8.GetBytes(pins))) !=
            "4CD941D1421DCE40563A568B6184EAFEB0D378771287EE246842125AF2F2B435") throw new JsonException();

        if (!r.TryGetProperty("companion_card", out var card) || GetStr(card, "path") != CardPath ||
            !r.TryGetProperty("notices", out var notices) || notices.ValueKind != JsonValueKind.Object)
            throw new JsonException();
        var companion = new LocaleCardInfo("locale-cn-card", Required(card, "title", 160), CardPath,
            "/" + CardPath, Required(card, "note"));

        var tradMap = new Dictionary<char, char>();
        foreach (string pair in Required(r, "trad_to_simp_pairs", 8192).Split(' ', StringSplitOptions.RemoveEmptyEntries))
        {
            if (pair.Length != 2 || (tradMap.TryGetValue(pair[0], out char ch) && ch != pair[1]))
                throw new JsonException();
            tradMap[pair[0]] = pair[1];
        }
        var numberPattern = new Regex(Required(r, "emergency_number_regex", 2048),
            RegexOptions.CultureInvariant, RegexLimit);
        if (!numberPattern.IsMatch("120") || numberPattern.IsMatch("120 vac") || numberPattern.IsMatch(""))
            throw new JsonException();

        if (!r.TryGetProperty("emergency_pairs", out var pairs) || pairs.ValueKind != JsonValueKind.Object
            || !pairs.TryGetProperty("vulnerable_help", out _)) throw new JsonException();
        var emergencyPairs = new List<TermMatcher[]>();
        foreach (var pair in pairs.EnumerateObject())
        {
            if (pair.Value.ValueKind != JsonValueKind.Array || pair.Value.GetArrayLength() is < 2 or > 3)
                throw new JsonException();
            emergencyPairs.Add(pair.Value.EnumerateArray().Select(MatchRoot).ToArray());
        }

        string Expr(string key) => Required(expressions, key);
        string Reading(string gas) => Expr("gas_reading")
            .Replace("#", Expr(gas + "_reading")).Replace("~N", Expr(gas + "_gap")).Replace("@", Expr(gas + "_value"));
        Regex Pattern(string pattern) => new(pattern, RegexOptions.CultureInvariant, RegexLimit);
        return new TierARules(approved, companion,
            Terms(r, expressions, "emergency_terms_zh", "emergency_terms_en", required: true),
            emergencyPairs.ToArray(),
            Terms(r, expressions, "general_terms_zh", "general_terms_en", required: true),
            numberPattern,
            Pattern(Expr("concentration_unit")), Pattern(Expr("device_en")), Pattern(Expr("device_zh")),
            Pattern(Reading("co2") + "|" + Reading("o2")),
            Pattern(Expr("thousands")), Pattern(Expr("other")),
            Pattern(Expr("clause")), Pattern(Expr("co2_reading")),
            Pattern(Expr("co2_other").Replace("@", Expr("other")).Replace("#", Expr("co2_reading"))),
            Pattern(Expr("co2_risk")), Pattern(Expr("co2_scene")), Pattern(Expr("co2_scene_en")),
            Pattern(Expr("co2_stay")), Pattern(Expr("co2_cue")),
            Pattern(Expr("outdoor")), Pattern(Expr("exposure")), Expr("alias_zh"), Expr("alias_en"),
            tradMap, Required(notices, "tier_a_emergency"),
            Required(notices, "tier_a_general"), Required(notices, "background_reading_note"));
    }

    // All roots in a group must match, in either language and any order.
    private static TermMatcher MatchRoot(JsonElement root)
    {
        if (root.ValueKind != JsonValueKind.Array || root.GetArrayLength() is < 1 or > 2)
            throw new JsonException();
        Regex? Compile(string? pattern) => string.IsNullOrEmpty(pattern) ? null :
            new Regex(pattern, RegexOptions.CultureInvariant, RegexLimit);
        Regex? zh = Compile(root[0].GetString());
        Regex? en = root.GetArrayLength() == 2 ? Compile(root[1].GetString()) : null;
        if (zh is null && en is null) throw new JsonException();
        return new TermMatcher(zh, en, null, null);
    }

    private static TermMatcher Terms(JsonElement parent, JsonElement expressions, string zh, string en, bool required)
    {
        Regex? Compile(JsonElement source, string name, bool english)
        {
            if (!source.TryGetProperty(name, out var items) && !required) return null;
            if (items.ValueKind != JsonValueKind.Array || items.GetArrayLength() is < 1 or > 256)
                throw new JsonException();
            var patterns = new List<string>();
            foreach (var item in items.EnumerateArray())
            {
                if (item.ValueKind != JsonValueKind.String) throw new JsonException();
                string term = item.GetString()!.Trim().ToLowerInvariant();
                if (term.Length is < 1 or > 80) throw new JsonException();
                if (english)
                {
                    if (term == "co")
                    {
                        patterns.Add(Required(expressions, "co"));
                        continue;
                    }
                    string phrase = term is "cpr" or "aed" || term.Contains(' ') || term.Contains('-')
                        ? string.Join("[-.% ]*", term.Where(ch => ch is not (' ' or '-')).Select(ch => Regex.Escape(ch.ToString())))
                        : Regex.Escape(term);
                    patterns.Add(@"(?:^|[^a-z])" + phrase + @"(?![a-z])");
                }
                else if (term == "煤气")
                    patterns.Add(Required(expressions, "coal_gas"));
                else if (term == "急救")
                    patterns.Add(Required(expressions, "first_aid"));
                else
                    patterns.Add(Regex.Escape(term));
            }
            if (name is "emergency_terms_zh" or "emergency_terms_en")
                patterns.Add(Required(expressions, english ? "en" : "zh", 1024));
            return new Regex(string.Join("|", patterns.Distinct()), RegexOptions.CultureInvariant, RegexLimit);
        }
        bool paired = parent.TryGetProperty("tier_a_route_pair", out var pair);
        return new TermMatcher(Compile(parent, zh, false), Compile(parent, en, true),
            paired ? Compile(pair, "topic", false) : null, paired ? Compile(pair, "context", false) : null);
    }
}
