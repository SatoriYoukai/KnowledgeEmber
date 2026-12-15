"""Make a printable A4 page from independently supplied pins. No network, no payload access."""
import argparse
from datetime import date
from hashlib import sha256
from html import escape
import importlib.util
from pathlib import Path
import re
import sys
import tempfile

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("ke_integrity", HERE / "ke_integrity.py")
ke = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ke)

# Optional pure-Python authoring dependency. Never execute the supplied file in place.
WHEEL = "qrcode-8.2-py3-none-any.whl"
WHEEL_BYTES = 45986
WHEEL_SHA256 = "16e64e0716c14960108e85d853062c9e8bba5ca8252c0b4d0231b9df4060ff4f"


def qr_images(raw_path, digests):
    if raw_path is None:
        return [""] * len(digests)
    wheel = ke._checked(raw_path)
    if wheel.stat().st_size != WHEEL_BYTES:
        raise ValueError("Unexpected QR helper length")
    payload = wheel.read_bytes()
    if sha256(payload).hexdigest() != WHEEL_SHA256:
        raise ValueError("Untrusted QR helper")
    if any(name == "qrcode" or name.startswith("qrcode.") for name in sys.modules):
        raise ValueError("Use a fresh isolated Python interpreter for QR output")
    with tempfile.TemporaryDirectory(prefix="ke-print-") as temp:
        source = Path(temp) / WHEEL
        with source.open("xb") as out:
            out.write(payload)
        sys.path.insert(0, str(source))
        try:
            import qrcode
            from qrcode.util import MODE_ALPHA_NUM, QRData
            images = []
            for digest in digests:
                code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_Q, border=4)
                # Even all-numeric digests must have the same printed dimensions.
                code.add_data(QRData(ke._hash(digest).upper(), mode=MODE_ALPHA_NUM))
                code.make(fit=True)
                grid = code.get_matrix()
                if len(grid) != 41 or any(len(row) != 41 for row in grid):
                    raise ValueError("Unexpected checksum QR dimensions")
                shape = "".join(f"M{x} {y}h1v1h-1z" for y, row in enumerate(grid)
                                for x, black in enumerate(row) if black)
                images.append('<svg viewBox="0 0 41 41" role="img" aria-label="分块清单摘要" '
                              'shape-rendering="crispEdges"><rect width="41" height="41" fill="white"/>'
                              f'<path fill="black" d="{shape}"/></svg>')
            return images
        finally:
            sys.path.pop(0)


def checked_file(path, pin, names):
    file = ke._checked(path)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,43}", file.name):
        raise ValueError("Use a short ASCII file name on the sheet")
    if file.name.casefold() in names:
        raise ValueError("Duplicate file name on sheet")
    names.add(file.name.casefold())
    return file, ke._hash(pin)


def halves(pin):
    pin = ke._hash(pin).upper()
    return f"<code>{pin[:32]}<br>{pin[32:]}</code>"


def render(edition, inventories, attachments=(), wheel=None):
    if date.fromisoformat(edition).isoformat() != edition:
        raise ValueError("Use YYYY-MM-DD")
    if not 1 <= len(inventories) <= 6 or len(attachments) > 3:
        raise ValueError("Use 1–6 inventories and up to three attachments per sheet")
    names, labels, records, tools = set(), set(), [], []
    for label, path, pin in inventories:
        if not re.fullmatch(r"[A-Za-z0-9一-鿿 .-]{1,14}", label) or " ".join(label.split()) != label:
            raise ValueError("Choose a short unambiguous label")
        if label.casefold() in labels:
            raise ValueError("Repeated label")
        labels.add(label.casefold())
        file, digest = checked_file(path, pin, names)
        _, report = ke._load(file, digest)
        records.append((label, file.name, digest, report))
    for path, pin in attachments:
        file, digest = checked_file(path, pin, names)
        if not 0 < file.stat().st_size <= 64 * 1024**2 or sha256(file.read_bytes()).hexdigest() != digest:
            raise ValueError("Wrong attachment length or hash")
        tools.append(f'<div class="tool"><b>{escape(file.name)}</b>{halves(digest)}</div>')
    images = qr_images(wheel, [row[2] for row in records])
    cards = []
    for i, ((label, name, digest, record), image) in enumerate(zip(records, images), 1):
        cards.append(f'<article><div><h2><span>{i:02}</span> {escape(label)}</h2>'
                     f'<div class="file">{escape(name)}</div><small>{record["files"]:,} 项　'
                     f'{record["bytes"]:,} 字节</small></div>{halves(digest)}{image}</article>')
    hint = "每个二维码只含同一行的 64 位摘要，可离线扫描。" if wheel else "上下两行连成 64 位，不加空格。"
    tools_title = "<h3>先核对工具及附表本身的 SHA-256</h3>" if tools else ""
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">
<title>智识火种 · 盘外验收卡</title><style>{STYLE}</style></head><body>
<header><strong>智识火种　/　KE</strong><span>封存记录　{edition}</span></header>
<h1>盘外验收卡</h1>
<p>用可信工具检查对应版本。验盘程序要求输入的是下列分块清单的 SHA-256。{hint}</p>
<main>{"".join(cards)}</main>
{tools_title}{"".join(tools)}
<footer><b>分开保管</b>　核对后打印，和原盘分开存放。记录来源与日期。数字不符时保留原件，换可信副本核对。此卡只记录摘要，不能修复文件或证明内容可靠。</footer>
<div class="blank">副本代号 ____________________　　　复验日期 ____________________　　　经手人 ______________</div>
</body></html>
"""


STYLE = """
@page{size:A4 portrait;margin:12mm}
*{box-sizing:border-box}
body{font:10pt/1.45 'Microsoft YaHei','Noto Sans CJK SC',sans-serif;color:#172e29;max-width:186mm;margin:auto}
h1,h2,h3,p{margin:0}
header{display:flex;justify-content:space-between;border-bottom:1.5pt solid #184f44;padding-bottom:2.2mm;font-size:10pt}
h1{font-size:19pt;line-height:1.3;margin:3mm 0 1mm}
main{margin-top:2.6mm;border-top:.8pt solid #1b5548}
article,.tool{display:grid;align-items:center;break-inside:avoid;border-bottom:.55pt solid #a1afa9}
article{grid-template-columns:74mm 1fr 25mm;min-height:26mm;gap:1.3mm}
h2{font-size:11pt}h2 span,footer b{color:#974219}
.file,small{font-size:8.4pt;color:#435850;overflow-wrap:anywhere}
.file{font:8pt/1.3 Consolas,monospace;margin-top:1mm}
code{white-space:nowrap;font:600 10.6pt/1.42 Consolas,'Courier New',monospace;letter-spacing:.15pt;color:#0c1713}
svg{width:25mm;height:25mm}
h3{margin-top:3mm;font-size:10pt}
.tool{grid-template-columns:74mm 1fr;min-height:11.9mm;gap:1.3mm}
.tool b{font:600 9pt Consolas,monospace;overflow-wrap:anywhere}
.tool code{font-size:9.4pt;line-height:1.23}
footer{margin:3mm 0;font-size:9pt}
.blank{font-size:8.8pt}
@media screen{body{padding:1rem;box-sizing:content-box}}
@media screen and (max-width:735px){
article,.tool{display:block;padding:.85em 0}
code,.tool code{display:block;font-size:min(3.7vw,15px);margin:.5em 0}
svg{width:38mm;height:38mm}header{flex-wrap:wrap}
}
"""


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edition", required=True)
    parser.add_argument("--inventory", nargs=3, action="append", required=True, metavar=("LABEL", "FILE", "PIN"))
    parser.add_argument("--attach", nargs=2, action="append", default=[], metavar=("FILE", "PIN"))
    parser.add_argument("--qr-wheel", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        out = ke._checked(args.out, new=True)
        if out.suffix.lower() != ".html":
            raise ValueError("Choose a new .html file outside the release")
        text = render(args.edition, args.inventory, args.attach, args.qr_wheel)
        with out.open("xb") as f:
            f.write(text.encode("utf8"))
        print(sha256(out.read_bytes()).hexdigest())
    except (ValueError, OSError, ImportError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
