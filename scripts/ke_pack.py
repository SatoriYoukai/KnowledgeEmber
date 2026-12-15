"""Export a deterministic download, pocket or practice ZIP. No downloads."""

import argparse
import hashlib
import io
import json
from pathlib import Path
import sys
from zipfile import ZipFile, ZipInfo, ZIP_STORED

if __package__:
    from . import ke_fetch, ke_plan, ke_practice
else:
    import ke_fetch
    import ke_plan
    import ke_practice

HERE = Path(__file__).resolve().parent
catalog = ke_plan.catalog

GUIDE = """# KE 公开输入取件封套

适用于接手的 Agent 和人工复核。仅提供普通下载项，使用 Python 3.10+ 标准库，无需 GitHub 仓库权限。
先从可信独立渠道取得 ZIP 的 SHA-256，解压前比对整包摘要。解压到干净的新目录。不要信任来源不明的脚本。
包内 SHA256SUMS 用于检出文件变化，不能证明发布者身份。取件用 ke_fetch.py。地图来源正文另有 ke_map_text.py，不安装、解包或执行下载内容。

## 选定档位

| 标称容量 GB | 组合 | 默认 | 去重件数 | 空缓存字节 |
|---:|---|---|---:|---:|
{table}

## 操作顺序

1. 在解压根目录查看计划。plan 只读，会重新核验已有文件。--json 输出一份可解析结果。
2. 默认选择这一档的全部直取文件。--module 指定一项或多项模块，--id 指定一项或多项资产编号，两者互斥。
   选择单项不会拉取其他依赖。profile 是模型和运行器模块，--profile 指定同盘组合。不要把两者混淆。
3. 读出 remaining_bytes，确认下载权限、来源、网络预算和空间后才运行 fetch。逐步检查退出码，异常即停。
4. 在同一目录串行操作。下载中断后使用相同选择重新 plan 并在剩余预算内续传。最后执行 verify。

示例只取四份 PDF，预计最多新增 3,239,125 字节的文件载荷。

~~~text
python -I -B ke_fetch.py plan --capacity 128 --module manuals --json
python -I -B ke_fetch.py fetch --capacity 128 --module manuals --budget-bytes 3239125
python -I -B ke_fetch.py verify --capacity 128 --module manuals
~~~

下列两条命令只看计划。

~~~text
python -I -B ke_fetch.py plan --capacity 128 --profile legacy --module profile --json
python -I -B ke_fetch.py plan --capacity 8 --id cdc-132189 --json
~~~

模块名为 {modules}。各档只接受已包含的模块或编号。
默认缓存为解压目录下的 .ke/assets。可在每次命令中用 --cache 指定相同的专用目录。
文件名由哈希决定。自定义缓存时沿用计划中 cache 的文件名。一份文件供多个目标使用时只下载一次。
--budget-bytes 限制本次新增响应载荷，协议和重试开销另算。不要并发写同一缓存。
旧缓存损坏、来源变化或断点不匹配时保留现场，在新缓存中复核。不要放宽摘要、改动地址或关闭 TLS 校验。

## 先确认容易失效的项目

先小后大。需要 maps 时，先单独核对来源网页。两份旧 HTML 本轮已不能原样取得。
若只需要相同的署名与许可正文，使用下面的独立路径，保留两种检查的区别。不要取整张全球底图。
ke_map_text.py 的 fetch 需要系统 curl。仅请求四个固定页面，在内存中提取，核对先前锁定的正文和交付文本。
请先 plan。确认预算再 fetch，使用尚不存在的新目录。若已有四份 TXT，直接 verify。任一步失败都先保留原件。

~~~text
python -I -B ke_map_text.py plan
python -I -B ke_map_text.py fetch --out map-text --budget-bytes 400000
python -I -B ke_map_text.py verify --out map-text
python -I -B ke_fetch.py plan --capacity 128 --module maps --omit-map-pages --json
~~~

对含地图的选择，后续 plan、fetch、verify 沿用 --omit-map-pages。这只排除四份 HTML，命令成功不代表 TXT 已核对。
交给制图者时一并带走四份 TXT 与核验记录，按源码的 docs/MAP-TEXT.md 操作。原始 HTML 仍走不加参数的严格流程。
中文百科的默认站点有时会转向返回 403 的镜像。可显式选用 Kiwix 公布的同版镜像 kiwix 或 your。
只改对应 ZIM 的来源，沿用同一缓存名、预算和整文件摘要。先 plan，再按实际预算决定是否 fetch。

~~~text
python -I -B ke_fetch.py plan --capacity 128 --module wiki --wiki-mirror kiwix --json
python -I -B ke_fetch.py plan --capacity 128 --wiki-mirror kiwix --omit-map-pages --json
~~~

## 范围

maps 只包含公开工具和许可材料。禁止整张底图下载。分段裁切、已冻结网页与许可快照、仓库专有内容、构建和安装都不在本封套内。
拿到文件与通过签名、许可、分发和整盘验收是独立事项。构建前另审来源、许可证及必要签名。
"""


def plan_index():
    """Retain only public download metadata. Never copy the private checkout or generated commands."""
    assets, plans = {}, []
    for size in ke_plan.CAPACITIES:
        reports = [ke_plan.plan(size)]
        if size == 128:
            default = reports[0]["media"]["profile"]
            reports.extend(ke_plan.plan(size, profile) for profile in ke_plan.frontier.FULL_PROFILES
                           if profile != default)
        for n, report in enumerate(reports):
            ids = []
            for row in report["downloads"]:
                for use in row["uses"]:
                    name = use["id"]
                    asset = {k: row[k] for k in ("bytes", catalog.digest(row), "cache")}
                    asset.update(module=use["module"], url=use.get("url", row["url"]))
                    catalog.require(assets.setdefault(name, asset) == asset, "Conflicting asset ID")
                    ids.append(name)
            plans.append(dict(capacity_gb=size, profile=report["media"]["profile"], default=n == 0,
                              downloads=ids, download_count=report["download_count"],
                              download_bytes=report["download_bytes"]))
    document = dict(schema=1, assets=assets, plans=plans)
    ke_fetch.validate(catalog, document)
    return document


def contents():
    doc = plan_index()
    table = "\n".join(f"| {r['capacity_gb']} | {r['profile']} | {'是' if r['default'] else '否'} "
                      f"| {r['download_count']} | {r['download_bytes']:,} |" for r in doc["plans"])
    modules = "、".join(sorted({a["module"] for a in doc["assets"].values()}))
    files = {
        "AGENTS.md": GUIDE.format(table=table, modules=modules).encode("utf-8"),
        "plans.json": (json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii"),
    }
    for name in ("ke_catalog.py", "ke_fetch.py", "ke_map_text.py"):
        path = HERE / name
        catalog.require(catalog.regular(path), "Missing kit helper")
        files[name] = path.read_bytes().replace(b"\r\n", b"\n")
    files["SHA256SUMS"] = ke_fetch.checksums(files)
    return files


POCKET = {
    "core/index.html": "core/index.html",
    "core/KE.txt": "core/KE.txt",
    "stockbook/index.html": "examples/stockbook/index.html",
    "stockbook/交接练习.txt": "examples/stockbook/README.md",
}

FIRST = """智识火种 · 随身版

请先解压。能打开文本就能读，能打开本地网页还可以计算和打印。无需安装或登录。

1　打开 core 里的 index.html。五页分别是家庭联络、物资交接、余量计算、消息核对、纸笔教学。
   浏览器不方便时，改用文本阅读器打开 core 里的 KE.txt。需要纸质版时在浏览器中选 A4 打印。
2　只想估算能用几天，在第 3 页填前五项。没有收发时填 0。数字还不清楚时先查账。
3　要逐笔登记，在自己的工作目录复制 stockbook，打开其中的 index.html。
   先按同目录的交接练习.txt 试一次。脚本不能用时可以抄写或打印纸笔交接单。

小册和台账都能单独复制。把空白原件留好。台账不自动存档，请导出、读回核对后再关闭。
填写过的卡片、印件和导出的明文记录请另行保管。不要把私人记录装回给下一位的空白包。
本包只含本地阅读和计算材料，不含 AI、百科、机构原件或下载程序。SHA256SUMS 用于检查解压结果。
用另一份可信记录核对 ZIP 的 SHA-256，避免把被换过的包当作原件。
"""


def pocket_contents():
    # Fixed paths only. Never walk a directory that could contain a person's completed ledgers.
    files = {"先读我.txt": FIRST.encode("utf-8")}
    for target, relative in POCKET.items():
        path = HERE.parent / relative
        catalog.require(catalog.regular(path) and path.stat().st_nlink == 1, "Missing or linked pocket input")
        files[target] = path.read_bytes().replace(b"\r\n", b"\n")
    files["SHA256SUMS"] = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in sorted(files.items())
    ).encode("utf-8")
    return files


def practice_contents():
    files = {}
    for name, relative in ke_practice.KIT.items():
        path = HERE.parent / relative
        catalog.require(catalog.regular(path) and path.stat().st_nlink == 1, "Missing or linked practice input")
        files[name] = path.read_bytes().replace(b"\r\n", b"\n")
    ke_practice.references(catalog, files)
    files["SHA256SUMS"] = ke_practice.checksums(files)
    return files


def archive(*, pocket=False, practice=False):
    catalog.require(not (pocket and practice), "Select at most one kit")
    files = practice_contents() if practice else pocket_contents() if pocket else contents()
    out = io.BytesIO()
    with ZipFile(out, mode="w", compression=ZIP_STORED) as kit:
        for name, data in sorted(files.items()):
            info = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            kit.writestr(info, data)
    return out.getvalue()


def export(output, *, pocket=False, practice=False):
    output = output.absolute()
    catalog.require(output.suffix.lower() == ".zip" and ".." not in output.parts, "Choose a new ZIP path")
    catalog.require(not catalog.regular(output), "Output already exists")
    payload = archive(pocket=pocket, practice=practice)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as target:
        target.write(payload)
    summary = dict(bytes=len(payload), sha256=hashlib.sha256(payload).hexdigest())
    catalog.verify_file(output, summary)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--pocket", action="store_true", help="Only the offline booklet and blank stockbook")
    group.add_argument("--practice", action="store_true", help="Worksheets, lesson and optional PDF fetcher")
    parser.add_argument("--out", type=Path, required=True, help="New ZIP file. Keep the SHA-256 separately.")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(export(args.out, pocket=args.pocket, practice=args.practice)))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
