using System.Net;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Text;

namespace KnowledgeEmber.Web;

internal sealed record LanInterfaceInfo(
    string Name,
    string Type,
    string Ip,
    string Url,
    int Priority,
    bool HasGateway);

internal sealed class LanShareService
{
    private readonly string root;
    private readonly bool lanReadOnly;
    private readonly bool readerOnly;
    private readonly IPAddress bindAddress;
    private readonly string bindHost;
    // /lan/, /api/lan-info and /api/lan-qr all execute the same QR encoder.
    private readonly RequestGate qrGate = new(4, 2, 2, 16);
    private readonly bool qrPreview;
    private int boundPort;

    internal LanShareService(string root, bool lanReadOnly, bool readerOnly, IPAddress bindAddress, bool qrPreview)
    {
        this.qrPreview = qrPreview;
        this.root = root;
        this.lanReadOnly = lanReadOnly;
        this.readerOnly = readerOnly;
        this.bindAddress = bindAddress;
        this.bindHost = bindAddress.ToString();
    }

    internal void SetBoundPort(int port) => boundPort = port;

    /// <summary>
    /// Enumerate phone-reachable LAN IPv4 addresses consistent with the actual listening BindAddress:
    /// - 127.0.0.1 (loopback) -> empty (not reachable from phones on LAN).
    /// - Specific single IPv4 -> only that exact bound IP (never unrelated NICs).
    /// - 0.0.0.0 (IPAddress.Any) -> active RFC 1918 private LAN NICs, prioritized for Wi-Fi / gateway.
    /// </summary>
    internal IReadOnlyList<LanInterfaceInfo> DiscoverInterfaces()
    {
        if (!lanReadOnly || IPAddress.IsLoopback(bindAddress))
            return [];

        var list = new List<LanInterfaceInfo>();
        try
        {
            foreach (NetworkInterface nic in NetworkInterface.GetAllNetworkInterfaces())
            {
                if (nic.OperationalStatus != OperationalStatus.Up) continue;
                if (nic.NetworkInterfaceType is NetworkInterfaceType.Loopback or NetworkInterfaceType.Tunnel)
                    continue;

                IPInterfaceProperties props;
                try { props = nic.GetIPProperties(); }
                catch { continue; }

                bool hasGateway = HasIpv4Gateway(props);
                bool looksVirtual = LooksVirtualNic(nic);

                foreach (UnicastIPAddressInformation uni in props.UnicastAddresses)
                {
                    if (uni.Address.AddressFamily != AddressFamily.InterNetwork) continue;
                    if (!bindAddress.Equals(IPAddress.Any) && !bindAddress.Equals(uni.Address)) continue;
                    byte[] b = uni.Address.GetAddressBytes();
                    if (b.Length != 4) continue;
                    // Exclude loopback 127.0.0.0/8, unspecified 0.0.0.0, APIPA 169.254.0.0/16, multicast >= 224.
                    if (b[0] == 127 || b[0] == 0 || (b[0] == 169 && b[1] == 254) || b[0] >= 224)
                        continue;

                    int rangeRank = ClassifyPrivateIpv4(b);
                    if (rangeRank < 0) continue; // Only expose RFC 1918 private LAN addresses

                    int priority = rangeRank * 10
                        + (looksVirtual ? 40 : 0)
                        + (hasGateway ? 0 : 5)
                        + (nic.NetworkInterfaceType == NetworkInterfaceType.Wireless80211 ? 0 : 2);

                    string ip = uni.Address.ToString();
                    string url = FormatBaseUrl(ip) + "/";
                    list.Add(new LanInterfaceInfo(nic.Name, nic.NetworkInterfaceType.ToString(), ip, url, priority, hasGateway));
                }
            }
        }
        catch
        {
            // Keep service resilient if NIC inspection fails on a constrained environment.
        }

        return list
            .GroupBy(i => i.Ip, StringComparer.Ordinal)
            .Select(g => g.OrderBy(x => x.Priority).First())
            .OrderBy(x => x.Priority)
            .ThenBy(x => x.Ip, StringComparer.Ordinal)
            .ToList();
    }

    private static bool HasIpv4Gateway(IPInterfaceProperties props) =>
        props.GatewayAddresses.Any(g =>
            g.Address.AddressFamily == AddressFamily.InterNetwork
            && !IPAddress.Any.Equals(g.Address)
            && !IPAddress.IsLoopback(g.Address));

    private static bool LooksVirtualNic(NetworkInterface nic) =>
        nic.Description.Contains("Virtual", StringComparison.OrdinalIgnoreCase)
        || nic.Description.Contains("Hyper-V", StringComparison.OrdinalIgnoreCase)
        || nic.Description.Contains("vEthernet", StringComparison.OrdinalIgnoreCase)
        || nic.Description.Contains("WSL", StringComparison.OrdinalIgnoreCase)
        || nic.Description.Contains("TAP-", StringComparison.OrdinalIgnoreCase)
        || nic.Name.Contains("vEthernet", StringComparison.OrdinalIgnoreCase);

    private static int ClassifyPrivateIpv4(byte[] b)
    {
        if (b[0] == 192 && b[1] == 168) return 1;            // 192.168.0.0/16 (home Wi-Fi & mobile hotspot)
        if (b[0] == 10) return 2;                            // 10.0.0.0/8
        if (b[0] == 172 && b[1] >= 16 && b[1] <= 31) return 3; // 172.16.0.0/12
        return -1;
    }

    private string FormatBaseUrl(string ip) =>
        boundPort > 0 ? $"http://{ip}:{boundPort}" : $"http://{ip}";

    internal bool IsShareable(IReadOnlyList<LanInterfaceInfo> interfaces) =>
        lanReadOnly && interfaces.Count > 0;

    internal string? UnavailableReason(IReadOnlyList<LanInterfaceInfo> interfaces)
    {
        if (!lanReadOnly || IPAddress.IsLoopback(bindAddress))
            return $"当前仅绑定本机回环地址（{bindHost}），手机无法访问。请使用 --lan-readonly 并选择活跃的私网网卡。";
        if (interfaces.Count == 0 && !bindAddress.Equals(IPAddress.Any))
            return $"没有活跃的局域网网卡持有指定的私网 IPv4 地址（{bindHost}）。请核对 Wi-Fi 或热点连接及地址范围（192.168 / 10 / 172.16-31）。";
        if (interfaces.Count == 0)
            return "未检测到可供手机访问的活跃局域网私网 IPv4 地址（192.168 / 10 / 172.16-31）。请连接同一 Wi-Fi 或开启本机移动热点后刷新本页。";
        return null;
    }

    private List<object> BuildQuickLinks(string baseUrl)
    {
        var links = new List<object>
        {
            new { label = "离线资料首页", path = "/", url = baseUrl + "/", description = "总览小册、应急原文、地图与工具" },
            new { label = "盘内检索与引用问答", path = "/ask/", url = baseUrl + "/ask/", description = "离线 BM25 检索与带出处问答（Tier-A 安全提示）" },
            new { label = "随身小册与台账", path = "/core/index.html", url = baseUrl + "/core/index.html", description = "家庭联络卡、物资台账与余量计算器" },
            new { label = "应急原文库", path = "/manuals/index.html", url = baseUrl + "/manuals/index.html", description = "权威机构防灾/停电/饮水原文与 PDF" },
        };
        if (BundleCapabilities.HasRegionMap(root))
            links.Add(new { label = "地区离线地图", path = "/maps/", url = baseUrl + "/maps/", description = "WGS-84 离线地图与全区地名检索" });
        if (HasFile("core/locale-cn-card.html"))
        {
            links.Add(new { label = "本土应急电话与单位换算卡", path = "/core/locale-cn-card.html", url = baseUrl + "/core/locale-cn-card.html", description = "120/119/110 速查及 °F/加仑/英尺换算（Tier-A 伴随卡）" });
        }
        if (HasFile("offgrid-power/index.html"))
        {
            links.Add(new { label = "离网电力与冷存手册", path = "/offgrid-power/index.html", url = baseUrl + "/offgrid-power/index.html", description = "直流直驱、光伏×磷酸铁锂与线径保险丝红线" });
        }
        if (HasFile("examples/powercalc/index.html"))
        {
            const string p = "/examples/powercalc/index.html";
            links.Add(new { label = "离网能源计算器", path = p, url = baseUrl + p, description = "光伏板、锂电与逆变器离线估算" });
        }
        return links;
    }

    private bool HasFile(string relative)
    {
        try
        {
            using var file = BundleFiles.OpenChecked(root, relative);
            return true;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { return false; }
    }

    private static bool TryBuildCanonicalTargetUrl(string baseUrl, string relPath, out string targetUrl)
    {
        targetUrl = string.Empty;
        if (!Uri.TryCreate(baseUrl + "/", UriKind.Absolute, out Uri? baseUri))
            return false;
        if (!Uri.TryCreate(baseUri, relPath, out Uri? resolved))
            return false;
        if (!string.Equals(resolved.Scheme, baseUri.Scheme, StringComparison.OrdinalIgnoreCase)
            || !string.Equals(resolved.Host, baseUri.Host, StringComparison.OrdinalIgnoreCase)
            || resolved.Port != baseUri.Port
            || !string.IsNullOrEmpty(resolved.UserInfo))
            return false;
        targetUrl = resolved.AbsoluteUri;
        return true;
    }

    internal Task HandleInfoAsync(HttpContext context) =>
        qrGate.RunAsync(context, HandleInfoCoreAsync);

    internal Task HandleQrSvgAsync(HttpContext context) =>
        qrGate.RunAsync(context, HandleQrSvgCoreAsync);

    internal Task HandlePageAsync(HttpContext context) =>
        qrGate.RunAsync(context, HandlePageCoreAsync);

    // Preview never adds an interface or advertises the host as reachable by phone.
    private string? QrBase(IReadOnlyList<LanInterfaceInfo> interfaces) =>
        IsShareable(interfaces) ? interfaces[0].Url : qrPreview ? FormatBaseUrl(bindHost) + "/" : null;

    private async Task HandleInfoCoreAsync(HttpContext context)
    {
        if (!HttpMethods.IsGet(context.Request.Method))
        {
            context.Response.StatusCode = StatusCodes.Status405MethodNotAllowed;
            context.Response.Headers.Allow = "GET";
            return;
        }
        var interfaces = DiscoverInterfaces();
        bool shareable = IsShareable(interfaces);
        string? unavailableReason = UnavailableReason(interfaces);
        string? primaryUrl = QrBase(interfaces);
        string? qrSvg = null;
        List<object> quickLinks = [];
        if (primaryUrl is not null)
        {
            string baseUrl = primaryUrl.TrimEnd('/');
            if (Encoding.UTF8.GetByteCount(primaryUrl) <= QrCodeSvg.MaxByteCapacity)
                qrSvg = QrCodeSvg.Render(primaryUrl, quietZone: 4, title: $"扫码访问 {primaryUrl}");
            quickLinks = BuildQuickLinks(baseUrl);
        }

        context.Response.Headers.CacheControl = "no-store";
        await context.Response.WriteAsJsonAsync(new
        {
            shareable,
            unavailable_reason = unavailableReason,
            lan_readonly = lanReadOnly,
            reader_only = readerOnly,
            bind_host = bindHost,
            port = boundPort,
            max_qr_bytes = QrCodeSvg.MaxByteCapacity,
            primary_url = shareable ? primaryUrl : null,
            preview_url = qrPreview ? primaryUrl : null,
            urls = interfaces.Select(i => i.Url).ToArray(),
            interfaces = interfaces.Select(i => new
            {
                name = i.Name,
                type = i.Type,
                ip = i.Ip,
                url = i.Url,
                has_gateway = i.HasGateway
            }).ToArray(),
            qr_svg = qrSvg,
            quick_links = quickLinks,
            security = new
            {
                coding_blocked = readerOnly || lanReadOnly,
                write_endpoints_blocked = lanReadOnly,
                offline_qr = true
            }
        });
    }

    private async Task HandleQrSvgCoreAsync(HttpContext context)
    {
        if (!HttpMethods.IsGet(context.Request.Method))
        {
            context.Response.StatusCode = StatusCodes.Status405MethodNotAllowed;
            context.Response.Headers.Allow = "GET";
            return;
        }

        var interfaces = DiscoverInterfaces();
        string? qrBase = QrBase(interfaces);
        if (qrBase is null)
        {
            context.Response.StatusCode = StatusCodes.Status409Conflict;
            await context.Response.WriteAsJsonAsync(new
            {
                error = UnavailableReason(interfaces) ?? "当前无可供手机访问的局域网监听地址，无法生成有效二维码。",
                shareable = false
            });
            return;
        }

        string relPath = context.Request.Query["path"].ToString();
        if (string.IsNullOrWhiteSpace(relPath)) relPath = "/";
        if (!relPath.StartsWith('/')
            || relPath.StartsWith("//", StringComparison.Ordinal)
            || relPath.Contains("..", StringComparison.Ordinal)
            || relPath.Contains('\\')
            || relPath.Any(char.IsControl)
            || relPath.Length > 2048)
        {
            context.Response.StatusCode = StatusCodes.Status400BadRequest;
            await context.Response.WriteAsJsonAsync(new { error = "仅支持合法的站内相对路径。" });
            return;
        }

        string requestedIp = context.Request.Query["ip"].ToString();
        string baseUrl = qrBase.TrimEnd('/');
        if (!string.IsNullOrWhiteSpace(requestedIp))
        {
            var match = interfaces.FirstOrDefault(i => i.Ip.Equals(requestedIp, StringComparison.Ordinal));
            if (match is null)
            {
                context.Response.StatusCode = StatusCodes.Status400BadRequest;
                await context.Response.WriteAsJsonAsync(new { error = "指定的局域网地址当前不在本服务的有效监听范围内。" });
                return;
            }
            baseUrl = match.Url.TrimEnd('/');
        }

        if (!TryBuildCanonicalTargetUrl(baseUrl, relPath, out string targetUrl))
        {
            context.Response.StatusCode = StatusCodes.Status400BadRequest;
            await context.Response.WriteAsJsonAsync(new { error = "无法规范化目标二维码地址。" });
            return;
        }

        int byteCount = Encoding.UTF8.GetByteCount(targetUrl);
        if (byteCount > QrCodeSvg.MaxByteCapacity)
        {
            context.Response.StatusCode = StatusCodes.Status400BadRequest;
            await context.Response.WriteAsJsonAsync(new
            {
                error = $"二维码内容超过当前版本最大容量（上限 {QrCodeSvg.MaxByteCapacity} 字节，当前 {byteCount} 字节）。",
                max_bytes = QrCodeSvg.MaxByteCapacity,
                actual_bytes = byteCount
            });
            return;
        }

        string svg = QrCodeSvg.Render(targetUrl, quietZone: 4, title: $"扫码访问 {targetUrl}");
        context.Response.Headers.CacheControl = "no-store";
        context.Response.Headers.XContentTypeOptions = "nosniff";
        context.Response.ContentType = "image/svg+xml; charset=utf-8";
        await context.Response.WriteAsync(svg, Encoding.UTF8);
    }

    private async Task HandlePageCoreAsync(HttpContext context)
    {
        if (!HttpMethods.IsGet(context.Request.Method))
        {
            context.Response.StatusCode = StatusCodes.Status405MethodNotAllowed;
            context.Response.Headers.Allow = "GET";
            return;
        }
        var interfaces = DiscoverInterfaces();
        bool shareable = IsShareable(interfaces);
        string? unavailableReason = UnavailableReason(interfaces);

        string statusBanner;
        string qrSectionHtml;
        var ifaceRows = new StringBuilder();

        if (QrBase(interfaces) is string qrBase)
        {
            string baseUrl = qrBase.TrimEnd('/');
            string primaryUrl = baseUrl + "/";
            string askUrl = baseUrl + "/ask/";
            string primaryQr = Encoding.UTF8.GetByteCount(primaryUrl) <= QrCodeSvg.MaxByteCapacity
                ? QrCodeSvg.Render(primaryUrl, quietZone: 4, title: $"扫码打开 {primaryUrl}")
                : "<p>地址超出二维码字节上限。</p>";
            string askQr = Encoding.UTF8.GetByteCount(askUrl) <= QrCodeSvg.MaxByteCapacity
                ? QrCodeSvg.Render(askUrl, quietZone: 4, title: $"扫码打开盘内问答 {askUrl}")
                : "<p>地址超出二维码字节上限。</p>";

            statusBanner = $"<div class=\"badge ok\">局域网只读模式已开启（监听 {WebUtility.HtmlEncode(bindHost)}:{boundPort}）</div>"
                + "<p>手机连接同一 Wi-Fi 或本机热点后，扫码即可只读浏览小册、台账、地图、应急原文与盘内检索。所有编程工作台（<code>/api/coding/*</code>）与盘内写入接口均已彻底阻断。</p>";

            if (!shareable)
                statusBanner = "<p class=\"badge warn\">仅预览本机回环二维码，无法供手机访问。</p>";

            qrSectionHtml = $$"""
  <section class="card">
    <h2>纯离线本地二维码（零外部请求）</h2>
    <div class="qr-grid">
      <div class="qr-box">
        {{primaryQr}}
        <div><strong>资料总入口</strong></div>
        <code>{{WebUtility.HtmlEncode(primaryUrl)}}</code>
      </div>
      <div class="qr-box">
        {{askQr}}
        <div><strong>盘内检索与引用问答</strong></div>
        <code>{{WebUtility.HtmlEncode(askUrl)}}</code>
      </div>
    </div>
  </section>
""";
            foreach (var nic in interfaces)
            {
                string safeUrl = WebUtility.HtmlEncode(nic.Url);
                string safeName = WebUtility.HtmlEncode($"{nic.Name} ({nic.Type})");
                ifaceRows.Append($"<li><a href=\"{safeUrl}\"><code>{safeUrl}</code></a> <small>· {safeName}</small></li>");
            }
        }
        else
        {
            string safeReason = WebUtility.HtmlEncode(unavailableReason ?? "当前无可共享的手机局域网地址。");
            statusBanner = $"<div class=\"badge warn\">当前不可共享（监听 {WebUtility.HtmlEncode(bindHost)}:{boundPort}）</div>"
                + $"<p>{safeReason}</p>";
            qrSectionHtml = $$"""
  <section class="card">
    <h2>纯离线本地二维码（当前不可用）</h2>
    <p>未检测到与当前监听地址匹配的有效手机局域网地址，因此不生成无效二维码。请在启动器点击「开启手机局域网共享」，或以 <code>ke-web.exe --root ... --lan-readonly</code> 启动并确认已连接 Wi-Fi / 移动热点。</p>
  </section>
""";
            ifaceRows.Append($"<li>{safeReason}</li>");
        }

        string html = $$"""
<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>手机局域网只读共享 · 智识火种 KE</title>
  <style>
    :root { color-scheme: light; color: #172f32; background: #f5f3ec; font: 16px/1.6 system-ui, "Microsoft YaHei", sans-serif; }
    * { box-sizing: border-box; }
    body { margin: 0; }
    main { max-width: 60rem; margin: 0 auto; padding: 1.4rem 1rem 3rem; }
    nav { display: flex; gap: 1rem; flex-wrap: wrap; margin-bottom: 1rem; font-size: .92rem; }
    nav a { color: #174e4c; font-weight: 700; text-decoration: none; }
    .card { background: #fffdf7; border: 1px solid #cbd1c8; border-radius: .85rem; padding: 1.3rem; margin-bottom: 1.1rem; }
    .badge { display: inline-block; padding: .28rem .75rem; border-radius: 999px; font-weight: 700; font-size: .88rem; margin-bottom: .6rem; }
    .badge.ok { background: #dcfce7; color: #14532d; }
    .badge.warn { background: #fef3c7; color: #78350f; }
    .qr-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 1rem; }
    .qr-box { text-align: center; padding: 1rem; border: 1px solid #d7ddd4; border-radius: .7rem; background: #fff; }
    .qr-box svg { width: 200px; height: 200px; max-width: 100%; display: block; margin: 0 auto .6rem; }
    .qr-box code { font-size: .88rem; word-break: break-all; }
    ul { padding-left: 1.3rem; }
    li { margin: .35rem 0; }
    code { background: #eaece4; padding: .12rem .35rem; border-radius: .25rem; }
  </style>
</head>
<body>
<main>
  <nav>
    <a href="/">← 返回离线资料首页</a>
    <a href="/ask/">盘内检索与问答</a>
    <a href="/core/index.html">随身小册</a>
    <a href="/maps/">地区离线地图</a>
  </nav>
  <section class="card">
    <h1>低功耗手机局域网只读共享</h1>
    {{statusBanner}}
  </section>
  {{qrSectionHtml}}
  <section class="card">
    <h2>当前有效局域网监听地址</h2>
    <ul>{{ifaceRows}}</ul>
    <p><small>提示：若 Windows 防火墙首次拦截，请仅勾选「专用网络（家庭/热点）」，不要对公共网络开放。</small></p>
  </section>
</main>
</body>
</html>
""";
        context.Response.Headers.CacheControl = "no-store";
        context.Response.Headers.XContentTypeOptions = "nosniff";
        context.Response.ContentType = "text/html; charset=utf-8";
        await context.Response.WriteAsync(html, Encoding.UTF8);
    }
}
