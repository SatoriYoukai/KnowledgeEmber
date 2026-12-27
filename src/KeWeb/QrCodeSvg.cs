using System.Text;

namespace KnowledgeEmber.Web;

/// <summary>
/// Pure C# zero-dependency ISO/IEC 18004 QR Code encoder (Byte mode, EC Level M, Versions 1-10)
/// rendering crisp, scannable offline SVG documents.
/// </summary>
internal static class QrCodeSvg
{
    public const int MaxByteCapacity = 213;

    private readonly record struct VersionSpec(
        int Version,
        int TotalCodewords,
        int EcCodewordsPerBlock,
        int Group1Blocks,
        int Group1DataCodewords,
        int Group2Blocks,
        int Group2DataCodewords,
        int[] AlignmentCenters)
    {
        internal int DataCodewords => Group1Blocks * Group1DataCodewords + Group2Blocks * Group2DataCodewords;
        internal int Size => 17 + 4 * Version;
    }

    // ISO/IEC 18004 Error Correction Level M tables for Versions 1 through 10 (up to 213 UTF-8 bytes).
    private static readonly VersionSpec[] VersionsM =
    [
        new(1,  26,  10, 1, 16, 0,  0, []),
        new(2,  44,  16, 1, 28, 0,  0, [6, 18]),
        new(3,  70,  26, 1, 44, 0,  0, [6, 22]),
        new(4,  100, 18, 2, 32, 0,  0, [6, 26]),
        new(5,  134, 24, 2, 43, 0,  0, [6, 30]),
        new(6,  172, 16, 4, 27, 0,  0, [6, 34]),
        new(7,  196, 18, 4, 31, 0,  0, [6, 22, 38]),
        new(8,  242, 22, 2, 38, 2, 39, [6, 24, 42]),
        new(9,  292, 22, 3, 36, 2, 37, [6, 26, 46]),
        new(10, 346, 26, 4, 43, 1, 44, [6, 28, 50]),
    ];

    internal static bool[,] EncodeMatrix(string text) => EncodeMatrixWithDiagnostics(text).Matrix;

    internal static (bool[,] Matrix, int Mask, int Penalty) EncodeMatrixWithDiagnostics(string text)
    {
        byte[] payload = Encoding.UTF8.GetBytes(text);
        VersionSpec spec = ChooseVersion(payload.Length);
        byte[] dataCodewords = BuildDataCodewords(payload, spec);
        byte[] finalCodewords = InterleaveWithEcc(dataCodewords, spec);

        int size = spec.Size;
        var modules = new bool[size, size];
        var isFunction = new bool[size, size];

        DrawFunctionPatterns(modules, isFunction, spec);
        DrawCodewords(modules, isFunction, finalCodewords, size);

        int bestMask = 0;
        int bestPenalty = int.MaxValue;
        bool[,]? bestMatrix = null;

        for (int mask = 0; mask < 8; mask++)
        {
            var candidate = (bool[,])modules.Clone();
            ApplyMask(candidate, isFunction, mask, size);
            DrawFormatBits(candidate, isFunction, ecLevelBits: 0, mask, size); // Level M = 00
            int penalty = ComputePenalty(candidate, size);
            if (penalty < bestPenalty)
            {
                bestPenalty = penalty;
                bestMask = mask;
                bestMatrix = candidate;
            }
        }

        return (bestMatrix!, bestMask, bestPenalty);
    }

    internal static string Render(string text, int quietZone = 4, string title = "Knowledge Ember LAN QR Code")
    {
        bool[,] matrix = EncodeMatrix(text);
        int size = matrix.GetLength(0);
        int dim = size + quietZone * 2;
        var path = new StringBuilder(size * size * 4);

        for (int r = 0; r < size; r++)
        {
            int c = 0;
            while (c < size)
            {
                if (!matrix[r, c])
                {
                    c++;
                    continue;
                }
                int runStart = c;
                while (c < size && matrix[r, c]) c++;
                int runLen = c - runStart;
                path.Append('M').Append(runStart + quietZone).Append(',').Append(r + quietZone)
                    .Append('h').Append(runLen).Append("v1h-").Append(runLen).Append('z');
            }
        }

        string safeTitle = System.Net.WebUtility.HtmlEncode(title);
        return $"<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 {dim} {dim}\" role=\"img\" aria-label=\"{safeTitle}\" shape-rendering=\"crispEdges\">"
            + $"<title>{safeTitle}</title>"
            + $"<rect width=\"{dim}\" height=\"{dim}\" fill=\"#ffffff\"/>"
            + $"<path d=\"{path}\" fill=\"#11181c\"/>"
            + "</svg>";
    }

    private static VersionSpec ChooseVersion(int byteCount)
    {
        foreach (var spec in VersionsM)
        {
            int countBits = spec.Version <= 9 ? 8 : 16;
            int neededBits = 4 + countBits + byteCount * 8;
            if (neededBits <= spec.DataCodewords * 8)
                return spec;
        }
        throw new ArgumentException($"QR 内容超过离线二维码最大容量（{MaxByteCapacity} 字节），当前 {byteCount} 字节。");
    }

    private static byte[] BuildDataCodewords(byte[] payload, VersionSpec spec)
    {
        int capacityBits = spec.DataCodewords * 8;
        var bits = new List<bool>(capacityBits);

        void AppendBits(int value, int length)
        {
            for (int i = length - 1; i >= 0; i--)
                bits.Add(((value >> i) & 1) != 0);
        }

        // Mode indicator: Byte mode = 0100
        AppendBits(0b0100, 4);
        int countBits = spec.Version <= 9 ? 8 : 16;
        AppendBits(payload.Length, countBits);
        foreach (byte b in payload)
            AppendBits(b, 8);

        // Terminator: up to 4 zero bits
        int terminator = Math.Min(4, capacityBits - bits.Count);
        AppendBits(0, terminator);

        // Pad to byte boundary
        while (bits.Count % 8 != 0)
            bits.Add(false);

        var bytes = new byte[spec.DataCodewords];
        int byteIndex = 0;
        for (int i = 0; i < bits.Count; i += 8)
        {
            byte val = 0;
            for (int bit = 0; bit < 8; bit++)
                if (bits[i + bit]) val |= (byte)(1 << (7 - bit));
            bytes[byteIndex++] = val;
        }

        // Pad codewords: alternating 0xEC and 0x11
        bool flip = false;
        while (byteIndex < bytes.Length)
        {
            bytes[byteIndex++] = flip ? (byte)0x11 : (byte)0xEC;
            flip = !flip;
        }

        return bytes;
    }

    private static byte[] InterleaveWithEcc(byte[] data, VersionSpec spec)
    {
        byte[] gen = ReedSolomonGenerator(spec.EcCodewordsPerBlock);
        int totalBlocks = spec.Group1Blocks + spec.Group2Blocks;
        var dataBlocks = new byte[totalBlocks][];
        var eccBlocks = new byte[totalBlocks][];

        int offset = 0;
        int idx = 0;
        for (int i = 0; i < spec.Group1Blocks; i++)
        {
            dataBlocks[idx] = data[offset..(offset + spec.Group1DataCodewords)];
            eccBlocks[idx] = ReedSolomonRemainder(dataBlocks[idx], gen);
            offset += spec.Group1DataCodewords;
            idx++;
        }
        for (int i = 0; i < spec.Group2Blocks; i++)
        {
            dataBlocks[idx] = data[offset..(offset + spec.Group2DataCodewords)];
            eccBlocks[idx] = ReedSolomonRemainder(dataBlocks[idx], gen);
            offset += spec.Group2DataCodewords;
            idx++;
        }

        var result = new byte[spec.TotalCodewords];
        int pos = 0;
        int maxDataLen = Math.Max(spec.Group1DataCodewords, spec.Group2DataCodewords);
        for (int col = 0; col < maxDataLen; col++)
        {
            for (int b = 0; b < totalBlocks; b++)
            {
                if (col < dataBlocks[b].Length)
                    result[pos++] = dataBlocks[b][col];
            }
        }
        for (int col = 0; col < spec.EcCodewordsPerBlock; col++)
        {
            for (int b = 0; b < totalBlocks; b++)
                result[pos++] = eccBlocks[b][col];
        }
        return result;
    }

    private static byte GfMul(byte a, byte b)
    {
        int result = 0;
        int x = a;
        int y = b;
        for (int i = 0; i < 8; i++)
        {
            if ((y & 1) != 0) result ^= x;
            bool hi = (x & 0x80) != 0;
            x = (x << 1) & 0xFF;
            if (hi) x ^= 0x1D; // primitive polynomial 0x11D
            y >>= 1;
        }
        return (byte)result;
    }

    private static byte[] ReedSolomonGenerator(int degree)
    {
        var poly = new byte[degree];
        poly[degree - 1] = 1;
        byte root = 1;
        for (int i = 0; i < degree; i++)
        {
            for (int j = 0; j < degree; j++)
            {
                poly[j] = GfMul(poly[j], root);
                if (j + 1 < degree)
                    poly[j] ^= poly[j + 1];
            }
            root = GfMul(root, 0x02);
        }
        return poly;
    }

    private static byte[] ReedSolomonRemainder(byte[] data, byte[] generator)
    {
        var rem = new byte[generator.Length];
        foreach (byte b in data)
        {
            byte factor = (byte)(b ^ rem[0]);
            Array.Copy(rem, 1, rem, 0, rem.Length - 1);
            rem[^1] = 0;
            for (int i = 0; i < generator.Length; i++)
                rem[i] ^= GfMul(generator[i], factor);
        }
        return rem;
    }

    private static void DrawFunctionPatterns(bool[,] modules, bool[,] isFunction, VersionSpec spec)
    {
        int size = spec.Size;

        // Timing patterns
        for (int i = 0; i < size; i++)
        {
            SetFunctionModule(modules, isFunction, 6, i, i % 2 == 0);
            SetFunctionModule(modules, isFunction, i, 6, i % 2 == 0);
        }

        // Three finder patterns + separators
        DrawFinderPattern(modules, isFunction, 3, 3, size);
        DrawFinderPattern(modules, isFunction, 3, size - 4, size);
        DrawFinderPattern(modules, isFunction, size - 4, 3, size);

        // Alignment patterns
        int[] centers = spec.AlignmentCenters;
        for (int i = 0; i < centers.Length; i++)
        {
            for (int j = 0; j < centers.Length; j++)
            {
                if ((i == 0 && j == 0) || (i == 0 && j == centers.Length - 1) || (i == centers.Length - 1 && j == 0))
                    continue;
                DrawAlignmentPattern(modules, isFunction, centers[i], centers[j]);
            }
        }

        // Reserve format info modules and set fixed dark module
        DrawFormatBits(modules, isFunction, 0, 0, size);
        SetFunctionModule(modules, isFunction, size - 8, 8, true);

        // Version info (Versions >= 7)
        if (spec.Version >= 7)
            DrawVersionBits(modules, isFunction, spec.Version, size);
    }

    private static void SetFunctionModule(bool[,] modules, bool[,] isFunction, int r, int c, bool dark)
    {
        modules[r, c] = dark;
        isFunction[r, c] = true;
    }

    private static void DrawFinderPattern(bool[,] modules, bool[,] isFunction, int centerR, int centerC, int size)
    {
        for (int dr = -4; dr <= 4; dr++)
        {
            for (int dc = -4; dc <= 4; dc++)
            {
                int r = centerR + dr;
                int c = centerC + dc;
                if (r < 0 || r >= size || c < 0 || c >= size) continue;
                int dist = Math.Max(Math.Abs(dr), Math.Abs(dc));
                bool dark = dist != 2 && dist != 4;
                SetFunctionModule(modules, isFunction, r, c, dark);
            }
        }
    }

    private static void DrawAlignmentPattern(bool[,] modules, bool[,] isFunction, int centerR, int centerC)
    {
        for (int dr = -2; dr <= 2; dr++)
        {
            for (int dc = -2; dc <= 2; dc++)
            {
                int dist = Math.Max(Math.Abs(dr), Math.Abs(dc));
                SetFunctionModule(modules, isFunction, centerR + dr, centerC + dc, dist != 1);
            }
        }
    }

    private static void DrawFormatBits(bool[,] modules, bool[,] isFunction, int ecLevelBits, int mask, int size)
    {
        int data = (ecLevelBits << 3) | mask;
        int rem = data;
        for (int i = 0; i < 10; i++)
            rem = (rem << 1) ^ ((rem >> 9) * 0x537);
        int bits = ((data << 10) | rem) ^ 0x5412;

        // First copy around top-left finder
        for (int i = 0; i <= 5; i++)
            SetFunctionModule(modules, isFunction, 8, i, ((bits >> (14 - i)) & 1) != 0);
        SetFunctionModule(modules, isFunction, 8, 7, ((bits >> 8) & 1) != 0);
        SetFunctionModule(modules, isFunction, 8, 8, ((bits >> 7) & 1) != 0);
        SetFunctionModule(modules, isFunction, 7, 8, ((bits >> 6) & 1) != 0);
        for (int i = 0; i <= 5; i++)
            SetFunctionModule(modules, isFunction, 5 - i, 8, ((bits >> (5 - i)) & 1) != 0);

        // Second copy along bottom-left and top-right finders
        for (int i = 0; i <= 6; i++)
            SetFunctionModule(modules, isFunction, size - 1 - i, 8, ((bits >> (14 - i)) & 1) != 0);
        for (int i = 0; i <= 7; i++)
            SetFunctionModule(modules, isFunction, 8, size - 8 + i, ((bits >> (7 - i)) & 1) != 0);
    }

    private static void DrawVersionBits(bool[,] modules, bool[,] isFunction, int version, int size)
    {
        int rem = version;
        for (int i = 0; i < 12; i++)
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25);
        int bits = (version << 12) | rem;
        for (int i = 0; i < 18; i++)
        {
            bool dark = ((bits >> i) & 1) != 0;
            int a = size - 11 + (i % 3);
            int b = i / 3;
            SetFunctionModule(modules, isFunction, b, a, dark);
            SetFunctionModule(modules, isFunction, a, b, dark);
        }
    }

    private static void DrawCodewords(bool[,] modules, bool[,] isFunction, byte[] data, int size)
    {
        int bitIdx = 0;
        int totalBits = data.Length * 8;
        bool upward = true;

        for (int right = size - 1; right >= 1; right -= 2)
        {
            if (right == 6) right = 5;
            for (int step = 0; step < size; step++)
            {
                int r = upward ? (size - 1 - step) : step;
                for (int j = 0; j < 2; j++)
                {
                    int c = right - j;
                    if (isFunction[r, c]) continue;
                    bool dark = false;
                    if (bitIdx < totalBits)
                    {
                        dark = ((data[bitIdx >> 3] >> (7 - (bitIdx & 7))) & 1) != 0;
                        bitIdx++;
                    }
                    modules[r, c] = dark;
                }
            }
            upward = !upward;
        }
    }

    private static void ApplyMask(bool[,] modules, bool[,] isFunction, int mask, int size)
    {
        for (int r = 0; r < size; r++)
        {
            for (int c = 0; c < size; c++)
            {
                if (isFunction[r, c]) continue;
                bool invert = mask switch
                {
                    0 => (r + c) % 2 == 0,
                    1 => r % 2 == 0,
                    2 => c % 3 == 0,
                    3 => (r + c) % 3 == 0,
                    4 => ((r / 2) + (c / 3)) % 2 == 0,
                    5 => ((r * c) % 2) + ((r * c) % 3) == 0,
                    6 => (((r * c) % 2) + ((r * c) % 3)) % 2 == 0,
                    7 => (((r + c) % 2) + ((r * c) % 3)) % 2 == 0,
                    _ => false,
                };
                if (invert) modules[r, c] = !modules[r, c];
            }
        }
    }

    private static int ComputePenalty(bool[,] m, int size)
    {
        int penalty = 0;

        // Rule 1: Adjacent modules in row/col in same color (5+ in a row)
        for (int r = 0; r < size; r++)
        {
            int run = 1;
            for (int c = 1; c < size; c++)
            {
                if (m[r, c] == m[r, c - 1])
                {
                    run++;
                    if (run == 5) penalty += 3;
                    else if (run > 5) penalty += 1;
                }
                else run = 1;
            }
        }
        for (int c = 0; c < size; c++)
        {
            int run = 1;
            for (int r = 1; r < size; r++)
            {
                if (m[r, c] == m[r - 1, c])
                {
                    run++;
                    if (run == 5) penalty += 3;
                    else if (run > 5) penalty += 1;
                }
                else run = 1;
            }
        }

        // Rule 2: 2x2 blocks of same color
        for (int r = 0; r < size - 1; r++)
        {
            for (int c = 0; c < size - 1; c++)
            {
                bool v = m[r, c];
                if (v == m[r, c + 1] && v == m[r + 1, c] && v == m[r + 1, c + 1])
                    penalty += 3;
            }
        }

        // Rule 3 (ISO/IEC 18004 N3): Finder-like 1:1:3:1:1 pattern (1011101)
        // preceded or followed by 4 light modules (00001011101 or 10111010000), +40 each.
        for (int r = 0; r < size; r++)
        {
            for (int c = 0; c <= size - 7; c++)
            {
                if (m[r, c] && !m[r, c + 1] && m[r, c + 2] && m[r, c + 3] && m[r, c + 4] && !m[r, c + 5] && m[r, c + 6])
                {
                    bool lightBefore = c >= 4 && !m[r, c - 1] && !m[r, c - 2] && !m[r, c - 3] && !m[r, c - 4];
                    bool lightAfter = c + 10 < size && !m[r, c + 7] && !m[r, c + 8] && !m[r, c + 9] && !m[r, c + 10];
                    if (lightBefore || lightAfter)
                        penalty += 40;
                }
            }
        }
        for (int c = 0; c < size; c++)
        {
            for (int r = 0; r <= size - 7; r++)
            {
                if (m[r, c] && !m[r + 1, c] && m[r + 2, c] && m[r + 3, c] && m[r + 4, c] && !m[r + 5, c] && m[r + 6, c])
                {
                    bool lightBefore = r >= 4 && !m[r - 1, c] && !m[r - 2, c] && !m[r - 3, c] && !m[r - 4, c];
                    bool lightAfter = r + 10 < size && !m[r + 7, c] && !m[r + 8, c] && !m[r + 9, c] && !m[r + 10, c];
                    if (lightBefore || lightAfter)
                        penalty += 40;
                }
            }
        }

        // Rule 4: Dark/light balance
        int darkCount = 0;
        for (int r = 0; r < size; r++)
            for (int c = 0; c < size; c++)
                if (m[r, c]) darkCount++;
        int total = size * size;
        int k = Math.Abs(darkCount * 20 - total * 10) / total;
        penalty += k * 10;

        return penalty;
    }
}
