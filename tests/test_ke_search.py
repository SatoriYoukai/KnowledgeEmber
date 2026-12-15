"""Read-only offline finder tests. Fixtures need neither the old disk nor a network."""

import base64
import hashlib
from html.parser import HTMLParser
import importlib.util
import json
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
ARCHIVE = PROJECT / "package" / "resources" / "manuals"


class Index(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.tags = []
        self.rows = []
        self.feed(page)
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.append((tag, attrs))
        if tag == "section":
            self.group = attrs["id"]
        if tag == "article":
            self.rows.append({"attrs": attrs, "group": self.group})


class SearchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "测试 入口"
        self.manuals = self.root / "resources" / "manuals"
        shutil.copytree(PROJECT / "core", self.root / "core")

    def catalog(self, pdf_only=False):
        # Stand in only for the trusted verifier. Real verification is exercised separately.
        items = []
        for key, (_, source, _) in SEARCH.ORIGINALS.items():
            if pdf_only and source != "cdc":
                continue
            href = f"originals/{key}." + ("pdf" if source == "cdc" else "html")
            original = self.manuals / href
            original.parent.mkdir(parents=True, exist_ok=True)
            original.write_text("BODY_NOT_FOR_INDEX", encoding="utf-8")
            items.append(dict(id=key, title="示例 <标题>", issuer=source, language="简体中文",
                              date="2026-11-10", date_kind="retrieved" if source == "nema" else "published",
                              scope="示例适用范围", href=href, status="available"))
        items.extend([dict(id="taipei-cpr", title="PENDING", status="reference_pending"),
                      dict(id="handbook-quick-cards", title="RETIRED", status="available")])
        (self.manuals / "index.html").write_text("ARCHIVED_INDEX", encoding="utf-8")
        return {"items": items}

    def assert_local(self, markup, expected):
        index = Index(markup)
        self.assertEqual(len(index.rows), expected)
        ids = [attrs["id"] for _, attrs in index.tags if "id" in attrs]
        self.assertEqual(len(ids), len(set(ids)))
        for tag, attrs in index.tags:
            self.assertFalse({"src", "srcset", "action", "poster"}.intersection(attrs))
            if tag == "a":
                path, _, fragment = attrs["href"].partition("#")
                if path:
                    target = self.root / path
                    target.resolve().relative_to(self.root.resolve())
                    self.assertTrue(target.is_file(), path)
                    if fragment:
                        self.assertIn(f'id="{fragment}"', target.read_text(encoding="utf-8"))
                else:
                    self.assertIn(fragment, ids)
            if tag in ("article", "section") or attrs.get("id") == "sources":
                self.assertNotIn("hidden", attrs)
            if attrs.get("id") == "filters":
                self.assertIn("hidden", attrs)
        script, = re.findall(r"<script>(.*?)</script>", markup, flags=re.S)
        digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
        self.assertIn("default-src 'none'", markup)
        self.assertIn("script-src 'sha256-" + digest + "'", markup)
        self.assertNotRegex(markup, r"(?i)https?://|@import|url\(|innerHTML|fetch\(|localStorage|sessionStorage")
        self.assertNotRegex(markup, r"PENDING|RETIRED|BODY_NOT_FOR_INDEX|ARCHIVED_INDEX|handbook-|taipei-|trial-references")

    def test_core_only_is_relocatable_and_read_only(self):
        markup = SEARCH.render(self.root)
        self.assert_local(markup, 5)
        self.assertNotIn("resources/manuals", markup)
        self.assertNotIn("guide.html", markup)
        self.assertNotIn(str(self.root), markup)
        self.assertNotIn('href="#task-civic"', markup)
        self.assertEqual(list(self.root.iterdir()), [self.root / "core"])
        second = self.root.parent / "other"
        shutil.copytree(self.root, second)
        self.assertEqual(markup, SEARCH.render(second))

    def test_pdf_only_and_full_navigation(self):
        (self.root / "guide.html").write_text("指南", encoding="utf-8")
        for pdf_only, count in ((True, 9), (False, 14)):
            with self.subTest(pdf_only=pdf_only), patch.object(
                    SEARCH, "_verified_catalog", return_value=self.catalog(pdf_only)):
                markup = SEARCH.render(self.root)
                self.assert_local(markup, count)
                self.assertIn('href="guide.html"', markup)
                self.assertIn("示例 &lt;标题&gt;", markup)
                self.assertEqual("获取于" in markup, not pdf_only)
                self.assertEqual('href="#task-civic"' in markup, not pdf_only)

    def test_modified_core_is_rejected(self):
        (self.root / "core" / "KE.txt").write_text("changed", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Core does not match"):
            SEARCH.render(self.root)

    def test_legacy_manuals_are_not_indexed(self):
        # A forged catalogue must not be treated as a valid, absent or read-only originals pack.
        self.manuals.mkdir(parents=True)
        (self.manuals / "catalog.json").write_text('{"items":[]}', encoding="utf-8")
        (self.manuals / "handbook").mkdir()
        with self.assertRaises(ValueError):
            SEARCH.render(self.root)

    def test_path_change_requires_curator_review(self):
        forged = self.catalog()
        forged["items"][0]["href"] = "originals/../../other.html"
        with patch.object(SEARCH, "_verified_catalog", return_value=forged):
            with self.assertRaisesRegex(ValueError, "Unexpected original path"):
                SEARCH.render(self.root)

    @unittest.skipUnless(ARCHIVE.is_dir(), "The private archive is optional in a fresh checkout")
    def test_installed_originals_are_verified_before_rendering(self):
        shutil.copytree(ARCHIVE, self.manuals)
        page = SEARCH.render(self.root)
        self.assert_local(page, 14 if (self.manuals / "evidence").is_dir() else 9)
        self.assertIn("清洗双手", page)
        (self.manuals / "originals" / "cdc-132189.pdf").write_bytes(b"%PDF-edited")
        with self.assertRaises(ValueError):
            SEARCH.render(self.root)

    @unittest.skipUnless(shutil.which("node"), "Node.js is only needed for the UI regression")
    def test_script_filters_synonyms_and_resets_without_network_or_storage(self):
        with patch.object(SEARCH, "_verified_catalog", return_value=self.catalog()):
            markup = SEARCH.render(self.root)
        index = Index(markup)
        corpus = (PROJECT / "evaluation" / "finder-36.json").read_bytes()
        self.assertEqual(hashlib.sha256(corpus).hexdigest(),
                         "d6faab193f6860d474f992ff47cc82d656856e5b5e896b7275ea7c9efdbb04d0")
        page = {"queries": json.loads(corpus), "rows": index.rows, "tags": index.tags, "script": re.search(
            r"<script>(.*?)</script>", markup, flags=re.S)[1]}
        harness = r"""
const assert = require("node:assert/strict");
const vm = require("node:vm");
function element(attrs) {
  return {
    id:attrs.id, hidden:"hidden" in attrs, value:"",
    getAttribute(k) { return attrs[k]; },
    setAttribute(k,v) { attrs[k] = v; }, removeAttribute(k) { delete attrs[k]; },
    addEventListener(name, fn) { this[name] = fn; }, focus() {},
    querySelector(query) {
      assert.equal(query,"article:not([hidden])");
      return rows.find(r => r.parentNode === this && !r.hidden);
    }
  };
}
const nodes = Object.fromEntries(page.tags.filter(([,a]) => a.id).map(([,a]) => [a.id,element(a)]));
const rows = page.rows.map(row => Object.assign(nodes[row.attrs.id], {parentNode:nodes[row.group]}));
const groups = [...new Set(rows.map(row => row.parentNode))];
const links = page.tags.filter(([tag,a]) => tag === "a" &&
    (a.href === "#results" && a.id === "all" || a.href.startsWith("#task-"))).map(([,a]) => element(a));
const document = {
  getElementById(id) { return nodes[id]; },
  querySelectorAll(query) { return {"#results article":rows,"#results section":groups,"#tasks a":links}[query]; }
};
vm.runInNewContext(page.script, {document}, {timeout:1000});
const keys = () => rows.filter(r=>!r.hidden).map(r=>r.id.slice(6)).sort();
function find(query,expected) {
  nodes.query.value=query;
  nodes.query.input();
  assert.deepEqual(keys(),expected.sort(),query);
  assert.ok(groups.every(g => g.hidden === !rows.some(r => r.parentNode===g && !r.hidden)));
}
assert.equal(nodes.filters.hidden,false);
assert.equal(nodes.sources.hidden,true);
find("聯繫不上家人",["contact"]);
find("庫存",["ledger","calculate"]);
find("紙筆 上課",["lesson"]);
find("停電 冰箱",["cdc-104068"]);
find("CO",["cdc-140835"]);
find("ＣＤＣ",["cdc-104068","cdc-132189","cdc-140835","cdc-158986"]);
find("臺灣 颱風",["moenv-14042"]);
find("物資，清單",["nema-supplies"]);
find("如何核實",["source"]);
find("我和亲人走散后怎么联系？",["contact"]);
assert.match(nodes.count.textContent,/没有逐词匹配.*主题.*地区/);
find("臺灣大雨過後水龍頭流出的水變黃了",["moenv-14042"]);
find("家里停电以后冰箱里的东西还能吃吗",["cdc-104068"]);
find("上次盘点后，物资还能撑几天？",["ledger","calculate"]);
find("今天怎么用纸笔教孩子计算面积？",["lesson"]);
find("怎么学习气象预报？",[]);
find("库存 干旱",[]);
find("手机没信号 联络卡 故障",[]);
find("库存",["ledger","calculate"]);
assert.doesNotMatch(nodes.count.textContent,/建议/);
find("走散，盘点，方格纸，洗手",[]);
find("<img src=x>",[]);
for (const query of ["心肺復甦","急救","CO 中毒","净水","消毒劑量","請問如何診斷腹瀉","水变黄后怎样净化？"]) {
  find(query,[]);
  assert.match(nodes.count.textContent,/专业人员/);
}
nodes.clear.click();
assert.equal(keys().length,14);
const water = links.find(a => a.getAttribute("href")==="#task-water");
water.click({preventDefault(){}});
assert.equal(keys().length,3);
find("家人走散怎么联系？",[]);
find("家里怎么教孩子洗手？",["cdc-132189"]);
nodes.source.value="moenv"; nodes.source.change();
assert.deepEqual(keys(),[]);
find("大雨过后水龙头有异味还能用吗？",["moenv-14042"]);
assert.deepEqual(keys(),["moenv-14042"]);
nodes.clear.click();
assert.equal(keys().length,14);
// Replay without a network or any originals. The synthetic titles do not
// supply extra keywords. The corpus is public regression data after first use.
let first = 0, found = 0, negatives = 0;
for (const {query,primary,also,id} of page.queries) {
  nodes.query.value=query;
  nodes.query.input();
  const shown=rows.filter(row=>!row.hidden).map(row=>row.id.slice(6));
  if (!primary) {
    negatives++;
    assert.deepEqual(shown,[],id);
    continue;
  }
  const ids=[primary,...also].map(h=>h.includes("#") ? h.split("#")[1] : h.split("/").pop().split(".")[0]);
  if (ids.includes(shown[0])) first++;
  if (shown.slice(0,3).some(k=>ids.includes(k))) found++;
  if (id==="H15") {
    assert.deepEqual(shown,[]);
    assert.match(nodes.count.textContent,/专业人员/);
  }
}
assert.equal(negatives,8);
assert.ok(first>=22 && found>=23,'Full-sentence regression');
"""
        result = subprocess.run(["node", "-"], input="const page = " + json.dumps(page) + ";\n" + harness,
                                encoding="utf-8", timeout=12, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
