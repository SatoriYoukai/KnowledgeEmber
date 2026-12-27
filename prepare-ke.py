"""Prepare a pinned legacy v0.2 KE drive (schema 1 assets.json + config/profiles.json) while online.

Boundary note (M-19A):
- This script manages the legacy v0.2 schema-1 workflow (`assets.json` + v0.2 profiles:
  rescue, field, balanced, qwen4, community, archive, legacy).
- For v0.3 schema-2 adaptive drives (`config/v03-manifest.json`, profiles `v03-pocket`..`v03-archive`
  and opt-in `addon-35b`, multi-mirror failover, and same-volume hardlink assembly), use
  `scripts/ke_builder.py plan / fetch / assemble` instead.
The end-user launcher runs offline.
"""

import argparse
import importlib.util
from contextlib import contextmanager
import errno
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import zipfile


GIB = 1024**3
LIMIT = 460_000_000_000
RESERVE = 5 * GIB
HERE = Path(__file__).resolve().parent
ALLOWED_HOSTS = {"github.com", "huggingface.co"}
RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL"}
RESERVED_NAMES.update(f"{prefix}{number}" for prefix in ("COM", "LPT") for number in range(1, 10))
RESERVED_NAMES.update(f"{prefix}{number}" for prefix in ("COM", "LPT") for number in "¹²³")


def digest(path):
    sha256 = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha256.update(chunk)
    return sha256.hexdigest()


def safe_path(name):
    if not isinstance(name, str) or not name or "\\" in name or ":" in name:
        raise ValueError(f"不安全的相对路径 {name!r}")
    relative = PurePosixPath(name)
    parts = name.split("/")
    if relative.is_absolute() or any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"不安全的相对路径 {name!r}")
    for part in parts:
        if (part.endswith((".", " ")) or any(ord(character) < 32 or character in '<>\"|?*' for character in part)
                or part.split(".", 1)[0].rstrip(" ").upper() in RESERVED_NAMES):
            raise ValueError(f"路径包含不支持的名称 {name!r}")
    return Path(*parts)


def output_path(root, name):
    path = root / safe_path(name)
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError as error:
        raise ValueError(f"路径通过链接超出目标目录 {path}") from error
    if path.is_symlink():
        raise ValueError(f"目标不能是符号链接 {path}")
    return path


def validate_asset(asset):
    key = asset["id"]
    if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9._-]+", key) or key in {".", ".."}:
        raise ValueError(f"资产编号无效 {key!r}")
    target = safe_path(asset["target"])
    if target.parts[0] not in {"models", "runtimes"}:
        raise ValueError(f"资产路径超出模型或运行器目录 {target}")
    if not any(asset["url"].startswith(f"https://{host}/") for host in ALLOWED_HOSTS):
        raise ValueError(f"资产下载来源不在已知范围 {key}")
    if asset["kind"] not in {"archive", "file"}:
        raise ValueError(f"无法识别资产类型 {key}")
    if not isinstance(asset.get("sha256"), str) or not re.fullmatch(r"[a-fA-F0-9]{64}", asset["sha256"]):
        raise ValueError(f"资产缺少固定 SHA-256 {key}")
    if type(asset.get("bytes")) is not int or not 0 < asset["bytes"] <= LIMIT:
        raise ValueError(f"资产缺少有效的固定字节数 {key}")


def load_assets(include_optional, selected_ids=None):
    manifest = json.loads((HERE / "assets.json").read_text(encoding="utf-8-sig"))
    if manifest["schema"] != 1:
        raise ValueError("无法识别资产清单版本。")
    known_ids = [asset["id"] for asset in manifest["assets"]]
    if len(set(known_ids)) != len(known_ids):
        raise ValueError("资产清单包含重复编号。")
    if selected_ids:
        unknown = set(selected_ids) - set(known_ids)
        if unknown:
            raise ValueError(f"资产编号不存在 {', '.join(sorted(unknown))}")
        assets = [asset for asset in manifest["assets"] if asset["id"] in selected_ids]
    else:
        assets = [asset for asset in manifest["assets"] if include_optional or not asset["optional"]]
    if not assets:
        raise ValueError("没有选中任何资产。")
    for asset in assets:
        validate_asset(asset)
    return assets


def check_space(destination, additional_bytes):
    existing = destination
    while not existing.exists() and existing != existing.parent:
        existing = existing.parent
    if shutil.disk_usage(existing).free < additional_bytes + RESERVE:
        raise OSError(f"空间不足 {destination}。准备过程需另留至少 5 GiB 可用空间。")


def verify(path, expected_hash, expected_bytes=None):
    return (path.is_file() and not path.is_symlink()
            and (expected_bytes is None or path.stat().st_size == expected_bytes)
            and digest(path) == expected_hash.lower())


def existing_matches(path, expected_hash, expected_bytes=None):
    if not path.exists() and not path.is_symlink():
        return False
    if not verify(path, expected_hash, expected_bytes):
        raise ValueError(f"已有文件校验失败，保留原文件 {path}。请检查或选用新的输出目录。")
    return True


def atomic_copy(source, output, expected_hash, expected_bytes):
    if existing_matches(output, expected_hash, expected_bytes):
        return
    check_space(output, expected_bytes)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".ke-", suffix=".partial", delete=False) as stream:
            temporary = Path(stream.name)
            with source.open("rb") as read:
                shutil.copyfileobj(read, stream, 1024 * 1024)
            stream.flush()
            os.fsync(stream.fileno())
        if not verify(temporary, expected_hash, expected_bytes):
            raise ValueError(f"复制未通过校验，原文件保留 {source}")
        shutil.copymode(source, temporary)
        if not existing_matches(output, expected_hash, expected_bytes):
            temporary.replace(output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def retain_failed_partial(partial):
    failed = partial.with_name(f"{partial.stem}.failed-{time.time_ns()}.part")
    partial.rename(failed)
    print(f"保留失败下载 {failed}", flush=True)


def download(asset, staging, curl):
    partial = staging / f"{asset['sha256'].lower()}.part"
    if verify(partial, asset["sha256"], asset["bytes"]):
        return partial
    if partial.exists() and partial.stat().st_size >= asset["bytes"]:
        retain_failed_partial(partial)
    check_space(staging, asset["bytes"] - (partial.stat().st_size if partial.exists() else 0))
    common = [curl, "--disable", "--fail", "--location", "--proto", "=https", "--proto-redir", "=https",
              "--connect-timeout", "15", "--speed-limit", "1024", "--speed-time", "120", "--retry", "2", "--output", str(partial)]
    status = subprocess.run([*common, "--continue-at", "-", asset["url"]], check=False)
    if status.returncode == 33 and partial.exists():
        retain_failed_partial(partial)
        status = subprocess.run([*common, asset["url"]], check=False)
    if status.returncode:
        raise OSError(f"下载未完成 {asset['id']}，暂存保留于 {partial}。curl 退出码 {status.returncode}。")
    if not verify(partial, asset["sha256"], asset["bytes"]):
        raise ValueError(f"下载未通过固定大小及 SHA-256 校验，保留于暂存区 {partial}")
    return partial


def cached_asset(asset, asset_store, staging, curl, existing_output=None):
    cached = output_path(asset_store, f"{asset['sha256'].lower()}.asset")
    if existing_matches(cached, asset["sha256"], asset["bytes"]):
        return cached
    if existing_output is not None and existing_matches(existing_output, asset["sha256"], asset["bytes"]):
        atomic_copy(existing_output, cached, asset["sha256"], asset["bytes"])
        return cached
    partial = download(asset, staging, curl)
    try:
        partial.replace(cached)
    except OSError as error:
        if error.errno != errno.EXDEV and getattr(error, "winerror", None) != 17:
            raise
        atomic_copy(partial, cached, asset["sha256"], asset["bytes"])
        partial.unlink()
    return cached


def extract_windows(archive, target, staging, asset):
    with zipfile.ZipFile(archive) as source:
        entries = [(safe_path(entry.filename), entry) for entry in source.infolist() if not entry.is_dir()]
        if not entries:
            raise ValueError(f"运行器归档为空 {archive.name}")
        if any(stat.S_ISLNK(entry.external_attr >> 16) for _, entry in entries):
            raise ValueError(f"Windows 运行器归档中出现符号链接 {archive.name}")
        roots = {path.parts[0] for path, _ in entries}
        if len(roots) == 1 and all(len(path.parts) > 1 for path, _ in entries):
            entries = [(Path(*path.parts[1:]), entry) for path, entry in entries]
        names = [path.as_posix().casefold() for path, _ in entries]
        if len(set(names)) != len(names):
            raise ValueError(f"运行器归档包含重复路径 {asset['id']}")
        check_space(staging, sum(entry.file_size for _, entry in entries))
        with tempfile.TemporaryDirectory(dir=staging, prefix=f"{asset['id']}-") as temporary:
            extracted = Path(temporary)
            files = []
            for path, entry in entries:
                local = extracted / path
                local.parent.mkdir(parents=True, exist_ok=True)
                with source.open(entry) as read, local.open("wb") as write:
                    shutil.copyfileobj(read, write, 1024 * 1024)
                output = output_path(target, path.as_posix())
                sha256 = digest(local)
                existing_matches(output, sha256, entry.file_size)
                files.append((local, output, sha256, entry.file_size))
            for local, output, sha256, size in files:
                atomic_copy(local, output, sha256, size)


def prepare_asset(asset, destination, staging, curl, asset_store):
    target = output_path(destination, asset["target"])
    if asset["kind"] == "file" or not target.name.startswith(("windows-", "qwen4-windows-")):
        output = target if asset["kind"] == "file" else output_path(target, "runtime.tar.gz")
        existing_matches(output, asset["sha256"], asset["bytes"])
        cached = cached_asset(asset, asset_store, staging, curl, output)
        atomic_copy(cached, output, asset["sha256"], asset["bytes"])
    else:
        cached = cached_asset(asset, asset_store, staging, curl)
        extract_windows(cached, target, staging, asset)
    print(f"已校验并准备 {asset['id']}", flush=True)


@contextmanager
def prepare_locks(destination, asset_store, staging):
    locks = [asset_store / ".prepare.lock", staging / "prepare.lock",
             destination.parent / f".{destination.name}.ke-prepare.lock"]
    acquired = []
    try:
        for lock in sorted(locks, key=lambda path: str(path).casefold()):
            lock.parent.mkdir(parents=True, exist_ok=True)
            try:
                handle = lock.open("x", encoding="ascii")
            except FileExistsError as error:
                raise OSError(f"正在制盘或上次异常退出。确认程序已关闭后检查 {lock}。") from error
            acquired.append((lock, handle))
            handle.write(str(os.getpid()))
            handle.flush()
        yield
    finally:
        for lock, handle in reversed(acquired):
            handle.close()
            lock.unlink(missing_ok=True)


def verify_manuals(package_root):
    directory = package_root / "resources" / "manuals"
    if directory.exists() or directory.is_symlink():
        spec = importlib.util.spec_from_file_location("ke_manuals", HERE / "scripts" / "prepare-manuals.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.verify_existing(directory)


def search_bytes(root):
    spec = importlib.util.spec_from_file_location("ke_search", HERE / "scripts" / "ke_search.py")
    search = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(search)
    return search.render(root).encode("utf-8")


def package_list():
    """The source checkout may contain additional local files. Do not distribute them."""
    spec = json.loads((HERE / "config" / "package-files.json").read_bytes())
    if spec.get("schema") != 1 or not isinstance(spec.get("files"), list) or not spec["files"]:
        raise ValueError("Invalid package file list")
    seen = set()
    for item in [*spec["files"], "package/Start-KE.exe"]:
        rel = safe_path(item)
        if item not in {"LICENSE", "THIRD-PARTY.md", "config/tier-a-rules.json"} and rel.parts[0] not in {"package", "core", "licenses", "offgrid-power", "examples"}:
            raise ValueError(f"Unrecognized package source {item}")
        name = rel.relative_to("package").as_posix() if rel.parts[0] == "package" else item
        if name.casefold() in seen or name.casefold().startswith("resources/manuals/"):
            raise ValueError(f"Duplicate or reserved package path {name}")
        seen.add(name.casefold())
        yield HERE / rel, name


def plain_source(path):
    folder = HERE
    for part in path.relative_to(HERE).parts:
        folder /= part
        info = folder.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError(f"Package source is a link or reparse point {folder}")
    if not path.is_file():
        raise ValueError(f"Package source missing {path}")
    return path


def package_sources():
    files = [(plain_source(path), name) for path, name in package_list()]
    package = HERE / "package"
    verify_manuals(package)
    manuals = package / "resources" / "manuals"
    if manuals.exists():
        files.extend((plain_source(path), path.relative_to(package).as_posix())
                     for path in sorted(manuals.rglob("*")) if path.is_file())
    return files


def publish_package(destination, assets):
    verify_manuals(destination)
    files = [(path, output_path(destination, name)) for path, name in package_sources()]
    for source, output in files:
        existing_matches(output, digest(source), source.stat().st_size)
    receipt = output_path(destination, "assets.json")
    merged = {}
    if receipt.exists():
        previous = json.loads(receipt.read_text(encoding="utf-8"))
        if previous["schema"] != 1:
            raise ValueError(f"已有资产清单无法识别，保留原文件 {receipt}")
        for asset in previous["assets"]:
            validate_asset(asset)
            if asset["id"] in merged:
                raise ValueError(f"已有资产清单包含重复编号，保留原文件 {receipt}")
            merged[asset["id"]] = asset
    for asset in assets:
        previous = merged.get(asset["id"])
        if previous and (previous["sha256"].lower(), previous["target"]) != (asset["sha256"].lower(), asset["target"]):
            raise ValueError(f"已有资产版本不同 {asset['id']}。请选用新的输出目录。")
        merged[asset["id"]] = asset
    encoded = (json.dumps({"schema": 1, "assets": list(merged.values())}, indent=2) + "\n").encode("utf-8")
    total = sum(path.stat().st_size for path in destination.rglob("*") if path.is_file())
    total += sum(source.stat().st_size for source, output in files if not output.exists())
    total += len(encoded) - (receipt.stat().st_size if receipt.exists() else 0)
    if total > LIMIT:
        raise ValueError("制盘目录已超过 460 GB，请检查是否混入其他资料。")
    for source, output in files:
        atomic_copy(source, output, digest(source), source.stat().st_size)
    if (HERE / "core").is_dir():
        index = search_bytes(destination)
        out = output_path(destination, "find.html")
        if total + (0 if out.exists() else len(index)) > LIMIT:
            raise ValueError("No space for offline index in release budget")
        with tempfile.TemporaryDirectory(dir=destination) as t:
            source = Path(t) / "find.html"
            source.write_bytes(index)
            atomic_copy(source, out, hashlib.sha256(index).hexdigest(), len(index))
    with tempfile.NamedTemporaryFile(dir=destination, prefix=".ke-manifest-", delete=False) as stream:
        pending = Path(stream.name)
        try:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            pending.unlink(missing_ok=True)
            raise
    try:
        pending.replace(receipt)
    finally:
        pending.unlink(missing_ok=True)


def evaluation_options():
    files = []
    for folder in ("evaluation", "alternatives"):
        files += sorted((HERE / "config" / folder).glob("assets-*.json"))
    return {path.stem[7:]: path for path in files}


def evaluation_assets(name):
    opts = evaluation_options()
    if name not in opts:
        raise ValueError(f"Unknown evaluation: {name}")
    pack = json.loads(opts[name].read_bytes())
    if pack["schema"] != 1 or not pack["assets"]:
        raise ValueError("Empty or unknown evaluation schema")
    for item in pack["assets"]:
        validate_asset(item)
    return pack["assets"]


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog=(
            "Version boundary: prepare-ke.py handles legacy v0.2 schema-1 assets.json profiles only. "
            "For v0.3 schema-2 profiles (v03-community, addon-35b, etc.), run "
            "`python -B scripts/ke_builder.py plan|fetch|assemble`."
        ),
    )
    parser.add_argument("--destination", type=Path, default=HERE / ".ke" / "preview-v0.2")
    parser.add_argument("--asset-store", type=Path, default=HERE / ".ke" / "assets")
    parser.add_argument("--staging", type=Path, default=HERE / ".ke" / "staging")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--evaluate", choices=sorted(evaluation_options()), help="独立下载评测候选，不制作正式预览")
    parser.add_argument("--budget-bytes", type=int, help="按选定的不同文件总字节设上限，含缓存，不含传输重试")
    group.add_argument("--profile", choices=["rescue", "field", "balanced", "qwen4", "community", "archive", "legacy"])
    group.add_argument("--all", action="store_true", help="同时准备其他平台及可选模型")
    group.add_argument("--ids", nargs="+", help="仅准备指定的清单编号，以空格或逗号分隔")
    parser.add_argument("--plan", action="store_true", help="列出文件与目标路径，零下载和零写入")
    args = parser.parse_args()
    if args.evaluate:
        args.destination = ((HERE / ".ke") if args.destination == HERE / ".ke" / "preview-v0.2" else args.destination) / "evaluation" / args.evaluate
    paths = [args.destination, args.asset_store, args.staging]
    if any(not path.is_absolute() for path in paths):
        parser.error("目标目录、资产库和暂存区都须使用绝对路径。")
    destination, asset_store, staging = [path.resolve() for path in paths]
    paths = [destination, asset_store, staging]
    if any(path == Path(path.anchor) for path in paths):
        parser.error("请指定专用目录，不能使用磁盘根目录。")
    for index, path in enumerate(paths):
        if any(path.is_relative_to(other) or other.is_relative_to(path) for other in paths[index + 1:]):
            parser.error("目标目录、资产库和暂存区须相互独立，不能重叠。")
    selected_ids = {key for argument in (args.ids or []) for key in argument.split(",") if key}
    if args.ids is not None and not selected_ids:
        parser.error("--ids 必须包含至少一个资产编号。")
    if args.profile:
        profiles = json.loads((HERE / "config" / "profiles.json").read_text(encoding="utf-8"))
        selected_ids = set(profiles[args.profile])
        if not selected_ids:
            parser.error("空配置")
    assets = evaluation_assets(args.evaluate) if args.evaluate else load_assets(args.all, selected_ids)
    projected = sum({asset["sha256"]: asset["bytes"] for asset in assets}.values())
    if args.budget_bytes is not None and projected > args.budget_bytes:
        parser.error(f"所选资产合计 {projected} 字节，超过预算。")
    if args.evaluate and not args.plan and args.budget_bytes is None:
        parser.error("评测候选请明确 --budget-bytes，先用 --plan 获取总量。")
    if projected > LIMIT:
        raise ValueError("所选资产的下载体积超过 460 GB。")
    print(f"目标目录 {destination}")
    print(f"已校验资产库 {asset_store}")
    print(f"下载及解包暂存 {staging}")
    print(f"无缓存下载体积（按摘要去重） {projected} B ({projected / 1e9:.2f} GB)，发布体积另计解包及随盘文件")
    for asset in assets:
        print(f"  {asset['id']} → {asset['target']}")
    if args.plan:
        return
    verify_manuals(HERE / "package")
    verify_manuals(destination)
    curl = shutil.which("curl.exe" if os.name == "nt" else "curl")
    if not curl:
        raise OSError("制盘电脑需要 curl。启动离线助手时无需 curl。")
    if not args.evaluate and not (HERE / "package" / "Start-KE.exe").is_file():
        raise OSError("预览包缺少 Windows 启动器，请先构建启动器。")
    if not args.evaluate:
        package_sources()  # Check the complete source set before downloading large inputs.
    for path in paths:
        check_space(path, 0)
    with prepare_locks(destination, asset_store, staging):
        destination.mkdir(parents=True, exist_ok=True)
        for asset in assets:
            print(f"准备 {asset['id']}", flush=True)
            prepare_asset(asset, destination, staging, curl, asset_store)
        if args.evaluate:
            print(f"仅供单独评测，不适用正式启动器。目录 {destination}")
            return
        publish_package(destination, assets)
        print(f"所选资产准备完成。打开 {destination / 'guide.html'}。")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as error:
        print(f"KE 制盘失败：{error}", file=sys.stderr)
        sys.exit(1)
