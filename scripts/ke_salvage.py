"""从一份或两份受损的 KE 副本取回选定文件。离线使用，Python 3.10+。"""

import argparse
from contextlib import ExitStack
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile


SPEC = importlib.util.spec_from_file_location("ke_integrity", Path(__file__).with_name("ke_integrity.py"))
ke = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ke)

CORE = {"core/index.html", "core/ke.txt"}
PRIVATE = ke.MUTABLE | {".git", "__pycache__"}


def _select(manifest, pin, scope):
    # Authenticate and validate *all* metadata before filtering. Never use the selector as a disk path.
    entries, info = ke._load(manifest, pin)
    if scope == "core":
        chosen = [row for row in entries if ke._key(row["path"]) in CORE]
        if len(chosen) != len(CORE):
            raise ValueError("清单缺少 core/index.html 或 core/KE.txt。可改选一个文件。")
    elif scope.startswith("path:"):
        key = ke._key(scope[5:])
        chosen = [row for row in entries if (name := ke._key(row["path"])) == key or name.startswith(key + "/")]
        if not chosen:
            raise ValueError("清单中没有匹配的文件或子目录。")
    else:
        raise ValueError("请使用 core 或 path:相对路径。")
    if any(PRIVATE.intersection(ke._key(row["path"]).split("/")) for row in chosen):
        raise ValueError("拒绝取回私人或可变目录。")
    return chosen, dict(scope=scope, selected_only=True, files=len(chosen), bytes=sum(e["bytes"] for e in chosen),
                        manifest_sha256=info["manifest_sha256"])


def plan(manifest, pin, scope="core"):
    chosen, report = _select(ke._checked(manifest), pin, scope)
    return dict(report, action="plan", ok=True, output_verified=False,
                entries=[dict(path=e["path"], bytes=e["bytes"]) for e in chosen])


def _empty(stream):
    try:
        return stream is not None and os.fstat(stream.fileno()).st_size == 0
    except OSError:
        return False


def _copy(root, second, stage, entry, report):
    name = entry["path"]
    folder = stage
    for part in name.split("/")[:-1]:
        folder = folder / part
        try:
            folder.mkdir()
        except FileExistsError:
            ke._checked(folder, directory=True)
    digest = sha256()
    with ExitStack() as stack:
        first = ke._source(stack, root, entry)
        donor = None
        if not entry["bytes"] and not _empty(first):
            if second is None or not _empty(ke._source(stack, second, entry)):
                raise ValueError(f"未找到清单中的空文件 {name}")
        output = stack.enter_context(ke._checked(stage / name, new=True).open("xb"))
        for index in range(len(entry["chunks"])):
            data = ke._try_block(first, entry, index)
            if data is None and second is not None:
                if donor is None:
                    donor = ke._source(stack, second, entry)
                data = ke._try_block(donor, entry, index)
                if data is not None:
                    report["chunks_from_second"] += 1
                    report["bytes_from_second"] += len(data)
            if data is None:
                raise ValueError(f"无法取回 {name}，缺少有效分块 {index}（从 0 开始）。")
            if output.write(data) != len(data):
                raise OSError(f"写入不完整 {name}")
            digest.update(data)
            del data
        if digest.hexdigest() != entry["sha256"]:
            raise ValueError(f"整文件 SHA-256 不符 {name}")
        ke._write_sync(output)


def _verify_stage(stage, chosen):
    expected = {}
    for entry in chosen:
        issue = ke._check_file(stage, entry)
        if issue:
            raise ValueError(f"目标复读未通过 {issue}")
        folder = stage
        for part in entry["path"].split("/"):
            expected.setdefault(folder, set()).add(part)
            folder = folder / part
    # Never scan a source tree or descend into an unexpected output folder.
    for folder, children in expected.items():
        if {p.name for p in ke._checked(folder, directory=True).iterdir()} != children:
            raise ValueError("暂存目录与所选项目不符。")


def take(root, target, manifest, pin, budget_bytes, scope="core", second=None):
    manifest = ke._checked(manifest)
    root = ke._checked(root, directory=True)
    target = ke._checked(target, new=True)
    if second is not None:
        second = ke._checked(second, directory=True)
    ke._separate(*(p for p in (root, second, manifest, target) if p is not None))
    chosen, report = _select(manifest, pin, scope)
    if type(budget_bytes) is not int or budget_bytes < report["bytes"]:
        raise ValueError(f"请提供足够的整数预算，所选文件需要 {report['bytes']} 字节。")
    if shutil.disk_usage(target.parent).free < report["bytes"]:
        raise OSError("目标盘剩余空间不足。")
    report.update(chunks_from_second=0, bytes_from_second=0)
    # Only the selected payload is staged. Check it again after the last write, before publication.
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".ke-salvage-") as temp:
        stage = Path(temp)
        for entry in chosen:
            _copy(root, second, stage, entry, report)
        _verify_stage(stage, chosen)
        stage.rename(ke._checked(target, new=True))
    return dict(report, action="take", ok=True, output_verified=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    for name, help_text in (("plan", "只读分块清单，列出文件和所需字节。"), ("take", "取回所选文件并复读。")):
        cmd = commands.add_parser(name, help=help_text, allow_abbrev=False)
        if name == "take":
            cmd.add_argument("root", help="第一份 KE 根目录")
            cmd.add_argument("target", help="必须尚不存在的目标目录")
            cmd.add_argument("--second", help="可选的同版第二份根目录")
            cmd.add_argument("--budget-bytes", type=int, required=True, help="允许取回的文件总字节数上限")
        cmd.add_argument("manifest", help="独立保存的 ke-integrity-v1 分块清单")
        cmd.add_argument("--sha256", dest="pin", required=True, help="事先另存的分块清单 SHA-256")
        cmd.add_argument("--scope", default="core", help="默认 core 只取两份小册，或指定 path:resources/manuals")
    args = vars(parser.parse_args(argv))
    action = args.pop("action")
    try:
        result = (plan if action == "plan" else take)(**args)
    except (OSError, ValueError, RecursionError) as error:
        print(json.dumps(dict(ok=False, error=str(error)), ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
