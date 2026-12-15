"""Write a small, offline reading list beside an edition, never into the verified directory."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

if __package__:
    from . import ke_search as search, ke_static as static
else:
    import ke_search as search
    import ke_static as static

cat = static.cat


def practice_rows(root):
    """Titles and page numbers come from the checkout, never from a used copy."""
    folder = root / "practice"
    if not search._plain(folder, directory=True, optional=True):
        return []
    kit = static.pack.practice_contents()
    refs = static.practice.references(cat, kit)
    for name in ("references.json", "KE.txt"):
        cat.verify_file(folder / name, {"bytes": len(kit[name]), "sha256": sha256(kit[name]).hexdigest()})
    lines = []
    for item in json.loads(kit["references.json"])["references"]:
        row = refs[item["id"]]
        cat.verify_file(folder / row["seed"], row)
        pages = "、".join(map(str, row["pages"]))
        lines.extend(["", item["title"], item["ref"],
                      f'  practice/{row["seed"]}　电子第 {pages} 页'])
    return lines


def render(root):
    """Use the same approved originals and dates as the HTML finder."""
    root = static.reader.checked(Path(root))
    search._plain(root, directory=True)
    chapters = search._chapters(root)
    originals = search._originals(root)
    lines = ["智识火种 · 纯文本索引", "",
             "从配套资料夹根目录查找以下文件。用文本阅读器搜题名、机构或文件名。",
             "这张索引不含原文。打开 PDF 需有阅读器，打开 HTML 可用离线浏览器。",
             "资料日期沿用原目录。获取日只记录何时取得文件，不能据此推断发布日期。",
             "先核对地区、计量单位和适用条件。旧资料不能替代当地最新通知。",
             "", "一　小册　core/KE.txt", ""]
    for i, row in enumerate(chapters, 1):
        lines.append(f"[{i:02d}] {row.title}　{row.scope}")
    lines += ["", f"二　机构原文　{len(originals)} 份"]
    if not originals:
        lines += ["", "这份副本未装机构原文。"]
    for row in originals:
        lines += ["", row.title, f"{search.SOURCES[row.source]}　{row.date}　{row.language}",
                  row.issuer, row.scope, "  " + row.href]
    extra = practice_rows(root)
    if extra:
        lines += ["", "三　实践册　practice/KE.txt", "",
                  "从 PDF 第一页开始数，含封面和空白页。印在纸面上的页号可能不同。"] + extra
    return "\n".join(lines) + "\n"


def write(root, out):
    root, out = (static.reader.checked(Path(p)) for p in (root, out))
    if out.suffix.lower() != ".txt" or static.asm.overlap(root, out):
        raise ValueError("Choose a new .txt outside the verified directory")
    text = render(root)
    with out.open("xb") as stream:
        stream.write(text.replace("\n", "\r\n").encode("utf-8-sig"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    options = parser.parse_args()
    try:
        write(options.root, options.out)
    except (OSError, ValueError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
