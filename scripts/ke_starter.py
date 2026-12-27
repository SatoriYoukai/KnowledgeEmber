"""Create an offline starter from a clean KE checkout, with no donor archive or network."""
import argparse
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import sys
from zipfile import BadZipFile, ZIP_STORED, ZipFile, ZipInfo

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
try:
    import ke_integrity as fs
    import ke_pack as pack
    import ke_readings as readings
    import ke_seed as seed
finally:
    sys.path.pop(0)

# Pin the canonical member lists, independent of zlib and outer ZIP metadata.
KITS = {
    "pocket": (6, "f5afde88b91b92d7df007f40388b738ebf89fda4b3664064d7114d0dbad44327"),
    "practice": (12, "756fbadda0a234b16ff4aab99a4318ca677b5bc9078cfb406e620d80a22d55e5"),
    "readings": (8, "e42aa71461caef42a6448c3e37f9190deec6d6cd0041fdf8b8e69e959255f010"),
    "seed": (28, "d3d5f0f7b48965be2c7f32b8627738e990c74ff5f7050b625cc199cdeaa3ffcf"),
    "take": (7, "6392ecb8d3c08f4a516807101d035b68c152c077485b8a0c254142c65a6e31fe"),
    "repair": (18, "2adffa8140f826d4764dc5d651c647fc14d64851aad6576ca4972fad040bbff1"),
}
LONE = {
    "capacity.html": ("examples/capacity/index.html", "6cd4a71cc62a356912ef0d9b0562061f6a23b467f36bba596f51dcaf9b162b3f"),
    "ke_leaf.py": ("scripts/ke_leaf.py", "1fb7c1f867c39b9cddad3323380817b0ae6699d9b5136d20fd2901286fcc9d9f"),
}
UI = {"AGENTS.md": "starter/AGENT-GUIDE.md", "index.html": "starter/index.html",
      "paper.txt": "starter/paper.txt", "check.py": "starter/check.py"}
LIMIT = 1_000_000


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(data):
    return sha256(data).hexdigest()


def sums(files):
    return "".join(f"{digest(v)}  {k}\n" for k, v in sorted(files.items())).encode("utf8")


def frozen(key, data):
    """These are freshly generated in-memory archives. Never extract paths from a caller's ZIP."""
    count, pin = KITS[key]
    result = {}
    seen = set()
    with ZipFile(io.BytesIO(data)) as z:
        require(len(z.infolist()) == count and sum(i.file_size for i in z.infolist()) < 350_000,
                "Unexpected kit size: " + key)
        for i in z.infolist():
            name = i.filename
            normalized = fs._key(name)
            require(name == i.orig_filename and normalized not in seen and not i.is_dir()
                    and i.external_attr >> 16 == 0o100644 and 0 < i.file_size < 250_000
                    and Path(name).suffix.lower() not in {".pdf", ".exe", ".part", ".zip", ".gguf", ".zim"},
                    "Unexpected member in " + key)
            seen.add(normalized)
            result[name] = z.read(i)
    actual = result.pop("SHA256SUMS", None)
    require(actual == sums(result) and digest(actual) == pin, "Review kit changes before release: " + key)
    result["SHA256SUMS"] = actual
    return result


def read(name):
    src = fs._checked(ROOT/name)
    require(0 < src.stat().st_size <= 60_000, "Unexpected navigation file length")
    return src.read_bytes().replace(b"\r\n", b"\n")


def routes():
    python = ["python", "-I", "-B"]
    example = ["take/ke_fetch.py", "plan", "--capacity", "128", "--omit-map-pages",
               "--wiki-mirror", "kiwix", "--json"]
    reader = ["take/ke_fetch.py", "plan", "--capacity", "32", "--module", "ke-web", "ocr",
              "maps", "map-ui", "glyphs", "manuals", "--omit-map-pages", "--json"]
    paths = [
        ("pocket", "离线小册和空白台账", "pocket/core/index.html", [], 0),
        ("practice", "交接与翻格练习，可另取原件", "practice/index.html",
         [["practice/ke_practice.py", "plan"]], 34_663_897),
        ("readings", "另取纸盒、量杯和工具图解", "readings/AGENTS.md",
         [["readings/ke_readings.py", "plan"]], 6_947_850),
        ("seed", "重建静态直取版", "seed/AGENTS.md",
         [["seed/ke_sow.py", "plan", "--cache", "work-seed"]], 37_903_022),
        ("take", "列制盘输入。示例只算 128 GB 推荐方案直取件，地图另计", "take/AGENTS.md",
         [example, ["take/ke_map_text.py", "plan"]], 75_098_844_776),
        ("repair", "从独立清单找缺块，另备可信输入", "repair/AGENTS.md", [], None),
    ]
    records = []
    for name, goal, entry, plans, size in paths:
        count, sha = KITS[name]
        records.append(dict(key=name, goal=goal, entry=entry, folder=name, files=count,
                            instructions=name+("/先读我.txt" if name == "pocket" else "/AGENTS.md"),
                            sha256sums=sha, plan_argv=[python + row for row in plans],
                            cold_payload_bytes=size))
    return dict(schema="ke-starter-v1", distribution="distribution_blocked", directory=".",
                source="https://github.com/SatoriYoukai/KnowledgeEmber", minimum_python="3.10",
                offline_check_argv=python+["check.py"], includes_downloaded_assets=False,
                working_rule="核对独立摘要后先只读。按需把整份子目录复制到新工作区，再另外取件。",
                overlap="各行预算不可累加。seed 含 practice 的六份原件，并与 take 的四件机构 PDF 重合。",
                reader=dict(goal="只取无模型阅读版的六个模块输入。借用 32 GB 表筛选，另核地图正文和区域底图。",
                            plan_argv=python+reader, text_plan_argv=python+["take/ke_map_text.py", "plan"],
                            direct_count=52, cold_payload_bytes=422_439_119,
                            source_required_for_build=True, includes_regional_map=False,
                            instructions="AGENTS.md"),
                capacity_gb=[8, 32, 64, 128, 256, 512], plans="take/plans.json", capacity="capacity.html",
                paper="paper.txt", routes=records)


def contents():
    files = {target: read(name) for target, name in UI.items()}
    files["LICENSE-MIT.txt"] = pack.mit_notice()
    for target, (path, pin) in LONE.items():
        raw = read(path)
        require(digest(raw) == pin, "Recheck input: " + path)
        files[target] = raw
    for key, data in (("pocket", pack.archive(pocket=True)), ("practice", pack.archive(practice=True)),
                      ("readings", readings.packaging()), ("seed", seed.from_source()),
                      ("take", pack.archive()), ("repair", pack.archive(repair=True))):
        files.update({key+"/"+name: body for name, body in frozen(key, data).items()})
    doc = routes()
    require([r["key"] for r in doc["routes"]] == list(KITS), "Missing a route")
    for r in doc["routes"]:
        require(r["entry"] in files and r["instructions"] in files and
                all(args[3] in files and args[4] == "plan" for args in r["plan_argv"]),
                "Unresolved offline entry")
    files["routes.json"] = (json.dumps(doc, ensure_ascii=False, separators=(",", ":"))+"\n").encode("utf8")
    files["SHA256SUMS"] = sums(files)
    require(len(files) == 88 and sum(map(len, files.values())) < LIMIT, "Review changed member set")
    return files


def build():
    data = contents()
    buf = io.BytesIO()
    with ZipFile(buf, "w", compression=ZIP_STORED) as z:
        for name in sorted(data):
            info = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system, info.external_attr = 3, 0o100644 << 16
            z.writestr(info, data[name])
    raw = buf.getvalue()
    require(len(raw) < LIMIT, "Starter exceeded one decimal MB")
    with ZipFile(io.BytesIO(raw)) as z:
        require(z.namelist() == sorted(data) and all(z.read(k) == v for k, v in data.items()),
                "ZIP readback differed")
    return raw, dict(files=len(data), bytes=len(raw), unpacked_bytes=sum(map(len, data.values())),
                     sha256=digest(raw), sha256sums=digest(data["SHA256SUMS"]), downloads=False,
                     originals_verified=False, status="distribution_blocked")


def make(out=None, expect=None):
    require((out is None) == (expect is None), "Supply --out and the previous --expect-sha256 together")
    if out is not None:
        target = fs._checked(out, new=True)
        require(target.suffix.lower() == ".zip", "Expected a new ZIP path")
    raw, result = build()
    if out is not None:
        require(result["sha256"] == fs._hash(expect), "Unexpected starter digest")
        with target.open("xb") as stream:
            require(stream.write(raw) == len(raw), "Short write")
            stream.flush()
            os.fsync(stream.fileno())
        require(fs._checked(target).read_bytes() == raw, "Output changed")
    return result


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--out", type=Path, help="New ZIP in an existing directory. Omit for a no-write plan.")
    p.add_argument("--expect-sha256", help="Previously recorded ZIP SHA-256")
    a = p.parse_args(argv)
    try:
        print(json.dumps(make(a.out, a.expect_sha256), indent=2))
    except (ValueError, OSError, BadZipFile, TypeError, KeyError) as e:
        p.error(str(e))


if __name__ == "__main__":
    main()
