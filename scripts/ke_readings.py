"""Make a detached optional reading list and bind verified PDFs to its local page index."""
import argparse
from contextlib import redirect_stdout
from hashlib import sha256
from html import escape
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import sys
from zipfile import ZipFile, ZipInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
try:
    import ke_catalog as catalog
    import ke_integrity as fs
    from ke_practice import checksums, mit_notice, pdf_opener
finally:
    sys.path.pop(0)

PIN = "3a76b8b7a0be392b15794e2a68f190d0582908d07d0d99a365b7881b3014d7cb"
SOURCES = {"box": "mathseed.ntue.edu.tw", "cup": "www.edb.gov.hk", "bike": "documents.cdn.ifixit.com"}
LOCK = "readings.json"
SCRIPT_NAMES = ("ke_readings.py", "ke_catalog.py", "ke_practice.py", "ke_integrity.py")
require = catalog.require


def packaging():
    """Only named files can enter the recipe ZIP. Personal books and cache are out of scope."""
    paths = {n: HERE / n for n in SCRIPT_NAMES}
    paths.update({LOCK: HERE.parent / "catalog" / LOCK, "AGENTS.md": HERE.parent / "docs/READINGS.md"})
    require(HERE.name == "scripts" and not (HERE / LOCK).exists(), "Package from a clean source checkout.")
    data = {"LICENSE-MIT.txt": mit_notice()}
    for n, path in paths.items():
        src = fs._checked(path)
        require(0 < src.stat().st_size < 400_000, "Unexpected input length")
        data[n] = src.read_bytes().replace(b"\r\n", b"\n")
    parse(data[LOCK])
    data["SHA256SUMS"] = checksums(data)
    buf = BytesIO()
    with ZipFile(buf, "w") as z:
        for name, payload in sorted(data.items()):
            row = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            row.create_system, row.external_attr = 3, 0o100644 << 16
            z.writestr(row, payload)
    return buf.getvalue()


def read_list():
    if (HERE / LOCK).exists():
        files = {}
        for name in (*SCRIPT_NAMES, LOCK, "AGENTS.md", "LICENSE-MIT.txt", "SHA256SUMS"):
            src = fs._checked(HERE / name)
            require(0 < src.stat().st_size < 400_000, "Unexpected kit input")
            files[name] = src.read_bytes()
        require(files.pop("SHA256SUMS") == checksums(files), "The reading kit changed. Restore your trusted copy.")
        return parse(files[LOCK])
    require(HERE.name == "scripts", "Missing local reading list.")
    return parse(fs._checked(HERE.parent / "catalog" / LOCK).read_bytes().replace(b"\r\n", b"\n"))


def parse(data):
    require(sha256(data).hexdigest() == PIN, "Unknown reading list")
    doc = json.loads(data, object_pairs_hook=catalog.pairs)
    require(doc["schema"] == 1 and doc["distribution"] == "blocked" and
            [r["id"] for r in doc["sources"]] == list(SOURCES), "Review sources and distribution status.")
    for r in doc["sources"]:
        key = r["id"]
        catalog.check_record(r)
        url = catalog.https(r["url"])
        require(re.fullmatch("[a-z][a-z0-9-]{0,24}", key) and
                url.hostname == SOURCES[key] and r["url"] == f"https://{url.hostname}{url.path}" and
                re.fullmatch(r"/(?:[a-zA-Z0-9_./()~-]|%[0-9A-F]{2})+\.pdf", url.path, re.I) and
                not {"", ".", ".."}.intersection(url.path[1:].split("/")), "Review PDF URL.")
        require(catalog.digest(r) == "sha256" and r["bytes"] <= 15_000_000, "Unexpected reading size.")
        require(type(r["pages"]) is int and 0 < r["pages"] < 1000 and r["index"], "Missing page count")
        for p, title in r["index"]:
            require(type(p) is int and 1 <= p <= r["pages"] and title.strip(), "Page out of range")
        require(("notice" in r) == (key == "cup"), "The notice must accompany the teaching guide.")
        if "notice" in r:
            notice = r["notice"]
            catalog.check_record(notice)
            require(notice["url"] == r["rights_url"] == "https://www.edb.gov.hk/tc/important-notices/index.html"
                    and notice["id"] == "cup-notice" and notice["bytes"] < 500_000, "Unexpected notice")
        for link in ("source", "rights_url"):
            catalog.https(r[link])
    return doc["sources"]


def payloads(rows):
    # A changing copyright notice must fail before the associated PDF is fetched.
    for r in rows:
        if "notice" in r:
            yield dict(r["notice"], seed="cup-notice.html.txt", kind="download")
        yield dict(kind="download", seed=r["id"]+".pdf",
                   **{k: r[k] for k in ("id", "url", "bytes", "sha256")})


def selection(rows):
    items = list(payloads(rows))
    require(len(set(r["sha256"] for r in items)) == len(items) > 0, "Select distinct items")
    return {"readings": {"inputs": items}}


def folder(path):
    try:
        return fs._checked(path, directory=True)
    except FileNotFoundError:
        return fs._checked(path, new=True)


def write(path, data):
    with fs._checked(path, new=True).open("xb") as f:
        require(f.write(data) == len(data), "Short write")
        f.flush()
        os.fsync(f.fileno())
    result = dict(bytes=len(data), sha256=sha256(data).hexdigest())
    catalog.verify_file(path, result)
    return result


def originals(rows, cache):
    for original in payloads(rows):
        fs._checked(cache / catalog.cache_name(original))
    for item in rows:
        p = cache / catalog.cache_name(item)
        fs._checked(p)
        with p.open("rb") as f:
            require(f.read(5) == b"%PDF-", "Missing PDF header")
    catalog.verify_cache(selection(rows), cache)


def contents(rows):
    text, page = render(rows)
    files = {"index.html": page.encode("utf8"), "KE.txt": text.encode("utf-8-sig"),
             "sources.json": (json.dumps(rows, ensure_ascii=False, indent=2)+"\n").encode("utf-8")}
    pins = checksums(files) + "".join(f'{r["sha256"]}  {r["seed"]}\n' for r in payloads(rows)).encode("ascii")
    return {**files, "SHA256SUMS": pins}


def inspect(rows, dest):
    root = fs._checked(dest, directory=True)
    data = contents(rows)
    require({x.name for x in root.iterdir()} == set(data) | {r["seed"] for r in payloads(rows)},
            "Unexpected or missing files. Check the selected IDs.")
    for name, raw in data.items():
        catalog.verify_file(fs._checked(root/name), dict(bytes=len(raw), sha256=sha256(raw).hexdigest()))
    artifacts = list(payloads(rows))
    for r in artifacts:
        catalog.verify_file(fs._checked(root / r["seed"]), r)
    return dict(files=len(artifacts)+len(data),
                bytes=sum(len(v) for v in data.values())+sum(r["bytes"] for r in artifacts),
                sha256sums=sha256(data["SHA256SUMS"]).hexdigest())


def assemble(rows, cache, dest):
    dest = fs._checked(dest, new=True)
    cache = fs._checked(cache, directory=True)
    fs._separate(cache, dest)
    originals(rows, cache)
    data = contents(rows)
    need = sum(len(v) for v in data.values()) + sum(r["bytes"] for r in payloads(rows))
    require(shutil.disk_usage(dest.parent).free >= need+1_048_576, "Insufficient destination space")
    dest.mkdir()
    catalog.seed(selection(rows), cache, dest)
    for name, payload in data.items():
        write(dest / name, payload)
    return inspect(rows, dest)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("mode", choices=("pack", "plan", "fetch", "assemble", "check"))
    p.add_argument("--cache", type=Path)
    p.add_argument("--out", type=Path)
    p.add_argument("--id", nargs="+", choices=list(SOURCES))
    p.add_argument("--budget-bytes", type=int)
    args = p.parse_args(argv)
    if ((args.mode == "fetch") != (args.budget_bytes is not None)
            or (args.mode in {"pack", "assemble", "check"}) != (args.out is not None)
            or (args.mode in {"pack", "check"} and args.cache)
            or (args.id and (args.mode == "pack" or len(set(args.id)) != len(args.id)))):
        p.error("Check mode, output, cache, budget or repeated ID.")
    try:
        if args.mode == "pack":
            require(args.out.suffix.lower() == ".zip", "Choose a new ZIP")
            print(json.dumps(write(fs._checked(args.out, new=True), packaging())))
            return
        rows = [r for r in read_list() if not args.id or r["id"] in args.id]
        report = dict(mode=args.mode, selected=[r["id"] for r in rows])
        if args.mode == "check":
            report.update(inspect(rows, args.out))
        else:
            cache = folder(args.cache or Path.cwd() / "reading-cache")
            downloads = list(payloads(rows))
            for r in downloads:
                for suffix in (".asset", ".part"):
                    entry = cache / (r["sha256"] + suffix)
                    if os.path.lexists(entry):
                        fs._checked(entry)
            if args.mode == "plan":
                report["remaining_bytes"] = sum(catalog.remaining(cache/catalog.cache_name(r), r) for r in downloads)
                report["downloads"] = [dict(r, cache=catalog.cache_name(r)) for r in downloads]
            elif args.mode == "fetch":
                opener = pdf_opener(catalog)
                opener.addheaders = [("User-Agent", "KnowledgeEmber/0.3 (personal offline reading; source verification)"),
                                     ("Accept", "text/html,application/pdf")]
                with redirect_stdout(sys.stderr):
                    report["fetched_bytes"] = catalog.fetch(selection(rows), cache, args.budget_bytes, opener)
                originals(rows, cache)
            else:
                report.update(assemble(rows, cache, args.out))
        print(json.dumps(report, sort_keys=True))
    except (ValueError, OSError, KeyError, TypeError) as error:
        p.error(str(error))


STYLE = """
*{box-sizing:border-box}
html{color-scheme:light}
body{max-width:930px;margin:auto;background:#f9f7f0;color:#1e3732;padding:4vw 24px;
 font:16px/1.7 system-ui,'Microsoft YaHei',sans-serif}
h1,h2,h3,p{margin:0}
header,footer{padding:12px 0}
header{border-bottom:3px solid #155045}
header b,.num{color:#aa431c;letter-spacing:.08em;font:700 .9rem/1.6 system-ui}
h1{font-size:clamp(24px,4.4vw,34px);line-height:1.28;margin:10px 0}
h2{font-size:1.3rem;line-height:1.4;margin:.18rem 0}
h3{font-size:1rem}
aside{padding:.6rem 0 0}
article{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.16fr);gap:1.5rem;
 padding:1.4rem 0;border-bottom:1px solid #9aafa8}
.activity{padding:1rem 1.2rem;background:white;border:1px solid #d3ded7}
a{color:#075d52;font-weight:600;text-underline-offset:3px}
nav a{display:inline-block;padding:.12em 0;margin:0 .78em .2em 0}
.meta,small,footer{font-size:.925rem;line-height:1.6;color:#445c55}
nav{margin:.55em 0}
label{font-weight:bold;cursor:pointer;padding:.6rem 0;color:#075d52}
input{accent-color:#075d52;width:1.08rem;height:1.08rem;margin:1rem .45rem 0 0;vertical-align:-.15rem}
.answer{display:none;background:#e4f2e8;padding:.7rem;margin-top:.6rem}
input:checked~.answer{display:block}
small{display:block;margin-top:7px}
footer{padding-top:1.2rem}
@media(max-width:670px){article{grid-template-columns:minmax(0,1fr);gap:1rem}
 body{padding:14px 16px}nav a{padding:.34em .15em}h2{font-size:1.2rem}}
@page{size:A4 portrait;margin:13mm}
@media print{
 body{background:white;padding:0;font:10.7pt/1.5 'Microsoft YaHei',sans-serif;color:#13221f}
 header,footer{padding:0 0 2mm}header b,.num{font-size:8.5pt}
 h1{font-size:17pt;margin:1.5mm 0}h2{font-size:12.5pt}h3{font-size:10pt}
 article{padding:5mm 0;gap:6mm;break-inside:avoid}
 .activity{border:0;border-left:.2mm solid #aabaa9;padding:0 0 0 4mm}
 .meta,small,footer{font-size:9.5pt;color:#253b36}
 small{margin-top:1mm}footer{padding-top:3mm}
 nav{margin:1mm 0}nav a{text-decoration:none;color:#155045}
 .answer{display:block;background:none;margin:2mm 0;padding:2mm 0 0;border-top:.2mm solid #aabaa9}
 input,label,.screen{display:none}
}
"""


def render(rows):
    articles = []
    title = "看图、动手，再核一遍"
    subtitle = "电子页从封面算起。先抄下问题，两人分别试答，再看核对方法。"
    foot = "原件未经改写。出处和权限见 sources.json。请将笔记另存。"
    lines = ["智识火种 · 补充阅读", title, subtitle, ""]
    for seq, row in enumerate(rows, 1):
        r = {k: escape(v) for k, v in row.items() if isinstance(v, str)}
        name = row["id"] + ".pdf"
        item = f'{seq:02}　{name}　{r["language"]}　{row["pages"]} 页'
        pages = "　".join(f'P{p} {desc}' for p, desc in row["index"])
        jumps = "".join(f'<a href="{name}#page={p}">{escape(desc)} · {p}</a>' for p, desc in row["index"])
        info = f'{row["by"]} · {row["date"]}'
        notice = "　公告保存在 cup-notice.html.txt。" if "notice" in row else ""
        lines.extend([item, row["title"], row["name"], info, pages, row["note"], "练习　"+row["task"],
                      "核对　"+row["solution"], row["rights"] + notice, ""])
        articles.append(f"""<article>
<section>
<div class="num">{item}</div>
<h2>{r["title"]}</h2>
<p class="meta">{escape(info)}</p>
<nav aria-label="{r['title']}页码">{jumps}</nav>
<p>{r["note"]}</p>
</section>
<section class="activity">
<h3>两人练习</h3>
<p>{r["task"]}</p>
<input type="checkbox" id="reveal-{seq}"><label for="reveal-{seq}">显示核对方法</label>
<p class="answer"><b>核对　</b>{r["solution"]}</p>
<small>{r["rights"]}{notice}</small>
</section>
</article>""")
    page = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{title} · 智识火种</title>
<style>{STYLE}</style>
</head>
<body>
<header><b>智识火种　/　补充阅读　 ·　2026.12.15</b><h1>{title}</h1><p>{subtitle}</p>
<p class="screen">点标题下的页码打开原件。阅读器未跳页时，手动输入页码。打印会同时显示答案。</p></header>
<main>{"".join(articles)}</main>
<footer>{foot} <span class="screen">也可打开<a href="KE.txt">纯文本</a>。查看<a href="sources.json">原件目录</a>。</span></footer>
</body>
</html>
"""
    return "\n".join(lines + [foot, ""]), page


if __name__ == "__main__":
    main()
