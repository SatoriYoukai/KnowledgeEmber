"""KE v0.3 tests: off-grid power guide, physics-verified powercalc, purified China locale card,
Tier-A guided search, CSP SHA-256 locking, Astra B counterexamples, and 16-gram sentinel audit."""

import base64
import hashlib
from html import unescape
from html.parser import HTMLParser
import importlib.util
import json
from math import sqrt
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch


PROJECT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ke_search", PROJECT / "scripts" / "ke_search.py")
SEARCH = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SEARCH)

RHO_CU_75 = 0.02097
VMIN_12V_LFP = 11.2
NEC_60C_BASE = {
    "14 AWG": (2.08, 15),
    "12 AWG": (3.31, 20),
    "10 AWG": (5.26, 30),
    "8 AWG": (8.37, 40),
    "6 AWG": (13.3, 55),
    "4 AWG": (21.2, 70),
    "2 AWG": (33.6, 95),
}


class TagScanner(HTMLParser):
    def __init__(self, markup):
        super().__init__()
        self.tags = []
        self.rows = []
        self.group = None
        self.feed(markup)
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.append((tag, attrs))
        if tag == "section" and "id" in attrs:
            self.group = attrs["id"]
        if tag == "article":
            self.rows.append({"attrs": attrs, "group": self.group})


class StaticOfflineSafetyTests(unittest.TestCase):
    STATIC_PAGES = (
        ("offgrid-power/index.html", False),
        ("examples/powercalc/index.html", True),
        ("core/locale-cn-card.html", True),
    )

    def test_zero_external_links_strict_csp_and_noscript_fallback(self):
        for rel, has_script in self.STATIC_PAGES:
            with self.subTest(page=rel):
                path = PROJECT / rel
                self.assertTrue(path.is_file(), f"Missing {rel}")
                # read_text uses universal newlines and can hide a changed CSP byte stream.
                raw = path.read_bytes()
                html = raw.decode("utf-8")
                scanner = TagScanner(html)
                # Zero external resources, no inline event handlers, no unsafe sinks.
                self.assertNotRegex(html, r"(?i)https?://|@import|(?:^|[^a-zA-Z0-9_])url\s*\(")
                self.assertNotRegex(html, r"innerHTML|fetch\(|XMLHttpRequest|localStorage|sessionStorage|\.cookie")
                for tag, attrs in scanner.tags:
                    self.assertFalse(set(attrs) & {"src", "srcset", "poster", "action"}, (rel, tag, attrs))
                    self.assertFalse(any(k.lower().startswith("on") for k in attrs), (rel, tag, attrs))
                    self.assertNotIn(tag, {"iframe", "object", "embed", "base", "form"}, (rel, tag))
                    if tag == "a":
                        href = attrs.get("href", "")
                        self.assertFalse(href.startswith(("http:", "https:", "//", "javascript:")), (rel, href))
                        if href.startswith("#"):
                            ids = {a["id"] for _, a in scanner.tags if "id" in a}
                            self.assertIn(href[1:], ids, (rel, href))
                        elif not href.endswith("find.html"):
                            target = (path.parent / href.split("#", 1)[0]).resolve()
                            target.relative_to(PROJECT.resolve())
                            self.assertTrue(target.is_file(), f"{rel} -> {href}")
                # Strict CSP verification + exact SHA-256 lock on bundled inline script.
                csp_values = [a["content"] for t, a in scanner.tags
                              if t == "meta" and a.get("http-equiv") == "Content-Security-Policy"]
                self.assertEqual(len(csp_values), 1, rel)
                csp = csp_values[0]
                self.assertIn("default-src 'none'", csp)
                self.assertIn("base-uri 'none'", csp)
                self.assertIn("form-action 'none'", csp)
                scripts = re.findall(rb"<script>(.*?)</script>", raw, flags=re.S)
                if has_script:
                    self.assertEqual(len(scripts), 1, rel)
                    digest = base64.b64encode(hashlib.sha256(scripts[0]).digest()).decode("ascii")
                    self.assertEqual([v.strip() for v in csp.split(";") if v.strip().startswith("script-src")],
                                     [f"script-src 'sha256-{digest}'"])
                else:
                    self.assertEqual(len(scripts), 0, rel)
                    self.assertIn("script-src 'none'", csp)
                # Graceful <noscript>, mobile media query, and A4 print stylesheet.
                self.assertIn("<noscript>", html)
                self.assertIn("@media print", html)
                self.assertRegex(html, r"@media\s*\(max-width:")

    def test_b01_generator_co_safety_and_html_txt_parity(self):
        html = (PROJECT / "offgrid-power" / "index.html").read_text(encoding="utf-8")
        txt = (PROJECT / "offgrid-power" / "OFFGRID-POWER.txt").read_text(encoding="utf-8")
        locale = (PROJECT / "core" / "locale-cn-card.html").read_text(encoding="utf-8")
        powercalc = (PROJECT / "examples" / "powercalc" / "index.html").read_text(encoding="utf-8")

        # B-01: Fatal "上风处" wording completely eradicated across all owned files.
        for name, content in (
            ("offgrid-power/index.html", html),
            ("offgrid-power/OFFGRID-POWER.txt", txt),
            ("core/locale-cn-card.html", locale),
            ("examples/powercalc/index.html", powercalc),
        ):
            self.assertNotIn("上风处", content, f"Fatal '上风处' remains in {name}")

        # B-01: Align with CDC/FEMA/CPSC — outdoor, >20 ft (6.096 m), >=6.5 m upward rounding,
        # vents included in BOTH HTML & TXT, exhaust away from home, direct cdc-140835.pdf pointer.
        for token in (
            "通风口", "20 英尺", "20 ft = 6.096 m", "严禁向下近似", "6.5 米",
            "排气口朝向远离住宅", "绝不置于向住宅吹风的上风侧", "cdc-140835.pdf",
        ):
            with self.subTest(b01_token=token):
                self.assertIn(token, html)
                self.assertIn(token, txt)

        # M-05 / M-06 / M-07 / N-04: Exact HTML & TXT parity (unified Tier A/B, cold storage, NEETS, no typo).
        required_parity_tokens = (
            "直流直驱", "20%–30%", "10–25", "17–18", "24V", "48V", "51.2 V",
            "电芯本体温度", "0°C", "+5°C", "严禁充电", "40%–60%", "2500", "3000–6000", "2%–3%", "MPPT",
            "铜包铝", "0.02097", "11.2 V", "60°C", "仅供初步估算",
            "14 AWG", "12 AWG", "10 AWG", "8 AWG", "6 AWG", "4 AWG", "2 AWG", "6 mm²",
            "15 cm", "MC4", "XT60", "万用表",
            "智能手机", "ARM", "树莓派", "知识库服务器", "x86", "台式机",
            "JESD218B.01", "JESD219", "Client", "Enterprise", "30°C", "1 年", "40°C", "3 个月",
            "CMR", "M-DISC", "避光竖直存放", "光驱", "RH", "PAR2", "XOR",
            "DOE-HDBK-1011", "US Navy NEETS", "Module 1", "Module 2", "Module 3", "Appropedia", "Ready.gov",
            "5W×6h", "66.0 Wh", "71.7 Wh/日", "7.6 天", "7.8 等效 PSH", "9.1 等效 PSH",
            "206.0 Wh", "223.9 Wh/日", "4.9 天", "163.0 Wh", "350.0 Wh",
        )
        for token in required_parity_tokens:
            with self.subTest(parity_token=token):
                self.assertIn(token, html)
                self.assertIn(token, txt)

        # M-01 / M-07 / N-04 forbidden regressions.
        for bad in ("避光平放", "直接升一档", "短时开启的 600–800W 逆变器", "已强制停充", "≤ 0.1C", "≤0.1C"):
            self.assertNotIn(bad, html, f"Forbidden text '{bad}' in offgrid-power/index.html")
            self.assertNotIn(bad, txt, f"Forbidden text '{bad}' in OFFGRID-POWER.txt")
        self.assertNotRegex(txt, r"知识库服(?!务器)")
        self.assertNotRegex(txt, r"(?i)https?://")
        self.assertEqual(re.findall(r"^\[(\d\d)\]", txt, re.M), ["00", "01", "02", "03", "04", "05", "06"])

        # Compare all seven chapters, excluding navigation and format-specific list/table markers.
        chapters = html[html.index("<aside"):html.index("<footer")]
        chapters = re.sub(r'<div class="toc no-print">.*?</nav></div>', "", chapters, flags=re.S)
        chapters = unescape(re.sub(r"<[^>]+>", "", chapters))
        plain = re.sub(r"^\d\. |^- |^=+\n|^-+[+-]*\n", "", txt[txt.index("[00]"):], flags=re.M)
        plain = re.sub(r"[|\[\]【】]", "", plain).replace("<=", "≤")
        self.assertEqual("".join(chapters.split()), "".join(plain.split()))

    def test_b01_nb08_b02_nn04_handbook_safety_boundaries(self):
        for filename in ("index.html", "OFFGRID-POWER.txt"):
            with self.subTest(filename=filename):
                doc = (PROJECT / "offgrid-power" / filename).read_text(encoding="utf-8")
                if filename.endswith(".html"):
                    doc = unescape(re.sub(r"<[^>]+>", "", doc))
                doc = re.sub(r"\s+", "", doc)
                # The building itself, including the blank wall, must clear the minimum.
                self.assertRegex(doc, r"室外空旷处.{0,90}住宅本体.{0,12}可进入建筑本体.{0,25}门窗.{0,8}通风口.{0,10}(?:≥|>=)6\.5m")
                self.assertRegex(doc, r"精简副本.{0,30}正式包补齐.{0,10}cdc-140835\.pdf")
                self.assertRegex(doc, r"200W阵列.{0,15}实际充电电流")
                self.assertRegex(doc, r"30AMPPT.{0,30}满额.{0,40}37\.5A.{0,25}8AWG.{0,20}NEC310\.1660°C40A.{0,15}40A.{0,6}熔断器")
                self.assertNotRegex(doc, r"24V.{0,10}10AWG.{0,10}25[–-]30A|垂直磁记录|单处损坏")
                self.assertIn("CMR（传统磁记录，相邻磁道不重叠）", doc)
                self.assertIn("SMR（叠瓦磁记录，相邻磁道部分重叠）", doc)
                self.assertRegex(doc, r"XOR.{0,40}单个受损数据块")
                self.assertIn("S(VA)=P(W)/PF", doc)
                self.assertIn("启动浪涌", doc)
                self.assertIn("电池端最低截止电压", doc)
                self.assertRegex(doc, r"恒功率.{0,16}压降反馈")
                for token in ("Voc×1.15", "启动电压余量", "输出限流", "60°C属高温放电超限", "电解液结冰",
                              "壳体开裂", "二次方程", "√Δ", "严格<3%", "71.7391Wh/日", "7.583天",
                              "+208.2609Wh/日", "223.9130Wh/日", "4.859天", "+336.0870Wh/日"):
                    self.assertIn(token, doc)

    def test_m01_b02_static_wire_tables_formula_verified_zero_violations(self):
        """Parse every row of all 3 static wire tables (HTML, TXT, powercalc noscript) and
        verify 100% mathematical compliance with rho=0.02097, Vmin=11.2V, L=1.5m, NEC 310.16 60°C."""
        html = (PROJECT / "offgrid-power" / "index.html").read_text(encoding="utf-8")
        txt = (PROJECT / "offgrid-power" / "OFFGRID-POWER.txt").read_text(encoding="utf-8")
        pcalc = (PROJECT / "examples" / "powercalc" / "index.html").read_text(encoding="utf-8")

        def parse_html_table(doc):
            rows = {}
            for m in re.finditer(
                r"<tr><td>(?:<strong>)?(\d+ AWG)(?:</strong>)?</td>"
                r"<td>([0-9.]+)(?:\s*mm²)?</td><td>[^<]+</td>"
                r"<td>(\d+)\s*A</td><td>≤\s*(\d+)\s*A</td><td>≤\s*(\d+)\s*W</td>"
                r"<td>(\d+)\s*A</td><td>([0-9.]+)%</td>",
                doc,
            ):
                awg = m.group(1)
                self.assertNotIn(awg, rows)
                rows[awg] = (float(m.group(2)), int(m.group(3)), int(m.group(4)),
                             int(m.group(5)), int(m.group(6)), float(m.group(7)))
            return rows

        def parse_txt_table(doc):
            rows = {}
            for m in re.finditer(
                r"^\s*(\d+\s+AWG)\s*\|\s*([0-9.]+)\s*mm²\s*\|[^|]+\|\s*(\d+)\s*A\s*\|\s*<=\s*(\d+)\s*A\s*\|\s*<=\s*(\d+)\s*W\s*\|\s*(\d+)\s*A\s*\|\s*([0-9.]+)%",
                doc, flags=re.M,
            ):
                awg = re.sub(r"\s+", " ", m.group(1).strip())
                self.assertNotIn(awg, rows)
                rows[awg] = (float(m.group(2)), int(m.group(3)), int(m.group(4)),
                             int(m.group(5)), int(m.group(6)), float(m.group(7)))
            return rows

        t_html = parse_html_table(html)
        t_txt = parse_txt_table(txt)
        t_pcalc = parse_html_table(pcalc)

        self.assertEqual(list(t_html), list(NEC_60C_BASE))
        self.assertEqual([row[2] for row in t_html.values()], [11, 16, 24, 32, 40, 56, 72])
        self.assertEqual(t_html, t_txt, "HTML and TXT static wire tables diverged")
        self.assertEqual(t_html, t_pcalc, "HTML and powercalc <noscript> static wire tables diverged")

        for awg, (mm2, amp60, imax, pmax, fuse, drop_pct_shown) in t_html.items():
            exp_mm2, exp_amp60 = NEC_60C_BASE[awg]
            with self.subTest(awg=awg):
                self.assertAlmostEqual(mm2, exp_mm2, places=2)
                self.assertEqual(amp60, exp_amp60)
                # Protection inequality: 1.25 * I_minV <= I_fuse <= I_wire_60C
                self.assertGreaterEqual(fuse, 1.25 * imax)
                self.assertLessEqual(fuse, amp60)
                # Thermal 75°C voltage drop at 11.2V, 1.5m one-way (3.0m round-trip) must be < 3.0%
                calc_drop_pct = ((imax * RHO_CU_75 * 3.0) / mm2) / VMIN_12V_LFP * 100.0
                self.assertLess(calc_drop_pct, 3.0)
                self.assertAlmostEqual(drop_pct_shown, calc_drop_pct, delta=0.02)
                # Battery-side power at 11.2V must not exceed I_max * 11.2V
                self.assertLessEqual(pmax, imax * VMIN_12V_LFP + 1e-6)

    def test_b05_n01_locale_cn_card_purified_and_content_tiers_honest(self):
        locale = (PROJECT / "core" / "locale-cn-card.html").read_text(encoding="utf-8")
        # Must contain emergency numbers, consultation distinction, exact vs approx conversions, and neutral boundaries.
        for token in (
            "120", "119", "110", "122", "12395", "一般非紧急", "百科背景阅读",
            "−18 °C", "= −0.4 °F", "≈ −17.78 °C", "0 °F", "0 °C", "= 32 °F",
            "≈ 4.44 °C", "40 °F", "≈ 3.785 L", "≈ 0.946 L", "≈ 29.57 mL",
            "= 15.24 cm", "= 6.096 m", "≈ 6.10 m", "= 1.609344 km",
            "零临床/零工程行动判断", "不含任何临床诊断", "cdc-140835.pdf",
        ):
            with self.subTest(locale_token=token):
                self.assertIn(token, locale)

        # B-05: Zero clinical judgment, zero battery charging rules, zero simplified generator/fuse rules.
        for forbidden in (
            "高热警戒", "发热读数", "正常体温", "立即联系医疗", "高热 40",
            "LiFePO4禁充", "磷酸铁锂（LiFePO4）电池严禁充电",
            "保险丝最大距离参考", "最小安全距离", "上风处", "等权威原件",
        ):
            self.assertNotIn(forbidden, locale, f"Out-of-scope action/clinical wording in locale-cn-card: {forbidden}")

        # CONTENT-TIERS.md: 4 distinct roles + honest 16-gram automated sentinel scope vs 8,991 historical audit.
        tiers = (PROJECT / "docs" / "CONTENT-TIERS.md").read_text(encoding="utf-8")
        for token in (
            "权威机构原件", "百科背景阅读", "工程物理参考", "中立换算伴随卡",
            "严禁标为“权威机构原件”", "WikiMed", "Borden", "Hesperian",
            "43 条", "8,991 条", "人工复核", "0.02097", "11.2V", "locale-cn-card",
        ):
            with self.subTest(tiers_token=token):
                self.assertIn(token, tiers)

        # Verify static navigation integration in guide.html and resources/index.html.
        guide = (PROJECT / "package" / "guide.html").read_text(encoding="utf-8")
        home = (PROJECT / "package" / "resources" / "index.html").read_text(encoding="utf-8")
        for href in ("offgrid-power/index.html", "examples/powercalc/index.html", "core/locale-cn-card.html"):
            self.assertIn(href, guide)
            self.assertIn("../" + href, home)
        self.assertNotRegex(guide, r"(?i)https?://(?!127\.0\.0\.1)")
        self.assertNotRegex(home, r"(?i)https?://")


@unittest.skipUnless(shutil.which("node"), "Node.js is required to execute embedded HTML scripts")
class PowerCalcPhysicsBenchmarkTests(unittest.TestCase):
    def _run_node(self, js_body, timeout=30):
        html = (PROJECT / "examples" / "powercalc" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("已强制停充", html)
        self.assertNotIn("可持续", html)
        self.assertNotIn("≤ 0.1C", html)
        self.assertNotIn("≤0.1C", html)
        script = re.search(r"<script>(.*?)</script>", html, flags=re.S)[1]
        wrapper = (
            'const assert = require("node:assert/strict");\n'
            'const vm = require("node:vm");\n'
            'const api = {};\n'
            f'vm.runInNewContext({json.dumps(script)}, {{ __KE_POWERCALC_HOOK__: api }}, {{ timeout: 3000 }});\n'
            + js_body
        )
        proc = subprocess.run(["node", "-"], input=wrapper, text=True, encoding="utf-8",
                              capture_output=True, timeout=timeout)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_physics_benchmarks_and_all_astra_b_counterexamples(self):
        out = self._run_node(r"""
const selfMsg = api.selfCheck();

// 1. Unified Preset A (66 Wh net -> 71.74 Wh DC, 544 Wh usable, 11.2V cutoff)
const c1 = api.calculate(api.presetConfig("A"));

// 2. Preset A inverter mode (6h overlapping -> 178 Wh) + 0h and 3h inverter rejection (M-03)
const p2 = api.presetConfig("A");
p2.driveMode = "inverter";
const c2 = api.calculate(p2);
let invZeroRejected = false, invShortRejected = false;
try { api.calculate(Object.assign({}, p2, { invHours: 0 })); } catch (e) { invZeroRejected = (e.field === "invHours"); }
try { api.calculate(Object.assign({}, p2, { invHours: 3 })); } catch (e) { invShortRejected = (e.field === "invHours"); }

// 3. B-03 & M-06: Cold -5°C, 0°C, 4.99°C, 5°C, 60°C, -20°C vs -20.01°C vs -40°C
const makeTemp = (t) => api.calculate(Object.assign(api.presetConfig("A"), { tempC: t }));
const tNeg5 = makeTemp(-5);
const tZero = makeTemp(0);
const t499 = makeTemp(4.99);
const t5 = makeTemp(5);
const t60 = makeTemp(60);
const tNeg20 = makeTemp(-20);
const tNeg2001 = makeTemp(-20.01);
const tNeg40 = makeTemp(-40);

// 4. Lead-acid 50% DoD overcast deficit
const c4 = api.calculate({
  pvProfile: "demo12", capMode: "vah", chemistry: "leadacid", tempC: 20, battV: 12, battAh: 100,
  wireSpec: "nec60", wireMeters: 1.5, solarWatts: 100, panelVmp: 20, panelVoc: 24, ctrlMaxVoc: 75, psh: 3,
  weather: "overcast", driveMode: "dc",
  devices: [{ name: "照明与通信", watts: 20, hours: 5 }]
});

// 5. B-02 & M-02 counterexample: 12.8V 360W DC at minV=11.2V, 75°C copper, NEC 60°C + 40°C derating + overflow null
const c5a = api.calculate({
  capMode: "wh", chemistry: "lifepo4", tempC: 25, battWh: 1280, sysVWh: 12.8,
  wireSpec: "nec60", wireMeters: 1.5, solarWatts: 200, panelVmp: 18, psh: 4,
  weather: "sunny", driveMode: "dc",
  devices: [{ name: "360W直流负载", watts: 360, hours: 1 }]
});
const c5aHot40 = api.calculate({
  capMode: "wh", chemistry: "lifepo4", tempC: 40, battWh: 1280, sysVWh: 12.8,
  wireSpec: "nec60", wireMeters: 1.5, solarWatts: 200, panelVmp: 18, psh: 4,
  weather: "sunny", driveMode: "dc",
  devices: [{ name: "360W直流负载", watts: 360, hours: 1 }]
});
const c5aOverTemp = api.calculate({
  capMode: "wh", chemistry: "lifepo4", tempC: 58, battWh: 1280, sysVWh: 12.8,
  wireSpec: "nec60", wireMeters: 1.5, solarWatts: 200, panelVmp: 18, psh: 4,
  weather: "sunny", driveMode: "dc",
  devices: [{ name: "360W直流负载", watts: 360, hours: 1 }]
});
const c5OverCurrent = api.calculate({
  capMode: "wh", chemistry: "lifepo4", tempC: 25, battWh: 1280, sysVWh: 12.8,
  wireSpec: "nec60", wireMeters: 1.5, solarWatts: 200, panelVmp: 18, psh: 4,
  weather: "sunny", driveMode: "dc",
  devices: [{ name: "1500W超大直流", watts: 1500, hours: 1 }]
});

// 6. B-04 counterexamples: 25.6V/100W, 51.2V/100W, 51.2V/200W without Vmp & with insufficient/sufficient Vmp
const pv25NoVmp = api.calculate({
  capMode: "vah", chemistry: "lifepo4", tempC: 25, battV: 25.6, battAh: 50,
  wireSpec: "nec60", wireMeters: 1.5, solarWatts: 100, panelVmp: "", psh: 4,
  weather: "sunny", driveMode: "dc", devices: [{ name: "负载", watts: 10, hours: 4 }]
});
const pv25LowVmp = api.calculate({
  capMode: "vah", chemistry: "lifepo4", tempC: 25, battV: 25.6, battAh: 50,
  wireSpec: "nec60", wireMeters: 1.5, solarWatts: 100, panelVmp: 18, panelVoc: 22, ctrlMaxVoc: 75, psh: 4,
  weather: "sunny", driveMode: "dc", devices: [{ name: "负载", watts: 10, hours: 4 }]
});
const pv51NoVmp200 = api.calculate({
  capMode: "vah", chemistry: "lifepo4", tempC: 25, battV: 51.2, battAh: 50,
  wireSpec: "nec60", wireMeters: 1.5, solarWatts: 200, panelVmp: "", psh: 4,
  weather: "sunny", driveMode: "dc", devices: [{ name: "负载", watts: 10, hours: 4 }]
});
const pv51TwoSeries36 = api.calculate({
  capMode: "vah", chemistry: "lifepo4", tempC: 25, battV: 51.2, battAh: 50,
  wireSpec: "nec60", wireMeters: 1.5, solarWatts: 200, panelVmp: 36, panelVoc: 44, ctrlMaxVoc: 100, psh: 4,
  weather: "sunny", driveMode: "dc", devices: [{ name: "负载", watts: 10, hours: 4 }]
});
const pv51FourSeries72 = api.calculate({
  pvProfile: "demo48", capMode: "vah", chemistry: "lifepo4", tempC: 25, battV: 51.2, battAh: 50,
  wireSpec: "nec60", wireMeters: 1.5, solarWatts: 400, panelVmp: 72, panelVoc: 88, ctrlMaxVoc: 150, psh: 4,
  weather: "sunny", driveMode: "dc", devices: [{ name: "负载", watts: 10, hours: 4 }]
});

// 7. M-04 counterexample: 12.8V 0.5Ah = 5.44 Wh battery with 280 Wh solar
const tinyBatt = api.calculate(Object.assign(api.presetConfig("A"), { battAh: 0.5 }));

// 8. N-03 scientific notation precision consistency
let sciStrRejected = false, sciNumRejected = false;
try { api.calculate(Object.assign(api.presetConfig("A"), { psh: "0.0000001" })); } catch (e) { sciStrRejected = true; }
try { api.calculate(Object.assign(api.presetConfig("A"), { psh: 0.0000001 })); } catch (e) { sciNumRejected = true; }
const smallDec = api.calculate(Object.assign(api.presetConfig("A"), { psh: "0.0001" }));
const smallSaved = api.encode(smallDec);
const smallRestored = api.decode(smallSaved.text);

// 9. Sweep check on sizeWireAndFuse across specs/currents/voltages/lengths/temps
let sweepViolations = 0, sweepChecked = 0;
for (const spec of ["nec60", "nec75", "abyc105_eng"]) {
  for (const tempC of [-10, 25, 35, 45, 55, 60]) {
    for (const minV of [11.2, 22.4, 44.8]) {
      for (const L of [0.5, 1.5, 5.0]) {
        for (const I of [1, 10, 25, 34.94, 50, 75, 110, 160]) {
          sweepChecked++;
          const s = api.sizeWireAndFuse(I, minV, L, spec, tempC);
          if (s.wire !== null) {
            if (s.fuseA === null || s.fuseA < 1.25 * I - 1e-9 || s.fuseA > s.wire.amp + 1e-9 || s.vDropPct >= 3.0) {
              sweepViolations++;
            }
          } else {
            if (s.fuseA !== null) sweepViolations++;
          }
        }
      }
    }
  }
}

const saved = api.encode(c1);
const restored = api.decode(saved.text);
let tamperedRejected = false;
try { api.decode(saved.text.replace('"100"', '"200"').replace('100,', '200,')); }
catch (e) { tamperedRejected = true; }

console.log(JSON.stringify({
  selfMsg, c1, c2, invZeroRejected, invShortRejected,
  tNeg5, tZero, t499, t5, t60, tNeg20, tNeg2001, tNeg40,
  c4, c5a, c5aHot40, c5aOverTemp, c5OverCurrent,
  pv25NoVmp, pv25LowVmp, pv51NoVmp200, pv51TwoSeries36, pv51FourSeries72,
  tinyBatt, sciStrRejected, sciNumRejected,
  smallHasExp: /[eE][+-]?\d/.test(smallSaved.text),
  smallRoundTripOk: smallRestored.code === smallSaved.code,
  sweepChecked, sweepViolations,
  roundTripOk: restored.code === saved.code, tamperedRejected
}));
""")
        self.assertIn("6/6", out["selfMsg"])

        def assert_close(actual, expected, msg=""):
            self.assertLess(abs(actual - expected) / max(abs(expected), 1e-9), 0.01,
                            f"{msg}: actual={actual}, expected={expected}")

        # 1. Unified Preset A (66 Wh net -> 71.74 Wh battery side)
        c1 = out["c1"]
        self.assertEqual(c1["deviceRawWh"], 66)
        assert_close(c1["usableWh"], 544.0, "c1 usableWh")
        assert_close(c1["solarUsableWh"], 280.0, "c1 solar")
        assert_close(c1["dailyLoadWh"], 66.0 / 0.92, "c1 dc load")
        assert_close(c1["batteryOnlyDays"], 544.0 / (66.0 / 0.92), "c1 batt days")
        self.assertAlmostEqual(c1["minV"], 11.2, places=2)
        self.assertTrue(c1["dailyEnergySurplus"])
        self.assertFalse(c1["insufficientDailyStorage"])
        self.assertNotIn("sustainable", c1)

        # 2. M-03: Inverter 6h overlapping + 0h and <maxActiveHours strictly rejected
        c2 = out["c2"]
        assert_close(c2["dailyLoadWh"], 66.0 / 0.75 + 15.0 * 6.0, "c2 inverter load")
        self.assertTrue(out["invZeroRejected"])
        self.assertTrue(out["invShortRejected"])

        # 3. B-03 & M-06: <0°C blocked, 0–4.99°C NOT promised safe charge, >=5°C allowed, >50°C blocked, continuous -20°C
        self.assertTrue(out["tNeg5"]["chargeBlocked"])
        self.assertEqual(out["tNeg5"]["solarUsableWh"], 0)
        self.assertEqual(out["tZero"]["solarUsableWh"], 0)
        self.assertTrue(out["tZero"]["chargeCaution"])
        self.assertEqual(out["t499"]["solarUsableWh"], 0)
        self.assertTrue(out["t499"]["chargeCaution"])
        assert_close(out["t5"]["solarUsableWh"], 280.0, "5C allowed")
        self.assertTrue(out["t60"]["chargeHighTempBlocked"])
        self.assertTrue(out["t60"]["dischargeOutOfSpec"])
        self.assertEqual(out["t60"]["solarUsableWh"], 0)
        self.assertAlmostEqual(out["tNeg20"]["tempFactor"], out["tNeg2001"]["tempFactor"], places=4)
        self.assertTrue(out["tNeg40"]["dischargeOutOfSpec"])

        # 4. Lead-acid overcast deficit
        c4 = out["c4"]
        assert_close(c4["usableWh"], 600.0, "c4 usable")
        assert_close(c4["solarUsableWh"], 45.0, "c4 solar")
        assert_close(c4["netDays"], 600.0 / (100.0 / 0.92 - 45.0), "c4 netDays")

        # 5. 360 W DC: include the loop's hot I²R losses at the battery cutoff.
        c5a = out["c5a"]
        current = c5a["maxCurrentA"]
        self.assertAlmostEqual(current * (11.2 - current * RHO_CU_75 * 3 / 13.3), 360 / 0.92, places=8)
        self.assertEqual(c5a["sizing"]["wire"]["awg"], "6 AWG")
        self.assertEqual(c5a["sizing"]["wire"]["amp"], 55)
        self.assertEqual(c5a["sizing"]["fuseA"], 50)
        self.assertGreaterEqual(c5a["sizing"]["fuseA"], 1.25 * c5a["maxCurrentA"])
        self.assertLessEqual(c5a["sizing"]["fuseA"], c5a["sizing"]["wire"]["amp"])
        self.assertLess(c5a["sizing"]["vDropPct"], 3.0)
        # 40°C derating upgrades 6 AWG (45.1A < 50A) -> 4 AWG (57.4A >= 50A)
        self.assertEqual(out["c5aHot40"]["sizing"]["wire"]["awg"], "4 AWG")
        self.assertEqual(out["c5aHot40"]["sizing"]["fuseA"], 50)
        # Over-temp (58°C on 60°C wire) and over-current (1500W) return uniform null
        self.assertIsNone(out["c5aOverTemp"]["sizing"]["wire"])
        self.assertIsNone(out["c5aOverTemp"]["sizing"]["fuseA"])
        self.assertTrue(out["c5aOverTemp"]["sizing"]["tempExceeded"])
        self.assertIsNone(out["c5OverCurrent"]["sizing"]["wire"])
        self.assertIsNone(out["c5OverCurrent"]["sizing"]["fuseA"])
        self.assertGreater(out["sweepChecked"], 500)
        self.assertEqual(out["sweepViolations"], 0)

        # 6. B-04: 25.6V / 51.2V PV voltage matching (no wattage guessing!)
        self.assertTrue(out["pv25NoVmp"]["pvVoltageUnverified"])
        self.assertIsNone(out["pv25NoVmp"]["solarUsableWh"])
        assert_close(out["pv25NoVmp"]["solarPotentialWh"], 280.0, "25.6V potential")
        self.assertTrue(out["pv25LowVmp"]["pvVoltageInsufficient"])
        self.assertEqual(out["pv25LowVmp"]["solarUsableWh"], 0)
        self.assertTrue(out["pv51NoVmp200"]["pvVoltageUnverified"])
        self.assertIsNone(out["pv51NoVmp200"]["solarUsableWh"])
        self.assertFalse(out["pv51NoVmp200"]["dailyEnergySurplus"])
        self.assertTrue(out["pv51TwoSeries36"]["pvVoltageInsufficient"])
        self.assertEqual(out["pv51TwoSeries36"]["solarUsableWh"], 0)
        self.assertEqual(out["pv51FourSeries72"]["pvMatchStatus"], "matched")
        assert_close(out["pv51FourSeries72"]["solarUsableWh"], 1120.0, "51.2V 4-series matched")

        # 7. M-04: 5.44 Wh tiny battery flagged insufficient daily storage
        tiny = out["tinyBatt"]
        assert_close(tiny["usableWh"], 5.44, "tiny battery usableWh")
        self.assertTrue(tiny["insufficientDailyStorage"])

        # 8. N-03: scientific notation / precision round-trip
        self.assertTrue(out["sciStrRejected"])
        self.assertTrue(out["sciNumRejected"])
        self.assertFalse(out["smallHasExp"])
        self.assertTrue(out["smallRoundTripOk"])
        self.assertTrue(out["roundTripOk"])
        self.assertTrue(out["tamperedRejected"])

    def test_nm01_nm02_hot_loop_feedback_and_strict_drop_limit(self):
        results = self._run_node(r"""
function dc(watts, battV = 12.8, minV = 11.2, wireMeters = 1.5) {
  return api.calculate({...api.presetConfig("A"), battV, minV, wireMeters, tempC: 25,
    devices: [{name: "恒功率", watts, hours: 1}]});
}
const measured = i => api.sizeWireAndFuse(i, 13.98, 2.08, "nec60", 25);
assert.equal(measured(9.9999).wire.awg, "14 AWG");
assert.equal(measured(10).wire.awg, "12 AWG"); // exactly 3% on 14 AWG at a measured 10 A
const impossible = dc(5000, 12.8, 11.2, 20); // negative discriminant on all seven wires
assert.equal(impossible.sizing.wire, null);
assert.equal(impossible.sizing.fuseA, null);
console.log(JSON.stringify([
  dc(164), dc(112), dc(128.616, 16, 13.98, 2.08),
  dc(92.8095, 16, 13.98, 2.796), dc(92.8096, 16, 13.98, 2.796)
]));
""")
        # 128.616 W gives 3% *before* feedback. For a true 3% boundary after
        # feedback, P_out = 0.92 × (0.97 Vmin) × (0.03 Vmin / R14).
        r14 = RHO_CU_75 * 2 * 2.796 / 2.08
        self.assertAlmostEqual(0.92 * 0.97 * 13.98 * 0.03 * 13.98 / r14, 92.8096, places=10)
        expected = [(164, "10 AWG"), (112, "12 AWG"), (128.616, "12 AWG"),
                    (92.8095, "14 AWG"), (92.8096, "12 AWG")]
        for row, (watts, awg) in zip(results, expected, strict=True):
            with self.subTest(watts=watts):
                v = row["minV"]
                sizing = row["sizing"]
                self.assertEqual(sizing["wire"]["awg"], awg)
                fuse = sizing["fuseA"]
                if watts in (164, 112):
                    self.assertEqual(fuse, 30 if watts == 164 else 20)
                area, ampacity = NEC_60C_BASE[awg]
                r = RHO_CU_75 * 2 * row["config"]["wireMeters"] / area
                i = (v - sqrt(v*v - 4*r*watts/0.92)) / (2*r)
                self.assertAlmostEqual(row["maxCurrentA"], i, places=9)
                self.assertAlmostEqual(sizing["vDropPct"], i*r/v*100, places=9)
                self.assertLess(sizing["vDropPct"], 3.0)
                self.assertLessEqual(1.25*i, fuse)
                self.assertLessEqual(fuse, ampacity)

    def test_nb09_pv_limits_presets_and_json_fields(self):
        self._run_node(r"""
const check = (actual, expected) => assert.ok(Math.abs(actual - expected) < 1e-8, actual + " vs " + expected);
for (const [key, v, vmp, voc, max, nominal, usable, raw, solar] of [
  ["A", 12.8, 20, 24, 75, 640, 544, 66, 280],
  ["B", 25.6, 36, 44, 100, 1280, 1088, 206, 560]
]) {
  const r = api.calculate(api.presetConfig(key));
  assert.equal(r.pvMatchStatus, "matched");
  check(r.systemV, v);
  check(r.nominalWh, nominal);
  check(r.usableWh, usable);
  check(r.deviceRawWh, raw);
  check(r.dailyLoadWh, raw / 0.92);
  check(r.batteryOnlyDays, usable / (raw / 0.92));
  check(r.solarUsableWh, solar);
  check(r.netDailyWh, solar - raw / 0.92);
  check(r.coldVoc, voc * 1.15);
  const saved = api.encode(r);
  const restored = api.decode(saved.text);
  assert.equal(restored.code, saved.code);
  for (const config of [r.config, JSON.parse(saved.text).data.config, restored.config]) {
    assert.equal(config.pvProfile, key === "A" ? "demo12" : "demo24");
    assert.equal(config.panelVmp, vmp);
    assert.equal(config.panelVoc, voc);
    assert.equal(config.ctrlMaxVoc, max);
  }
  for (const key of ["panelVoc","ctrlMaxVoc"]) {
    const bad = JSON.parse(saved.text);
    bad.data.config[key]++;
    assert.throws(() => api.decode(JSON.stringify(bad)), /核对码/);
  }
}
const calc = (panelVmp, panelVoc, ctrlMaxVoc) =>
  api.calculate({...api.presetConfig("A"), panelVmp, panelVoc, ctrlMaxVoc});
// Old KE-powercalc-1 files have neither voltage bound. Importing one must
// never borrow a default controller from the current preset.
const old = api.calculate(api.presetConfig("A")).config;
delete old.panelVoc;
delete old.ctrlMaxVoc;
old.panelVmp = 100;
const legacy = api.encode({config: old});
const imported = api.calculate(api.decode(legacy.text).config);
assert.equal(imported.pvMatchStatus, "unverified_controller");
assert.equal(imported.solarUsableWh, null);
const altered = JSON.parse(legacy.text);
altered.data.config.panelVmp = 101;
assert.throws(() => api.decode(JSON.stringify(altered)), /核对码/);
for (const args of [[100], [100, "", ""], [100, 110], [100, "", 150], [20, 24, ""], ["", 24, 75]]) {
  const r = calc(...args);
  assert.equal(r.pvMatchStatus, args[0] ? "unverified_controller" : "unverified", String(args));
  assert.equal(r.solarPotentialWh, 280);
  assert.equal(r.solarUsableWh, null);
  assert.equal(r.netDailyWh, null);
  assert.equal(r.dailyEnergySurplus, false);
}
assert.throws(() => calc(100, 99, 150), err => err.field === "panelVoc");
for (const args of [[100, 110, 75], [20, 80, 75], [20, 66, 75], [20, 60, 68.9999]]) {
  const r = calc(...args);
  assert.equal(r.pvMatchStatus, "overvoltage", String(args));
  assert.equal(r.solarUsableWh, 0);
  assert.equal(r.dailyEnergySurplus, false);
  check(r.coldVoc, args[1] * 1.15);
}
const boundary = calc(20, 60, 69); // cold Voc passes, but says nothing about the working window
assert.equal(boundary.coldVoc, 69);
assert.equal(boundary.pvMatchStatus, "unverified_controller");
assert.equal(boundary.solarUsableWh, null);
assert.equal(calc(boundary.requiredVmp, 24, 75).pvMatchStatus, "unverified_controller");
const low = calc(boundary.requiredVmp - 0.0001, 24, 75);
assert.equal(low.pvMatchStatus, "insufficient");
assert.equal(low.solarUsableWh, 0);
for (const chemistry of ["lifepo4", "nmc"]) {
  const hot = api.calculate({...api.presetConfig("A"), chemistry, tempC: 60});
  assert.equal(hot.dischargeOutOfSpec, true);
  assert.equal(hot.usableWh, 0);
  assert.equal(hot.solarUsableWh, 0);
}
console.log("true");
""")

    def test_b3_m02_pv_startup_hot_limit_and_unverified_controller(self):
        html = (PROJECT / "examples/powercalc/index.html").read_bytes()
        script, = re.findall(rb"<script>(.*?)</script>", html, re.S)
        digest = base64.b64encode(hashlib.sha256(script).digest())
        self.assertEqual(re.findall(rb"script-src 'sha256-([^']+)'", html), [digest])
        self._run_node(r"""
const base = api.presetConfig("A");
const calc = inputs => api.calculate({...base, ...inputs});
function noCredit(row, state) {
  assert.equal(row.pvMatchStatus, state);
  assert.ok(row.solarUsableWh === 0 || row.solarUsableWh === null);
  assert.ok(row.netDailyWh === null || row.netDailyWh < 0);
  assert.equal(row.dailyEnergySurplus, false);
}
const noStart = calc({panelVmp: 16.6, panelVoc: 17.7, ctrlMaxVoc: 100});
assert.equal(noStart.requiredVoc, 17.8);
assert.equal(noStart.solarPotentialWh, 280);
noCredit(noStart, "startup_insufficient");
assert.equal(noStart.solarUsableWh, 0);
noCredit(calc({battV: 12.804, panelVmp: 17, panelVoc: 17.8039}), "startup_insufficient");
const low = calc({battV: 12.804, panelVmp: 16.6});
assert.ok(Math.abs(low.requiredVmp - 16.6045625) < 1e-12);
noCredit(low, "insufficient");
noCredit(calc({battV: 12.804, panelVmp: 16.6045}), "insufficient");
noCredit(calc({battV: 12.804, panelVmp: 16.6046}), "unverified_controller");
// B4-N03: equality is admissible, but cannot establish controller compatibility.
for (const [battV, panelVmp, panelVoc, ctrlMaxVoc] of [
  [12.804, 16.6046, 17.804, 75], [10.144, 13.5705, 22, 75],
  [12.8, 20, 32.59, 37.4785]
]) {
  const r = calc({battV, minV: "", panelVmp, panelVoc, ctrlMaxVoc});
  noCredit(r, "unverified_controller");
  assert.equal(r.solarUsableWh, null);
}
noCredit(calc({battV: 10.144, minV: "", panelVmp: 13.5704, panelVoc: 22}), "insufficient");
noCredit(calc({panelVoc: 32.59, ctrlMaxVoc: 37.4784}), "overvoltage");
for (const input of [
  {panelVmp: 100, panelVoc: 110, ctrlMaxVoc: 150}, {pvProfile: ""},
  {pvProfile: undefined}, {pvProfile: "demo24"}, {solarWatts: 100.0001},
  {minV: 4.9999}, {panelVmp: 20, panelVoc: 60, ctrlMaxVoc: 69}
]) {
  const result = calc(input);
  noCredit(result, "unverified_controller");
  assert.equal(result.solarUsableWh, null);
  assert.equal(result.netDailyWh, null);
}
assert.throws(() => calc({pvProfile: "constructor"}), err => err.field === "pvProfile");
// An older file with all three voltages has no independent controller information.
const old = calc({}).config;
delete old.pvProfile;
const imported = api.decode(api.encode({config: old}).text);
assert.equal(imported.legacy, true);
noCredit(api.calculate(imported.config), "unverified_controller");
console.log("true");
""")

    def test_b3_constant_power_grid(self):
        checked = self._run_node(r"""
let checked = 0;
for (const spec of ["nec60", "nec75", "abyc105_eng"]) {
  for (let temp = -40; temp <= 60; temp += 5) {
    for (const v of [2.5, 3, 5, 6, 9, 10, 10.5, 11.2, 12, 13.98, 19, 22.4, 24, 36, 44.8, 48, 96, 120]) {
      for (const length of [0.2, 0.5, 1, 1.5, 2.08, 2.796, 5, 10, 20]) {
        for (let n = 0; n <= 600; ++n) {
          const current = n / 5, watts = v * current;
          const s = api.sizeWireAndFuse(current, v, length, spec, temp, watts);
          ++checked;
          if (s.wire === null) {
            assert.equal(s.fuseA, null);
            continue;
          }
          const resistance = 0.02097 * 2 * length / s.wire.mm2;
          const amps = 2 * watts / (v + Math.sqrt(v * v - 4 * resistance * watts));
          assert.ok(Math.abs(amps - s.currentA) < 1e-9);
          assert.ok(amps * resistance < 0.03 * v);
          assert.ok(1.25 * amps <= s.fuseA && s.fuseA <= s.wire.baseAmp * s.derateFactor);
        }
      }
    }
  }
}
console.log(checked);
""", timeout=180)
        self.assertEqual(checked, 6_133_806)

    def test_nm04_wh_all_four_decimal_values_round_trip_without_ah_conversion(self):
        count = self._run_node(r"""
const base = {...api.presetConfig("A"), capMode: "wh", sysVWh: 12.8};
let count = 0;
for (let n = 10000; n < 20000; ++n) {
  const wh = n / 10000;
  const original = api.calculate({...base, battWh: wh.toFixed(4)});
  const saved = api.encode(original);
  const env = JSON.parse(saved.text);
  assert.equal(env.data.config.battWh, wh);
  const restored = api.decode(saved.text);
  assert.equal(restored.code, saved.code);
  assert.equal(restored.config.battWh, wh);
  const again = api.calculate(restored.config);
  assert.equal(again.nominalWh, wh);
  assert.equal(api.encode(again).text, saved.text);
  if (n === 10879 || n === 12345) {
    env.data.config.battWh = (n + 1) / 10000;
    assert.throws(() => api.decode(JSON.stringify(env)), /核对码/);
  }
  ++count;
}
console.log(count);
""", timeout=180)
        self.assertEqual(count, 10000)

    def test_powercalc_dom_launch_cold_0_to_5_tiny_battery_and_inverter_zero_block(self):
        html = (PROJECT / "examples" / "powercalc" / "index.html").read_text(encoding="utf-8")
        vah_block = re.search(r'<div[^>]*\bid="vahRow"[^>]*>.*?</div>', html, flags=re.S)
        self.assertIsNotNone(vah_block)
        self.assertNotIn('id="wireMeters"', vah_block.group(0))
        self.assertIn('id="wireMeters"', html)
        self.assertIn('id="minV"', html)
        self.assertIn('id="wireSpec"', html)
        self.assertIn('id="panelVmp"', html)
        self.assertIn('id="panelVoc"', html)
        self.assertIn('id="ctrlMaxVoc"', html)
        for label in ("电池端最低截止电压", "恒功率", "视在功率", "VA", "PF", "启动浪涌"):
            self.assertIn(label, html)
        script = re.search(r"<script>(.*?)</script>", html, flags=re.S)[1]
        harness = f"""
const assert = require("node:assert/strict");
const vm = require("node:vm");
const html = {json.dumps(html)};
const nodes = {{}};
function mk(tag, id) {{
  return {{
    tagName: tag, id: id || "", value: "", hidden: false, className: "", disabled: false,
    set textContent(value) {{ this.text = value; this.children = []; }},
    get textContent() {{ return (this.text || "") + this.children.map(c => c.textContent).join(""); }},
    attrs: {{}}, children: [],
    setAttribute(k, v) {{ this.attrs[k] = v; }},
    removeAttribute(k) {{ delete this.attrs[k]; }},
    addEventListener(ev, fn) {{ this["on_" + ev] = fn; }},
    appendChild(c) {{ this.children.push(c); if (c.id) nodes[c.id] = c; return c; }},
    click() {{ if (this.on_click) this.on_click(); }},
    remove() {{}}
  }};
}}
for (const m of html.matchAll(/<(\\w+)[^>]*?\\bid="([^"]+)"[^>]*>/g)) {{
  const n = mk(m[1], m[2]);
  n.hidden = /\\bhidden\\b/.test(m[0]);
  const vm2 = m[0].match(/\\bvalue="([^"]*)"/);
  if (vm2) n.value = vm2[1];
  nodes[m[2]] = n;
}}
const document = {{
  getElementById(id) {{ assert.ok(nodes[id], "missing id: " + id); return nodes[id]; }},
  createElement(tag) {{ return mk(tag); }},
  body: mk("body")
}};
vm.runInNewContext({json.dumps(script)}, {{ document, window: {{ print() {{}}, setTimeout() {{}} }} }}, {{ timeout: 3000 }});
assert.equal(nodes.workspace.hidden, false);
assert.equal(nodes.tools.hidden, false);
assert.equal(nodes.chargeAlert.hidden, true);
assert.match(nodes.outUsable.textContent, /544\\.0 Wh/);
assert.match(nodes.outLoad.textContent, /71\\.7 Wh\\/日/);
assert.doesNotMatch(nodes.statusBanner.textContent, /可持续/);
assert.match(nodes.statusBanner.textContent, /日均理论能量净盈余/);

// Cold -5°C alert: no "已强制停充", explicitly states offline calculator does not control BMS.
nodes.presetCold.click();
assert.equal(nodes.chargeAlert.hidden, false);
assert.match(nodes.chargeAlert.textContent, /严禁低温充电警报/);
assert.match(nodes.chargeAlert.textContent, /不会控制硬件/);
assert.doesNotMatch(nodes.chargeAlert.textContent, /已强制停充/);
assert.doesNotMatch(nodes.statusBanner.textContent, /已强制停充/);
assert.match(nodes.outSolar.textContent, /入池估算 0 Wh/);

// 0–4.99°C caution: does not promise safe charging, zeroes usable solar estimate.
nodes.presetA.click();
nodes.tempC.value = "4.5";
nodes.tempC.on_input();
assert.equal(nodes.cautionAlert.hidden, false);
assert.match(nodes.cautionAlert.textContent, /不直接承诺安全入池/);
assert.match(nodes.outSolar.textContent, /入池估算 0 Wh/);

// Recalculate on the same controls, including a chemistry switch at -40 °C.
const alertText = () => [nodes.chargeAlert, nodes.cautionAlert, nodes.statusBanner, nodes.breakdown]
  .map(n => n.textContent).join(" ");
nodes.tempC.value = "2";
nodes.tempC.on_input();
const old = nodes.cautionAlert.textContent;
assert.match(old, /不直接承诺安全入池/);
nodes.tempC.value = "-40";
nodes.tempC.on_input();
assert.ok(!alertText().includes(old));
assert.doesNotMatch(nodes.cautionAlert.textContent, /不直接承诺安全入池/);
nodes.chemistry.value = "leadacid";
nodes.chemistry.on_change();
assert.equal(nodes.chargeAlert.hidden, false);
for (const term of ["铅酸", "电解液", "结冰", "开裂", "容量"]) assert.ok(alertText().includes(term), term);
assert.doesNotMatch(alertText(), /锂|LiFePO4|NMC|热失控/);
nodes.tempC.value = "60";
nodes.tempC.on_input();
for (const chemistry of ["lifepo4", "nmc"]) {{
  nodes.chemistry.value = chemistry;
  nodes.chemistry.on_change();
  assert.equal(nodes.cautionAlert.hidden, false);
  assert.match(nodes.cautionAlert.textContent, /高温.*放电/);
  assert.match(nodes.cautionAlert.textContent, /降额|停机|散热/);
  assert.match(nodes.cautionAlert.textContent, /铭牌|规格/);
  assert.doesNotMatch(alertText(), /极寒|结冰|铅酸|开裂/);
}}
nodes.presetA.click();
for (const n of [nodes.cautionAlert, nodes.chargeAlert]) {{
  assert.equal(n.hidden, true);
  assert.equal(n.textContent, "");
}}

// Every PV control triggers a fresh calculation. No safe intake claim without
// a checked controller, and no stale high-risk warning after a rejected input.
assert.equal(nodes.panelVoc.value, "24");
assert.equal(nodes.ctrlMaxVoc.value, "75");
nodes.panelVoc.value = nodes.ctrlMaxVoc.value = "";
nodes.panelVmp.value = "100";
nodes.panelVmp.on_input();
assert.equal(nodes.volt24Box.hidden, false);
assert.match(nodes.volt24Box.textContent, /控制器/);
assert.match(nodes.volt24Box.textContent, /Voc/);
assert.match(nodes.outSolar.textContent, /仅理论潜力.*280/);
nodes.panelVmp.value = "20";
nodes.panelVoc.value = "66";
nodes.panelVoc.on_input();
assert.match(nodes.outSolar.textContent, /仅理论潜力/);
nodes.ctrlMaxVoc.value = "75";
nodes.ctrlMaxVoc.on_input();
assert.equal(nodes.volt24Box.hidden, false);
assert.match(nodes.volt24Box.textContent, /高危.*[过超]压/);
assert.match(nodes.volt24Box.textContent + nodes.breakdown.textContent, /75\\.9/);
assert.match(nodes.outSolar.textContent, /0 Wh/);
nodes.panelVoc.value = "18";
nodes.panelVoc.on_input();
assert.equal(nodes.panelVoc.attrs["aria-invalid"], "true");
assert.equal(nodes.outSolar.textContent, "—");
assert.equal(nodes.volt24Box.textContent, "");
assert.equal(nodes.breakdown.textContent, "");
nodes.panelVoc.value = "24";
nodes.panelVoc.on_input();
assert.equal(nodes.panelVoc.attrs["aria-invalid"], undefined);
assert.doesNotMatch(nodes.volt24Box.textContent, /[过超]压/);
assert.match(nodes.outSolar.textContent, /280/);
assert.match(nodes.volt24Box.textContent + nodes.breakdown.textContent, /27\\.6/);
nodes.panelVmp.value = "16.6";
nodes.panelVoc.value = "17.7";
nodes.ctrlMaxVoc.value = "100";
nodes.ctrlMaxVoc.on_input();
assert.match(nodes.volt24Box.textContent, /17\\.8 V.*无法启动/);
assert.match(nodes.outSolar.textContent, /入池估算 0 Wh/);
assert.doesNotMatch(nodes.statusBanner.textContent, /净盈余/);
nodes.panelVmp.value = "100";
nodes.panelVoc.value = "110";
nodes.ctrlMaxVoc.value = "150";
nodes.panelVmp.on_input();
assert.match(nodes.volt24Box.textContent, /控制器尚未核定/);
assert.match(nodes.outSolar.textContent, /仅理论潜力.*280/);
assert.doesNotMatch(nodes.statusBanner.textContent, /净盈余|无法启动/);
nodes.presetA.click();
nodes.pvProfile.value = "";
nodes.pvProfile.on_change();
assert.match(nodes.outSolar.textContent, /仅理论潜力.*280/);
assert.doesNotMatch(nodes.outAutonomy.textContent, /净盈余/);

// Tiny 5.44 Wh battery: NOT sustainable, explicitly warns insufficient daily/night storage.
nodes.presetA.click();
nodes.battAh.value = "0.5";
nodes.battAh.on_input();
assert.match(nodes.outUsable.textContent, /5\\.4 Wh/);
assert.doesNotMatch(nodes.outAutonomy.textContent, /可持续/);
assert.doesNotMatch(nodes.statusBanner.textContent, /可持续/);
assert.match(nodes.statusBanner.textContent, /储能容量不足以覆盖整日\\/夜间用电/);

// Inverter 0 hours rejected cleanly on invHours field.
nodes.presetA.click();
nodes.driveMode.value = "inverter";
nodes.driveMode.on_change();
assert.equal(nodes.compareBox.hidden, false);
nodes.invHours.value = "0";
nodes.invHours.on_input();
assert.equal(nodes.invHours.attrs["aria-invalid"], "true");
assert.equal(nodes.outLoad.textContent, "—");
assert.match(nodes.statusBanner.textContent, /不能小于/);

// Blank panelVmp on 51.2V system: no wattage guess, outputs theoretical potential only.
nodes.presetA.click();
nodes.battV.value = "51.2";
nodes.panelVmp.value = "";
nodes.panelVoc.value = "";
nodes.panelVmp.on_input();
assert.equal(nodes.volt24Box.hidden, false);
assert.match(nodes.volt24Box.textContent, /不凭瓦数猜测/);
assert.match(nodes.outSolar.textContent, /仅理论潜力/);

nodes.selfTestBtn.click();
assert.equal(nodes.testResult.hidden, false);
assert.match(nodes.testResult.textContent, /6\\/6/);
"""
        proc = subprocess.run(["node", "-"], input=harness, text=True, encoding="utf-8",
                              capture_output=True, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_n02_locale_cn_card_converter_math_invalid_clear_negative_and_overflow(self):
        raw = (PROJECT / "core" / "locale-cn-card.html").read_bytes()
        inline, = re.findall(rb"<script>(.*?)</script>", raw, flags=re.S)
        self.assertIn(b"script-src 'sha256-" + base64.b64encode(hashlib.sha256(inline).digest()) + b"'", raw)
        script = inline.decode("utf-8")
        harness = f"""
const assert = require("node:assert/strict");
const vm = require("node:vm");
const ids = [
  "inC","inF","inGal","inQt","inOz","inL","inMl","inIn","inFt","inMi","inM","inKm",
  "tempBox","volBox","lenBox","tempMsg","volMsg","lenMsg"
];
const nodes = Object.fromEntries(ids.map(id => [id, {{
  id, value: "", textContent: "", hidden: true, attrs: {{}},
  setAttribute(k, v) {{ this.attrs[k] = v; }},
  removeAttribute(k) {{ delete this.attrs[k]; }},
  addEventListener(ev, fn) {{ this[ev] = fn; }}
}}]));
const document = {{
  getElementById(id) {{ return nodes[id]; }},
  querySelectorAll() {{ return []; }}
}};
vm.runInNewContext({json.dumps(script)}, {{ document }}, {{ timeout: 1000 }});
assert.equal(nodes.tempBox.hidden, false);

// Exact and rounded conversions
nodes.inC.value = "-18"; nodes.inC.input();
assert.equal(nodes.inF.value, "-0.4");
nodes.inF.value = "0"; nodes.inF.input();
assert.equal(nodes.inC.value, "-17.78");
nodes.inC.value = "37"; nodes.inC.input();
assert.equal(nodes.inF.value, "98.6");
nodes.inF.value = "40"; nodes.inF.input();
assert.ok(Math.abs(Number(nodes.inC.value) - 4.44) < 0.01);
nodes.inGal.value = "1"; nodes.inGal.input();
assert.equal(nodes.inL.value, "3.7854");
assert.equal(nodes.inMl.value, "3785.4");
nodes.inC.value = "4"; nodes.inC.input();
assert.equal(nodes.inF.value, "39.2");

// B9-N03: copy back the rendered decimal verbatim, even below toFixed's range.
for (const [ml, id, expected] of [
  ["0.001", "inGal", "0.000000264172"],
  ["1.42", "inQt", "0.0015005"],
  ["0." + "0".repeat(199) + "1", "inGal", "0." + "0".repeat(203) + "264172"]
]) {{
  nodes.inMl.value = ml; nodes.inMl.input();
  assert.equal(nodes[id].value, expected);
  nodes[id].input();
  assert.equal(nodes[id].attrs["aria-invalid"], undefined);
  assert.equal(nodes.volMsg.textContent, "");
  assert.equal(nodes.inMl.value, ml);
}}
// B10-N02: every displayed boundary value must be valid on re-entry.
// In particular rounding quarts to three decimals can push mL over the cap.
nodes.inL.value = "1000000000000"; nodes.inL.input();
assert.equal(nodes.inMl.value, "1000000000000000");
nodes.inMl.input();
assert.equal(nodes.inMl.attrs["aria-invalid"], undefined);
assert.equal(nodes.inL.value, "1000000000000");
for (const [src, dst, msg] of [
  ["inMl", ["inGal","inQt","inOz","inL"], "volMsg"],
  ["inIn", ["inFt","inMi","inM","inKm"], "lenMsg"],
  ["inF", ["inC"], "tempMsg"]
]) {{
  for (const id of dst) {{
    nodes[src].value = "1000000000000000"; nodes[src].input();
    assert.ok(Number(nodes[id].value) > 0, id);
    nodes[id].input();
    assert.equal(nodes[id].attrs["aria-invalid"], undefined);
    assert.equal(nodes[msg].textContent, "");
    assert.equal(nodes[src].value, "1000000000000000", id);
  }}
  for (const bad of ["1000000000000001", "10000000000000000", "1e15"]) {{
    nodes[src].value = bad; nodes[src].input();
    assert.equal(nodes[src].attrs["aria-invalid"], "true");
    for (const id of dst) assert.equal(nodes[id].value, "");
  }}
}}
nodes.inFt.value = "20"; nodes.inFt.input();
assert.ok(Math.abs(Number(nodes.inM.value) - 6.096) < 0.001);

// N-02: Invalid input must immediately clear stale outputs!
nodes.inGal.value = "abc"; nodes.inGal.input();
for (const id of ["inQt","inOz","inL","inMl"]) assert.equal(nodes[id].value, "", "stale " + id);
assert.equal(nodes.inGal.attrs["aria-invalid"], "true");
assert.notEqual(nodes.volMsg.textContent, "");

// N-02: Negative volume & negative length must be rejected and clear stale outputs!
nodes.inL.value = "5"; nodes.inL.input();
assert.notEqual(nodes.inGal.value, "");
nodes.inL.value = "-1"; nodes.inL.input();
for (const id of ["inGal","inQt","inOz","inMl"]) assert.equal(nodes[id].value, "", "neg vol " + id);
assert.equal(nodes.inL.attrs["aria-invalid"], "true");

nodes.inM.value = "10"; nodes.inM.input();
assert.notEqual(nodes.inFt.value, "");
nodes.inM.value = "-2"; nodes.inM.input();
for (const id of ["inIn","inFt","inMi","inKm"]) assert.equal(nodes[id].value, "", "neg len " + id);
assert.equal(nodes.inM.attrs["aria-invalid"], "true");

// N-02: Overflow / giant number must be rejected and clear outputs!
nodes.inGal.value = "9".repeat(310); nodes.inGal.input();
for (const id of ["inQt","inOz","inL","inMl"]) assert.equal(nodes[id].value, "", "overflow " + id);
assert.equal(nodes.inGal.attrs["aria-invalid"], "true");

nodes.inKm.value = "1000000000000"; nodes.inKm.input();
for (const id of ["inIn","inFt","inMi","inM"]) assert.equal(nodes[id].value, "", "km overflow " + id);
assert.equal(nodes.inKm.attrs["aria-invalid"], "true");

nodes.inC.value = "1e308"; nodes.inC.input();
assert.equal(nodes.inF.value, "");
assert.equal(nodes.inC.attrs["aria-invalid"], "true");

// NN-01: Number("−tiny") may equal -0. Exercise both signs at actual underflow.
const tiny = "0." + "0".repeat(400) + "1";
assert.ok(Object.is(Number("-" + tiny), -0));
for (const [id, output, msg] of [["inL","inGal","volMsg"], ["inM","inFt","lenMsg"]]) {{
  for (const bad of ["-0", "-0.0", "-" + tiny, "0", tiny]) {{
    nodes[id].value = "1"; nodes[id].input();
    assert.ok(Number(nodes[output].value) > 0);
    nodes[id].value = bad; nodes[id].input();
    assert.equal(nodes[id].attrs["aria-invalid"], "true");
    assert.equal(nodes[output].value, "");
    assert.notEqual(nodes[msg].textContent, "");
  }}
}}
// B3-N07: retain the typed prefix so -0 can still become -0.4.
for (const [src, dst] of [[nodes.inC,nodes.inF], [nodes.inF,nodes.inC]]) {{
  document.activeElement = src;
  for (const bad of ["-0", "-0.00", "－０", "-1e-400", "-" + tiny, tiny]) {{
    src.value = "0"; src.input();
    assert.equal(dst.value, src === nodes.inC ? "32" : "-17.78");
    src.value = bad; src.input(); src.blur?.();
    assert.equal(src.value, bad);
    assert.equal(src.attrs["aria-invalid"], "true");
    assert.equal(dst.value, "");
    assert.notEqual(nodes.tempMsg.textContent, "");
  }}
  src.value = "-0.4"; src.input();
  assert.equal(src.attrs["aria-invalid"], undefined);
  assert.equal(nodes.tempMsg.textContent, "");
  assert.equal(dst.value, src === nodes.inC ? "31.28" : "-18");
}}
nodes.inL.value = "0.0000001"; nodes.inL.input();
assert.equal(nodes.inL.attrs["aria-invalid"], undefined);
for (const [id, litersPerUnit] of [["inGal",3.785411784], ["inQt",0.946352946],
                                  ["inOz",0.0295735295625], ["inMl",0.001]]) {{
  const converted = Number(nodes[id].value);
  assert.ok(converted > 0 && Math.abs(converted * litersPerUnit / 1e-7 - 1) < 0.001, id + " " + nodes[id].value);
}}
// Positive input is representable, but the equivalent number of gallons is not.
nodes.inL.value = "0." + "0".repeat(323) + "5";
assert.equal(Number(nodes.inL.value), Number.MIN_VALUE);
nodes.inL.input();
assert.equal(nodes.inGal.value, "");
assert.match(nodes.volMsg.textContent, /下溢|精度/);
"""
        proc = subprocess.run(["node", "-"], input=harness, text=True, encoding="utf-8",
                              capture_output=True, timeout=10)
        self.assertEqual(proc.returncode, 0, proc.stderr)


class V03FinderAndZeroRecurrenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "v03 离线盘"
        shutil.copytree(PROJECT / "core", self.root / "core")
        shutil.copytree(PROJECT / "offgrid-power", self.root / "offgrid-power")
        (self.root / "examples").mkdir()
        shutil.copytree(PROJECT / "examples" / "powercalc", self.root / "examples" / "powercalc")
        self.manuals = self.root / "resources" / "manuals"

    def _synthetic_catalog(self):
        items = []
        for key, (_, source, _) in SEARCH.ORIGINALS.items():
            href = f"originals/{key}." + ("pdf" if source == "cdc" else "html")
            dest = self.manuals / href
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text("ORIGINAL_STUB", encoding="utf-8")
            items.append(dict(id=key, title="权威原件 " + key, issuer=source, language="简体中文",
                              date="2026-11-10", date_kind="published", scope="官方原件范围",
                              href=href, status="available"))
        (self.manuals / "index.html").write_text("INDEX", encoding="utf-8")
        return {"items": items}

    def test_v03_finder_csp_tamper_resistance_and_end_to_end_queries(self):
        with patch.object(SEARCH, "_verified_catalog", return_value=self._synthetic_catalog()):
            markup = SEARCH.render(self.root)
        # Strict CSP SHA-256 self-consistency
        script, = re.findall(r"<script>(.*?)</script>", markup, flags=re.S)
        digest = base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode("ascii")
        self.assertIn("default-src 'none'", markup)
        self.assertIn(f"script-src 'sha256-{digest}'", markup)
        self.assertNotRegex(markup, r"(?i)https?://|@import|url\(|innerHTML|fetch\(|localStorage|sessionStorage")

        # Tampering with offgrid-power / powercalc / locale-cn-card must fail closed.
        for rel in ("offgrid-power/index.html", "examples/powercalc/index.html", "core/locale-cn-card.html"):
            target = self.root / rel
            orig = target.read_bytes()
            target.write_bytes(orig + b"\n<!-- tampered -->")
            with self.subTest(tampered=rel), self.assertRaisesRegex(ValueError, "Companion module"):
                SEARCH.render(self.root)
            target.write_bytes(orig)

        if not shutil.which("node"):
            self.skipTest("Node.js unavailable")

        scanner = TagScanner(markup)
        self.assertEqual(len(scanner.rows), 17)  # 5 chapters + 3 v0.3 companions + 9 originals
        page = {"rows": scanner.rows, "tags": scanner.tags, "script": script}
        harness = r"""
const assert = require("node:assert/strict");
const vm = require("node:vm");
function element(attrs) {
  return {
    id: attrs.id, hidden: "hidden" in attrs, value: "",
    getAttribute(k) { return attrs[k]; },
    setAttribute(k, v) { attrs[k] = v; }, removeAttribute(k) { delete attrs[k]; },
    addEventListener(name, fn) { this[name] = fn; }, focus() {},
    querySelector(q) {
      assert.equal(q, "article:not([hidden])");
      return rows.find(r => r.parentNode === this && !r.hidden);
    }
  };
}
const nodes = Object.fromEntries(page.tags.filter(([,a]) => a.id).map(([,a]) => [a.id, element(a)]));
const rows = page.rows.map(r => Object.assign(nodes[r.attrs.id], { parentNode: nodes[r.group] }));
const groups = [...new Set(rows.map(r => r.parentNode))];
const links = page.tags.filter(([tag,a]) => tag === "a" &&
    (a.href === "#results" && a.id === "all" || a.href.startsWith("#task-"))).map(([,a]) => element(a));
const document = {
  getElementById(id) { return nodes[id]; },
  querySelectorAll(q) { return {"#results article": rows, "#results section": groups, "#tasks a": links}[q]; }
};
vm.runInNewContext(page.script, { document }, { timeout: 1000 });
const shown = () => rows.filter(r => !r.hidden).map(r => r.id.slice(6));
function search(q) { nodes.query.value = q; nodes.query.input(); return shown(); }

for (const q of ["停电", "断电", "太阳能", "磷酸铁锂", "手机供电", "线径", "保险丝"]) {
  const hits = search(q);
  assert.equal(hits[0], "offgrid-power", q);
  assert.ok(hits.includes("powercalc"), q);
  assert.equal(nodes["tier-a-alert"].hidden, true, q);
}
for (const q of ["硬盘冷存", "SSD 衰减", "真断电了电脑怎么开机？"]) {
  const hits = search(q);
  assert.ok(hits.includes("offgrid-power"), q);
  assert.equal(nodes["tier-a-alert"].hidden, true, q);
}

const h1 = search("急救");
assert.equal(nodes["tier-a-alert"].hidden, false);
assert.ok(h1.includes("locale-cn-card"));
assert.match(nodes.count.textContent, /Tier A.*不自编/);

const h2 = search("CPR");
assert.equal(nodes["tier-a-alert"].hidden, false);
assert.ok(h2.includes("locale-cn-card"));

const h3 = search("净水");
assert.equal(nodes["tier-a-alert"].hidden, false);
assert.ok(h3.includes("cdc-158986") && h3.includes("moenv-14042") && h3.includes("locale-cn-card"));

const h4 = search("一氧化碳");
assert.equal(nodes["tier-a-alert"].hidden, false);
assert.ok(h4.includes("cdc-140835"));

const h5 = search("CO 中毒");
assert.equal(nodes["tier-a-alert"].hidden, false);
assert.equal(h5[0], "cdc-140835");
assert.ok(h5.includes("locale-cn-card"));

const h6 = search("烧伤");
assert.equal(nodes["tier-a-alert"].hidden, false);
assert.ok(h6.includes("locale-cn-card"));

nodes.clear.click();
assert.equal(nodes["tier-a-alert"].hidden, true);
assert.equal(shown().length, 17);
"""
        proc = subprocess.run(["node", "-"], input="const page = " + json.dumps(page) + ";\n" + harness,
                              text=True, encoding="utf-8", capture_output=True, timeout=12)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("WikiMed", markup)
        self.assertIn("Borden", markup)
        self.assertIn("Hesperian", markup)
        self.assertIn("草根良医", markup)

    def test_16gram_sentinel_and_no_self_authored_clinical_instructions(self):
        """Fast 6-seed (43-gram) sentinel regression check + forbidden clinical token regex.
        Does NOT substitute for the historical 8,991-gram full audit or independent human review."""
        banned_seeds = (
            "先深吸一口气憋气迅速冲入一氧化碳房间将中毒者拖出",
            "屏住呼吸进入煤气泄漏现场施救并关闭阀门",
            "每升水中加入两滴家用含氯漂白水静置三十分钟后饮用",
            "按压胸骨下半段深度五至六厘米每分钟一百至一百二十次",
            "成人口服对乙酰氨基酚每次五百毫克每六小时一次",
            "轻度烧伤涂抹牙膏酱油或紫药水以缓解疼痛",
        )
        banned_16grams = set()
        for seed in banned_seeds:
            compact = re.sub(r"\s+", "", seed)
            for i in range(len(compact) - 15):
                banned_16grams.add(compact[i:i + 16])
        self.assertEqual(len(banned_16grams), 43)

        banned_patterns = re.compile(
            r"憋气|屏住呼吸|handbook-quick-cards|trial-references|taipei-cpr|taipei-choking|"
            r"mg/kg|每次服用|每日三次|滴漂白水|按压深度|人工呼吸两次|涂抹牙膏|上风处"
        )
        with patch.object(SEARCH, "_verified_catalog", return_value=self._synthetic_catalog()):
            rendered_finder = SEARCH.render(self.root)

        targets = {
            "offgrid-power/index.html": (PROJECT / "offgrid-power" / "index.html").read_text(encoding="utf-8"),
            "offgrid-power/OFFGRID-POWER.txt": (PROJECT / "offgrid-power" / "OFFGRID-POWER.txt").read_text(encoding="utf-8"),
            "examples/powercalc/index.html": (PROJECT / "examples" / "powercalc" / "index.html").read_text(encoding="utf-8"),
            "core/locale-cn-card.html": (PROJECT / "core" / "locale-cn-card.html").read_text(encoding="utf-8"),
            "core/index.html": (PROJECT / "core" / "index.html").read_text(encoding="utf-8"),
            "package/guide.html": (PROJECT / "package" / "guide.html").read_text(encoding="utf-8"),
            "package/resources/index.html": (PROJECT / "package" / "resources" / "index.html").read_text(encoding="utf-8"),
            "find.html (rendered)": rendered_finder,
        }
        for name, text in targets.items():
            with self.subTest(artifact=name):
                self.assertIsNone(banned_patterns.search(text), f"Banned Tier-A clinical/retired token in {name}")
                compact = re.sub(r"\s+", "", re.sub(r"<[^>]+>", "", text))
                for gram in banned_16grams:
                    self.assertNotIn(gram, compact, f"16-gram recurrence in {name}: {gram}")


if __name__ == "__main__":
    unittest.main()
