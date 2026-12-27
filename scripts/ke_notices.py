"""Verify only a pinned KE edition's THIRD-PARTY.md and its declared local attachments."""
import argparse
from hashlib import sha256
from html import escape
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import quote

if __package__:
    from . import ke_integrity as fs
else:
    sys.path.insert(0, str(Path(__file__).absolute().parent))
    try:
        import ke_integrity as fs
    finally:
        sys.path.pop(0)


INDEX = "THIRD-PARTY.md"
LEGACY_PIN = "5bec97a727a93ada89871bd6e21460e678f5fbf75619ae272931f7fbbeaca46e"
PIN = "2edff83ffb8bcdd1e6638f7a97ed441c13f28b9d7ba28c793c74f22ebea48724"
LICENSE_PIN = "3e8d9fec7313ad85418e0a352a4f438f49c3dd8770809c91916a92737603672e"
LIMIT = 128 * 1024
LINK = re.compile(r"\[([^\[\]\r\n]+)\]\(([a-zA-Z0-9_.+/\-]+)\)")
TEXT = {".md", ".txt", ".json"}
# Inventory hints only. Do not infer that an installed engine works just because its license exists.
MARKERS = {
    "机构原文目录": ("resources/manuals/catalog.json",),
    "浙江底图": ("resources/maps/zhejiang.pmtiles",),
    "识字脚本及中英文字库": ("resources/ocr/vendor/tesseract.min.js",
                       "resources/ocr/lang/chi_sim.traineddata.gz", "resources/ocr/lang/eng.traineddata.gz"),
    "本地网页服务": ("runtimes/windows-x64-ke-web/ke-web.exe",),
    "中文百科及阅读程序": ("resources/wiki/wikipedia_zh_all_maxi_2026-08.zim", "runtimes/windows-x64-kiwix/kiwix-serve.exe"),
    "语音程序及权重": ("runtimes/windows-x64-whisper/whisper-cli.exe", "models/ggml-small.bin"),
    "编程程序": ("runtimes/windows-x64-codex/codex.exe",),
    "1.7B 权重": ("models/spark-1.7b.gguf",),
    "4B 权重": ("models/spark-4b.gguf",),
    "9B 权重": ("models/qwen-9b.gguf",),
    "27B 权重": ("models/qwen-27b.gguf",),
    "35B 三片权重": tuple(f"models/qwen4-35b-a3b/Qwen4-35B-A3B-Q4_K_M-0000{i}-of-00003.gguf"
                         for i in range(1, 4)),
}
CURRENT_MARKERS = {
    "机构原文目录": ("resources/manuals/catalog.json",),
    "区域地图收据": ("resources/maps/region-manifest.json",),
    "五类宿主收据": ("runtimes/windows-x64-ke-web/ke-publish-manifest.json",
                  "resources/ocr/manifest.json", "resources/vendor/map-ui-manifest.json",
                  "resources/glyphs/glyph-manifest.json", "kiwix-manifest.json"),
    "Qwen4 35B 双分片": tuple(f"models/addon-35b/Qwen4-35B-A3B-UD-Q4_K_M-0000{i}-of-00002.gguf"
                           for i in (1, 2)),
}


def declared(entries, markers=MARKERS):
    states = {"all_listed": [], "some_listed": [], "none_listed": []}
    for label, paths in markers.items():
        count = sum(path in entries for path in paths)
        key = "all_listed" if count == len(paths) else "some_listed" if count else "none_listed"
        states[key].append(label)
    return states


def require(ok, message):
    if not ok:
        raise ValueError(message)


def references(data):
    # Parse local paths in these two reviewed editions only. Never follow external URLs.
    digest = sha256(data).hexdigest()
    require(digest in (PIN, LEGACY_PIN), "Unrecognized notices index")
    text = data.decode("utf8")
    result = {}
    group = ""
    for line in text.splitlines():
        if line.startswith("## "):
            group = line[3:]
        for label, path in LINK.findall(line):
            fs._key(path)
            require(group and path != INDEX, "Unknown reference group")
            row = result.setdefault(path, dict(group=group, path=path, labels=[]))
            require(row["group"] == group, "Unexpected cross-reference")
            row["labels"].append(label)
    if digest == PIN:
        require(list(result) == ["LICENSE"] and result["LICENSE"]["labels"] == ["LICENSE"]
                and text.count("](") == 8 and text.count("](https://") == 7, "Check the reference inventory")
    else:
        require(len(result) == 97 and sum(len(r["labels"]) for r in result.values()) == 98
                and text.count("](") == 98, "Check the reference inventory")
    return result


def audit(root, manifest, pin):
    root = fs._checked(root, directory=True)
    manifest = fs._checked(manifest)
    fs._separate(root, manifest)
    files, meta = fs._load(manifest, pin)
    entries = {row["path"]: row for row in files}
    index = entries.get(INDEX)
    require(index and index["sha256"] in (PIN, LEGACY_PIN) and 0 < index["bytes"] <= LIMIT,
            "No matching notices index in inventory")
    require(fs._check_file(root, index) is None, "Index does not match inventory")
    with fs._checked(root / INDEX).open("rb") as stream:
        data = stream.read(LIMIT+1)
    require(sha256(data).hexdigest() == index["sha256"], "Index changed during verification")
    records = references(data)
    current = index["sha256"] == PIN
    normalized = {fs._key(k): k for k in entries}
    checked_bytes = 0
    for key, ref in records.items():
        require(normalized.get(fs._key(key), key) == key, "Different spelling in inventory: " + key)
        entry = entries.get(key)
        if current and key == "LICENSE":
            require(entry and entry["sha256"] == LICENSE_PIN, "Missing or unrecognized root LICENSE")
        if entry is None:
            ref["status"] = "not_listed"
            continue
        require(fs._check_file(root, entry) is None, "Listed attachment failed verification: " + key)
        ref.update(status="verified", bytes=entry["bytes"], sha256=entry["sha256"])
        checked_bytes += entry["bytes"]
    checked = [r for r in records.values() if r["status"] == "verified"]
    return dict(schema="ke-notices-v1", scope="index_and_listed_links_only",
                distribution_status="distribution_blocked", index_sha256=index["sha256"],
                manifest_sha256=meta["manifest_sha256"], inventory_files=meta["files"],
                inventory_markers=declared(entries, CURRENT_MARKERS if current else MARKERS),
                total_links=sum(len(r["labels"]) for r in records.values()),
                checked_links=sum(len(r["labels"]) for r in checked),
                checked_attachments=len(checked), checked_attachment_bytes=checked_bytes,
                not_listed=len(records)-len(checked), references=list(records.values()))


STYLE = """
*{box-sizing:border-box}
body{max-width:870px;margin:auto;padding:1.5rem 1.2rem 2rem;font:16px/1.6 system-ui,'Microsoft YaHei',sans-serif;color:#193733;background:#fbfaf4}
header{display:flex;justify-content:space-between;flex-wrap:wrap;gap:.25em 1em;border-bottom:2px solid #19584a;padding:.5em 0}
h1{font-size:clamp(1.5rem,4vw,2.25rem);line-height:1.28;margin:1.25em 0 .4em}
h2{margin:1.7em 0 .45em;font-size:1.08rem}
p{margin:.5em 0}ul{list-style:none;margin:0;padding:0}
li{border-top:1px solid #a9bcb1;padding:.52rem 0;break-inside:avoid}
a{color:#07564e;font-weight:600;text-underline-offset:.2em}
a:focus-visible,summary:focus-visible{outline:3px solid #b95720;outline-offset:3px}
code,small{font-size:.89rem;line-height:1.5;color:#415d56}
code{overflow-wrap:anywhere;font-family:Consolas,monospace;display:block}
strong{color:#145c4c}
small{margin-left:1em;white-space:nowrap}
aside{border-left:4px solid #b15321;margin:1.1rem 0;padding:0 .85rem}
details{margin:1.6em 0}summary{color:#783306;font-weight:600}
footer{border-top:1px solid #506b64;padding-top:.5rem;font-size:.91em}
h2{break-after:avoid}
@media print{body{background:white;font-size:10pt;padding:0}code,small{font-size:8.7pt}li{padding:.22rem 0}h2{margin-top:1rem}details{display:none}}
@page{size:A4;margin:14mm}
"""


def html(folder, doc):
    def link(path, title):
        # Keep archives, code and active HTML as plain locators. Do not launch any files.
        if path == "LICENSE" or Path(path).suffix.lower() in TEXT:
            return f'<a href="{quote(folder, safe="")}/{quote(path)}">{escape(title)}</a>'
        return f'<b>{escape(title)}</b>'

    def rows(verified):
        result = []
        group = ""
        for row in doc["references"]:
            if (row["status"] == "verified") != verified:
                continue
            if row["group"] != group:
                if group:
                    result.append("</ul>")
                group = row["group"]
                result.append(f"<h2>{escape(group)}</h2><ul>")
            label = " · ".join(row["labels"])
            item = link(row["path"], label) if verified else escape(label)
            size = f'<small>{row["bytes"]:,} 字节</small>' if verified else ""
            result.append(f'<li>{item}{size}<code>{escape(row["path"])}</code></li>')
        if group:
            result.append("</ul>")
        return "\n".join(result)

    markers = doc["inventory_markers"]
    observed = "、".join(markers["all_listed"]) or "无"
    omitted = "、".join(markers["none_listed"])
    partial = "、".join(markers["some_listed"])
    hint = f"<p>清单列有　{observed}</p>"
    if partial:
        hint += f"<p>只列出部分文件　{partial}</p>"
    if omitted:
        hint += f"<p>清单未列　{omitted}</p>"
    extra = ""
    if doc["not_listed"]:
        extra = (f'<details><summary>总索引另有 {doc["not_listed"]} 件未列入本版清单</summary>'
                 '<p>这些路径只供对照。未检查磁盘上是否有同名文件。部分组件按需安装。</p>'
                 + rows(False) + "</details>")
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>智识火种 · 随盘附件</title>
<style>{STYLE}</style>
</head>
<body>
<header><strong>智识火种　/　随盘附件</strong>{link(INDEX, '查看原始总索引')}</header>
<main>
<h1>本版核对了 {doc["checked_attachments"]} 件附件</h1>
<p>总索引有 {doc["total_links"]} 处本地引用，指向 {len(doc["references"])} 件不同文件。其中 {doc["checked_links"]} 处指向本版清单中已核对的附件。</p>
<aside>{hint}
<p>上面只查清单中的指定文件名。附有许可或界面，不能说明已有数据、程序或运行条件。此页只复验索引和对应附件，不能替代整盘校验或许可复核。</p></aside>
<p>路径从 <bdi>{escape(folder)}</bdi> 目录起算。下划线可打开文本，其他文件只标位置。保留原始声明，不要运行附件中的脚本。</p>
{rows(True)}
{extra}
</main>
<footer>依据的盘外分块清单 SHA-256<code>{doc["manifest_sha256"]}</code></footer>
</body>
</html>
""".encode("utf8")


def run(root, manifest, pin, out=None):
    folder = fs._checked(root, directory=True)
    if out is not None:
        path = fs._checked(out, new=True)
        require(path.parent == folder.parent and path.suffix.lower() == ".html",
                "Create a new HTML file beside the edition folder")
        require(all(c.isprintable() for c in folder.name), "Use a printable edition folder name")
    doc = audit(folder, manifest, pin)
    if out is not None:
        raw = html(folder.name, doc)
        with path.open("xb") as stream:
            require(stream.write(raw) == len(raw), "Short write")
            stream.flush()
            os.fsync(stream.fileno())
        require(fs._checked(path).read_bytes() == raw, "Notice page differs after writing")
        doc["html_sha256"] = sha256(raw).hexdigest()
    return doc


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--sha256", required=True, help="Trusted independent digest of the chunk inventory")
    parser.add_argument("--out", type=Path, help="New HTML beside the edition folder. Includes its name.")
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.root, args.manifest, args.sha256, args.out), indent=2))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
