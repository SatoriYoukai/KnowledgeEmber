"""Make a portable seed for one pinned static direct ZIP. Never fetch or execute its contents."""

import argparse
from hashlib import sha256
import io
import json
from pathlib import Path
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile

if __package__:
    from . import ke_sow as sow
else:
    import ke_sow as sow


HERE = Path(__file__).absolute().parent
GUIDE = """# 智识火种 · 静态直取版复原种子

先比对你从可信渠道另存的种子 ZIP SHA-256。只有整包摘要一致且来源可信时才解压和运行脚本。
解压到全新空目录 seed，保持其内容不变。包内 SHA256SUMS 只用于发现变化，不能证明来源。
不需要 Git、仓库权限、模型或账号。电脑需要 Python 3.10 以上的标准库。按下列顺序串行运行。

在 **seed 的上一级目录** 打开终端。每步先检查退出码，为 0 再读取 JSON，否则停止。

~~~text
python -I -B seed/ke_sow.py plan --cache assets
python -I -B seed/ke_sow.py fetch --cache assets --budget-bytes 37903022
python -I -B seed/ke_sow.py verify --cache assets
python -I -B seed/ke_sow.py build --cache assets --out KE-v0.2-static-direct.zip
~~~

1. plan 只读。先确认十件公开 PDF 的来源、用途、授权、remaining_bytes 和可用空间。
   缓存和输出在同一盘时至少要为下载件与成品留出约 76 MB，另留文件系统开销。
2. 只有得到联网和预算授权时运行 fetch。空缓存新增文件载荷合计 37,903,022 字节。
   预算限制本次读取的文件载荷，网络协议、代理和重试另计。中断后再 plan，按剩余授权预算续传。
   不要并发操作，不要关闭 TLS 验证或更改 URL、哈希和大小。无法取得原版本就按缺失处理。
3. 已有完好输入时可跳过 fetch。缓存仅放这十项，命名见 plan 的 cache，文件内容均须通过 verify。
4. build 全程离线，把已有的 18 份模板和十件原文组合为 28 项 ZIP。输出必须是尚不存在的新文件。
   成品应为 38,069,767 字节，SHA-256 应为
   1066b6f4b247c424e2ceb0d8c448c99d075f171805e44f619aa18393d24cbb1f。
   独立复核后再解压，在新目录里从 index.html 或 KE.txt 开始。不要执行下载件。

若有未知文件、锁、错误摘要或不可续传的断点，保留现场并换干净目录核实。
种子只还原固定的 static-direct 个人副本，未包含另行生成的印刷附件。内容适用性、许可和分发资格另行复核。
distribution_blocked 表示未放行对外分发。不要将成品上传或分享给第三方。
"""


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
                        "Expected exactly the 28 direct-edition members in canonical order")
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


def contents(direct):
    templates, doc = source_templates(direct)
    files = {"template/" + name: data for name, data in templates.items()}
    files["AGENTS.md"] = GUIDE.encode("utf-8")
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


def make(direct, out=None):
    direct = sow.local(direct)
    target = sow.new_zip(out, direct) if out is not None else None
    files = contents(direct)
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name, data in sorted(files.items()):
            archive.writestr(sow.zip_info(name), data, compress_type=ZIP_DEFLATED, compresslevel=9)
    raw = buffer.getvalue()
    digest = sha256(raw).hexdigest()
    if target is not None:
        target.parent.mkdir(parents=True, exist_ok=True)
        sow.local(target.parent, directory=True)
        with target.open("xb") as file:
            file.write(raw)
        sow.require(sha256(sow.local(target).read_bytes()).hexdigest() == digest, "Failed seed readback")
    return dict(files=len(files), bytes=len(raw), sha256=digest, download_count=len(sow.PDFS),
                download_bytes=sow.PDF_TOTAL, target_sha256=sow.TARGET_SHA,
                distribution_status="distribution_blocked")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--direct", required=True, type=Path, help="The original pinned static-direct ZIP")
    parser.add_argument("--out", type=Path, help="New seed ZIP. Omit for an offline plan only.")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(make(args.direct, args.out), indent=2))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, BadZipFile) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
