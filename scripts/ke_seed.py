"""Export a seed from the pinned direct ZIP or reconstruct its templates from trusted sources."""

import argparse
from hashlib import sha256
import importlib.util
import io
import json
from pathlib import Path
import sys
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile

HERE = Path(__file__).absolute().parent
if __package__:
    from . import ke_sow as sow
else:
    sys.path.insert(0, str(HERE))
    try:
        import ke_sow as sow
    finally:
        sys.path.pop(0)


SEED_LIMIT = 350_000

GUIDE = """# 智识火种 · 静态直取版复原种子

先比对你从可信渠道另存的种子 ZIP SHA-256。只有整包摘要一致且来源可信时才解压和运行脚本。
解压到全新空目录 seed，保持其内容不变。包内 SHA256SUMS 只用于发现变化，不能证明来源。
不需要 Git、仓库权限、模型或账号。电脑需要 Python 3.10 以上的标准库。按下列顺序串行运行。

在 **seed 的上一级目录** 打开终端。每步先检查退出码，为 0 再读取 JSON，否则停止。

~~~text
python -I -B seed/ke_sow.py plan --cache assets
python -I -B seed/ke_sow.py fetch --cache assets --budget-bytes 37903022
python -I -B seed/ke_sow.py verify --cache assets
python -I -B seed/ke_sow.py build --cache assets --out KE-v0.3-static-direct.zip
~~~

1. plan 只读。先确认十件公开 PDF 的来源、用途、授权、remaining_bytes 和可用空间。
   缓存和输出在同一盘时至少要为下载件与成品留出约 76 MB，另留文件系统开销。
2. 只有得到联网和预算授权时运行 fetch。空缓存新增文件载荷合计 37,903,022 字节。
   预算限制本次读取的文件载荷，网络协议、代理和重试另计。中断后再 plan，按剩余授权预算续传。
   不要并发操作，不要关闭 TLS 验证或更改 URL、哈希和大小。无法取得原版本就按缺失处理。
3. 已有完好输入时可跳过 fetch。缓存仅放这十项，命名见 plan 的 cache，文件内容均须通过 verify。
4. build 全程离线，把已有的 22 份模板（含小册、本土换算卡、离网电力手册与计算器）和十件原文组合为 32 项 ZIP。输出必须是尚不存在的新文件。
   成品应为 {size:,} 字节，SHA-256 应为
   {digest}。
   独立复核后再解压，在新目录里从 index.html 或 KE.txt 开始。不要执行下载件。

若有未知文件、锁、错误摘要或不可续传的断点，保留现场并换干净目录核实。
种子只还原固定的 static-direct 个人副本，未包含另行生成的印刷附件。内容适用性、许可和分发资格另行复核。
distribution_blocked 表示未放行对外分发。不要将成品上传或分享给第三方。
"""


def recipient_guide():
    return GUIDE.format(size=sow.TARGET_SIZE, digest=sow.TARGET_SHA).encode("utf-8")


def source_templates(path):
    """Pin bytes before parsing ZIP structures, then enforce exact members and per-file identities."""
    path = sow.local(path)
    sow.require(path.stat().st_size == sow.TARGET_SIZE, "Wrong direct ZIP size")
    with path.open("rb") as source:
        digest = sha256()
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
        sow.require(digest.hexdigest() == sow.TARGET_SHA, "Untrusted direct ZIP digest")
        with ZipFile(source) as archive:
            sow.require(not archive.comment and archive.namelist() == sorted(sow.MEMBERS),
                        "Expected exactly the 32 direct-edition members in canonical order")
            for info in archive.infolist():
                sow.require(info.orig_filename == info.filename and not info.extra and not info.comment and
                            info.flag_bits == 0 and info.compress_type == ZIP_STORED and
                            info.create_system == 3 and info.external_attr == 0o100644 << 16 and
                            info.date_time == (1980, 1, 1, 0, 0, 0) and info.file_size == info.compress_size and
                            0 < info.file_size <= (100_000 if info.filename in sow.TEMPLATES else 32_000_000),
                            "Unexpected member metadata in direct ZIP")
            templates = {name: archive.read(name) for name in sow.TEMPLATES}
            doc = sow.recipe(templates)
            for row in doc["inputs"]:
                member = archive.getinfo(row["target"])
                sow.require(member.file_size == row["bytes"], "Incorrect PDF length")
                digest = sha256()
                with archive.open(member) as stream:
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(block)
                sow.require(digest.hexdigest() == row["sha256"], "Incorrect PDF hash")
    return templates, doc


def _checkout_module(name):
    """Load only a named producer beside this script, never from an archive or a device."""
    sow.require(name in ("ke_catalog.py", "ke_practice.py", "prepare-manuals.py", "ke_search.py"),
                "Unexpected seed producer")
    path = sow.local(HERE / name)
    if name == "ke_catalog.py":
        raw = sow.read_small(path).replace(b"\r\n", b"\n")
        sow.require(sha256(raw).hexdigest() == sow.CATALOG_SHA, "Untrusted download helper")
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _direct_page(name):
    """The no-print branch of ke_static.section, without importing the release assembler."""
    lines = sow.read_small(HERE.parent / "static-reader" / name).decode("utf-8").splitlines()
    start, end = ("<!-- PRINTS -->", "<!-- /PRINTS -->") if name == "index.html" else ("[PRINTS]", "[/PRINTS]")
    sow.require(lines.count(start) == lines.count(end) == 1 and lines.index(start) < lines.index(end),
                "Expected one optional print section")
    body = "\n".join(lines[:lines.index(start)] + lines[lines.index(end) + 1:]) + "\n"
    sow.require("print/" not in body, "Unexpected print attachment")
    return body.encode("utf-8")


def _checkout_templates():
    """Generate the intended pages and their checksum table. PDF hashes are commitments only."""
    cat = _checkout_module("ke_catalog.py")
    practice = _checkout_module("ke_practice.py")
    manuals = _checkout_module("prepare-manuals.py")
    search = _checkout_module("ke_search.py")
    templates = {name: _direct_page(name) for name in ("index.html", "KE.txt")}
    for name in ("core/index.html", "core/KE.txt", "core/locale-cn-card.html",
                 "offgrid-power/index.html", "offgrid-power/OFFGRID-POWER.txt",
                 "examples/powercalc/index.html"):
        templates[name] = sow.read_small(HERE.parent / name)

    pages, catalog = manuals.pdf_only_templates()
    templates.update({"resources/manuals/" + name: data for name, data in pages.items()})
    booklet = templates["core/index.html"].decode("utf-8")
    templates["find.html"] = search.pdf_only_template(booklet, catalog).encode("utf-8")

    # Bind the same page links and ordered appendix as ke_practice.assemble. No PDF filesystem tree.
    lessons = {name: sow.read_small(HERE.parent / path).replace(b"\r\n", b"\n")
               for name, path in practice.READER.items()}
    rows = list(practice.references(cat, lessons).values())
    for row in rows:
        marker = f'data-ref="{row["id"]}"'.encode()
        link = f' href="{row["seed"]}#page={row["pages"][0]}"'.encode()
        lessons["index.html"] = lessons["index.html"].replace(marker, marker + link)
    lessons["SHA256SUMS"] = practice.checksums(lessons) + "".join(
        f'{row["sha256"]}  {row["seed"]}\n' for row in rows).encode("ascii")
    templates.update({"practice/" + name: data for name, data in lessons.items()})

    hashes = {name: sha256(body).hexdigest() for name, body in templates.items()}
    pins = [("resources/manuals/" + item["href"], item) for item in manuals.PDFS]
    pins.extend(("practice/" + item["seed"], item) for item in rows)
    for path, item in pins:
        cat.check_record(item)
        sow.require(path == sow.PDFS[item["id"]] and path not in hashes, "Unexpected PDF target")
        hashes[path] = item["sha256"]
    sow.require(hashes.keys() == sow.MEMBERS - {"SHA256SUMS"}, "Unexpected static member set")
    templates["SHA256SUMS"] = "".join(f"{digest}  {name}\n" for name, digest in sorted(hashes.items())).encode("ascii")
    sow.require(sha256(templates["SHA256SUMS"]).hexdigest() == sow.SUMS_SHA, "Reconstructed template digest mismatch")
    return templates


def _seed_files(templates, doc):
    files = {"template/" + name: data for name, data in templates.items()}
    license_text = sow.read_small(HERE.parent / "LICENSE").decode("utf-8").replace("\r\n", "\n")
    start = license_text.index("## 1. Layer 0")
    files["LICENSE-MIT.txt"] = (license_text[start:license_text.index("\n---", start)].strip() + "\n").encode()
    notice = files["LICENSE-MIT.txt"]
    sow.require(len(notice) == 1_491 and sha256(notice).hexdigest() ==
                "b87eb149349738efb3350ec8c846e0c85eadf7d2bc86c0c30744fcbe6d98ed2f", "Untrusted MIT notice")
    files["AGENTS.md"] = recipient_guide()
    sow.require(sha256(files["AGENTS.md"]).hexdigest() == sow.GUIDE_SHA,
                "Review the changed recipient instructions before exporting.")
    files["seed.json"] = sow.encode(doc)
    for name in ("ke_catalog.py", "ke_sow.py"):
        files[name] = sow.read_small(HERE / name).replace(b"\r\n", b"\n")
    sow.require(sha256(files["ke_catalog.py"]).hexdigest() == sow.CATALOG_SHA,
                "Download helper changed. Review before issuing a new seed.")
    files["SHA256SUMS"] = sow.sums(files)
    sow.require(files.keys() == sow.SEED_FILES, "Unexpected seed member")
    return files


def contents(direct):
    return _seed_files(*source_templates(direct))


def _archive(files):
    sow.require(sum(map(len, files.values())) < SEED_LIMIT, "Expanded seed must be < 350,000 B")
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name, data in sorted(files.items()):
            archive.writestr(sow.zip_info(name), data, compress_type=ZIP_DEFLATED, compresslevel=9)
    raw = buffer.getvalue()
    sow.require(len(raw) < SEED_LIMIT, "Seed ZIP must be < 350,000 B")
    return raw


def from_source() -> bytes:
    """Return the pinned seed recipe, without accessing or verifying any of its ten PDFs."""
    templates = _checkout_templates()
    return _archive(_seed_files(templates, sow.recipe(templates)))


def from_direct(direct) -> bytes:
    """Return the same seed from a verified, complete direct edition."""
    return _archive(contents(direct))


def _publish(raw, target):
    digest = sha256(raw).hexdigest()
    if target is not None:
        target.parent.mkdir(parents=True, exist_ok=True)
        sow.local(target.parent, directory=True)
        with target.open("xb") as file:
            file.write(raw)
        sow.require(sha256(sow.local(target).read_bytes()).hexdigest() == digest, "Failed seed readback")
    return digest


def make(direct, out=None):
    direct = sow.local(direct)
    target = sow.new_zip(out, direct) if out is not None else None
    raw = from_direct(direct)
    digest = _publish(raw, target)
    return dict(files=len(sow.SEED_FILES), bytes=len(raw), sha256=digest, download_count=len(sow.PDFS),
                download_bytes=sow.PDF_TOTAL, target_sha256=sow.TARGET_SHA,
                distribution_status="distribution_blocked")


def _source_report(out):
    inputs = [HERE, *(HERE.parent / name for name in ("static-reader", "core", "practice", "examples", "offgrid-power"))]
    target = sow.new_zip(out, *inputs) if out is not None else None
    raw = from_source()
    digest = _publish(raw, target)
    return dict(mode="from-source", files=len(sow.SEED_FILES), bytes=len(raw), sha256=digest,
                verified_templates=len(sow.TEMPLATES), template_sums_sha256=sow.SUMS_SHA,
                required_pdfs=len(sow.PDFS), required_pdf_bytes=sow.PDF_TOTAL, verified_pdfs=0,
                downloaded_pdfs=0, downloaded_bytes=0, target_verified=False,
                distribution_status="distribution_blocked")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--direct", type=Path, help="The original pinned static-direct ZIP")
    mode.add_argument("--from-source", action="store_true", help="Verify templates only. No original PDFs read.")
    parser.add_argument("--out", type=Path, help="New seed ZIP. Omit for an offline plan only.")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(_source_report(args.out) if args.from_source else make(args.direct, args.out), indent=2))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ImportError, BadZipFile) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
