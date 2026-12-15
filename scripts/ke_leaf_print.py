"""Print the pinned public text as 11 independent UTF-8 QR frames and one recovery frame."""
import argparse
import base64
from hashlib import sha256
from html import escape
from pathlib import Path
import struct
import sys
import tempfile
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import ke_leaf as leaf
    from ke_paper import WHEEL, WHEEL_BYTES, WHEEL_SHA256, ke
finally:
    sys.path.pop(0)

TITLES = ("目录与联络约定", "家庭联络空表", "捎话与物资登记", "收发流水与盘点",
          "差额与可用余量", "计划用量与算例", "估算表与消息来源", "消息核对空表",
          "纸笔课与方格上半", "方格下半与练习", "验算与使用说明", "补回一段")
VERSION = 28


def _encode(payload, code, charset):
    """Construct a QR stream using ECI 26 for UTF-8. The last frame is ASCII alphanumeric."""
    from qrcode import base, util
    bits = util.BitBuffer()
    if charset:
        bits.put(7, 4)
        bits.put(26, 8)
    mode = util.MODE_8BIT_BYTE if charset else util.MODE_ALPHA_NUM
    bits.put(mode, 4)
    bits.put(len(payload), util.length_in_bits(mode, VERSION))
    util.QRData(payload, mode=mode).write(bits)
    blocks = base.rs_blocks(VERSION, code.error_correction)
    maximum = sum(x.data_count for x in blocks) * 8
    if len(bits) > maximum:
        raise ValueError("Frame exceeds printed symbol capacity")
    bits.put(0, min(4, maximum-len(bits)))
    bits.put(0, -len(bits) % 8)
    for i in range((maximum-len(bits))//8):
        bits.put((0xEC, 0x11)[i % 2], 8)
    code.data_cache = util.create_bytes(bits, blocks)
    code.make(fit=False)
    return code.get_matrix()


def _image(grid, scale=6):
    # Monochrome PNG with a four-module quiet zone, integer modules, no external resources.
    if len(grid) != 137 or any(len(row) != 137 for row in grid):
        raise ValueError("Wrong QR dimensions")

    def chunk(tag, value):
        return (struct.pack(">I", len(value)) + tag + value +
                struct.pack(">I", zlib.crc32(tag + value)))

    n = len(grid) * scale
    rows = bytearray()
    for row in grid:
        bits = "".join(("0" if dark else "1") * scale for dark in row) + "1"*(-n % 8)
        rows.extend((b"\x00" + int(bits, 2).to_bytes(len(bits)//8, "big")) * scale)
    raw = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">2I5B", n, n, 1, 0, 0, 0, 0)) +
           chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b""))
    return base64.b64encode(raw).decode("ascii")


def make_codes(wheel, frames):
    wheel = ke._checked(wheel)
    if wheel.stat().st_size != WHEEL_BYTES:
        raise ValueError("Wrong authoring wheel size")
    data = wheel.read_bytes()
    if sha256(data).hexdigest() != WHEEL_SHA256:
        raise ValueError("Unexpected authoring wheel hash")
    if any(n == "qrcode" or n.startswith("qrcode.") for n in sys.modules):
        raise ValueError("Use a fresh isolated interpreter")
    with tempfile.TemporaryDirectory(prefix="ke-paper-") as d:
        target = Path(d) / WHEEL
        with target.open("xb") as f:
            f.write(data)
        sys.path.insert(0, str(target))
        try:
            import qrcode
            codes = []
            for n, payload in enumerate(frames):
                code = qrcode.QRCode(version=VERSION, border=4,
                                     error_correction=qrcode.constants.ERROR_CORRECT_M)
                codes.append(_image(_encode(payload, code, n < leaf.COUNT)))
            return codes
        finally:
            sys.path.pop(0)


def render(wheel):
    source = ke._checked(ROOT / "core/KE.txt")
    if source.stat().st_size != sum(leaf.LENGTHS):
        raise ValueError("Check the edition and LF line endings")
    frames = leaf.encode(source.read_bytes())
    cards = []
    for i, (title, encoded, frame) in enumerate(zip(TITLES, make_codes(wheel, frames), frames, strict=True), 1):
        if i <= leaf.COUNT:
            text = leaf._read_frame(i, frame).decode("utf8")
            # A leading newline directly after a PRE start tag is stripped by HTML parsers.
            details = f'<details><summary>展开文字</summary><pre><span>{escape(text)}</span></pre></details>'
        else:
            details = '<p class="hint">这段用来补缺，不能直接阅读。</p>'
        cards.append(f'<article><h2><b>{i:02}</b>{title}</h2>'
                     f'<img src="data:image/png;base64,{encoded}" alt="第 {i} 码　{title}">{details}</article>')
    return TEMPLATE.replace("@@CARDS@@", "".join(cards)).replace("@@SHA@@", leaf.BOOK_SHA256.upper())


TEMPLATE = """<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>智识火种 · 一张纸保存断网手册</title>
<style>
*{box-sizing:border-box}body{margin:auto;max-width:1000px;padding:22px;background:#faf9f1;
font:16px/1.6 system-ui,'Microsoft YaHei',sans-serif;color:#103e35}
h1,h2,p,pre{margin:0}h1{font-size:1.6rem;line-height:1.26;letter-spacing:.03em}
header{border-bottom:2px solid #104d42;padding-bottom:12px;margin-bottom:15px}
.top{display:flex;align-items:baseline;justify-content:space-between;gap:.4em;flex-wrap:wrap}
.top span{font-weight:650;color:#924017;letter-spacing:.03em}header p{margin-top:.5em}
p,pre{color:#283834}main{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,255px),1fr));gap:12px}
article{background:white;border:1px solid #ccd6cc;padding:10px;min-width:0;text-align:center}
img{width:100%;max-width:400px;height:auto;display:block;margin:0 auto;image-rendering:pixelated}
h2{font-size:17px;font-weight:650;line-height:1.25}
b{display:inline-block;font:700 1em Arial,sans-serif;padding-right:.65em;color:#983e14;font-variant-numeric:tabular-nums}
summary{cursor:pointer;font-size:15px;text-decoration:underline;text-underline-offset:.2em}
.hint{font-size:14px}details{margin-top:5px}
pre{overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;text-align:left;font:15px/1.7 ui-monospace,monospace}
footer{margin-top:1em;border-top:1px solid #648379;padding:.8em 0;font-size:15px}
footer p+p{margin-top:.4em}code{overflow-wrap:anywhere;line-height:1.3}
@page{size:A4 portrait;margin:9mm 10mm}
@media print{
body{width:189mm;margin:0 auto;padding:0;background:white;color:#102f29}
header{margin:0;height:20mm;padding:0;border-bottom:.45mm solid #124e42}
h1{font-size:16.5pt}.top span{font:700 9pt Arial,'Microsoft YaHei',sans-serif}
header p{font-size:9pt;line-height:1.45;margin:1mm 0 0}
main{grid-template-columns:repeat(3,1fr);grid-auto-rows:59mm;gap:0}
article{padding:1.25mm 0 0;border:none;border-bottom:.16mm solid #a0b0aa}
article:nth-child(3n+2){border-left:.16mm solid #a0b0aa;border-right:.16mm solid #a0b0aa}
h2{font-size:9.1pt;line-height:4.3mm}b{font-size:9pt}
img{width:52mm;height:52mm;max-width:none}
.hint,details,.screen{display:none}
footer{padding:1.4mm 0 0;border-top:none;margin:0;font-size:8.25pt;line-height:1.42}
footer p+p{margin-top:.8mm}code{font-family:Consolas,monospace;font-size:8.25pt;letter-spacing:.04em}
}
</style></head>
<body>
<header><div class="top"><h1>一张纸保存断网手册</h1><span>智识火种　KE v0.2　 /　2026.12.15</span></div>
<p>离线扫描 01 至 11 读中文原文。每次只对准一个码，扫不出时遮住相邻码。<br>12 是校验数据。任意一个码丢失，可用其余 11 个还原。这些码只含文字或校验数据，无需打开网址。</p>
<p class="screen">也可直接展开每段文字。打印选 A4 纵向、原尺寸，关闭浏览器页眉和页脚。整页须清晰、无裁切。</p>
</header>
<main>@@CARDS@@</main>
<footer>
<p>还原文件时，把扫码全文连同首尾标记按编号另存为 01.txt 至 12.txt。保留空格和换行，使用 UTF-8。<br>用另存的 ke_leaf.py 在电脑上还原，或将 01 至 11 的正文依次连接。填过的表格请另存。</p>
<p><strong>KE.txt　9,961 字节</strong>　<code>SHA-256　@@SHA@@</code></p>
</footer>
</body></html>
"""


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--qr-wheel", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path, help="New self-contained HTML page")
    args = p.parse_args(argv)
    try:
        dest = ke._checked(args.out, new=True)
        if dest.suffix.lower() != ".html":
            raise ValueError("Choose a new HTML page")
        data = render(args.qr_wheel).encode("utf8")
        with dest.open("xb") as f:
            f.write(data)
        if dest.read_bytes() != data:
            raise ValueError("HTML readback failed")
        print(sha256(data).hexdigest())
    except (OSError, ValueError) as error:
        p.error(str(error))


if __name__ == "__main__":
    main()
