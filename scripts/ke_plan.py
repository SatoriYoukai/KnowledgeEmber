"""Plan a Windows x64 Knowledge Ember build from the checkout, without network or writes."""

import argparse
import hashlib
import json
from pathlib import Path
import runpy
import sys

if __package__:
    from . import ke_catalog as catalog, ke_frontier as frontier, ke_inputs
else:
    import ke_catalog as catalog
    import ke_frontier as frontier
    import ke_inputs

ROOT = Path(__file__).resolve().parents[1]
require = catalog.require
CAPACITIES = tuple(option[0] for option in frontier.OPTIONS)


def read(name):
    return json.loads((ROOT / name).read_bytes(), object_pairs_hook=catalog.pairs)


def select_modules(assembly, modules):
    """Resolve runtime dependencies before consumers. A built-in wiki also uses the web service."""
    selected, visiting = {}, set()

    def visit(key):
        if key in selected:
            return
        require(key not in visiting, f"Dependency cycle at {key}")
        visiting.add(key)
        mod = modules[key]
        requires = list(mod["runtime"])
        if key == "wiki" and "ke-web" not in requires:
            requires.append("ke-web")
        for dependency in requires:
            visit(dependency)
        visiting.remove(key)
        selected[key] = dict(mod, runtime=requires)

    visit("manuals")
    for name in assembly:
        visit("ke-web" if name == "web" else name)
    return selected


def add_download(index, row, use):
    """One cache entry may have several source URLs, purposes and installation paths."""
    catalog.check_record(row)
    source = catalog.https(row["url"])
    require(not source.query and not source.path.lower().endswith(".pmtiles"), "Invalid direct URL")
    name, algo = catalog.cache_name(row), catalog.digest(row)
    record = index.setdefault(name, {
        "url": row["url"], "bytes": row["bytes"], algo: row[algo],
        "cache": ".ke/assets/" + name, "uses": [],
    })
    require(record["bytes"] == row["bytes"], f"Inconsistent size for {name}")
    if row["url"] != record["url"]:
        use = dict(use, url=row["url"])
    record["uses"].append(dict(use, id=row["id"]))


def add_models(media, index):
    ids = read("config/profiles.json")[media["profile"]]
    require(isinstance(ids, list) and ids and len(ids) == len(set(ids)), "Missing or repeated profile ID")
    prep = runpy.run_path(str(ROOT / "prepare-ke.py"))
    rows = prep["load_assets"](False, ids)
    manifest = read("assets.json")
    require(rows == [a for a in manifest["assets"] if a["id"] in ids], "Inconsistent asset manifest")
    qwen = read("config/qwen4-source-checks.json")
    shards = set(qwen["primary"]["shard_names"])
    runtimes = read("config/runtime-files.json")
    installed = 0
    for row in rows:
        require("windows-x64" in row["platforms"], "Expected a Windows x64 asset")
        if row["kind"] == "file":
            if row["id"].startswith("qwen4-"):
                name = row["url"].rsplit("/", 1)[1]
                pin = qwen["git_lfs"][name]
                require(row["sha256"] == pin["lfs_sha256"] and row["bytes"] == pin["lfs_bytes"]
                        and name == Path(row["target"]).name, "Qwen4 file lock mismatch")
                shards.discard(name)
            installed += row["bytes"]
        else:
            files = runtimes[row["sha256"]]
            require(files, f"Empty unpacked runtime lock for {row['id']}")
            for file in files:
                catalog.check_record(file)
                prep["safe_path"](file["path"])
                installed += file["bytes"]
        action = "copy" if row["kind"] == "file" else "extract"
        add_download(index, row, dict(module="profile", action=action, target=row["target"]))
    if any(row["id"].startswith("qwen4-") for row in rows):
        require(not shards, "Incomplete Qwen4 shard set")
    require(sum(r["bytes"] for r in index.values()) == media["model_and_runtime_download_bytes"],
            "Model download size differs from frontier")
    expected = installed + frontier.BASE + sum(frontier.MODULE[k] for k in media["modules"])
    require(expected == media["estimated_base_bytes"], "Runtime locks differ from frontier")
    return installed, prep["RESERVE"]


def manuals(selection):
    source = runpy.run_path(str(ROOT / selection["manuals"]["builder"]))
    pdfs = {a["id"]: a for a in source["PDFS"]}
    evidence = {a["id"]: a for a in source["EVIDENCE"]}
    items = selection["manuals"]["inputs"]
    require(len(pdfs) == 4 and len(items) == len(pdfs) + len(evidence), "Incomplete manual locks")
    originals = [a["id"] for a in source["TEXTS"]] + [
        "government-flood-drought-plan-2022", "prc-emergency-response-law-2024"]
    for row in items:
        pdf = row["kind"] == "download"
        expected = (pdfs if pdf else evidence)[row["id"]]
        require(row["url"] == expected["url" if pdf else "source_url"]
                and row["sha256"] == expected["sha256"] and row["bytes"] == expected["bytes"]
                and (pdf or row["kind"] == "archive" and row["path"] == "resources/manuals/" + expected["href"]),
                "Manual source lock mismatch")
    return {key: "resources/manuals/" + catalog.relative(p["href"]) for key, p in pdfs.items()}, originals


def range_source(module):
    source, = [a for a in module["inputs"] if a["kind"] == "range"]
    script = runpy.run_path(str(ROOT / module["builder"]))
    path = "config/maps/map-range-budget-seed.json"
    data = (ROOT / path).read_bytes()
    seed = json.loads(data, object_pairs_hook=catalog.pairs)
    sha = hashlib.sha256(data).hexdigest()
    region = read("config/maps/zhejiang-boundary.json")
    boundary, = [a for a in module["inputs"] if a["kind"] == "repo"]
    require(sha == script["BUDGET_SEED_SHA256"] and seed["schema"] == 1
            and source["url"] == seed["source_url"] == script["SOURCE_URL"]
            and region["sha256"] == seed["region_sha256"] == boundary["sha256"]
            and region["bytes"] == boundary["bytes"]
            and source["blake3"] == script["SOURCE_BLAKE3"] and source["bytes"] == script["SOURCE_BYTES"]
            and source["limit_bytes"] == seed["limit_bytes"] == script["TRANSFER_LIMIT"]
            and seed["baseline_bytes"] == script["BUDGET_BASELINE"]
            and seed["remaining_bytes_at_opening"] == seed["limit_bytes"] - seed["baseline_bytes"],
            "Map source, region or budget lock mismatch")
    return (dict(source, baseline_bytes=seed["baseline_bytes"],
                 remaining_bytes_at_opening=seed["remaining_bytes_at_opening"],
                 ledger=".ke/staging/maps/" + script["BUDGET_FILENAME"], current_remaining_bytes=None,
                 builder=module["builder"], full_download_allowed=False),
            dict(kind="repo", module="maps", path=path, bytes=len(data), sha256=sha))


def recipes(selection, assembly):
    config = read("config/components.json")
    require(config["schema"] == 2, "Unknown component format")
    result = {k: dict(label=m["label"], requires=m["runtime"], builder=m["builder"], note=m["note"])
              for k, m in selection.items()}
    for component in config["components"]:
        if component["module"] in assembly:
            key = component["id"]
            result[key]["receipt"] = (".ke/" + catalog.relative(component["source"]) + "/"
                                      + catalog.relative(component["receipt"]))
    for key in selection.keys() - {"wiki", "manuals"}:
        require(result[key]["builder"] and "receipt" in result[key], f"No assembly recipe for {key}")
    return result


def collect(selection, index, wiki_mirror=None):
    pdfs, originals = manuals(selection)
    repo, ranges, archive, seed_modules = [], [], [], []
    seed_bytes = 0
    for key, mod in selection.items():
        repo.extend(dict(r, kind="review", module=key) for r in mod.get("review_files", []))
        if key == "maps":
            info, seed = range_source(mod)
            ranges.append(info)
            repo.append(seed)
        for row in mod["inputs"]:
            if row["kind"] == "repo":
                repo.append(dict(row, module=key))
            elif row["kind"] == "archive":
                require(key == "manuals", f"Unexpected historical input for {key}")
                archive.append(row)
            elif row["kind"] == "download":
                use = dict(module=key, action="build")
                if key == "wiki":
                    wiki = read("config/wiki-content-windows-x64.json")
                    url = wiki["source"]
                    if wiki_mirror is not None:
                        url = ke_inputs.ke_fetch.mirror_url(dict(row, url=url), wiki_mirror)
                    require(url == row["url"] and wiki["bytes"] == row["bytes"]
                            and wiki["sha256"] == row["sha256"], "ZIM lock mismatch")
                    use.update(action="copy", target=catalog.relative(wiki["target"]))
                elif key == "manuals":
                    use.update(action="copy", target=pdfs[row["id"]])
                elif "seed" in row:
                    use["seed"] = ".ke/" + row["seed"]
                    seed_bytes += row["bytes"]
                    if key not in seed_modules:
                        seed_modules.append(key)
                add_download(index, row, use)
    return repo, ranges, dict(included=False, originals=originals, snapshots=archive), seed_modules, seed_bytes


def steps(media, selection, budget, seeds, map_text=False, wiki_mirror=None):
    profile, capacity = media["profile"], media["capacity_gb"]
    if "retained" in media:
        capacity = f"{capacity}-{profile}"
    names = " ".join(selection)
    preview = f".ke/preview-{capacity}"
    recipe = f".ke/release-{capacity}.json"
    prepare = f"python -B prepare-ke.py --profile {profile} --destination $preview"
    release = f"python -B scripts/ke_release.py --profile {profile} --preview $preview"
    if media["modules"]:
        release += " --modules " + " ".join(media["modules"])
    release += f" --destination .ke/release-{capacity} --out {recipe} --limit-gb {media['ceiling_gb']}"
    assemble = f"python -B scripts/assemble-release.py --config {recipe}"
    tasks = []

    def step(check, *commands):
        tasks.append(dict(before=check, commands=list(commands)))

    step("在干净克隆根目录的同一 Windows x64 PowerShell 会话逐条检查退出码。失败即停，使用空的专用输出目录。",
         '$env:PYTHONUTF8 = "1"', f'$preview = Join-Path (Get-Location) "{preview}"',
         prepare + " --plan", r".\scripts\build-launcher.ps1 -Test")
    if map_text:
        step("先取四份冻结正文。已有同版 .ke/map-text 时只执行 verify。没有核验历史网页字节。",
             "python -I -B scripts/ke_map_text.py plan",
             "if (-not (Test-Path -LiteralPath .ke)) { New-Item -ItemType Directory -Path .ke -ErrorAction Stop }",
             f"python -I -B scripts/ke_map_text.py fetch --out .ke/map-text --budget-bytes {ke_inputs.ke_map_text.BUDGET}",
             "python -I -B scripts/ke_map_text.py verify --out .ke/map-text")
    text_arg = " --map-text" if map_text else ""
    opts = text_arg + (f" --wiki-mirror {wiki_mirror}" if wiki_mirror else "")
    fetcher = "python -B scripts/" + ("ke_inputs.py" if opts else "ke_catalog.py")
    step("确认下载量、制作盘空间、来源和许可，批准联网后串行获取。每个预算只约束对应脚本。",
         f"{fetcher} fetch{opts} --budget-bytes {budget} {names}",
         f"{fetcher} verify{opts} {names}")
    if seeds:
        seed_cmd = "ke_inputs.py seed --map-text" if map_text else "ke_catalog.py seed"
        step("仅复制构建需要的暂存输入。" + ("组装直接使用已验的 ZIM 缓存。" if "wiki" in selection else ""),
             "python -B scripts/" + seed_cmd + " " + " ".join(seeds))
    for name, mod in selection.items():
        builder = mod["builder"]
        command = f"python -B {builder}"
        if name == "manuals":
            step("默认只生成四份 PDF。历史原文另按 docs/CONTENT.md 核验，禁止整目录导入。",
                 command + " --pdf-only --destination package/resources/manuals",
                 command + " --verify --destination package/resources/manuals")
        elif name == "ke-web":
            step(mod["label"], f"./{builder} -VerifyInputs", f"./{builder} -Offline")
        elif name == "kiwix":
            step("核对 Kiwix 签名与来源。", command + " --phase acquire", command + " --phase build")
        elif name == "maps":
            step("仅专用 Range。先核对原累计账本。旧账本丢失立即停止并恢复。"
                 "确认从未使用过的新工作区才按 docs/MODULES.md 完成首次登记。禁止整包下载。",
                 command + (" --verified-source-text .ke/map-text" if map_text else ""))
        elif name == "glyphs":
            step(mod["label"], "node " + builder)
        elif name == "codex":
            step("仅在可信工作区构建并验证编程工具。", command, command + " --verify")
        elif name in {"map-ui", "ocr", "whisper"}:
            step(mod["label"], command)
        else:
            require(name == "wiki" and builder is None, f"Unknown build step for {name}")
    step("核对模型和运行器总量。此预算包括缓存命中，预览和解压另占空间。",
         prepare + f" --budget-bytes {media['model_and_runtime_download_bytes']}")
    step("核对档位、构建收据、目标与空间。先将预检输出中的 expected_manifest_sha256 另存到盘外。",
         release, assemble + " --plan")
    step("仅当 ready 为 true、无缺项、目标为空、预期主清单摘要已另存时继续。将同一摘要用于组装和复验。",
         "$releasePin = Read-Host '输入预检时另存的主清单 SHA-256'",
         "if ($releasePin -notmatch '^[0-9a-fA-F]{64}$') { throw '主清单摘要格式有误' }",
         assemble + " --expect-manifest $releasePin",
         assemble + " --verify --manifest-sha256 $releasePin")
    step("核对复验结果 ok、pin_checked 均为 true，untracked_files 为空。生成盘外分块清单，另存其摘要和清单。"
         "后续按 docs/INTEGRITY.md 做交接检查。另做断网实测与分发审核。",
         f"python -I -B scripts/ke_integrity.py create .ke/release-{capacity} .ke/integrity-{capacity}.json"
         " --release-sha256 $releasePin")
    return tasks


def plan(capacity, profile=None, *, map_text=False, wiki_mirror=None):
    if profile is None:
        matches = [row for row in frontier.frontier() if row["capacity_gb"] == capacity]
    else:
        matches = [row for row in frontier.same_disk(capacity) if row["profile"] == profile]
    require(len(matches) == 1, "No matching build fits this capacity and reserve. Check ke_frontier.py.")
    media = matches[0]
    selection = select_modules(media["modules"], catalog.read_catalog())
    selection = ke_inputs.select(selection, map_text, wiki_mirror)
    direct = {}
    installed, reserve = add_models(media, direct)
    repo, ranges, archive, seeds, seed_bytes = collect(selection, direct, wiki_mirror)
    downloads = list(direct.values())
    total = sum(row["bytes"] for row in downloads)
    budget = catalog.plan(selection)["download_bytes"]
    report = dict(
        schema=1, status="distribution_blocked", media=media, modules=recipes(selection, media["modules"]),
        download_count=len(downloads), download_bytes=total, catalog_download_bytes=budget,
        downloads=downloads, range_only=ranges, repository_inputs=repo, optional_archive=archive,
        staging=dict(cache_bytes=total, seed_copy_bytes=seed_bytes, preview_model_runtime_bytes=installed,
                     free_space_reserve_bytes=reserve, peak_bytes=None),
        steps=steps(media, selection, budget, seeds, map_text, wiki_mirror),
    )
    if map_text:
        report["map_text"] = ke_inputs.text_plan()
        report["staging"]["map_text_bytes"] = report["map_text"]["text_bytes"]
    if wiki_mirror:
        report["wiki_mirror"] = wiki_mirror
    return report


def render(report):
    m, s = report["media"], report["staging"]
    yield f"{m['capacity_gb']} GB / {m['profile']} / Windows x64 / {report['status']}  离线计划，未执行"
    yield (f"直取 {report['download_count']} 件，共 {report['download_bytes']} B，按哈希去重。"
           f"模型和运行器 {m['model_and_runtime_download_bytes']} B，目录 {report['catalog_download_bytes']} B。")
    yield (f"制作机缓存 {s['cache_bytes']} B，seed 副本 {s['seed_copy_bytes']} B，"
           f"预览模型与运行器 {s['preview_model_runtime_bytes']} B。另留 {s['free_space_reserve_bytes']} B，"
           "构建、解压和组装副本另算，峰值未知。")
    yield (f"介质基础估计 {m['estimated_base_bytes']} B，拟增资料 {m['proposed_content_gb']} GB，"
           f"恢复预留 {m['recovery_reserve_gb']} GB，共估 {m['projected_bytes']} B，"
           f"上限 {m['ceiling_gb']} GB。拟增和预留未生成。")
    if "retained" in m:
        yield (f"同盘备选。另存大模型 {'、'.join(m['retained']) or '无'}。"
               f"扣除恢复预留，新增资料预算合计最多 {m['content_budget_bytes']} B，已含拟增资料。")
    if "map_text" in report:
        block = report["map_text"]
        yield (f"四份地图来源正文另取，交付文本 {block['text_bytes']} B，响应载荷另限 {block['budget_bytes']} B。"
               "只核验冻结正文，不宣称原 HTML 相同。")
    yield "\n模块与依赖"
    for key, mod in report["modules"].items():
        yield f"{key}  {mod['label']}  依赖 {', '.join(mod['requires']) or '-'}  {mod.get('receipt', '')}"
        yield "  " + mod["note"]
    yield "\n直取清单（空缓存，不含重试、构建脚本和 Range）"
    for item in report["downloads"]:
        algo = catalog.digest(item)
        yield f"{item['bytes']} B  {algo}={item[algo]}  {item['url']}"
        yield "  " + item["cache"]
        for use in item["uses"]:
            yield (f"  {use['module']}/{use['id']}  {use['action']}  "
                   f"{use.get('target', use.get('seed', ''))} {use.get('url', '')}").rstrip()
    if report["range_only"]:
        yield "\n仅专用 Range（禁止整包下载，整包 BLAKE3 未复验，当前余额以原账本为准）"
        for row in report["range_only"]:
            yield f"{row['url']}  全球源 {row['bytes']} B  blake3={row['blake3']}"
            yield (f"  {row['ledger']}  累计上限 {row['limit_bytes']} B，"
                   f"基线 {row['baseline_bytes']} B，初始剩余 {row['remaining_bytes_at_opening']} B")
    history = report["optional_archive"]
    yield "\n可选历史原文（默认不含）  " + ", ".join(history["originals"])
    for title, items in (("历史快照", history["snapshots"]), ("模块随仓库输入", report["repository_inputs"])):
        yield f"\n{title}（网址只溯源，不下载）"
        for item in items:
            yield f"{item['path']}  {item['bytes']} B  sha256={item['sha256']}  {item.get('url', '')}".rstrip()
    yield "\n后续步骤（未执行）"
    for i, task in enumerate(report["steps"], 1):
        yield f"{i}. {task['before']}"
        yield from ("  " + line for line in task["commands"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capacity", required=True, type=int, choices=CAPACITIES, help="Decimal GB")
    parser.add_argument("--profile", choices=frontier.FULL_PROFILES,
                        help="Optional full-library choice from ke_frontier.py --compare-gb")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--map-text", action="store_true", help="Verify the four map texts separately")
    parser.add_argument("--wiki-mirror", choices=sorted(ke_inputs.ke_fetch.WIKI_MIRRORS))
    args = parser.parse_args(argv)
    try:
        report = plan(args.capacity, args.profile, map_text=args.map_text, wiki_mirror=args.wiki_mirror)
        print(json.dumps(report, indent=2) if args.json else "\n".join(render(report)))
    except (ValueError, TypeError, KeyError, OSError, AttributeError, IndexError) as exc:
        parser.error(f"Cannot plan from these locks: {exc}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
