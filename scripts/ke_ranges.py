"""Repair a specific, locked GGUF or ZIM by downloading only requested 8 MiB chunks."""

import argparse
from hashlib import sha256
import http.client
import importlib.util
import json
from pathlib import Path
import re
import shutil
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


def _sibling(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ke = _sibling("ke_integrity")
blocks = _sibling("ke_blocks")
ROOT = Path(__file__).resolve().parent.parent
LOCKS = {
    "assets.json": "f5430b47fb9f4f639547315c625012624715aaf3156d4f7cd1a43ffb055b0139",
    "config/wiki-content-windows-x64.json": "46f053a769109a78ab3c6d10826da671d414ad72003c7884795289efd02af1a0",
}
MIRRORS = {
    "kiwix": "https://mirror.download.kiwix.org/zim/wikipedia/",
    "your": "https://ftpmirror.your.org/pub/kiwix/zim/wikipedia/",
}
MODEL_HOSTS = {
    "huggingface.co", "cas-bridge.xethub.hf.co", "cdn-lfs.hf.co", "cdn-lfs-us-1.hf.co",
    "cdn-lfs-eu-1.hf.co", "us.aws.cdn.hf.co", "eu.aws.cdn.hf.co",
}


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _origin(entry, mirror):
    # Neither the request nor the inventory supplies a URL. Only original, directly downloadable files.
    name = entry["path"]
    if name.startswith("models/") and name.endswith(".gguf"):
        _check(mirror is None, "模型不能使用百科镜像。")
        key = "assets.json"
        assets, _ = ke._read_json(ke._checked(ROOT / key), LOCKS[key])
        matches = [r for r in assets["assets"] if r["kind"] == "file" and r["target"] == name]
        _check(len(matches) == 1, "没有匹配的模型下载件。")
        item, = matches
        url = item["url"]
        hosts = MODEL_HOSTS
    elif name.startswith("resources/wiki/") and name.endswith(".zim"):
        key = "config/wiki-content-windows-x64.json"
        item, _ = ke._read_json(ke._checked(ROOT / key), LOCKS[key])
        _check(name == item["target"], "百科版本与锁不符。")
        _check(mirror in MIRRORS, "请用 --wiki-mirror kiwix 或 your 指定百科镜像。")
        url = MIRRORS[mirror] + Path(item["target"]).name
        hosts = {urlsplit(url).hostname}
    else:
        raise ValueError("只能按块下载锁定的原始 GGUF 或中文 ZIM。其他文件请用离线补块。")
    _check(item["bytes"] == entry["bytes"] and item["sha256"] == entry["sha256"],
           "分块清单与下载件的大小或整件摘要不符。")
    _validate_url(url, hosts)
    return url, hosts


def _validate_url(url, hosts):
    _check(isinstance(url, str) and url.isascii() and not re.search(r"[\x00-\x20\x7f\\]", url),
           "下载地址异常。")
    parsed = urlsplit(url)
    _check(parsed.scheme == "https" and parsed.hostname in hosts and parsed.port in (443, None)
           and parsed.username is None and parsed.password is None and not parsed.fragment,
           "拒绝未核准的下载地址。")


class _ManualRedirects(HTTPRedirectHandler):
    # Close redirect responses without consuming their bodies. Reapply the same Range explicitly.
    def http_error_302(self, req, fp, code, msg, headers):
        return fp

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _header(headers, key, default=None):
    fields = headers.get_all(key, [])
    _check(len(fields) <= 1, "服务器重复返回关键响应头。")
    return fields[0] if fields else default


def _download(opener, url, hosts, row, total):
    start, size = row["offset"], row["bytes"]
    end = start + size - 1
    hdr = {"Range": f"bytes={start}-{end}", "Accept-Encoding": "identity"}
    try:
        for _ in range(5):
            _validate_url(url, hosts)
            with opener.open(Request(url, headers=hdr), timeout=40) as resp:
                if resp.status in (301, 302, 303, 307, 308):
                    target = _header(resp.headers, "Location")
                    _check(target and not re.search(r"[\x00-\x20\x7f\\]", target), "跳转地址异常。")
                    url = urljoin(url, target)
                    continue
                _check(resp.status == 206, "服务器没有精确返回指定区段。停止读入，不回退整件。")
                _check(_header(resp.headers, "Content-Range") == f"bytes {start}-{end}/{total}",
                       "服务器返回的起止位置或总尺寸错误。")
                _check(_header(resp.headers, "Content-Encoding", "identity").lower() == "identity",
                       "拒绝编码后的区段。")
                length = _header(resp.headers, "Content-Length")
                transfer = _header(resp.headers, "Transfer-Encoding")
                _check((length == str(size) and transfer is None)
                       or (length is None and transfer and transfer.lower() == "chunked"),
                       "服务器返回的长度或传输格式异常。")
                data = resp.read(size)
                _check(len(data) == size and sha256(data).hexdigest() == row["sha256"],
                       "区段长度或 SHA-256 错误，未保存。")
                return data
    except HTTPError as error:
        error.close()
        raise ValueError(f"原件服务返回 HTTP {error.code}。没有改用其他来源。") from None
    except (URLError, OSError, http.client.HTTPException, UnicodeError) as error:
        # Exception strings and redirect targets may contain signed URLs.
        raise ValueError(f"无法取得这块数据（{type(error).__name__}）。请检查网络后重做计划。") from None
    raise ValueError("来源跳转过多。")


def _rows(entry, indexes):
    jobs = {}
    for index in indexes:
        off = index * ke.CHUNK_BYTES
        size = min(ke.CHUNK_BYTES, entry["bytes"] - off)
        digest = entry["chunks"][index]
        row = jobs.setdefault(digest, dict(sha256=digest, bytes=size, offset=off, indexes=[]))
        _check(row["bytes"] == size, "重复块大小冲突。")
        row["indexes"].append(index)
    return jobs


def _check_cache(folder, jobs):
    remaining = dict(jobs)
    for f in ke._checked(folder, directory=True).iterdir():
        key = f.name.removesuffix(".block")
        _check(key in remaining and f.name == key + ".block", "目录含有计划外项目，请另用专用目录。")
        row = remaining.pop(key)
        checked = ke._checked(f)
        with checked.open("rb") as stream:
            data = stream.read(row["bytes"] + 1)
        _check(len(data) == row["bytes"] and sha256(data).hexdigest() == key,
               "已有块的长度或摘要错误，请保留现场改用新目录。")
    return remaining


def run(manifest, pin, path, request, folder, *, mirror=None, budget=None, opener=None, request_pin=None):
    manifest, request = ke._checked(manifest), ke._checked(request)
    if request_pin is None:
        _check(budget is None, "联网前请先从计划核对需求单的 SHA-256。")
        with request.open("rb") as stream:
            raw = stream.read(blocks.MAX_REQUEST + 1)
        _check(len(raw) <= blocks.MAX_REQUEST, "需求单过大。")
        request_pin = sha256(raw).hexdigest()
    entry, indexes = blocks.load_request(manifest, pin, path, request, request_pin)
    url, hosts = _origin(entry, mirror)
    jobs = _rows(entry, indexes)
    try:
        folder = ke._checked(folder, directory=True)
        exists = True
    except FileNotFoundError:
        folder = ke._checked(folder, new=True)
        exists = False
    ke._separate(manifest, request, folder)
    remaining = _check_cache(folder, jobs) if exists else jobs
    need = sum(r["bytes"] for r in remaining.values())
    report = dict(action="plan", path=entry["path"], source=url, file_sha256=entry["sha256"],
                  request_sha256=request_pin.lower(),
                  file_bytes=entry["bytes"], requested_count=len(indexes), distinct_blocks=len(jobs),
                  remaining_bytes=need, downloads=list(remaining.values()), blocks_verified=False)
    if budget is None:
        return report
    _check(type(budget) is int and budget >= need, f"本次至少需要 {need} 字节响应载荷。")
    _check(shutil.disk_usage(folder if exists else folder.parent).free >= need, "补块目录空间不足。")
    if not exists:
        folder.mkdir()
    if remaining and opener is None:
        opener = build_opener(_ManualRedirects())
    for key, row in remaining.items():
        dest = ke._checked(folder / (key + ".block"), new=True)
        payload = _download(opener, url, hosts, row, entry["bytes"])
        with ke._checked(dest, new=True).open("xb") as out:
            _check(out.write(payload) == len(payload), "未能完整写入补块。")
            ke._write_sync(out)
        del payload
    _check(not _check_cache(folder, jobs), "补块目录复验未通过。")
    report.update(action="fetch", fetched_bytes=need, blocks_verified=True,
                  downloads=[], remaining_bytes=0, output_file_verified=False)
    return report


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = cli.add_subparsers(dest="action", required=True)
    for action in ("plan", "fetch"):
        cmd = commands.add_parser(action, allow_abbrev=False)
        cmd.add_argument("manifest")
        cmd.add_argument("request")
        cmd.add_argument("folder")
        cmd.add_argument("--sha256", dest="pin", required=True)
        cmd.add_argument("--path", required=True)
        cmd.add_argument("--request-sha256", dest="request_pin", required=action == "fetch")
        cmd.add_argument("--wiki-mirror", dest="mirror", choices=sorted(MIRRORS))
        if action == "fetch":
            cmd.add_argument("--budget-bytes", dest="budget", type=int, required=True)
    args = vars(cli.parse_args(argv))
    args.pop("action")
    try:
        print(json.dumps(run(**args), ensure_ascii=False, indent=2))
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        print(json.dumps(dict(ok=False, error=str(exc)), ensure_ascii=False), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
