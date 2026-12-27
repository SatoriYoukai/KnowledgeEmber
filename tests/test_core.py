"""Offline checks for KE's standalone field booklet. Run with python -B tests/test_core.py."""

import base64
import hashlib
from html.parser import HTMLParser
from pathlib import Path
import re
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1] / "core"
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
TEXT = (ROOT / "KE.txt").read_text(encoding="utf-8")
SCRIPT = re.findall(r"<script>(.*?)</script>", HTML, re.S)


class Index(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []
        self.feed(HTML)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


class BookletTests(unittest.TestCase):
    def test_each_page_has_a_working_fragment_and_no_external_dependencies(self):
        tags = Index().tags
        ids = [a["id"] for _, a in tags if "id" in a]
        self.assertEqual(len(set(ids)), len(ids))
        pages = [a["id"] for tag, a in tags if tag == "article"]
        self.assertEqual(pages, ["contact", "ledger", "calculate", "source", "lesson"])
        links = [a["href"] for _, a in tags if "href" in a]
        fragment_links = {href for href in links if href.startswith("#")}
        file_links = {href for href in links if not href.startswith("#")}
        self.assertEqual(fragment_links, {"#" + name for name in pages + ["start"]})
        self.assertTrue(all(href[1:] in ids for href in fragment_links))
        # v0.3 adds static relative links to companion offline tools in the non-print sidebar.
        expected_companions = {
            "locale-cn-card.html",
            "../offgrid-power/index.html",
            "../examples/powercalc/index.html",
            "../find.html",
        }
        self.assertEqual(file_links, expected_companions)
        for rel in file_links - {"../find.html"}:
            target = (ROOT / rel).resolve()
            target.relative_to(ROOT.parent.resolve())
            self.assertTrue(target.is_file(), rel)
        for tag, attrs in tags:
            self.assertFalse(set(attrs) & {"src", "srcset", "poster", "action"})
            self.assertFalse(any(name.startswith("on") for name in attrs))
            self.assertNotIn(tag, {"base", "link", "iframe", "object", "form"})
        self.assertNotRegex(HTML, r"(?i)https?://|@import|url\s*\(")

    def test_csp_allows_only_the_bundled_calculator(self):
        self.assertEqual(len(SCRIPT), 1)
        digest = base64.b64encode(hashlib.sha256(SCRIPT[0].encode()).digest()).decode()
        policies = [attrs["content"] for tag, attrs in Index().tags
                    if tag == "meta" and attrs.get("http-equiv") == "Content-Security-Policy"]
        self.assertEqual(len(policies), 1)
        rules = [item.strip() for item in policies[0].split(";")]
        self.assertIn("default-src 'none'", rules)
        self.assertIn("script-src 'sha256-" + digest + "'", rules)
        self.assertIn("form-action 'none'", rules)
        self.assertNotRegex(SCRIPT[0], r"innerHTML|fetch\(|localStorage|sessionStorage|\.cookie")

    def test_complete_paper_copy_even_without_javascript(self):
        # Exclude the interactive controls, styling and script from the content comparison.
        static = re.sub(r"<(script|style|section)\b[^>]*>.*?</\1>", "", HTML, flags=re.S)
        flat = re.sub(r"\s+", "", re.sub(r"<[^>]*>", "", static))
        text = re.sub(r"\s+", "", TEXT)
        for phrase in ("家庭联络卡", "备用地点与时间", "物资台账", "差额=实点数−账面结存",
                       "余量计算", "纸笔算法", "完整天数=可用量÷每日合计用量", "34÷4=8余2",
                       "8×4+2+6=40张", "消息核对单", "另一个独立出处", "停电纸笔课",
                       "0.5×0.5=0.25平方米", "来源与边界", "不含实时信息、医疗或安全处置指引"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, flat)
                self.assertIn(phrase, text)
        self.assertEqual(re.findall(r"^\[(\d\d)\]", TEXT, re.M), ["01", "02", "03", "04", "05"])
        self.assertEqual(len(re.findall(r"^  [O+](?:---\+){12}$", TEXT, re.M)), 9)
        self.assertIn("@media print", HTML)
        period = next(line for line in TEXT.splitlines() if line.startswith("约定时段"))
        self.assertEqual(period.count("分"), 2)
        self.assertIn("size: A4 portrait", HTML)
        self.assertIn("break-after: page", HTML)
        self.assertIn("article:last-of-type", HTML)
        self.assertIn("<noscript>", HTML)
        self.assertTrue(all("hidden" in a for _, a in Index().tags if a.get("id") in {"calculator", "print"}))

    @unittest.skipUnless(shutil.which("node"), "Node.js is needed only to exercise the calculator")
    def test_calculator_using_real_embedded_source_and_controls(self):
        # Mirror the repo's other dependency-free Node tests. The real browser is not required.
        harness = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const html = fs.readFileSync("index.html", "utf8");
let focused;
const nodes = {};
for (const match of html.matchAll(/<[\w]+ [^>]*?\bid="([^"]+)"[^>]*>/g)) {
  nodes[match[1]] = {
    value: "", hidden: match[0].includes("hidden"), attrs: {},
    addEventListener(name, fn) { this[name] = fn; },
    setAttribute(k, v) { this.attrs[k] = v; },
    removeAttribute(k) { delete this.attrs[k]; },
    focus() { focused = match[1]; }
  };
}
const document = {getElementById(id) { assert.ok(nodes[id], id); return nodes[id]; }};
vm.runInNewContext(html.match(/<script>([\s\S]*?)<\/script>/)[1], {document}, {timeout:1000});
const fields = ["opening","received","issued","reserve","daily","days"];
function check(values, expected, field) {
  fields.forEach((id, i) => {nodes[id].value = String(values[i]); nodes[id].input();});
  assert.match(nodes.answer.textContent, /重新计算/);
  nodes.run.click();
  assert.match(nodes.answer.textContent, expected, values.join(","));
  assert.equal(nodes.answer.className, field ? "error" : "");
  if (field) {
    assert.equal(focused, field);
    assert.equal(nodes[field].attrs["aria-invalid"], "true");
  }
}
assert.equal(nodes.calculator.hidden, false);
assert.equal(nodes.print.hidden, false);
nodes.sample.click();
assert.match(nodes.answer.textContent,/结存 40，可用 34。能用满 8 天，零头 2。计划 10 天需 40，还缺 6/);
check(["０．３",0,0,0,"０．１",3],/能用满 3 天，零头 0。.*刚好够用/);
check([0.1,0.2,0.1,0.05,0.049,2],/可用 0\.15。能用满 3 天，零头 0\.003。.*可剩 0\.052/);
check([0,0,0,0,0.001,1],/能用满 0 天，零头 0。.*还缺 0\.001/);
check([10,0,0,10,1,5],/可用 0。.*还缺 5/);
check([999999.999,999999.999,0,0,0.001,9999],/能用满 1999999998 天，零头 0。.*需 9\.999/);
check([0,0,0,0,999999.999,9999],/还缺 9998999990\.001/);
check([1,0,2,0,1,1],/发出总量超过/,"issued");
check([3,0,2,2,1,1],/预留数量超过/,"reserve");
check([1,0,0,0,0,1],/无法推算天数/,"daily");
check([32,10,8,4,6,""],/^结存 34，可用 30。能用满 5 天，零头 0。$/);
check([1,0,0,0,0.3,"　 "],/^结存 1，可用 1。能用满 3 天，零头 0\.1。$/);
check([1,0,0,0,0,""],/无法推算天数/,"daily");
check([1,0,0,0,"",""],/请填/,"daily");
for(const v of ["","-1","1e3","1,000",".","12.3456","1000000","NaN","Infinity","<b>1</b>"])
  check([v,0,0,0,1,1],/请填/,"opening");
for(const v of ["0","1.5","10000","-1","e3"]) check([1,0,0,0,1,v],/请填/,"days");
nodes.clear.click();
assert.ok(fields.every(id => nodes[id].value === "" && !nodes[id].attrs["aria-invalid"]));
assert.equal(focused,"opening");
assert.match(nodes.answer.textContent,/已清空/);
"""
        result = subprocess.run(["node", "-"], input=harness, cwd=ROOT, text=True,
                                encoding="utf-8", timeout=15, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
