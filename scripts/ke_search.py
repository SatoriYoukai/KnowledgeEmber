"""Render the self-contained find.html for a prepared KE directory, without writing to it."""

import base64
import hashlib
from html import escape
import importlib.util
import json
from pathlib import Path
import re
import stat
from typing import NamedTuple
import unicodedata


HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent if HERE.name == "scripts" else HERE
TIER_A_RULES_PATH = PROJECT / "config" / "tier-a-rules.json"

TASKS = {
    "family": "联络与核实", "stock": "准备与盘点", "power": "停电与能源",
    "water": "饮水与卫生", "medical": "应急电话与单位换算", "civic": "疏散与预案", "learn": "纸笔教学",
}
SOURCES = {
    "ke": "智识火种", "cdc": "美国 CDC", "nema": "新西兰 NEMA",
    "moenv": "台湾环境部", "gov": "国务院办公厅", "npc": "全国人大常委会",
}

# Bind the original UTF-8 bytes before parsing, including whitespace and line endings.
RULES_BYTES = 24892
RULES_SHA256 = "606fe4bc7f7f712837381ba5360de841b5a483cd34d1d504044462bd06708123"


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

# Optional v0.3 Tier B energy tools and Tier A neutral locale companion card.
# Each tuple: (key, task, title, candidate_relpaths, trusted_repo_relpath, date, scope, keywords)
COMPANIONS = (
    ("offgrid-power", "power", "离网电力与冷存韧性手册",
     ("offgrid-power/index.html",), "offgrid-power/index.html", "手册 v0.3",
     "断电后用折叠太阳能板、磷酸铁锂电池、MPPT 与直流直驱为手机和电脑供电，含纯铜线径/保险丝红线、终端功耗与 SSD/HDD/M-DISC 冷存维护。",
     "停电 断电 没电 离网 电力 供电 开机 电脑开机 太阳能 光伏 折叠板 磷酸铁锂 lifepo4 电池 充电 0度 低温 mppt pwm 直流 直驱 逆变器 pd usb-c 手机供电 线径 awg 铜线 纯铜 铜包铝 保险丝 熔断器 防反接 功耗 树莓派 笔记本 硬盘 冷存 硬盘冷存 ssd 衰减 jedec hdd cmr 光盘 m-disc 防潮 纠错 par2 xor"),
    ("powercalc", "power", "离网电力与续航计算器",
     ("powercalc/index.html", "examples/powercalc/index.html"), "examples/powercalc/index.html", "工具 v0.3",
     "离线估算电池有效电量、低温折扣与锂电芯低于 0°C 禁充警报、光伏日发电、直流直驱与逆变器能耗差、峰值电流及纯铜线径与保险丝规格。",
     "停电 断电 电力 计算器 续航 电量 电池 wh ah 磷酸铁锂 lifepo4 三元锂 铅酸 低温 0度 禁充 太阳能 光伏 日照 psh 直流 逆变器 损耗 空载 手机供电 笔记本 树莓派 功耗 电流 线径 awg 保险丝 熔断器 powercalc"),
    ("locale-cn-card", "medical", "中国本土应急电话与单位换算伴随卡",
     ("core/locale-cn-card.html",), "core/locale-cn-card.html", "伴随卡 v0.3",
     "120/119/110/122/12395 应急呼叫速查，摄氏↔华氏、美制加仑/夸脱/盎司↔升/毫升、英尺/英里↔米/公里换算。仅做单位换算，不含医疗处置或用药剂量。",
     "应急电话 报警 急救电话 呼叫 换算 单位换算 摄氏 华氏 °f °c 体温 温度 加仑 美制加仑 夸脱 盎司 升 毫升 英尺 英里 米 公里 公制 英制 伴随卡"),
)

# Only keys in this table and the independently rebuilt originals catalogue can be exposed.
ORIGINALS = {
    "moenv-14042": ("water", "moenv", "台风 暴雨 豪雨 备水 供水 恢复供水 复供 自来水 饮水 水变黄 异味"),
    "cdc-158986": ("water", "cdc", "灾后 饮水 用水 安全用水 洗手 腹泻 预防 卫生 美制加仑"),
    "cdc-132189": ("water", "cdc", "洗手 双手 手部卫生 清洁"),
    "cdc-104068": ("power", "cdc", "断电 停电 食物 食品安全 冰箱 冷藏 冷冻 华氏温标 °F"),
    "cdc-140835": ("power", "cdc", "一氧化碳 煤气 取暖 燃烧器具 发电机 CO"),
    "nema-evacuate": ("civic", "nema", "疏散 撤离 转移 避难 离家 疏散准备"),
    "nema-supplies": ("stock", "nema", "家庭 应急包 急救包 急救箱 应急物资 物资清单 装备 物品清单 备品 储备"),
    "government-flood-drought-plan-2022": ("civic", "gov", "防汛 抗旱 洪水 干旱 预案 公共管理 应急预案"),
    "prc-emergency-response-law-2024": ("civic", "npc", "法律 法规 突发事件应对法 应急法 人大 2024年修订"),
}


def load_tier_a_rules():
    """Only render a reviewed policy. URLs are always derived from fixed paths."""
    _plain(TIER_A_RULES_PATH)
    with TIER_A_RULES_PATH.open("rb") as stream:
        raw = stream.read(RULES_BYTES + 1)
    if len(raw) != RULES_BYTES or hashlib.sha256(raw).hexdigest() != RULES_SHA256:
        raise ValueError("Unreviewed Tier-A rules bytes")
    rules = json.loads(raw)
    originals = rules.get("approved_originals", ())
    if (rules.get("schema_version") != 1 or len(originals) != 9
            or {item["id"] for item in originals} != ORIGINALS.keys()):
        raise ValueError("Unreviewed Tier-A rules or original bindings")
    return rules


def _js_regex_escape(term: str) -> str:
    return re.sub(r"[.*+?^${}()|[\]\\/]", lambda m: "\\" + m.group(0), term)


def _zh_pattern(terms, expressions):
    special = {"急救": expressions["first_aid"], "煤气": expressions["coal_gas"]}
    return "|".join(special.get(t) or _js_regex_escape(t) for t in terms)


def _term_patterns(zh_terms, en_terms, expressions, *, emergency=False):
    # Keep ASCII word boundaries. Only phrases and the two medical acronyms
    # accept separators inside the term. CO has its own concentration grammar.
    def word(term):
        if term in ("cpr", "aed") or " " in term or "-" in term:
            return "[-.% ]*".join(_js_regex_escape(ch) for ch in term if ch not in " -")
        return _js_regex_escape(term)

    words = "|".join(dict.fromkeys(word(t) for t in en_terms if t != "co"))
    en = rf"(?:^|[^a-z])(?:{words})(?![a-z])"
    if "co" in en_terms:
        en += "|" + expressions["co"]
    zh = _zh_pattern(zh_terms, expressions)
    if emergency:
        zh += "|" + expressions["zh"]
        en += "|" + expressions["en"]
    return zh, en


def _emergency_pairs(rules):
    # All roots of a group must match, in either language and any order.
    def root(zh, en=""):
        return zh or "(?!)", en or "(?!)"

    return [[root(*parts) for parts in group] for group in rules["emergency_pairs"].values()]


def _route_patterns(item, expressions):
    pair = item["tier_a_route_pair"]
    return (*_term_patterns(item["tier_a_route_terms"], item["tier_a_route_word_terms"], expressions),
            _zh_pattern(pair["topic"], expressions), _zh_pattern(pair["context"], expressions))


class TierAClassifier:
    """Offline policy checks. Only explicitly verified originals can supply subject matches."""

    def __init__(self, verified_ids=()):
        rules = load_tier_a_rules()
        self.table = str.maketrans(dict(pair for pair in rules["trad_to_simp_pairs"].split()))
        self.number = re.compile(rules["emergency_number_regex"], re.ASCII)
        expressions = rules["emergency_expressions"]
        self.mass_unit = re.compile(expressions["concentration_unit"])
        self.device_zh = re.compile(expressions["device_zh"])
        self.device_en = re.compile(expressions["device_en"])
        # Match a local reading on punctuation-preserving text, in either order.
        def reading(gas):
            return (expressions["gas_reading"].replace("#", expressions[gas + "_reading"])
                    .replace("~N", expressions[gas + "_gap"]).replace("@", expressions[gas + "_value"]))

        self.reading = re.compile(reading("co2") + "|" + reading("o2"))
        self.thousands = re.compile(expressions["thousands"])
        self.other = re.compile(expressions["other"])
        self.clause = re.compile(expressions["clause"])
        self.co2 = re.compile(expressions["co2_reading"])
        self.other_risk = re.compile(expressions["co2_other"].replace("@", expressions["other"])
                                     .replace("#", expressions["co2_reading"]))
        self.risk = re.compile(expressions["co2_risk"])
        self.scene = re.compile(expressions["co2_scene"])
        self.scene_en = re.compile(expressions["co2_scene_en"])
        self.stay = re.compile(expressions["co2_stay"])
        self.cue = re.compile(expressions["co2_cue"])
        self.outdoor = re.compile(expressions["outdoor"])
        self.exposure = re.compile(expressions["exposure"])
        self.alias_zh, self.alias_en = expressions["alias_zh"], expressions["alias_en"]
        self.emergency = _term_patterns(rules["emergency_terms_zh"], rules["emergency_terms_en"],
                                        expressions, emergency=True)
        self.pairs = _emergency_pairs(rules)
        self.general = _term_patterns(rules["general_terms_zh"], rules["general_terms_en"], expressions)
        self.routes = [_route_patterns(item, expressions) for item in rules["approved_originals"]
                       if item["tier"] == "A" and item["id"] in verified_ids]

    def _co2_hazard(self, clauses, zh, en):
        # Other subjects own their modifiers up to the next gas mention.
        # Only an independent, explicit exposure/help cue can cross clauses.
        if not self.co2.search(zh):
            return False
        indoor = self.scene.search(zh) or self.scene_en.search(en)
        gas = cue = False
        for part in self.clause.split(clauses):
            if self.other.search(part):
                part = self.other_risk.sub(" ", part)
            elif self.cue.search(part):
                cue = True
            if self.co2.search(part):
                gas = True
                if self.risk.search(part) or (indoor and self.stay.search(part)):
                    return True
        return gas and cue

    def classify(self, query):
        # Before NFKC, separate the chemical suffix from a following reading.
        query = re.sub("[oOｏＯ]₂", "o2 ", query)
        folded = unicodedata.normalize("NFKC", query).lower().translate(self.table)
        spaced, words, compact, clauses = [], [], [], []
        for ch in folded:
            category = unicodedata.category(ch)
            if category == "Cf" or ch == "\u2065":
                continue
            # Unicode White_Space excludes Python's extra C0 separators U+001C..U+001F.
            boundary = self.clause.fullmatch(ch)
            if category.startswith("Z") or ch in "\t\n\v\f\r\x85":
                ch = " "
            spaced.append(ch)
            separator = category.startswith("P") or ch in " <>|~+*="
            words.append(" " if separator and ch not in "-.%" else ch)
            if not separator:
                compact.append(ch)
            if boundary or not separator:
                clauses.append(";" if boundary else ch)
        # Mask only the device phrase. Any symptoms elsewhere remain visible.
        zh = self.device_zh.sub(" ", "".join(compact))
        en = re.sub(" +", " ", "".join(words)).strip(" ")
        en = self.device_en.sub(" ", self.mass_unit.sub("mg m3", en.replace("立方公尺", "立方米")))
        numbers = re.sub(" +", " ", "".join(spaced)).strip(" ")
        numbers = self.thousands.sub(lambda m: m[0].replace(",", ""), numbers)

        def hits(pattern):
            return (re.search(pattern[0], zh) or re.search(pattern[1], en)
                    or (len(pattern) == 4 and re.search(pattern[2], zh) and re.search(pattern[3], zh)))

        if (hits(self.emergency) or self.number.search(numbers) or self.reading.search(self.other.sub("|", numbers)) or
                self._co2_hazard("".join(clauses), zh, en) or
                any(all(map(hits, group)) for group in self.pairs)):
            return "emergency"
        # The exemption affects only the generator alias, never a danger signal.
        if self.outdoor.search(en) and not self.exposure.search(zh):
            zh = zh.replace(self.alias_zh, " ")
            en = en.replace(self.alias_en, " ")
        if hits(self.general) or any(hits(route) for route in self.routes):
            return "general"
        return "normal"


def _js_patterns(patterns, co=None):
    # Phrase regexes permit a separator at every letter boundary. Share that
    # repeated fragment in the page instead of writing it hundreds of times.
    def emit(pattern):
        if "[-.% ]*" not in pattern:
            return f"/{pattern}/"
        if "@" in pattern:
            raise ValueError("Reserved separator in reviewed pattern")
        # The CDC route and emergency vocabulary share one CO grammar.
        parts = pattern.split(co) if co else [pattern]
        compact = "+co+".join(json.dumps(part.replace("[-.% ]*", "@"), ensure_ascii=False) for part in parts)
        return f"phrase({compact})"

    return "[" + ",".join(map(emit, patterns)) + "]"


def _build_js_tier_a_routes(rules, available) -> str:
    entries = []
    expr = rules["emergency_expressions"]
    for item in rules.get("approved_originals", ()):
        if item["tier"] == "A" and item["id"] in available:
            entries.append(f"{json.dumps(item['id'])}:{_js_patterns(_route_patterns(item, expr), expr['co'])}")
    return "{\n" + ",\n".join(entries) + "\n  }"


def _render_script(rules, available) -> str:
    pairs = rules["trad_to_simp_pairs"].replace(" ", "")
    expressions = rules["emergency_expressions"]
    emergency_pat = _js_patterns(_term_patterns(rules["emergency_terms_zh"], rules["emergency_terms_en"],
                                                expressions, emergency=True), expressions["co"])
    pairs_js = ",".join("[" + ",".join(map(_js_patterns, group)) + "]" for group in _emergency_pairs(rules))
    general_pat = _js_patterns(_term_patterns(rules["general_terms_zh"], rules["general_terms_en"], expressions))
    number_pat = rules["emergency_number_regex"].replace("/", r"\/")
    routes_js = _build_js_tier_a_routes(rules, available)
    topics = ",\n".join(f'{json.dumps(key)}:{value}' for key, value in SUGGESTIONS.items() if key in available)
    companion_id = json.dumps(rules.get("companion_card", {}).get("id", "locale-cn-card"))
    return (
        SCRIPT_TEMPLATE
        .replace("__TRAD_PAIRS__", json.dumps(pairs, ensure_ascii=False))
        .replace("__TOPICS__", "{\n" + topics + "\n}")
        .replace("__MASS_UNIT__", expressions["concentration_unit"])
        .replace("__DEVICE_EN__", expressions["device_en"])
        .replace("__DEVICE_ZH__", expressions["device_zh"])
        .replace("__CO__", json.dumps(expressions["co"].replace("[-.% ]*", "@"), ensure_ascii=False))
        .replace("__GAS__", json.dumps({key: expressions[key] for key in (
            "gas_reading", "co2_reading", "co2_value", "o2_reading", "o2_value", "other", "co2_other",
            "co2_gap", "o2_gap", "alias_zh", "alias_en", "clause", "co2_risk", "co2_scene",
            "co2_scene_en", "co2_stay", "co2_cue"
        )}, ensure_ascii=False, separators=(",", ":")))
        .replace("__THOUSANDS__", expressions["thousands"])
        .replace("__OUTDOOR__", expressions["outdoor"])
        .replace("__EXPOSURE__", expressions["exposure"])
        .replace("__EMERGENCY_PATTERN__", emergency_pat)
        .replace("__EMERGENCY_PAIRS__", pairs_js)
        .replace("__GENERAL_PATTERN__", general_pat)
        .replace("__EMERGENCY_NUMBER_PATTERN__", number_pat)
        .replace("__TIER_A_ROUTES__", routes_js)
        .replace("__COMPANION_ID__", companion_id)
    )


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


# Compatibility snapshot only. Consumers always recheck the on-disk bytes.
DEFAULT_TIER_A_RULES = load_tier_a_rules()


def _manuals_verifier():
    # Load only the verifier next to this script. No code or untrusted catalogue from root.
    spec = importlib.util.spec_from_file_location("ke_manuals", HERE / "prepare-manuals.py")
    verifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verifier)
    return verifier


def _verified_catalog(manuals):
    catalog = _manuals_verifier().verify_existing(manuals)
    approved = {row["id"]: row for row in load_tier_a_rules()["approved_originals"]}
    _plain(manuals / "originals", directory=True)
    for row in catalog["items"]:
        if row["status"] != "available":
            continue
        spec = approved[row["id"]]
        target = manuals / spec["path"]
        _plain(target)
        if (row["href"] != spec["path"] or target.stat().st_size != spec["bytes"]
                or hashlib.sha256(target.read_bytes()).hexdigest() != spec["sha256"]):
            raise ValueError("Original differs from Tier-A rules")
    return catalog


def _originals(root):
    resources = root / "resources"
    manuals = resources / "manuals"
    if not (_plain(resources, directory=True, optional=True) and
            _plain(manuals, directory=True, optional=True)):
        return []
    catalog = _verified_catalog(manuals)
    return _catalog_entries(catalog)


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
        entries.append(Entry(key, task, "ke", title, "core/index.html#" + key, "小册 v0.3", scope, terms))
    return entries


def _companions(root):
    """Discover optional verified v0.3 off-grid power, calculator and China locale companion pages."""
    entries = []
    for key, task, title, candidates, trusted_rel, date, scope, terms in COMPANIONS:
        trusted = PROJECT / trusted_rel
        for rel in candidates:
            parts = rel.split("/")
            parent = root
            ok = True
            for folder in parts[:-1]:
                parent = parent / folder
                if not _plain(parent, directory=True, optional=True):
                    ok = False
                    break
            if not ok:
                continue
            target = parent / parts[-1]
            if not _plain(target, optional=True):
                continue
            if not trusted.is_file() or target.stat().st_size != trusted.stat().st_size or target.read_bytes() != trusted.read_bytes():
                raise ValueError(f"Companion module does not match this release: {target}")
            if key == "locale-cn-card" and hashlib.sha256(target.read_bytes()).hexdigest() != (
                    "33788f1b099457b1f8abca7b711778c75c7fcd7cdb4140112b396460c14e4fb6"):
                raise ValueError("Companion card does not match reviewed bytes")
            entries.append(Entry(key, task, "ke", title, rel, date, scope, terms))
            break
    return entries


def _card(entry, tiers):
    fmt = "PDF" if entry.href.endswith(".pdf") else "HTML"
    # Do not index scope: some caveats name a topic explicitly *outside* that item's scope.
    identifier = "KE" if entry.source == "ke" else entry.key
    kind = "original" if entry.source != "ke" else ("companion" if entry.key == "locale-cn-card" else "general")
    fields = (entry.title, identifier, entry.issuer, SOURCES[entry.source], entry.language, entry.date, fmt)
    # Matching uses substrings. Do not repeat aliases already covered by metadata.
    words = " ".join(dict.fromkeys(fields))
    words += " " + " ".join(t for t in entry.keywords.split() if t not in words)
    tier = tiers.get(entry.key, "")
    kind_attr = f' data-kind="{kind}"' if kind != "general" else ""
    return f'''<article id="entry-{entry.key}" data-source="{entry.source}"{kind_attr} data-tier="{tier}" data-words="{escape(words)}">
<h3><a href="{escape(entry.href)}">{escape(entry.title)}<small>{fmt} ↗</small></a></h3>
<p class="byline">{SOURCES[entry.source]} · {escape(entry.date)} · {escape(entry.language)}</p>
<p>{escape(entry.scope)}</p></article>'''


def render(root: Path) -> str:
    """Return deterministic UTF-8-ready markup. A missing optional module is not a broken one."""
    root = Path(root)
    _plain(root, directory=True)
    chapters = _chapters(root)
    companions = _companions(root)
    originals = _originals(root)
    has_guide = _plain(root / "guide.html", optional=True)
    has_offgrid_txt = (
        _plain(root / "offgrid-power", directory=True, optional=True)
        and _plain(root / "offgrid-power" / "OFFGRID-POWER.txt", optional=True)
    )
    if has_offgrid_txt:
        trusted_txt = PROJECT / "offgrid-power" / "OFFGRID-POWER.txt"
        actual_txt = root / "offgrid-power" / "OFFGRID-POWER.txt"
        if not trusted_txt.is_file() or actual_txt.stat().st_size != trusted_txt.stat().st_size or actual_txt.read_bytes() != trusted_txt.read_bytes():
            raise ValueError(f"Off-grid text guide does not match this release: {actual_txt}")
    return _markup(chapters, originals, has_guide, companions=companions, has_offgrid_txt=has_offgrid_txt)


def pdf_only_template(core_html, catalog):
    """Render only the fixed future edition's finder. This does not verify an installed module."""
    if catalog["profile"] != "pdf-only":
        raise ValueError("Expected the PDF-only recipe")
    companions = [
        Entry(key, task, "ke", title, trusted_rel, date, scope, terms)
        for key, task, title, _, trusted_rel, date, scope, terms in COMPANIONS
    ]
    return _markup(_chapter_entries(core_html), _catalog_entries(catalog), False,
                   companions=companions, has_offgrid_txt=True)


def _markup(chapters, originals, has_guide, *, companions=(), has_offgrid_txt=False):
    rules = load_tier_a_rules()
    tiers = {item["id"]: item["tier"] for item in rules["approved_originals"]}
    # Place energy/companion entries ahead of originals within shared tasks (e.g. power)
    # so off-grid power queries surface the manual & calculator first.
    entries = list(chapters) + list(companions) + list(originals)
    by_key = {entry.key: entry for entry in entries}
    script = _render_script(rules, by_key)
    tabs, groups, options, sources = [], [], [], []
    for key, name in TASKS.items():
        rows = [entry for entry in entries if entry.task == key]
        if rows:
            tabs.append(f'<a href="#task-{key}">{name}</a>')
            groups.append(f'<section id="task-{key}"><h2>{name}</h2>' +
                          "".join(_card(row, tiers) for row in rows) + "</section>")
    for key, name in SOURCES.items():
        rows = [entry for entry in entries if entry.source == key]
        if rows:
            options.append(f'<option value="{key}">{name}（{len(rows)}）</option>')
            links = " · ".join(f'<a href="#entry-{row.key}">{escape(row.title)}</a>' for row in rows)
            sources.append(f'<p><strong>{name}</strong>　{links}</p>')
    guide = '<a href="guide.html">使用指南</a>' if has_guide else ""
    offgrid_nav = f'<a href="{escape(by_key["offgrid-power"].href)}">离网电力</a>' if "offgrid-power" in by_key else ""
    offgrid_txt_nav = '<a href="offgrid-power/OFFGRID-POWER.txt">电力纯文本</a>' if has_offgrid_txt else ""
    powercalc_nav = f'<a href="{escape(by_key["powercalc"].href)}">电力计算器</a>' if "powercalc" in by_key else ""
    locale_nav = f'<a href="{escape(by_key["locale-cn-card"].href)}">应急电话/单位卡</a>' if "locale-cn-card" in by_key else ""
    manuals = '<a href="resources/manuals/index.html">原文目录</a>' if originals else ""

    parts = [f"{len(chapters)} 张小册页"]
    if companions:
        parts.append(f"{len(companions)} 项离网能源/换算配套")
    if originals:
        parts.append(f"{len(originals)} 份机构原文")
    coverage = "本盘收录 " + "、".join(parts) + "。" if (companions or originals) else "本盘仅含随身小册的检索入口，未安装机构原文包。"

    tier_a_links = []
    if "locale-cn-card" in by_key:
        tier_a_links.append(f'<a href="{escape(by_key["locale-cn-card"].href)}">打开中国本土应急电话与单位换算伴随卡（120/119/°F/加仑）</a>')
    if originals:
        tier_a_links.append('<a href="resources/manuals/index.html">查看盘内已审权威机构原文目录</a>')
    tier_a_nav = ("<p class=\"tier-a-links\">" + " · ".join(tier_a_links) + "</p>") if tier_a_links else ""

    digest = base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode("ascii")
    rules_ver = escape(str(rules.get("rules_version", "0.3")))
    return f'''<!doctype html>
<html lang="zh-Hans"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-{digest}'; base-uri 'none'; form-action 'none'">
<title>盘内查找 · 智识火种</title><style>{STYLE}</style></head>
<body><header id="start">
<div class="mast"><strong>智识火种</strong><nav aria-label="盘内入口">{guide}<a href="core/index.html">随身小册</a><a href="core/KE.txt">纯文本</a>{offgrid_nav}{offgrid_txt_nav}{powercalc_nav}{locale_nav}{manuals}</nav></div>
<h1>盘内查找</h1><p>{coverage} 点击标题直接打开本地文件。</p>
<div id="filters" hidden>
<div class="inputs">
<label>关键词<input id="query" type="search" placeholder="例如 停电、太阳能、急救、物资、联络" maxlength="2000" autocomplete="off" aria-describedby="hint"></label>
<label>来源<select id="source"><option value="">全部来源</option>{"".join(options)}</select></label>
<button type="button" id="clear">清除筛选</button></div>
<p id="hint">用空格隔开多个词，查标题、机构和别名。整句找不到时会另标相关主题。命中 Tier A 生命安全/饮水/用药词将无条件触发红框声明并优先导向已审机构原件与单位换算卡。<a href="#results">跳到结果</a></p>
</div>
<details id="sources"><summary>按来源浏览</summary>{"".join(sources)}</details>
<nav id="tasks" aria-label="按任务浏览"><a href="#results" id="all">全部任务</a>{"".join(tabs)}</nav>
<p class="notice"><strong>内容分级边界：</strong>Tier A 医疗急救、毒理中毒、应急净水与用药剂量<strong>严禁自编处置</strong>，仅提供已审机构原件索引与中立单位换算伴随卡；危及生命紧急情景立即拨打 120 / 119 / 110，一般饮水与健康咨询请查阅原件并向当地专业人员核实。机构原文均有适用地区与日期限制。</p>
</header><main id="results" tabindex="-1">
<aside id="tier-a-alert" class="tier-a-alert" role="alert" hidden>
<strong>Tier A 生命安全红线提示：本工具严禁自编医疗处置、急救步骤、净水配比或用药剂量</strong>
<p id="tier-a-scenario"></p>
<p id="tier-a-gap"></p>
<p class="tier-a-zim"><strong>原件与背景阅读分级</strong> 请优先核对盘内已审机构原件。WikiMed 属医学百科背景阅读（源自维基百科，非权威机构临床原件）。Hesperian《草根良医》、Borden 手册等扩展资料须逐件核对来源、版本及许可。</p>
{tier_a_nav}
</aside>
<p id="count" role="status" aria-live="polite" aria-atomic="true">共 {len(entries)} 项</p>
{"".join(groups)}
</main>
<footer><a href="#start">返回查找</a>　KE v0.3 · 分级离线目录（规则 v{rules_ver}）</footer>
<script>{script}</script></body></html>
'''


STYLE = """
*{box-sizing:border-box}[hidden]{display:none !important}html{color:#1d3431;background:#f1f0e9;font:100%/1.65 "PingFang SC","Microsoft YaHei",sans-serif}body{max-width:61rem;margin:auto;padding:1.6rem 1.8rem}h1,h2,h3,p{margin:0}h1{font:700 2.35rem/1.3 "Songti SC",SimSun,serif;margin:.52em 0 .22em}a{color:#145a50;text-underline-offset:.2em}nav,.mast{display:flex;align-items:center;flex-wrap:wrap;column-gap:1.1rem;row-gap:.55rem}.mast{justify-content:space-between;padding-bottom:.8rem;border-bottom:1px solid #afc0b8;font-size:.94rem}.mast strong{color:#983e1c;letter-spacing:.18em;font-size:1.1rem}.mast a{text-decoration:none}.mast a:hover{text-decoration:underline}.inputs{margin-top:1rem;display:flex;gap:.75rem;align-items:end;flex-wrap:wrap}label{font-weight:600;font-size:.93rem;flex:1 1 12rem}label:first-child{flex:3 1 20rem}input,select,button{display:block;font:inherit;font-weight:400;font-size:1rem;line-height:1.5;color:inherit;padding:.55rem .7rem;border:1px solid #718780;border-radius:.3rem;background:#fffefa;height:2.95rem;margin-top:.18rem}input,select{width:100%}button,summary{cursor:pointer}button{background:#195b4f;color:white;border-color:#195b4f}button:hover{background:#103d36}#hint,footer{margin-top:.6rem;color:#50605d;font-size:.91rem}details{margin-top:1rem;background:#fffefa;padding:.85rem 1rem}details p{margin-top:.5em}#tasks{gap:.48rem;margin-top:1.1rem}#tasks a{font-weight:600;padding:.43em .78em;text-decoration:none;border:1px solid #8ca39a;border-radius:2rem}#tasks a:hover{background:#d7e7dd}#tasks a[aria-current]{color:white;background:#15584d;border-color:#15584d}.notice{margin-top:1.2rem;padding-left:.8rem;border-left:3px solid #a54620;font-size:.92rem;color:#604634}.tier-a-alert{margin:1.15rem 0 .7rem;padding:1rem 1.2rem;background:#fdf1f0;border:2px solid #9f1d1d;border-left-width:6px;border-radius:.45rem;color:#6f1414}.tier-a-alert strong{display:block;color:#9f1d1d;font-size:1.02rem;margin-bottom:.3rem}.tier-a-alert p + p{margin-top:.45rem}.tier-a-zim{font-size:.91rem;color:#53201b}.tier-a-links{font-weight:700}.tier-a-links a{color:#8f1a1a}#count{margin:1.25rem 0 .6rem;color:#91401c;font-weight:600}section{background:#fffefa;padding:.2rem 1.55rem;border-top:3px solid #276152;margin-bottom:1.2rem}h2{font-size:1rem;padding:.7rem 0;color:#4d645e}article{padding:.95rem 0 1.15rem;border-top:1px solid #d2dbd6}article:target,section:target{outline:3px solid #b45325;outline-offset:2px}h3{font-size:1.22rem;line-height:1.5}h3 a{display:flex;align-items:baseline;justify-content:space-between;gap:.65rem;text-decoration:none}h3 a:hover{text-decoration:underline}small{white-space:nowrap;font:600 .86rem/1.4 Consolas,monospace;color:#7a431f}.byline{margin:.22rem 0 .28rem;font-size:.9rem;color:#52615d}:focus-visible{outline:3px solid #a04920;outline-offset:3px}@media (max-width:600px){body{padding:1rem .85rem}.mast{flex-direction:column;align-items:start}nav{column-gap:.75rem}.inputs{gap:.5rem}label:first-child{flex-basis:100%}label{flex-basis:10rem;min-width:0}h1{font-size:1.85rem}h3{font-size:1.1rem}section{padding:0 .85rem}#tasks a{font-size:.93rem;padding:.46em .66em}}@media print{#filters,#sources,nav,.mast,footer{display:none}html,section,.tier-a-alert{color:black;background:white}body{padding:0}h2{break-after:avoid}article,.tier-a-alert{break-inside:avoid}h3 a::after{content:attr(href);font:9pt monospace;overflow-wrap:anywhere}}
"""


SUGGESTIONS = {
    "contact": r"""[/联络卡|失联|走散|碰头|会合|联系不上|联络不上|集合地点|紧急联系人|通讯录/,
/家人|家里人|亲人|家庭|亲友|父母|手机没信号/,/联系|联络|电话|号码|约好|约定|集合|见面|找不到|分开|团聚/]""",
    "source": r"""[/消息核对|核实消息|谣言|假消息|消息来源|查证消息/,
/消息|传言|通知|公告|群里|广播|听说|口信|传闻|网传|传话|新闻|转发/,/查证|核对|核实|来源|出处|真假|可靠|记录|时间|确认|可信|属实|分辨|辨别|是真的|是真是假/]""",
    "ledger": r"""[/物资台账|物资登记|出入库|收发记录|盘点|入库|出库|对账|库存表|交接表|台账|台帐/,
/库存|物资|仓库|货物|实物|领用|物品|账面/,/收发|交接|记账|记录|登记|对不|差额|核对|清点|结余|发出|发放|进出|差异/]""",
    "calculate": r"""[/余量计算|能用几天|够用几天|够用多久|能撑几天|够几天|还能用多久/,
/余量|剩下|还剩|物资|存货|库存|用量|每天用|每天要|每日|每天消耗|手头|够用|能撑/,/多少天|几天|多久|够不够|可以用|缺多少|还要补|能用|还差|能维持|还需|怎么算|估算/]""",
    "lesson": r"""[/纸笔课|平面图|方格纸|比例尺/,
/纸|方格|格子|孩子|小孩|小朋友|学生|上课|房间|教室|教学|练习/,/数学|面积|长度|比例|画图|平面|停电|断电|不用电|没电|几何|测量/]""",
    "offgrid-power": r"""[/离网|太阳能|光伏|磷酸铁锂|lifepo4|mppt|直流直驱|逆变器|线径|awg|铜包铝|保险丝|熔断器|防反接|硬盘冷存|冷存|ssd.*衰减|jedec|m-disc|mdisc|光驱|电脑怎么开机|停电.*开机|断电.*开机|手机供电/,
/停电|断电|没电|电池|硬盘|固态|机械盘|笔记本|树莓派|手机/,/供电|充电|开机|省电|功耗|瓦|功率|保存|寿命|衰减|防潮|冷备/]""",
    "powercalc": r"""[/电力计算|续航计算|太阳能.*算|光伏.*算|电池.*撑几天|电池.*能用多久|线径.*算|保险丝.*算|逆变器.*损耗|powercalc/,
/电池|太阳能|光伏|离网|逆变器|直流/,/计算|估算|能撑|续航|多少瓦|几安|线径|保险丝|够用/]""",
    "locale-cn-card": r"""[/应急电话|急救电话|单位换算|华氏.*摄氏|摄氏.*华氏|加仑.*升|英尺.*米|盎司.*毫升|伴随卡/,
/华氏|加仑|夸脱|盎司|英尺|英里|体温/,/换算|多少|几度|几升|几米|怎么算|对照/]""",
    "nema-evacuate": r"""[/疏散|撤离|撤走|紧急转移|紧急离家|撤退|避难|撤出/,
/离开家|离家|离开住所|搬离|转移|逃离/,/准备|紧急|赶快|必须|被迫|通知|带什么|避险|预警/]""",
    "nema-supplies": r"""[/急救[包箱]|应急包|应急物品|应急物资|应急用品|应急储备|应急清单|防灾包|避难包|物资清单|储备清单|物品清单/,
/应急|紧急|灾害|备灾|防灾|灾难|家庭|家里|断水断电/,/物资|清单|备品|囤什么|物品|用品|装备|储备|备哪些|准备什么|准备哪些|存哪些/]""",
    "government-flood-drought-plan-2022": r"""[/防汛|抗旱|防洪|汛期|旱灾|水旱|防涝/,
/洪水|洪灾|干旱|水灾|洪涝|旱情|旱涝|水患/,/预案|政府|国家|应急|响应|部门|职责|分工|国务院|指挥/]""",
    "prc-emergency-response-law-2024": r"""[/突发事件|应急法|应对法|2024年修订/,
/应急|突发|紧急事件|灾害|紧急情况/,/法律|法规|条款|修订|规定|人大|义务|责任|权利|条文/]""",
}


SCRIPT_TEMPLATE = r"""
(function(){
"use strict";
const get=id=>document.getElementById(id),list=q=>Array.from(document.querySelectorAll(q));
const pairs=__TRAD_PAIRS__,table={};
for(let i=0;i<pairs.length;i+=2)table[pairs[i]]=pairs[i+1];
const fold=t=>t.replace(/[oOｏＯ]₂/g,"o2 ").normalize("NFKC").toLowerCase().replace(/[\u3400-\u9fff]/g,c=>table[c]||c);
const query=get("query"),source=get("source"),alert=get("tier-a-alert"),notice=get("tier-a-scenario"),gap=get("tier-a-gap");
const results=get("results"),groups=list("#results section"),links=list("#tasks a"),card=__COMPANION_ID__;
let task="#results";
const rows=list("#results article").map(node=>{
const data=k=>node.getAttribute("data-"+k);
return {node,key:node.id.slice(6),source:data("source"),kind:data("kind"),tier:data("tier"),words:fold(data("words"))};
});
function matches(words,term){
if(words.includes(term))return true;
const t=term.replace(/^(请问|怎么|如何|查找|我想查)/,"").replace(/(怎么办|怎么做|怎么用|吗|呢)$/,"");
return t.length>=2&&words.includes(t);
}
const phrase=s=>new RegExp(s.replace(/@/g,"[-.% ]*"));
const co=__CO__;
var urgentTerms=__EMERGENCY_PATTERN__;
var emergencyPairs=[__EMERGENCY_PAIRS__];
var generalTerms=__GENERAL_PATTERN__;
const gas=__GAS__;
const reading=new RegExp(["co2","o2"].map(k=>gas.gas_reading.replace(/#/g,gas[k+"_reading"]).replace("~N",gas[k+"_gap"]).replace(/@/g,gas[k+"_value"])).join("|"));
const other=new RegExp(gas.other,"g"),co2=new RegExp(gas.co2_reading);
const mask=new RegExp(gas.co2_other.replace("@",gas.other).replace("#",gas.co2_reading),"g");
const [split,high,room,inside,stay,cue]=[gas.clause,gas.co2_risk,gas.co2_scene,gas.co2_scene_en,gas.co2_stay,gas.co2_cue].map(s=>new RegExp(s));
const pack=s=>s.replace(/[\p{White_Space}\p{P}<>|~+*=]+/gu,"");
function hazard(raw,q,w){
if(!co2.test(q))return false;
let seen=false,help=false,indoor=room.test(q)||inside.test(w);
for(let s of raw.split(split)){
s=pack(s);
if(s.search(other)>=0)s=s.replace(mask," ");
else if(cue.test(s))help=true;
if(co2.test(s)){
seen=true;
if(high.test(s)||indoor&&stay.test(s))return true;
}
}
return seen&&help;
}
var emergencyNumber=/__EMERGENCY_NUMBER_PATTERN__/;
var tierARoutes=__TIER_A_ROUTES__;
var topics=__TOPICS__;
function suggests({key},q){
const c=topics[key];
return c&&(c[0].test(q)||c[1].test(q)&&c[2].test(q));
}
const inScope=r=>(!source.value||r.source===source.value)&&(task==="#results"||"#"+r.node.parentNode.id===task);
function order(safe){
if(!results||!results.appendChild)return;
const rank=g=>rows.some(r=>r.node.parentNode===g&&!r.node.hidden&&r.kind==="original")?0:g.hidden?2:1;
const sorted=groups.slice();
if(safe)sorted.sort((a,b)=>rank(a)-rank(b));
sorted.forEach(g=>results.appendChild(g));
}
function filter(){
const raw=fold(query.value).replace(/[\p{Cf}\u2065]+/gu,"");
var text=raw.replace(/\p{White_Space}+/gu," ").trim();
const numbers=text.replace(/__THOUSANDS__/g,n=>n.replace(/,/g,""));
var words=text.replace(/(?![-.%])[\p{P}<>|~+*=]/gu," ").replace(/ +/g," ").trim();
var compact=pack(text);
words=words.replace(/立方公尺/g,"立方米").replace(/__MASS_UNIT__/g,"mg m3").replace(/__DEVICE_EN__/g," ");
compact=compact.replace(/__DEVICE_ZH__/g," ");
const hits=r=>r&&(r[0].test(compact)||r[1].test(words)||r[2]&&r[2].test(compact)&&r[3].test(compact));
const terms=/^急救[包箱]$/.test(compact)?[compact]:text.split(/[\s,，、;；。！？!?]+/).filter(Boolean);
const question=terms.join("");
const urgent=hits(urgentTerms)||emergencyNumber.test(numbers)||reading.test(numbers.replace(other,"|"))||hazard(raw,compact,words)||emergencyPairs.some(g=>g.every(hits));
if(!urgent&&/__OUTDOOR__/.test(words)&&!/__EXPOSURE__/.test(compact)){
compact=compact.split(gas.alias_zh).join(" ");words=words.split(gas.alias_en).join(" ");
}
const originals=rows.filter(r=>r.tier==="A"&&r.kind==="original"&&hits(tierARoutes[r.key]));
const n=originals.length,safe=urgent||hits(generalTerms)||n>0;
alert.hidden=!safe;
let count=0,suggested=0;
if(safe){
rows.forEach(r=>r.node.hidden=r.key!==card&&!originals.includes(r));
notice.textContent=urgent?
"【危及生命紧急呼叫提示】如现场危及生命，请立即拨打当地紧急电话（中国大陆 120 医疗急救、119 火警救援、110 报警），切勿因等待 AI 答复而延误救治。":
"【一般健康/饮水/用药咨询提示】请先核对机构原件，向当地医疗、疾控或水务专业人员咨询。仅在危及生命时拨打 120。";
gap.textContent=n?
"盘内有 "+n+" 份已审机构原件匹配。请核对发布机构、日期、地区与单位。未覆盖的处置、剂量或配比仍属资料缺口。":
"【明确资料缺口说明】盘内未匹配到该主题的已审机构原件。";
if(source.value||task!=="#results")gap.textContent+=" 当前筛选已保留，安全查询展示全盘匹配项，不受来源或任务筛选限制。";
}else{
for(const r of rows){
r.node.hidden=!(inScope(r)&&terms.every(t=>matches(r.words,t)));
if(!r.node.hidden)count++;
}
if(!count&&question.length>=5&&question.length<=120&&!/\s/.test(query.value.trim())){
const found=rows.filter(r=>inScope(r)&&suggests(r,question));
if(found.length<=3){
found.forEach(r=>r.node.hidden=false);
suggested=found.length;
}
}
}
groups.forEach(g=>g.hidden=!g.querySelector("article:not([hidden])"));
order(safe);
links.forEach(link=>{
if(link.getAttribute("href")===task)link.setAttribute("aria-current","true");
else link.removeAttribute("aria-current");
});
get("count").textContent=safe?
"Tier A 生命安全提示。本工具不自编医疗处置或剂量，请向专业人员核实。"+
(n?"盘内已审机构原件 "+n+" 项。":"无匹配原件。")+(rows.some(r=>r.key===card)?"附中立换算及应急电话卡。":""):
count?"找到 "+count+" 项，共 "+rows.length+" 项":
suggested?"没有逐词匹配。按主题建议查看 "+suggested+" 项，请核对适用地区、日期和原文。":
"没有匹配的资料。可试更短的关键词，或清除筛选查看本盘目录。";
}
query.addEventListener("input",filter);
source.addEventListener("change",filter);
links.forEach(link=>{
link.addEventListener("click",event=>{
event.preventDefault();
task=link.getAttribute("href");
filter();
});
});
get("clear").addEventListener("click",()=>{
query.value="";source.value="";task="#results";
filter();query.focus();
});
filter();
get("filters").hidden=false;
get("sources").hidden=true;
}());
"""
