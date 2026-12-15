"""Build a clean, offline catalogue from pinned originals. Never merge a legacy tree."""

import argparse
import hashlib
import html
from html.parser import HTMLParser
import importlib.util
import json
from pathlib import Path
import shutil
import stat
import sys
import tempfile
from urllib.parse import unquote, urljoin, urlsplit


ROOT = Path(__file__).resolve().parents[1]
CDC_POLICY = "https://stacks.cdc.gov/Content%20and%20Copyright"
CDC_USE = "https://www.cdc.gov/other/agencymaterials.html"
GOV_SOURCE = "https://www.mee.gov.cn/zcwj/gwywj/202207/t20220707_987881.shtml"
PRC_EMERGENCY_LAW_SOURCE = "https://www.gov.cn/yaowen/liebiao/202406/content_6960130.htm"
COPYRIGHT_LAW = "https://www.nsfc.gov.cn/p1/2871/2872/69475.html"
NEMA_POLICY = "https://getready.govt.nz/about-this-site"
MOENV_POLICY = "https://www.moenv.gov.tw/announcement/publicdeclare/913.html"
TEXTS = [
    {"id": "nema-evacuate", "title": "必须疏散", "issuer": "National Emergency Management Agency（新西兰国家紧急事务管理局，NEMA）",
     "region": "新西兰", "language": "简体中文", "category": "疏散准备", "status": "available",
     "source_url": "https://zh-hans.getready.govt.nz/prepared/household/impacts/have-to-evacuate",
     "published_date": None, "date_kind": "retrieved", "license": "CC BY 4.0", "license_url": "https://creativecommons.org/licenses/by/4.0/",
     "scope": "家庭与公众疏散准备，采用新西兰情境。原页未注明发布日期，目录日期为实际获取日。",
     "body_id": "nema-evacuate-body", "license_ids": ["nema-copyright-body", "cc-by-4-legalcode"]},
    {"id": "nema-supplies", "title": "列出需要的应急物品", "issuer": "National Emergency Management Agency（新西兰国家紧急事务管理局，NEMA）",
     "region": "新西兰", "language": "简体中文", "category": "应急物资", "status": "available",
     "source_url": "https://zh-hans.getready.govt.nz/prepared/household/supplies",
     "published_date": None, "date_kind": "retrieved", "license": "CC BY 4.0", "license_url": "https://creativecommons.org/licenses/by/4.0/",
     "scope": "家庭、汽车与工作单位的应急物资准备，含新西兰气象、交通、支付及公共卫生情境。原页未注明发布日期，目录日期为实际获取日。",
     "body_id": "nema-supplies-body", "license_ids": ["nema-copyright-body", "cc-by-4-legalcode"]},
    {"id": "moenv-14042", "title": "颱風豪雨後，水變黃、有味道？飲水安全先做好4件事", "issuer": "環境部",
     "region": "台湾", "language": "繁体中文", "category": "臺灣颱風豪雨前備水與災後自來水復供", "status": "available",
     "source_url": "https://enews.moenv.gov.tw/moenv-news/zh-tw/News/14042",
     "date": "2026-09-02", "date_kind": "published", "published_date": "2026-09-02", "updated_date": None, "reviewed_date": None,
     "sitewide_footer_update_date": "2026-11-10", "license_declaration_published_date": "2023-08-02", "license_declaration_reviewed_updated_date": "2026-09-18",
     "scope": "臺灣颱風豪雨前備水與災後自來水復供。面向台湾公众，保留原文全部四项正文及两条警示。通用应急净水仍为覆盖缺口。",
     "license": "CC BY 4.0", "license_url": "https://creativecommons.org/licenses/by/4.0/", "policy_url": MOENV_POLICY,
     "license_basis": "正文沿原机关授权提供，KE仅汇编排版。原声明的不得再授權及原提供機關名義措辞保留于许可快照。",
     "transformation": "仅重排版式，正文未改",
     "body_id": "moenv-14042-body", "body_format": "plain",
     "license_ids": ["moenv-913-license", "moenv-license-chain", "cc-by-4-legalcode"]},
]
PDFS = [
    {"id": "cdc-132189", "title": "清洗双手", "date": "2023-06-05",
     "issuer": "CDC 美国国家新发及人畜共患传染病中心食品、水源及环境疾病部",
     "language": "简体中文", "category": "卫生", "pages": 1,
     "scope": "普通公众与家庭。突发事件中的手部卫生。",
     "href": "originals/cdc-132189.pdf", "source_url": "https://stacks.cdc.gov/view/cdc/132189",
     "url": "https://stacks.cdc.gov/view/cdc/132189/cdc_132189_DS1.pdf",
     "bytes": 211905, "sha256": "fdeda7ace436dfbc734631af89065d44ff1138f71ca4f402bba0689a6afe612f"},
    {"id": "cdc-104068", "title": "停电后保持食品安全", "date": "2020-08-18",
     "issuer": "CDC 美国国家新发及人畜共患传染病中心食品、水源及环境疾病部",
     "language": "简体中文", "category": "停电与食品", "pages": 1,
     "scope": "普通公众与家庭。原文使用华氏温标（°F），按美国情境编制。",
     "href": "originals/cdc-104068.pdf", "source_url": "https://stacks.cdc.gov/view/cdc/104068",
     "url": "https://stacks.cdc.gov/view/cdc/104068/cdc_104068_DS1.pdf",
     "bytes": 1706337, "sha256": "bfc251d8bab3a81439c4ddffe7a8d2fc5d335fd6933b98b2ac4f7090cf6ec7ae"},
    {"id": "cdc-140835", "title": "甚麼是一氧化碳？", "date": "2023-03-24",
     "issuer": "美国疾病控制与预防中心（CDC）", "language": "繁体中文", "category": "一氧化碳",
     "pages": 2, "scope": "普通公众与家庭。燃烧器具、取暖及发电机相关风险。原文求助信息采用美国情境。",
     "href": "originals/cdc-140835.pdf", "source_url": "https://stacks.cdc.gov/view/cdc/140835",
     "url": "https://stacks.cdc.gov/view/cdc/140835/cdc_140835_DS1.pdf",
     "bytes": 668432, "sha256": "5d895ccbdf350996f6d844cf8691be862f296c649e4d755086c34f70649211c3"},
    {"id": "cdc-158986", "title": "灾难后预防腹泻", "date": "2018-11-27",
     "issuer": "美国疾病控制与预防中心（CDC）", "language": "简体中文", "category": "饮水与卫生",
     "pages": 2, "scope": "普通公众与家庭。灾后安全用水、洗手与预防腹泻。原文含美制加仑（1 加仑 ≈ 3.785 L），适用美国情境，请先核对计量单位和产品说明。",
     "href": "originals/cdc-158986.pdf", "source_url": "https://stacks.cdc.gov/view/cdc/158986",
     "url": "https://stacks.cdc.gov/view/cdc/158986/cdc_158986_DS1.pdf",
     "bytes": 652451, "sha256": "c6120aec3967f380f25fa677509014e359ac158b1955724cec821046c822f03f"},
]
PENDING = [
    {"id": "taipei-cpr", "title": "心肺停止急救處置", "issuer": "臺北市政府消防局",
     "date": "2025-01-15", "date_kind": "updated", "updated_date": "2025-01-15 10:16",
     "reviewed_date": "2026-10-28 15:27", "status": "reference_pending",
     "source_url": "https://www.119.gov.taipei/cp.aspx?n=83DD6BE15583BEBF"},
    {"id": "taipei-choking", "title": "異物哽塞急救處置", "issuer": "臺北市政府消防局",
     "date": "2026-09-29", "date_kind": "updated", "updated_date": "2026-09-29 22:58",
     "reviewed_date": "2026-10-28 14:49", "status": "reference_pending",
     "source_url": "https://www.119.gov.taipei/cp.aspx?n=0878BEC80AC87B33"},
]
STYLE = """body{margin:auto;max-width:64rem;padding:1.4rem;font:16px/1.7 system-ui,'Microsoft YaHei',sans-serif;color:#203438;background:#f6f4ed}h1,h2{line-height:1.3}a{color:#165c65}section,article,.notice{padding:1rem 1.3rem;margin:1rem 0;background:#fff;border:1px solid #c3cecb;border-radius:.6rem}.notice{border-left:5px solid #a35621}.meta{color:#425e63}.badge{font-weight:bold}li{margin:.5rem 0}code{overflow-wrap:anywhere}table{border-collapse:collapse}td,th{border:1px solid #bbc8c6;padding:.4rem} @media print{body{background:white;padding:0}section,article{border:0}nav{display:none}}"""


def encode_json(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


# Independent pins for the historical source snapshots. Do not trust metadata from the old drive.
EVIDENCE = [
    {
        'id': 'cdc-132189-record',
        'source_url': 'https://stacks.cdc.gov/view/cdc/132189',
        'href': 'evidence/cdc-132189-record.source.txt',
        'bytes': 60048,
        'sha256': '77d11220a51c860b3fdce65e83eaca28d301bc1780612ff9beb8721c6f0478de',
        'retrieved_at_utc': '2026-11-10T03:31:06.702643+00:00',
        'representation': 'UTF-8 original HTML response after HTTP content decoding; stored as inert text',
    },
    {
        'id': 'cdc-104068-record',
        'source_url': 'https://stacks.cdc.gov/view/cdc/104068',
        'href': 'evidence/cdc-104068-record.source.txt',
        'bytes': 61310,
        'sha256': 'b3af2db9ddb2977039361332a0803345863b4e4eb768c92069c08f8310e21d3e',
        'retrieved_at_utc': '2026-11-10T03:31:11.530039+00:00',
        'representation': 'UTF-8 original HTML response after HTTP content decoding; stored as inert text',
    },
    {
        'id': 'cdc-140835-record',
        'source_url': 'https://stacks.cdc.gov/view/cdc/140835',
        'href': 'evidence/cdc-140835-record.source.txt',
        'bytes': 58289,
        'sha256': 'ee5884ebb6b6c84ea855d2eaf21defe6491df2e335465e1d2c4cfbc543c2457b',
        'retrieved_at_utc': '2026-11-10T03:31:16.496228+00:00',
        'representation': 'UTF-8 original HTML response after HTTP content decoding; stored as inert text',
    },
    {
        'id': 'cdc-content-copyright',
        'source_url': 'https://stacks.cdc.gov/Content%20and%20Copyright',
        'href': 'evidence/cdc-content-copyright.source.txt',
        'bytes': 31633,
        'sha256': 'bd859bf17104c0b109542dd6e8248957f23fd6a66d1a0614af43acec25ec98ff',
        'retrieved_at_utc': '2026-11-10T03:31:21.272830+00:00',
        'representation': 'UTF-8 original HTML response after HTTP content decoding; stored as inert text',
    },
    {
        'id': 'cdc-agency-materials',
        'source_url': 'https://www.cdc.gov/other/agencymaterials.html',
        'href': 'evidence/cdc-agency-materials.source.txt',
        'bytes': 84012,
        'sha256': '421e5a7aba5b8dbe41aa1d89c5499e24484adf0239a1879d3e0fccc1751fd838',
        'retrieved_at_utc': '2026-11-10T03:31:26.117786+00:00',
        'representation': 'UTF-8 original HTML response after HTTP content decoding; stored as inert text',
    },
    {
        'id': 'government-flood-plan-response',
        'source_url': 'https://www.mee.gov.cn/zcwj/gwywj/202207/t20220707_987881.shtml',
        'href': 'evidence/government-flood-plan-response.source.txt',
        'bytes': 128476,
        'sha256': '9995090ac6bdbe313d73e0e165a51db437ea19bb260e8b3fe2b76184f5bfc125',
        'retrieved_at_utc': '2026-11-10T03:31:30.915676+00:00',
        'representation': 'UTF-8 original HTML response after HTTP content decoding; stored as inert text',
    },
    {
        'id': 'prc-copyright-law',
        'source_url': 'https://www.nsfc.gov.cn/p1/2871/2872/69475.html',
        'href': 'evidence/prc-copyright-law.source.txt',
        'bytes': 82635,
        'sha256': '24dfe27edbe95aad10125aa9fb582453ff3730b825d791c470c7c139e698844b',
        'retrieved_at_utc': '2026-11-10T03:31:35.750770+00:00',
        'representation': 'UTF-8 original HTML response after HTTP content decoding; stored as inert text',
    },
    {
        'source_url': 'https://creativecommons.org/licenses/by/4.0/legalcode.en',
        'status': 200,
        'response_content_encoding': None,
        'response_charset': 'utf-8',
        'stored_encoding': 'utf-8',
        'date': '2026-11-10',
        'retrieved_at_utc': '2026-11-10T04:49:52+00:00',
        'http_date': 'Tue, 10 Nov 2026 04:49:52 GMT',
        'bytes': 48742,
        'sha256': '58230517b7895aa219ff46a6ed63e67057a1582fb9ea054b16728a8c13525650',
        'id': 'cc-by-4-legalcode',
        'href': 'evidence/cc-by-4-legalcode.source.txt',
        'capture_method': 'Read-only browser DOM extraction',
        'representation': 'UTF-8 original HTML response after HTTP content decoding; stored as inert text',
    },
    {
        'id': 'nema-evacuate-body',
        'source_url': 'https://zh-hans.getready.govt.nz/prepared/household/impacts/have-to-evacuate',
        'href': 'evidence/nema-evacuate-body.source.txt',
        'bytes': 2119,
        'sha256': '5cf84c134d010976fe43379bec4d6c9bbb2f875320ea163042ed0c81ba99d4fd',
        'retrieved_at_utc': '2026-11-10T04:48:51+00:00',
        'capture_method': 'Read-only browser DOM extraction',
        'representation': 'Official article DOM semantic fragment, stripped site design/navigation/logos/media; text-node boundary layout whitespace trimmed; stored as inert UTF-8 text',
        'browser_capture_characters': 857,
        'browser_capture_fnv1a32': '4b28d697',
    },
    {
        'id': 'nema-supplies-body',
        'source_url': 'https://zh-hans.getready.govt.nz/prepared/household/supplies',
        'href': 'evidence/nema-supplies-body.source.txt',
        'bytes': 5185,
        'sha256': 'cbca3195be7301170cb662b482ca6a4c85483b605598df52bf35ea14ae5259fd',
        'retrieved_at_utc': '2026-11-10T04:48:51+00:00',
        'capture_method': 'Read-only browser DOM extraction',
        'representation': 'Official article DOM semantic fragment, stripped site design/navigation/logos/media; text-node boundary layout whitespace trimmed; stored as inert UTF-8 text',
        'browser_capture_characters': 2423,
        'browser_capture_fnv1a32': 'dacbf571',
    },
    {
        'id': 'nema-copyright-body',
        'source_url': 'https://getready.govt.nz/about-this-site',
        'href': 'evidence/nema-copyright-body.source.txt',
        'bytes': 1353,
        'sha256': 'd8b51dca58fb1fd2711c16e1a9f5833fef190c9eae315beb23c9e565c86bc963',
        'retrieved_at_utc': '2026-11-10T04:48:51+00:00',
        'capture_method': 'Read-only browser DOM extraction',
        'representation': 'Official article DOM semantic fragment, stripped site design/navigation/logos/media; text-node boundary layout whitespace trimmed; stored as inert UTF-8 text',
        'browser_capture_characters': 1353,
        'browser_capture_fnv1a32': '4bf26369',
    },
    {
        'source_url': 'https://enews.moenv.gov.tw/moenv-news/zh-tw/News/14042',
        'capture_method': 'Read-only browser DOM extraction',
        'retrieved_at_utc': '2026-11-10T07:08:03+00:00',
        'utf16_characters': 464,
        'browser_capture_fnv1a32': 'd9d0291b',
        'bytes': 1284,
        'sha256': '302a77db59d82c3f4f3230f094d6cbec265853ce38fb6f5b40ac05dee9d454e5',
        'id': 'moenv-14042-body',
        'href': 'evidence/moenv-14042-body.source.txt',
        'representation': 'Complete official article DOM plain text, outer-boundary whitespace trimmed; all original lines and warnings preserved',
        'browser_capture_characters': 464,
    },
    {
        'source_url': 'https://www.moenv.gov.tw/announcement/publicdeclare/913.html',
        'capture_method': 'Read-only browser DOM extraction',
        'retrieved_at_utc': '2026-11-10T07:08:03+00:00',
        'utf16_characters': 574,
        'browser_capture_fnv1a32': '3d25c74b',
        'bytes': 1652,
        'sha256': '54ba05aa8b8a84480af359781cbecf5c038ad51c18517cde0cafffd5ed32a6ff',
        'id': 'moenv-913-license',
        'href': 'evidence/moenv-913-license.source.txt',
        'representation': 'Complete official license DOM plain text, per-line layout whitespace trimmed',
        'browser_capture_characters': 574,
    },
    {
        'id': 'moenv-license-chain',
        'href': 'evidence/moenv-license-chain.source.txt',
        'source_url': 'https://enews.moenv.gov.tw/moenv-news/zh-tw/News/14042',
        'policy_navigation_chain': ['https://enews.moenv.gov.tw/moenv-news/zh-tw/News/14042', 'https://www.moenv.gov.tw/announcement/316.html', 'https://www.moenv.gov.tw/announcement/publicdeclare/913.html'],
        'retrieved_at_utc': '2026-11-10T07:20:03.219Z',
        'capture_method': 'Read-only browser DOM extraction',
        'representation': 'Official footer and policy-index anchor HTML recorded as inert JSON text; no executable page resources',
        'browser_capture_characters': 904,
        'browser_capture_fnv1a32': '7cc5c3ca',
        'bytes': 978,
        'sha256': '37a5f88e391ffb33c97db8fa61757d41a40e3c46a3cb2e580bbebeb599cf7e5a',
    },
    {
        'id': 'cdc-158986-record',
        'source_url': 'https://stacks.cdc.gov/view/cdc/158986',
        'href': 'evidence/cdc-158986-record.source.txt',
        'bytes': 58534,
        'sha256': '9bf27a40b60fd00ad3634eb43843a24b0f1ce5a418e9c30fb483ff4739ee8814',
        'retrieved_at_utc': '2026-11-13T14:07:13.552894+00:00',
        'representation': 'UTF-8 original HTML response after HTTP content decoding; stored as inert text',
    },
    {
        'id': 'prc-emergency-response-law-2024-response',
        'source_url': 'https://www.gov.cn/yaowen/liebiao/202406/content_6960130.htm',
        'href': 'evidence/prc-emergency-response-law-2024-response.source.txt',
        'bytes': 75042,
        'sha256': '3c1ccc10a381bb9a759d6ba757de6fd9fc372b4ab61d18fe553f9ad1d586eed2',
        'retrieved_at_utc': '2026-11-13T14:07:13.850074+00:00',
        'representation': 'UTF-8 original HTML response after HTTP content decoding; stored as inert text',
    },
]


class OriginalBody(HTMLParser):
    def __init__(self, required_class="TRS_Editor"):
        super().__init__(convert_charrefs=False)
        self.required_class = required_class
        self.depth = 0
        self.found = False
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if not self.found and tag == "div" and self.required_class in dict(attrs).get("class", "").split():
            self.found = True
            self.depth = 1
            return
        if self.depth:
            if tag == "div":
                self.depth += 1
            self.parts.append(self.get_starttag_text())

    def handle_endtag(self, tag):
        if self.depth:
            if tag == "div":
                self.depth -= 1
            if self.depth:
                self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        if self.depth:
            self.parts.append(data)

    def handle_entityref(self, name):
        if self.depth:
            self.parts.append("&" + name + ";")

    def handle_charref(self, name):
        if self.depth:
            self.parts.append("&#" + name + ";")


class OfflineBody(HTMLParser):
    ALLOWED = {"div", "p", "span", "br", "strong", "b", "em", "i", "u", "table", "thead", "tbody",
               "tr", "td", "th", "ol", "ul", "li", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.parts = []
        self.blocked = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "iframe", "object"}:
            self.blocked += 1
        if not self.blocked and tag in self.ALLOWED:
            spans = "".join(f' {key}="{value}"' for key, value in attrs
                            if key in {"colspan", "rowspan"} and value and value.isdigit())
            self.parts.append(f"<{tag}{spans}>")

    def handle_endtag(self, tag):
        if tag in {"script", "style", "iframe", "object"}:
            self.blocked -= 1
        elif not self.blocked and tag in self.ALLOWED:
            self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        if not self.blocked:
            self.parts.append(html.escape(data, quote=False))

    def handle_entityref(self, name):
        if not self.blocked:
            self.parts.append("&" + name + ";")

    def handle_charref(self, name):
        if not self.blocked:
            self.parts.append("&#" + name + ";")


class TextOnly(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


class LinkedTextBody(OfflineBody):
    def __init__(self, source_url, local_links):
        super().__init__()
        self.source_url = source_url
        self.local_links = local_links

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            super().handle_starttag(tag, attrs)
            return
        if self.blocked:
            return
        target = urljoin(self.source_url, dict(attrs).get("href", ""))
        parsed = urlsplit(target)
        if parsed.scheme != "https":
            raise ValueError("Original text contains an unsupported link.")
        if parsed.fragment and target.split("#")[0] == self.source_url:
            self.parts.append("<a>")
            return
        href = self.local_links.get(target, target)
        self.parts.append(f'<a href="{html.escape(href, quote=True)}">')

    def handle_endtag(self, tag):
        if tag == "a":
            if not self.blocked:
                self.parts.append("</a>")
        else:
            super().handle_endtag(tag)


def text_only(markup):
    parser = TextOnly()
    parser.feed(markup)
    return "".join(parser.parts)


def government_original(files, evidence):
    raw = next(item for item in evidence["items"] if item["id"] == "government-flood-plan-response")
    parser = OriginalBody()
    parser.feed(files[raw["href"]].decode("utf-8"))
    fragment = "".join(parser.parts)
    if not parser.found or parser.depth or "国办函〔2022〕48号" not in text_only(fragment):
        raise ValueError("The government source lacks the expected complete original body.")
    cleaned = OfflineBody()
    cleaned.feed(fragment)
    body = "".join(cleaned.parts)
    if text_only(body) != text_only(fragment):
        raise ValueError("Offline HTML changed the original government text.")
    title = "国务院办公厅关于印发国家防汛抗旱应急预案的通知"
    page = f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{title}</title><style>{STYLE}</style><body><nav><a href="../index.html">返回应急原文目录</a></nav>
<h1>{title}</h1><p class="meta">国务院办公厅 · 国办函〔2022〕48号 · 成文日期 2022-05-30 · 官方网页发布日期 2022-07-07</p>
<aside class="notice">官方行政预案，适用防汛抗旱组织指挥和公共管理。临床及公众急救指导应查相应专业资料。
本页保留官方公布正文和“本文有删减”说明。页面排版已为离线阅读整理，正文文字保持一致。
<a href="{GOV_SOURCE}">官方来源（联网后手动打开）</a> · <a href="../{raw['href']}">原始响应文本</a></aside>
<article id="official-original">{body}</article></body></html>'''
    encoded = page.encode("utf-8")
    href = "originals/government-flood-drought-plan-2022.html"
    files[href] = encoded
    return {"id": "government-flood-drought-plan-2022", "title": title, "issuer": "国务院办公厅",
            "date": "2022-07-07", "issued_date": "2022-05-30", "document_number": "国办函〔2022〕48号",
            "scope": "官方行政预案。适用防汛抗旱组织指挥和公共管理。保留官方公布版本的删减说明。",
            "category": "官方预案", "language": "简体中文", "status": "available", "href": href,
            "source_url": GOV_SOURCE, "bytes": len(encoded), "sha256": hashlib.sha256(encoded).hexdigest(),
            "license": "中国政府行政性质文件正文，按咨询裁定收录",
            "license_url": COPYRIGHT_LAW, "license_evidence": [raw["href"], "evidence/prc-copyright-law.source.txt"],
            "license_basis": "《中华人民共和国著作权法》第五条第一项；仅收录行政公文正文。",
            "original_response_sha256": raw["sha256"],
            "original_body_text_sha256": hashlib.sha256(text_only(body).encode("utf-8")).hexdigest(),
            "transformation": "Removed source-site scripts, active resources and styling; original body text verified unchanged."}


def emergency_law_original(files, evidence):
    raw = next(item for item in evidence["items"] if item["id"] == "prc-emergency-response-law-2024-response")
    parser = OriginalBody("TRS_UEDITOR")
    parser.feed(files[raw["href"]].decode("utf-8"))
    fragment = "".join(parser.parts)
    if not parser.found or parser.depth or "中华人民共和国突发事件应对法" not in text_only(fragment):
        raise ValueError("The PRC Emergency Response Law source lacks the expected complete original body.")
    body_href = "evidence/prc-emergency-response-law-2024-body.source.txt"
    frag_bytes = fragment.encode("utf-8")
    files[body_href] = frag_bytes
    cleaned = OfflineBody()
    cleaned.feed(fragment)
    body = "".join(cleaned.parts)
    if text_only(body) != text_only(fragment):
        raise ValueError("Offline HTML changed the original PRC Emergency Response Law text.")
    title = "中华人民共和国突发事件应对法（2024年修订）"
    page = f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{title}</title><style>{STYLE}</style><body><nav><a href="../index.html">返回应急原文目录</a></nav>
<h1>{title}</h1><p class="meta">全国人民代表大会常务委员会 · 中华人民共和国主席令第二十五号 · 2024-06-28 修订公布（2024-11-01 施行）</p>
<aside class="notice">中国国家立法机关公开发布之法律正式文本，适用突发事件预防与应急准备、监测与预警、应急处置与救援及事后恢复。本页供查阅法律条文。
本页清除原站脚本与外部样式以供离线阅读，正文文字经逐字符 SHA-256 核验未改。
<a href="{PRC_EMERGENCY_LAW_SOURCE}">官方来源（联网后手动打开）</a> · <a href="../{raw['href']}">原始响应文本</a></aside>
<article id="official-original">{body}</article></body></html>'''
    encoded = page.encode("utf-8")
    href = "originals/prc-emergency-response-law-2024.html"
    files[href] = encoded
    return {
        "id": "prc-emergency-response-law-2024",
        "title": title,
        "issuer": "全国人民代表大会常务委员会",
        "date": "2024-06-28",
        "issued_date": "2024-06-28",
        "document_number": "中华人民共和国主席令第二十五号",
        "scope": "国家法律正式文本。明确各级政府、单位、基层组织与公民在突发事件预防、预警、救援与避险中的法定职责与权利保障。",
        "category": "法律法规",
        "language": "简体中文",
        "status": "available",
        "href": href,
        "source_url": PRC_EMERGENCY_LAW_SOURCE,
        "bytes": len(encoded),
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "license": "中国国家立法机关公开法律文本，依法公开收录",
        "license_url": COPYRIGHT_LAW,
        "license_evidence": [raw["href"], "evidence/prc-copyright-law.source.txt"],
        "license_basis": "《中华人民共和国著作权法》第五条第一项；国家立法机关公布之法律全文。",
        "body_snapshot": body_href,
        "body_snapshot_sha256": hashlib.sha256(frag_bytes).hexdigest(),
        "original_response_sha256": raw["sha256"],
        "original_body_text_sha256": hashlib.sha256(text_only(body).encode("utf-8")).hexdigest(),
        "transformation": "Removed source-site scripts, active resources and styling; original law text verified unchanged.",
    }


def date_description(item):
    label = {"retrieved": "获取日", "updated": "资料更新", "published": "发布日期"}.get(item.get("date_kind"), "日期")
    primary_date = item.get("updated_date", item["date"]) if item.get("date_kind") == "updated" else item["date"]
    dates = [f'{label} {primary_date}']
    if item.get("updated_date") and item.get("date_kind") != "updated":
        dates.append("资料更新 " + item["updated_date"])
    if item.get("reviewed_date"):
        dates.append("资料检视 " + item["reviewed_date"])
    if item.get("date_kind") == "retrieved":
        dates.append("原页未注明发布日期")
    return " · ".join(dates)


def text_originals(files, evidence):
    records = {item["id"]: item for item in evidence["items"]}
    public_items = []
    local_links = {item["source_url"]: item["id"] + ".html" for item in TEXTS}
    for definition in TEXTS:
        item = {key: value for key, value in definition.items() if key not in {"body_id", "license_ids", "body_format"}}
        source = records[definition["body_id"]]
        fragment = files[source["href"]].decode("utf-8")
        body_record = source
        original_text = fragment
        if definition.get("body_format") == "plain":
            body = f'<div style="white-space:pre-wrap">{html.escape(fragment, quote=False)}</div>'
        else:
            cleaned = LinkedTextBody(item["source_url"], local_links)
            cleaned.feed(fragment)
            body = "".join(cleaned.parts)
            original_text = text_only(fragment)
        if not text_only(body).strip() or text_only(body) != original_text:
            raise ValueError(f'Offline typesetting changed original text: {item["id"]}')
        item.setdefault("date", source["retrieved_at_utc"][:10])
        item.update({"retrieved_at_utc": source["retrieved_at_utc"], "transformation": item.get("transformation", "仅重新排版"),
                     "source_capture_method": source.get("capture_method", "HTTP response"),
                     "body_snapshot": body_record["href"], "body_snapshot_sha256": body_record["sha256"],
                     "original_body_text_sha256": hashlib.sha256(original_text.encode("utf-8")).hexdigest(),
                     "license_evidence": [records[key]["href"] for key in definition["license_ids"]],
                     "distribution_review": "stage2_text_trial_approved; mainland_China_public_distribution_scope_pending"})
        if item["status"] != "available":
            raise ValueError(f'Unapproved article: {item["id"]}')
        href = f'originals/{item["id"]}.html'
        policy = item.get("policy_url", NEMA_POLICY)
        related = ""
        if item["id"].startswith("nema-"):
            related = '<a href="nema-supplies.html">列出需要的应急物品</a>' if item["id"] == "nema-evacuate" else '<a href="nema-evacuate.html">必须疏散</a>'
        related_navigation = " · " + related if related else ""
        page = f'''<!doctype html><html lang="{'zh-TW' if item['language'] == '繁体中文' else 'zh-CN'}"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{html.escape(item['title'])}</title><style>{STYLE}</style><body>
<nav><a href="../index.html">应急原文目录</a>{related_navigation}</nav><h1>{html.escape(item['title'])}</h1>
<p class="meta">{html.escape(item['issuer'])} · {item['region']} · {item['language']}</p>
<p class="meta">{date_description(item)} · 实际获取 {item['retrieved_at_utc']}</p>
<aside class="notice"><strong>{html.escape(item['transformation'])}。</strong><p>{html.escape(item['scope'])}</p>
<p>正文保留原字、段落与步骤。页面使用 KE 版式，原站导航、标志、影音及设计元素已移除。
原文中的关联网页链接须联网后手动打开。原站可免费查阅。</p>
<p>署名来源 — {html.escape(item['issuer'])}，{html.escape(item['title'])}，{date_description(item)}。
本页再排版，原机构对 KE 的认可或背书需由该机构另行作出。</p>
<p><a href="{html.escape(item['source_url'], quote=True)}">官方原文（联网后手动打开）</a> ·
<a href="{policy}">官方许可声明（联网后手动打开）</a> · <a href="{item['license_url']}">{html.escape(item['license'])}</a> ·
<a href="../LICENSES_AND_SCOPE.html">盘内许可与证据</a></p></aside>
<article id="official-original">{body}</article>
<section><h2>正文快照</h2><p><a href="../{item['body_snapshot']}">查看原文正文快照</a></p>
<p>快照 SHA-256 <code>{item['body_snapshot_sha256']}</code></p>
<p>正文文字 SHA-256 <code>{item['original_body_text_sha256']}</code></p></section></body></html>'''
        encoded = page.encode("utf-8")
        files[href] = encoded
        item.update({"bytes": len(encoded), "sha256": hashlib.sha256(encoded).hexdigest()})
        item["href"] = href
        public_items.append(item)
    return public_items


INDEX_STYLE = """
*{box-sizing:border-box}
body{margin:auto;max-width:68rem;padding:1.2rem 1.4rem 3rem;font:16px/1.72 system-ui,'Microsoft YaHei',sans-serif;color:#1d2f33;background:#f5f2ea}
h1,h2,h3{line-height:1.3;color:#14282b}
a{color:#125c66}
nav.top-nav{display:flex;flex-wrap:wrap;gap:.55rem .9rem;align-items:center;padding:.6rem .9rem;background:#fff;border:1px solid #c9d2cf;border-radius:.6rem;margin-bottom:1rem;font-size:.92rem}
nav.top-nav a{text-decoration:none;font-weight:600;padding:.2rem .5rem;border-radius:.35rem}
nav.top-nav a.active{background:#125c66;color:#fff}
.hero{padding:1.25rem 1.4rem;background:linear-gradient(135deg,#173f45,#21575e);color:#fff;border-radius:.8rem;margin:0 0 1rem}
.hero h1,.hero p{color:#fff;margin:.25rem 0}
.search-panel{background:#fff;border:1px solid #c3cecb;border-radius:.7rem;padding:.9rem 1.1rem;margin:0 0 1rem}
.search-row{display:flex;flex-wrap:wrap;gap:.6rem;align-items:center}
.search-row input{flex:1;min-width:14rem;padding:.55rem .8rem;font:inherit;border:1px solid #9db0ad;border-radius:.45rem}
.cat-bar{display:flex;flex-wrap:wrap;gap:.45rem;margin-top:.7rem}
.cat-btn{padding:.28rem .75rem;border:1px solid #b5c4c1;background:#f7f8f6;color:#203438;border-radius:999px;cursor:pointer;font:inherit;font-size:.88rem}
.cat-btn.active{background:#125c66;color:#fff;border-color:#125c66}
.results-box{margin-top:.75rem;border-top:1px dashed #c9d3d0;padding-top:.65rem}
.result-item{padding:.45rem .6rem;margin:.35rem 0;background:#f8faf8;border-left:4px solid #125c66;border-radius:.3rem}
.result-item a{font-weight:700;text-decoration:none}
section,article,.notice{padding:1rem 1.2rem;margin:.8rem 0;background:#fff;border:1px solid #c3cecb;border-radius:.65rem}
.pill{display:inline-block;padding:.12rem .55rem;background:#e6f0ef;color:#125c66;border-radius:999px;font-size:.8rem;font-weight:700}
.notice{border-left:5px solid #a35621}
.meta{color:#476166;font-size:.92rem}
.badge{font-weight:700}
table{width:100%;border-collapse:collapse;margin:.6rem 0}
td,th{border:1px solid #bbc8c6;padding:.45rem .55rem;text-align:left;vertical-align:top}
th{background:#eef3f2}
details{background:#fff;border:1px solid #c3cecb;border-radius:.65rem;padding:.75rem 1.1rem;margin:1rem 0}
summary{cursor:pointer;font-weight:700;color:#14282b}
code{overflow-wrap:anywhere;background:#eef2f0;padding:.1rem .3rem;border-radius:.25rem}
.hidden{display:none!important}
@media print{
  body{background:#fff;padding:0;max-width:none}
  nav.top-nav,.search-panel{display:none}
  .hero{background:#fff;color:#000;border:2px solid #000;padding:.6rem}
  .hero h1,.hero p{color:#000}
  section,article{border:1px solid #777;break-inside:avoid}
}
"""


def search_script(original_items):
    corpus = []
    for item in original_items:
        if item.get("status") != "available":
            continue
        corpus.append({
            "kind": "官方原文",
            "category": item.get("category", "官方原文"),
            "title": item["title"],
            "href": item["href"],
            "text": " ".join([item["title"], item.get("issuer", ""), item.get("category", ""), item.get("scope", "")]),
        })
    corpus_json = json.dumps(corpus, ensure_ascii=False)
    js = f'''/* Offline emergency manuals search & filter (zero network, works on http & file://) */
(function () {{
  "use strict";
  var CORPUS = {corpus_json};

  function norm(s) {{
    return String(s || "").toLowerCase().replace(/\\s+/g, " ").trim();
  }}

  function initIndexPage() {{
    var input = document.getElementById("manuals-search");
    var resultsBox = document.getElementById("manuals-search-results");
    var catButtons = Array.prototype.slice.call(document.querySelectorAll("[data-cat-filter]"));
    var cards = Array.prototype.slice.call(document.querySelectorAll("[data-manual-card]"));
    if (!input && !catButtons.length) return;

    var activeCat = "all";
    function applyFilter() {{
      var q = input ? norm(input.value) : "";
      var terms = q ? q.split(" ").filter(Boolean) : [];

      catButtons.forEach(function (btn) {{
        var val = btn.getAttribute("data-cat-filter");
        if (val === activeCat) btn.classList.add("active");
        else btn.classList.remove("active");
      }});

      cards.forEach(function (card) {{
        var cat = card.getAttribute("data-category") || "";
        var hay = norm(card.getAttribute("data-search-text") || card.textContent);
        var catOk = activeCat === "all" || cat === activeCat;
        var textOk = terms.every(function (t) {{ return hay.indexOf(t) !== -1; }});
        if (catOk && textOk) card.classList.remove("hidden");
        else card.classList.add("hidden");
      }});

      if (!resultsBox) return;
      while (resultsBox.firstChild) resultsBox.removeChild(resultsBox.firstChild);
      if (!terms.length) {{
        resultsBox.classList.add("hidden");
        return;
      }}
      var hits = CORPUS.filter(function (entry) {{
        if (activeCat !== "all" && entry.category !== activeCat) return false;
        var hay = norm(entry.text + " " + entry.title + " " + entry.category);
        return terms.every(function (t) {{ return hay.indexOf(t) !== -1; }});
      }}).slice(0, 24);

      resultsBox.classList.remove("hidden");
      var summary = document.createElement("p");
      summary.className = "meta";
      summary.textContent = hits.length
        ? "共命中 " + hits.length + " 条离线原文，点击即可打开。"
        : "未找到完全匹配“" + q + "”的条目，可试试“停电”“疏散”“一氧化碳”。";
      resultsBox.appendChild(summary);

      hits.forEach(function (entry) {{
        var row = document.createElement("div");
        row.className = "result-item";
        var link = document.createElement("a");
        link.href = entry.href;
        link.textContent = "[" + entry.kind + "] " + entry.title;
        var snippet = document.createElement("p");
        snippet.className = "meta";
        snippet.style.margin = ".2rem 0 0";
        var txt = entry.text || "";
        snippet.textContent = txt.length > 140 ? txt.slice(0, 140) + "…" : txt;
        row.appendChild(link);
        row.appendChild(snippet);
        resultsBox.appendChild(row);
      }});
    }}

    if (input) input.addEventListener("input", applyFilter);
    catButtons.forEach(function (btn) {{
      btn.addEventListener("click", function () {{
        activeCat = btn.getAttribute("data-cat-filter") || "all";
        applyFilter();
      }});
    }});
  }}

  document.addEventListener("DOMContentLoaded", initIndexPage);
}})();
'''
    return js.encode("utf-8")


def static_index(catalog):
    items = catalog["items"]
    available_items = [item for item in items if item["status"] == "available"]

    categories = []
    for entry in available_items:
        cat = entry.get("category")
        if cat and cat not in categories:
            categories.append(cat)
    cat_buttons = ['<button type="button" class="cat-btn active" data-cat-filter="all">全部资料</button>']
    for cat in categories:
        cat_buttons.append(
            f'<button type="button" class="cat-btn" data-cat-filter="{html.escape(cat, quote=True)}">{html.escape(cat)}</button>'
        )

    cards = []
    for item in available_items:
        heading = f'<a href="{html.escape(item["href"], quote=True)}">{html.escape(item["title"])} · 打开盘内原文</a>'
        details = f'{html.escape(item["issuer"])} · {html.escape(date_description(item))} · {html.escape(item.get("language", ""))}'
        source = html.escape(item["source_url"], quote=True)
        cat = item.get("category", "官方原文")
        search_txt = " ".join([item["title"], item["issuer"], cat, item["scope"]])
        cards.append(
            f'<section data-manual-card="1" data-category="{html.escape(cat, quote=True)}" '
            f'data-search-text="{html.escape(search_txt, quote=True)}">'
            f'<span class="pill">{html.escape(cat)}</span>'
            f'<h2>{heading}</h2><p class="badge">原文已保存到本地</p><p class="meta">{details}</p>'
            f'<p>{html.escape(item["scope"])}</p><p>许可记录 — {html.escape(item["license"])}</p>'
            f'<p><a href="{source}">官方来源（联网后手动打开）</a></p></section>'
        )

    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; base-uri 'none'; form-action 'none'">
<title>KE 应急原文库</title><style>{INDEX_STYLE}</style><body>
<nav class="top-nav"><a href="LICENSES_AND_SCOPE.html">许可与证据</a><a href="catalog.json">原文目录和摘要</a></nav>
<header class="hero">
  <h1>应急原文库</h1>
  <p>可直接打开 {len(available_items)} 份本地原文。请先核对地区、日期、计量单位及阅读对象。</p>
</header>
<div class="search-panel">
  <div class="search-row">
    <label for="manuals-search"><strong>查找标题、机构或适用范围</strong></label>
    <input id="manuals-search" type="search" placeholder="试试停电、疏散、一氧化碳…">
  </div>
  <div class="cat-bar" id="manuals-category-bar">{''.join(cat_buttons)}</div>
  <div class="results-box hidden" id="manuals-search-results"></div>
</div>
<aside class="notice">CDC 美版原件包含华氏温标和美制加仑。外部来源链接需要联网，盘内原文可离线查阅。收录不代表发布机构对 KE 的背书。</aside>
{''.join(cards)}
<section><h2>来源、许可与 SHA-256 证据</h2><p><a href="LICENSES_AND_SCOPE.html">查看许可、适用范围和归档证据</a> · <a href="catalog.json">查看资产清单与 SHA-256</a></p></section>
<script src="manuals-ui.js" defer></script>
</body></html>'''.encode("utf-8")


def full_license_page(evidence):
    links = "".join(f'<li><a href="{html.escape(item["href"], quote=True)}">{html.escape(item["id"])}</a> '
                    f'· {item["retrieved_at_utc"]} · SHA-256 <code>{item["sha256"]}</code></li>' for item in evidence["items"])
    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>KE 原文许可与范围</title><style>{STYLE}</style><body><nav><a href="index.html">返回目录</a></nav>
<h1>原文许可与适用范围</h1><section><h2>CDC 四份原 PDF</h2>
<p>馆藏逐件标示 Public Domain。CDC Stacks 版权政策允许公共领域资料复制与分发，并要求适当署名。
机构材料政策要求署名，并清晰说明资料使用不代表 CDC、HHS 或美国政府背书。原件保持完整。</p>
<p>来源 — 美国疾病控制与预防中心（CDC）及其食品、水源与环境疾病相关部门。原文官网可免费取得。
KE 的资料收录、链接及分发不代表 CDC、HHS 或美国政府对 KE、提供者、产品或服务的背书。</p>
<p>CDC 政策提示各司法辖区的版权规则可能不同。中国大陆实体盘及 ZIP 公开分发适用范围属于发布核对项。
当前试制收录依据与最终发布核对分别记录。</p></section>
<section><h2>法定法律与官方预案</h2><p>《中华人民共和国突发事件应对法（2024年修订）》及国务院办公厅国办函〔2022〕48号公文正文依《中华人民共和国著作权法》第五条第一项收录。
本地 HTML 删除原站活动资源与排版属性，逐字符校验正文文字。原始响应另以文本归档。</p></section>
<section><h2>新西兰 NEMA 两篇公众文字</h2><p>《必须疏散》与《列出需要的应急物品》按 CC BY 4.0 收录。原页未注明发布日期，目录分别记录实际获取日。
来源为 National Emergency Management Agency（NEMA）代表新西兰 Crown 发布的 Get Ready 网站简体中文正文，采用新西兰情境。
本地页面仅重新排版，保留原字、段落与步骤。许可原文及 CC BY 4.0 完整条款随证据归档。</p>
<p>官方命令行请求遇 Cloudflare 验证页后，正文经独立 Edge 浏览器正常加载后只读提取。快照为正文 DOM 语义片段，去除导航、版式、标志、影音及设计元素。
保留标题、段落、列表、步骤及关联文字，段落边缘的排版空白已整理。归档快照字符数和顺序指纹与浏览器提取值一致，成品正文再作逐字校验。</p></section>
<section><h2>環境部饮水文字与台湾情境</h2><p>《颱風豪雨後，水變黃、有味道？飲水安全先做好4件事》收录为原文，分类为「臺灣颱風豪雨前備水與災後自來水復供」。
原机关署名为「環境部」，地区为台湾，语言为繁体中文。发布日期2026-09-02，正文更新日留空，实际获取2026-11-10。站级页脚更新信息单独记于元数据。</p>
<p>正文沿原机关授权提供，KE仅汇编排版。标示「仅重排版式，正文未改」，完整保留四项正文、两条警示与原尾部标签。
通用应急净水仍为覆盖缺口。</p>
<p>正文与开放宣告以纯文字快照随包，新闻子站页脚至主站政策目录、再至开放宣告的原始锚点HTML以惰性文本归档。
声明原文的「不得再授權」及「僅得以原提供機關名義提供公眾使用」措辞完整保留。许可标示CC BY 4.0，KE的汇编排版与原机关正文分别标明。</p></section>
<section><h2>归档证据</h2>
<p>归档证据包括解除 HTTP 压缩后的原站 HTML 响应文本，以及 NEMA 官方浏览器正文 DOM 语义片段。各件 representation 字段标明获取和处理方式。
文本保存方式可避免执行原站脚本。证据清单同时记录实际获取时间、来源、字节数与摘要。</p>
<ul>{links}</ul><p><a href="evidence/manifest.json">证据清单</a></p></section></body></html>'''.encode("utf-8")


class LinkAudit(HTMLParser):
    def __init__(self, allowed_script_src=None):
        super().__init__()
        self.allowed_script_src = allowed_script_src
        self.links = []
        self.active = []

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "script":
            src = fields.get("src")
            if self.allowed_script_src and src == self.allowed_script_src and set(fields).issubset({"src", "defer"}):
                pass
            else:
                self.active.append(tag)
        elif tag in {"iframe", "object", "embed", "link", "img", "video", "audio"}:
            self.active.append(tag)
        if tag == "a" and "href" in fields:
            self.links.append(fields["href"])
        if any(key.startswith("on") for key in fields):
            self.active.append("event-handler")
        if tag == "meta" and fields.get("http-equiv", "").lower() == "refresh":
            self.active.append("meta-refresh")


PDF_ONLY_NOTICE = f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>KE 原文许可与范围</title><style>{STYLE}</style><body><nav><a href="index.html">返回目录</a></nav>
<h1>CDC 中文资料 · 四份 PDF</h1>
<p>来源为美国疾病控制与预防中心及其相关部门。馆藏记录中的 Public Domain 标示请按每件原文的官方来源复核。
本版未包含许可网页的离线快照，公开发行范围仍待审核。收录不代表 CDC、HHS 或美国政府对 KE 的认可。</p>
<p>以下两项需联网后打开。<a href="{CDC_POLICY}">馆藏版权说明</a> · <a href="{CDC_USE}">机构材料使用政策</a></p>
<p>各件原文件名、字节数、来源和 SHA-256 见<a href="catalog.json">原文清单</a>。</p></body></html>'''.encode("utf-8")


def check_plain(path, directory=False):
    """Refuse symlinks, junctions and special files before visiting a directory or reading a file."""
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(info.st_mode) or
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f"Unsupported path or link: {path}")


def read_pinned(root, item):
    # All hrefs are constants in this module, never values read from the old drive.
    path = root / item["href"]
    check_plain(path.parent, directory=True)
    check_plain(path)
    if path.stat().st_size != item["bytes"]:
        raise ValueError(f"Unexpected source size: {path}")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != item["sha256"]:
        raise ValueError(f"Unexpected source hash: {path}")
    return data


def read_originals(root, pdf_only):
    check_plain(root, directory=True)
    return {item["href"]: read_pinned(root, item)
            for item in (PDFS if pdf_only else PDFS + EVIDENCE)}


def _pdf_item(pdf, proof):
    return {**pdf, "status": "available", "license": "Public Domain (CDC Stacks item record)",
            "license_url": CDC_POLICY, "use_policy_url": CDC_USE, "license_evidence": proof,
            "distribution_review": "pending"}


def pdf_only_templates():
    """Render the future PDF-only edition's pages, without obtaining or verifying any originals."""
    return _catalog_pages([_pdf_item(pdf, []) for pdf in PDFS], True)


def render(files, pdf_only):
    """Build a closed set of outputs in memory, including a fresh, approved-only search index."""
    items = []
    for pdf in PDFS:
        if not files[pdf["href"]].startswith(b"%PDF-"):
            raise ValueError(f"Invalid PDF header: {pdf['id']}")
        proof = [] if pdf_only else [
            f"evidence/{pdf['id']}-record.source.txt",
            "evidence/cdc-content-copyright.source.txt", "evidence/cdc-agency-materials.source.txt",
        ]
        if proof and b"Public Domain" not in files[proof[0]]:
            raise ValueError(f"Missing CDC rights metadata: {pdf['id']}")
        items.append(_pdf_item(pdf, proof))
    if not pdf_only:
        evidence = {"schema": 1, "items": EVIDENCE}
        files["evidence/manifest.json"] = encode_json(evidence)
        items.append(government_original(files, evidence))
        items.append(emergency_law_original(files, evidence))
        items.extend(text_originals(files, evidence))
        files["LICENSES_AND_SCOPE.html"] = full_license_page(evidence)
    pages, catalog = _catalog_pages(items, pdf_only)
    files.update(pages)
    return catalog


def _catalog_pages(items, pdf_only):
    files = {"LICENSES_AND_SCOPE.html": PDF_ONLY_NOTICE} if pdf_only else {}
    script = search_script(items)
    files["manuals-ui.js"] = script
    catalog = {
        "schema": 1, "release_stage": "originals-v2",
        "profile": "pdf-only" if pdf_only else "archived-originals",
        "distribution_status": "pending",
        "ui_script": {"href": "manuals-ui.js", "bytes": len(script),
                      "sha256": hashlib.sha256(script).hexdigest()},
        "items": items + PENDING,
    }
    files["catalog.json"] = encode_json(catalog)
    files["index.html"] = static_index(catalog)
    return files, catalog


def audit_links(root, files):
    for name, data in files.items():
        if not name.endswith(".html"):
            continue
        markup = data.decode("utf-8")
        audit = LinkAudit(allowed_script_src="manuals-ui.js" if name == "index.html" else None)
        audit.feed(markup)
        audit.close()
        if audit.active or "url(" in markup.lower() or "@import" in markup.lower():
            raise ValueError(f"Offline page contains an active resource: {name}")
        for href in audit.links:
            parsed = urlsplit(href)
            if parsed.scheme == "https" and parsed.netloc:
                continue
            link = unquote(parsed.path)
            if parsed.scheme or parsed.netloc or link.startswith("/") or "\\" in link:
                raise ValueError(f"Invalid offline link: {href}")
            if link:
                target = ((root / name).parent / link).resolve().relative_to(root.resolve())
                if target.as_posix() not in files:
                    raise ValueError(f"Missing offline link: {name} -> {href}")


def verify_existing(destination):
    """Validate an existing manuals folder without writing, running scripts or accessing the network.

    Return the regenerated catalogue. Convert filesystem failures to ValueError for assemblers.
    """
    root = Path(destination)
    try:
        check_plain(root, directory=True)
        directories = {"originals"}
        present = {p.name for p in root.iterdir()}
        if "evidence" in present:
            directories.add("evidence")
        expected = directories | {"catalog.json", "manuals-ui.js", "index.html", "LICENSES_AND_SCOPE.html"}
        if present != expected:
            raise ValueError(f"Legacy or unexpected manuals tree at {root}. Rebuild into a new directory.")
        files = read_originals(root, pdf_only="evidence" not in directories)
        catalog = render(files, pdf_only="evidence" not in directories)
        for directory in directories:
            names = {f"{directory}/{p.name}" for p in (root / directory).iterdir()}
            wanted = {name for name in files if name.startswith(directory + "/")}
            if names != wanted:
                raise ValueError(f"Unexpected, legacy or missing originals in {directory}")
        for name, data in files.items():
            path = root / name
            check_plain(path)
            if path.stat().st_size != len(data) or path.read_bytes() != data:
                raise ValueError(f"Manual output differs from deterministic build: {name}")
        audit_links(root, files)
        return catalog
    except OSError as error:
        raise ValueError(f"Cannot verify manuals at {root}: {error}") from error


def verify_offline(destination):
    catalog = verify_existing(destination)
    count = sum(item["status"] == "available" for item in catalog["items"])
    print(f"Manuals verified: {count} originals ({catalog['profile']}).")
    return catalog


def get_pdfs(cache, staging, scratch):
    """Reuse the project downloader, and never execute a downloader from an imported drive."""
    spec = importlib.util.spec_from_file_location("ke_prepare", ROOT / "prepare-ke.py")
    prepare = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(prepare)
    curl = shutil.which("curl.exe") or shutil.which("curl")
    payload = {}
    with prepare.prepare_locks(scratch, cache, staging):
        for pdf in PDFS:
            cached = cache / (pdf["sha256"] + ".asset")
            if not curl and not cached.is_file():
                raise OSError("Downloading missing PDFs requires curl.")
            path = prepare.cached_asset(pdf, cache, staging, curl)
            payload[pdf["href"]] = path.read_bytes()
    return payload


def build(destination, *, source=None, pdf_only=False, cache=None, staging=None):
    """Only publish a verified, new directory. Existing archives are read-only migration inputs."""
    destination = Path(destination).absolute()
    if destination.exists() or destination.is_symlink():
        raise ValueError(f"Output already exists. Choose a new directory: {destination}")
    if not pdf_only and source is None:
        raise ValueError("Supply --source for archived snapshots, or select --pdf-only explicitly.")
    paths = [destination.resolve()]
    if source is not None:
        source = Path(source).absolute()
        paths.append(source.resolve())
    else:
        if cache is None or staging is None:
            raise ValueError("Supply dedicated cache and staging directories for downloads.")
        cache, staging = Path(cache).resolve(), Path(staging).resolve()
        paths.extend([cache, staging])
    for i, path in enumerate(paths):
        if path == Path(path.anchor) or any(
            path.is_relative_to(other) or other.is_relative_to(path) for other in paths[i + 1:]
        ):
            raise ValueError("Use separate, dedicated source, output, cache and staging directories.")

    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".ke-manuals-", dir=destination.parent) as temporary:
        scratch = Path(temporary)
        files = (read_originals(source, pdf_only) if source is not None
                 else get_pdfs(cache, staging, scratch))
        render(files, pdf_only)
        candidate = scratch / "manuals"
        for name, data in files.items():
            target = candidate / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        catalog = verify_existing(candidate)
        if destination.exists() or destination.is_symlink():
            raise ValueError("Destination appeared during the build. Original directory retained.")
        candidate.rename(destination)
    return catalog


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", type=Path, default=ROOT / "package" / "resources" / "manuals",
                        help="New directory for builds, existing directory for --verify.")
    parser.add_argument("--source", type=Path, help="Existing archived manuals with pinned PDFs and snapshots.")
    parser.add_argument("--pdf-only", action="store_true", help="Build just the four pinned CDC PDFs.")
    parser.add_argument("--asset-store", type=Path, default=ROOT / ".ke" / "assets")
    parser.add_argument("--staging", type=Path, default=ROOT / ".ke" / "staging" / "manuals")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true", help="Print machine-readable inputs without downloading.")
    mode.add_argument("--verify", action="store_true", help="Verify existing output without downloading.")
    args = parser.parse_args()
    if args.plan:
        # ASCII-escaped JSON also works with legacy Windows console code pages.
        print(json.dumps({"schema": 1, "download": PDFS,
                          "snapshot_required": [] if args.pdf_only else EVIDENCE}, indent=2))
        return
    if args.verify:
        verify_offline(args.destination)
        return
    catalog = build(args.destination, source=args.source, pdf_only=args.pdf_only,
                    cache=args.asset_store, staging=args.staging)
    print(f"Built and verified {catalog['profile']} at {args.destination}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as error:
        print(f"Manuals preparation failed. {error}", file=sys.stderr)
        raise SystemExit(1)
