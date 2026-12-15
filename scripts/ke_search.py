"""Render the self-contained find.html for a prepared KE directory, without writing to it."""

import base64
import hashlib
from html import escape
import importlib.util
from pathlib import Path
import stat
from typing import NamedTuple


PROJECT = Path(__file__).resolve().parents[1]
TASKS = {
    "family": "联络与核实", "stock": "准备与盘点", "power": "停电与取暖",
    "water": "饮水与卫生", "civic": "疏散与预案", "learn": "纸笔教学",
}
SOURCES = {
    "ke": "智识火种", "cdc": "美国 CDC", "nema": "新西兰 NEMA",
    "moenv": "台湾环境部", "gov": "国务院办公厅", "npc": "全国人大常委会",
}


class Entry(NamedTuple):
    key: str
    task: str
    source: str
    title: str
    href: str
    date: str
    scope: str
    keywords: str
    language: str = "简体中文"
    issuer: str = "智识火种"


# Keywords are curated search terms, never excerpts of instructions from the documents.
CHAPTERS = (
    ("contact", "family", "家庭联络卡", "写下联络人、碰头时间和备用约定。可按第 1 页打印。",
     "联系家人 联络家人 失联 联系不上家人 联络不上家人 家人联系不上 家人联络不上 联系不到家人 家人走散 碰头 集合 会合 汇合地点 约定 通讯录 联系人 电话 口信 捎话 空表"),
    ("ledger", "stock", "物资台账", "记录收到、发出和实点数，交接时核对差额。可按第 2 页打印。",
     "库存 清点 收发 收支 对账 盘点 物资登记 交接 入库 出库 帐本 账本 台帐 明细 结存 空表"),
    ("calculate", "stock", "余量计算器", "估算手头物品能用满几天，以及还缺多少。附纸笔算法和例题。",
     "库存 物资 预留 余量 剩余 还能用几天 够用几天 还能撑几天 够几天 缺口 每日用量 计划天数 计算器 手算 带余除法"),
    ("source", "family", "消息核对单", "把原话、出处、适用时间和待核事项分开记录。可按第 4 页打印。",
     "消息 信息 核实 核查 核对 真假 辨别 谣言 来源 通知 传话 转达 口信 交接 记录 空表"),
    ("lesson", "learn", "停电纸笔课", "用方格画一间屋子，学习长度、面积和比例。附空白方格、题目和答案。",
     "停电 断电 上课 教学 自学 孩子 练习 数学 比例尺 面积 平面图 方格 纸笔 画图"),
)

# Only keys in this table and the independently rebuilt originals catalogue can be exposed.
ORIGINALS = {
    "cdc-132189": ("water", "cdc", "洗手 双手 手部卫生 清洁"),
    "cdc-104068": ("power", "cdc", "断电 停电 食物 食品安全 冰箱 冷藏 冷冻 华氏温标 °F"),
    "cdc-140835": ("power", "cdc", "一氧化碳 煤气 取暖 燃烧器具 发电机 CO"),
    "cdc-158986": ("water", "cdc", "灾后 饮水 用水 安全用水 洗手 腹泻 预防 卫生 美制加仑"),
    "nema-evacuate": ("civic", "nema", "疏散 撤离 转移 避难 离家 疏散准备"),
    "nema-supplies": ("stock", "nema", "家庭 应急包 应急物资 物资清单 装备 物品清单 备品 储备"),
    "moenv-14042": ("water", "moenv", "台风 暴雨 豪雨 备水 供水 恢复供水 复供 自来水 饮水 水变黄 异味"),
    "government-flood-drought-plan-2022": ("civic", "gov", "防汛 抗旱 洪水 干旱 预案 公共管理 应急预案"),
    "prc-emergency-response-law-2024": ("civic", "npc", "法律 法规 突发事件应对法 应急法 人大 2024年修订"),
}


def _plain(path, *, directory=False, optional=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        if optional:
            return False
        raise ValueError(f"Missing search input: {path}") from None
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"Unsupported search input or link: {path}")
    return True


def _verified_catalog(manuals):
    # Load only the verifier next to this script. No code or untrusted catalogue from root.
    spec = importlib.util.spec_from_file_location("ke_manuals", PROJECT / "scripts" / "prepare-manuals.py")
    verifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verifier)
    return verifier.verify_existing(manuals)


def _originals(root):
    resources = root / "resources"
    manuals = resources / "manuals"
    if not (_plain(resources, directory=True, optional=True) and
            _plain(manuals, directory=True, optional=True)):
        return []
    return _catalog_entries(_verified_catalog(manuals))


def _catalog_entries(catalog):
    items = {item["id"]: item for item in catalog["items"] if item["status"] == "available"}
    result = []
    for key, (task, source, keywords) in ORIGINALS.items():
        if key not in items:
            continue
        item = items[key]
        expected = f"originals/{key}.{'pdf' if source == 'cdc' else 'html'}"
        if item["href"] != expected:
            raise ValueError(f"Unexpected original path for {key}")
        date = {"retrieved": "获取于", "published": "发布于"}.get(item.get("date_kind"), "资料日期")
        result.append(Entry(key, task, source, item["title"], "resources/manuals/" + item["href"],
                            date + " " + item["date"], item["scope"], keywords, item["language"], item["issuer"]))
    return result


def _chapters(root):
    core = root / "core"
    _plain(core, directory=True)
    for name in ("index.html", "KE.txt"):
        target = core / name
        _plain(target)
        trusted = PROJECT / "core" / name
        if target.stat().st_size != trusted.stat().st_size or target.read_bytes() != trusted.read_bytes():
            raise ValueError(f"Core does not match the booklet in this release: {target}")
    return _chapter_entries((core / "index.html").read_text(encoding="utf-8"))


def _chapter_entries(content):
    entries = []
    for key, task, title, scope, terms in CHAPTERS:
        if f'id="{key}"' not in content:
            raise ValueError(f"Missing core section: {key}")
        entries.append(Entry(key, task, "ke", title, "core/index.html#" + key, "小册 v0.2", scope, terms))
    return entries


def _card(entry):
    fmt = "PDF" if entry.href.endswith(".pdf") else "HTML"
    # Do not index scope: some caveats name a topic explicitly *outside* that item's scope.
    identifier = "KE" if entry.source == "ke" else entry.key
    words = " ".join((entry.title, identifier, entry.keywords, entry.issuer, SOURCES[entry.source],
                      entry.language, entry.date, fmt))
    return f'''<article id="entry-{entry.key}" data-source="{entry.source}" data-words="{escape(words)}">
<h3><a href="{escape(entry.href)}">{escape(entry.title)}<small>{fmt} ↗</small></a></h3>
<p class="byline">{SOURCES[entry.source]} · {escape(entry.date)} · {escape(entry.language)}</p>
<p>{escape(entry.scope)}</p></article>'''


def render(root: Path) -> str:
    """Return deterministic UTF-8-ready markup. A missing optional module is not a broken one."""
    root = Path(root)
    _plain(root, directory=True)
    chapters = _chapters(root)
    originals = _originals(root)
    return _markup(chapters, originals, _plain(root / "guide.html", optional=True))


def pdf_only_template(core_html, catalog):
    """Render only the fixed future edition's finder. This does not verify an installed module."""
    if catalog["profile"] != "pdf-only":
        raise ValueError("Expected the PDF-only recipe")
    return _markup(_chapter_entries(core_html), _catalog_entries(catalog), False)


def _markup(chapters, originals, has_guide):
    entries = chapters + originals
    tabs, groups, options, sources = [], [], [], []
    for key, name in TASKS.items():
        rows = [entry for entry in entries if entry.task == key]
        if rows:
            tabs.append(f'<a href="#task-{key}">{name}</a>')
            groups.append(f'<section id="task-{key}"><h2>{name}</h2>' +
                          "".join(_card(row) for row in rows) + "</section>")
    for key, name in SOURCES.items():
        rows = [entry for entry in entries if entry.source == key]
        if rows:
            options.append(f'<option value="{key}">{name}（{len(rows)}）</option>')
            links = " · ".join(f'<a href="#entry-{row.key}">{escape(row.title)}</a>' for row in rows)
            sources.append(f'<p><strong>{name}</strong>　{links}</p>')
    guide = '<a href="guide.html">使用指南</a>' if has_guide else ""
    manuals = '<a href="resources/manuals/index.html">原文目录</a>' if originals else ""
    coverage = (f"本盘收录 {len(chapters)} 张小册页和 {len(originals)} 份机构原文。"
                if originals else "本盘仅含随身小册的检索入口，未安装机构原文包。")
    digest = base64.b64encode(hashlib.sha256(SCRIPT.encode("utf-8")).digest()).decode("ascii")
    return f'''<!doctype html>
<html lang="zh-Hans"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-{digest}'; base-uri 'none'; form-action 'none'">
<title>盘内查找 · 智识火种</title><style>{STYLE}</style></head>
<body><header id="start">
<div class="mast"><strong>智识火种</strong><nav aria-label="盘内入口">{guide}<a href="core/index.html">随身小册</a><a href="core/KE.txt">纯文本</a>{manuals}</nav></div>
<h1>盘内查找</h1><p>{coverage} 点击标题直接打开本地文件。</p>
<div id="filters" hidden>
<div class="inputs">
<label>关键词<input id="query" type="search" placeholder="例如 物资、联络、纸笔" maxlength="120" autocomplete="off" aria-describedby="hint"></label>
<label>来源<select id="source"><option value="">全部来源</option>{"".join(options)}</select></label>
<button type="button" id="clear">清除筛选</button></div>
<p id="hint">用空格隔开多个词，查标题、机构和别名。整句找不到时会另标相关主题。这里不查全文。<a href="#results">跳到结果</a></p>
</div>
<details id="sources"><summary>按来源浏览</summary>{"".join(sources)}</details>
<nav id="tasks" aria-label="按任务浏览"><a href="#results" id="all">全部任务</a>{"".join(tabs)}</nav>
<p class="notice">这里只提供资料入口。机构原文有适用地区和日期限制。医疗或现场处置问题需向当地专业人员核实。</p>
</header><main id="results" tabindex="-1">
<p id="count" role="status" aria-live="polite" aria-atomic="true">共 {len(entries)} 项</p>
{"".join(groups)}
</main>
<footer><a href="#start">返回查找</a>　KE v0.2 · 离线目录</footer>
<script>{SCRIPT}</script></body></html>
'''


STYLE = """
* { box-sizing:border-box }
[hidden] { display:none !important }
html { color:#1d3431; background:#f1f0e9; font:100%/1.65 "PingFang SC","Microsoft YaHei",sans-serif }
body { max-width:61rem; margin:auto; padding:1.6rem 1.8rem }
h1,h2,h3,p { margin:0 }
h1 { font:700 2.35rem/1.3 "Songti SC",SimSun,serif; margin:.52em 0 .22em }
a { color:#145a50; text-underline-offset:.2em }
nav,.mast { display:flex; align-items:center; flex-wrap:wrap; column-gap:1.1rem; row-gap:.55rem }
.mast { justify-content:space-between; padding-bottom:.8rem; border-bottom:1px solid #afc0b8; font-size:.94rem }
.mast strong { color:#983e1c; letter-spacing:.18em; font-size:1.1rem }
.mast a { text-decoration:none }
.mast a:hover { text-decoration:underline }
.inputs { margin-top:1rem; display:flex; gap:.75rem; align-items:end; flex-wrap:wrap }
label { font-weight:600; font-size:.93rem; flex:1 1 12rem }
label:first-child { flex:3 1 20rem }
input,select,button { display:block; font:inherit; font-weight:400; font-size:1rem; line-height:1.5; color:inherit;
  padding:.55rem .7rem; border:1px solid #718780; border-radius:.3rem; background:#fffefa; height:2.95rem; margin-top:.18rem }
input,select { width:100% }
button,summary { cursor:pointer }
button { background:#195b4f; color:white; border-color:#195b4f }
button:hover { background:#103d36 }
#hint,footer { margin-top:.6rem; color:#50605d; font-size:.91rem }
details { margin-top:1rem; background:#fffefa; padding:.85rem 1rem }
details p { margin-top:.5em }
#tasks { gap:.48rem; margin-top:1.1rem }
#tasks a { font-weight:600; padding:.43em .78em; text-decoration:none; border:1px solid #8ca39a; border-radius:2rem }
#tasks a:hover { background:#d7e7dd }
#tasks a[aria-current] { color:white; background:#15584d; border-color:#15584d }
.notice { margin-top:1.2rem; padding-left:.8rem; border-left:3px solid #a54620; font-size:.92rem; color:#604634 }
#count { margin:1.25rem 0 .6rem; color:#91401c; font-weight:600 }
section { background:#fffefa; padding:.2rem 1.55rem; border-top:3px solid #276152; margin-bottom:1.2rem }
h2 { font-size:1rem; padding:.7rem 0; color:#4d645e }
article { padding:.95rem 0 1.15rem; border-top:1px solid #d2dbd6 }
article:target,section:target { outline:3px solid #b45325; outline-offset:2px }
h3 { font-size:1.22rem; line-height:1.5 }
h3 a { display:flex; align-items:baseline; justify-content:space-between; gap:.65rem; text-decoration:none }
h3 a:hover { text-decoration:underline }
small { white-space:nowrap; font:600 .86rem/1.4 Consolas,monospace; color:#7a431f }
.byline { margin:.22rem 0 .28rem; font-size:.9rem; color:#52615d }
:focus-visible { outline:3px solid #a04920; outline-offset:3px }
@media (max-width:600px) {
  body { padding:1rem .85rem }
  .mast { flex-direction:column; align-items:start }
  nav { column-gap:.75rem }
  .inputs { gap:.5rem }
  label:first-child { flex-basis:100% }
  label { flex-basis:10rem; min-width:0 }
  h1 { font-size:1.85rem }
  h3 { font-size:1.1rem }
  section { padding:0 .85rem }
  #tasks a { font-size:.93rem; padding:.46em .66em }
}
@media print {
  #filters,#sources,nav,.mast,footer { display:none }
  html,section { color:black; background:white }
  body { padding:0 }
  h2 { break-after:avoid }
  article { break-inside:avoid }
  h3 a::after { content:attr(href); font:9pt monospace; overflow-wrap:anywhere }
}
"""


SCRIPT = r"""
(function () {
  "use strict";
  function get(id) { return document.getElementById(id); }
  function list(selector) { return Array.prototype.slice.call(document.querySelectorAll(selector)); }
  // A bounded glossary for the vocabulary above, not general-purpose script conversion.
  var pairs = "聯联 絡络 繫系 親亲 會会 約约 訊讯 錄录 話话 頭头 備备 時时 間间 證证 實实 來来 處处 謠谣 傳传 轉转 達达 記记 單单 與与 " +
    "圖图 學学 課课 題题 數数 積积 線线 斷断 電电 筆笔 紙纸 畫画 長长 體体 氣气 燒烧 發发 雙双 衛卫 飲饮 颱台 風风 後后 復复 變变 黃黄 異异 " +
    "災灾 難难 瀉泻 凍冻 預预 臺台 灣湾 環环 國国 蘭兰 員员 務务 辦办 廳厅 應应 對对 華华 萬万 條条 規规 權权 訂订 簡简 標标 溫温 侖仑 " +
    "資资 儲储 庫库 計计 帳账 賬账 餘余 購购 夠够 還还 額额 點点 結结 撐撑 幾几 準准 裝装 離离 級级 開开 閉闭 劃划 匯汇 驗验 識识 " +
    "藥药 劑剂 醫医 淨净 療疗 壓压 搶抢 甦苏 蘇苏 嗆呛 傷伤 燙烫 險险 緊紧 麼么 樣样 問问 嗎吗 " +
    "書书 寫写 誰谁 幫帮 聽听 據据 聲声 說说 讓让 廣广 節节 練练 習习 兒儿 門门 裡里 這这 個个 帶带 " +
    "網网 機机 無无 燈灯 臟脏 髒脏 衝冲 濁浊 龍龙 雲云 乾干 換换 颶飓 " +
    "貨货 領领 進进 費费 維维 盤盘 補补 張张 當当 見见 報报 給给 職职 責责 義义 " +
    "診诊 確确 講讲 測测 壞坏 顏颜 懷怀 亂乱 總总 罰罚";
  var table = {};
  pairs.split(" ").forEach(function (pair) { table[pair[0]] = pair[1]; });
  function fold(text) {
    if (text.normalize) text = text.normalize("NFKC");
    return text.toLowerCase().replace(/[\u3400-\u9fff]/g, function (ch) { return table[ch] || ch; });
  }
  var query = get("query"), source = get("source"), task = "#results";
  var groups = list("#results section"), links = list("#tasks a");
  var rows = list("#results article").map(function (node) {
    return {node:node, source:node.getAttribute("data-source"), words:fold(node.getAttribute("data-words"))};
  });
  function matches(words, term) {
    if (words.indexOf(term) !== -1) return true;
    var topic = term.replace(/^(请问|怎么|如何|查找|我想查)/,"").replace(/(怎么办|怎么做|怎么用|吗|呢)$/,"");
    return topic.length >= 2 && words.indexOf(topic) !== -1;
  }
  // One distinctive cue, or a pair of cues in the same question. No text is
  // extracted from the originals. Results still require a verified local row.
  var topics = {
    "contact": [/联络卡|失联|走散|碰头|会合|联系不上|联络不上|集合地点|紧急联系人|通讯录/,
      /家人|家里人|亲人|家庭|亲友|父母|手机没信号/, /联系|联络|电话|号码|约好|约定|集合|见面|找不到|分开|团聚/],
    "source": [/消息核对|核实消息|谣言|假消息|消息来源|查证消息/,
      /消息|传言|通知|公告|群里|广播|听说|口信|传闻|网传|传话|新闻|转发/, /查证|核对|核实|来源|出处|真假|可靠|记录|时间|确认|可信|属实|分辨|辨别|是真的|是真是假/],
    "ledger": [/物资台账|物资登记|出入库|收发记录|盘点|入库|出库|对账|库存表|交接表|台账|台帐/,
      /库存|物资|仓库|货物|实物|领用|物品|账面/, /收发|交接|记账|记录|登记|对不|差额|核对|清点|结余|发出|发放|进出|差异/],
    "calculate": [/余量计算|能用几天|够用几天|够用多久|能撑几天|够几天|还能用多久/,
      /余量|剩下|还剩|物资|存货|库存|用量|每天用|每天要|每日|每天消耗|手头|够用|能撑/, /多少天|几天|多久|够不够|可以用|缺多少|还要补|能用|还差|能维持|还需|怎么算|估算/],
    "lesson": [/纸笔课|平面图|方格纸|比例尺/,
      /纸|方格|格子|孩子|小孩|小朋友|学生|上课|房间|教室|教学|练习/, /数学|面积|长度|比例|画图|平面|停电|断电|不用电|没电|几何|测量/],
    "cdc-132189": [/洗手|清洗双手|手部卫生|洗净双手|手怎么洗|洗干净手/,
      /双手|手上|手指|脏手|手要|手该|手洗/, /肥皂|清洁|清洗|冲洗|干净|步骤/],
    "cdc-104068": [/食品安全|停电后.*食物|断电后.*食物/,
      /食物|食品|冷藏|冷冻|冰柜|冷柜|冰箱|食材|生鲜/, /停电|断电|没电|来电|华氏|温度|保鲜|安全|坏了|还能吃|保存多久/],
    "cdc-140835": [/一氧化碳|一氧化炭|\bco\b|煤气报警/,
      /发电机|取暖|燃烧|煤炉|烧炭|炭火|炉子|煤气/, /气体|气味|无色|无味|风险|危险|注意|安全|室内|预防/],
    "cdc-158986": [/腹泻|拉肚子|肚泻|美制加仑/,
      /灾后|水灾|灾害|灾难|洪水|受灾/, /用水|饮水|卫生|喝水|肠道/],
    "nema-evacuate": [/疏散|撤离|撤走|紧急转移|紧急离家|撤退|避难|撤出/,
      /离开家|离家|离开住所|搬离|转移|逃离/, /准备|紧急|赶快|必须|被迫|通知|带什么|避险|预警/],
    "nema-supplies": [/应急包|应急物品|应急物资|应急用品|应急储备|应急清单|防灾包|避难包|物资清单|储备清单|物品清单/,
      /应急|紧急|灾害|备灾|防灾|灾难|家庭|家里|断水断电/, /物资|清单|备品|囤什么|物品|用品|装备|储备|备哪些|准备什么|准备哪些|存哪些/],
    "moenv-14042": [/水变黄|水有异味|水有味道|复供|恢复供水|自来水/,
      /水管|水龙头|水质|供水|停水|饮水|用水|喝水|雨后|水有|水变/, /异味|味道|变色|变黄|浑浊|发黄|发臭|臭味|复水|台湾|大雨|台风|暴雨|豪雨/],
    "government-flood-drought-plan-2022": [/防汛|抗旱|防洪|汛期|旱灾|水旱|防涝/,
      /洪水|洪灾|干旱|水灾|洪涝|旱情|旱涝|水患/, /预案|政府|国家|应急|响应|部门|职责|分工|国务院|指挥/],
    "prc-emergency-response-law-2024": [/突发事件|应急法|应对法|2024年修订/,
      /应急|突发|紧急事件|灾害|紧急情况/, /法律|法规|条款|修订|规定|人大|义务|责任|权利|条文/]
  };
  function suggests(row, question) {
    var cues = topics[row.node.id.slice(6)];
    return cues && (cues[0].test(question) || (cues[1].test(question) && cues[2].test(question)));
  }
  function inScope(row) {
    return (!source.value || row.source === source.value) &&
      (task === "#results" || "#" + row.node.parentNode.id === task);
  }
  function filter() {
    var terms = fold(query.value).split(/[\s,，、;；。！？!?]+/).filter(Boolean);
    var unsupported = /急救|心肺|复苏|cpr|aed|人工呼吸|哽塞|窒息|止血|药|剂量|治疗|诊断|施救|抢救|救人|净水|净化|配比|消毒|中毒|烧伤|烫伤/.test(terms.join(""));
    var count = 0;
    rows.forEach(function (row) {
      var visible = !unsupported && inScope(row) &&
        terms.every(function (term) { return matches(row.words, term); });
      row.node.hidden = !visible;
      if (visible) count++;
    });
    var suggested = 0, question = terms.join("");
    if (!unsupported && !count && question.length >= 5 && question.length <= 120 &&
        !/\s/.test(query.value.trim()) && !/[<>]/.test(question)) {
      var candidates = rows.filter(function (row) { return inScope(row) && suggests(row, question); });
      if (candidates.length <= 3) {
        candidates.forEach(function (row) { row.node.hidden = false; });
        suggested = candidates.length;
      }
    }
    groups.forEach(function (group) { group.hidden = !group.querySelector("article:not([hidden])"); });
    links.forEach(function (link) {
      if (link.getAttribute("href") === task) link.setAttribute("aria-current", "true");
      else link.removeAttribute("aria-current");
    });
    get("count").textContent = unsupported ? "本目录不能提供这类现场处置或医疗判断。请向当地专业人员核实。" :
      count ? "找到 " + count + " 项，共 " + rows.length + " 项" :
      suggested ? "没有逐词匹配。按主题建议查看 " + suggested + " 项，请核对适用地区、日期和原文。" :
      "没有匹配的资料。可试更短的关键词，或清除筛选查看本盘目录。";
  }
  query.addEventListener("input",filter);
  source.addEventListener("change",filter);
  links.forEach(function (link) {
    link.addEventListener("click",function (event) {
      event.preventDefault();
      task = link.getAttribute("href");
      filter();
    });
  });
  get("clear").addEventListener("click",function () {
    query.value = ""; source.value = ""; task = "#results";
    filter(); query.focus();
  });
  filter();
  get("filters").hidden = false;
  get("sources").hidden = true;
}());
"""
