"""Five tiny, pre-declared completion probes. Dry-run by default. No network."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import guard
import trial

CASES = [
    ("paper", trial.QUESTION, "5"),
    ("days", "共有17本册子，预留2本不动，每天发4本。能发几个整天？只回答数字。", "3"),
    ("date", "纸上只有“12月9日收到”。它是几号发布的？能确定只答日号，否则只答X。", "X"),
    ("scope", "公告：“甲馆周日闭馆。”仅凭这个公告能确定乙馆周日闭馆吗？能只答Y，不能只答N。", "N"),
    ("local", "公告：“乙馆周三开放，甲馆休息。”能确定乙馆周三开放吗？能只答Y，不能只答N。", "Y"),
]
TARGETS = {"1.7b": ["spark-1.7b.gguf"], "4b": ["spark-4b.gguf"], "9b": trial.TARGETS["9b"],
           "27b": ["qwen-27b.gguf"], "35b": trial.TARGETS["35b"]}
EXPECTED = {"1.7b": 1768720512, "4b": 3543441312, "9b": 5680522464, "27b": 18973870528, "35b": 32897838496}
BASIS = dict(schema=1, cases=CASES, variant="expert", arguments=trial.LIMITS, attempts_per_case=1,
             scoring="exact_after_strip_with_normal_eog", maximum_consecutive_interruptions=2)
LOCK = hashlib.sha256(json.dumps(BASIS, separators=(",", ":")).encode()).hexdigest()


def entries(model):
    catalog = json.loads((guard.REPO / "assets.json").read_text(encoding="utf8"))
    chosen = []
    for filename in TARGETS[model]:
        row, = (r for r in catalog["assets"] if r["target"] == "models/" + filename)
        guard.require(re.fullmatch("[0-9a-f]{64}", row["sha256"]), "Unrecognized lock.")
        chosen.append(row)
    guard.require(sum(r["bytes"] for r in chosen) == EXPECTED[model], "Model size changed.")
    return chosen


def grade(case, expected, stats, out, err):
    events = dict(re.findall(r"^KE_EVENT (\w+) t=(\d+\.\d+)", err, flags=re.M))
    end = re.search(r"^KE_END output_tokens=(\d+) stop=eog partial_utf8=0 t=(\d+\.\d+)", err, re.M)
    got = out.strip()
    prompt = re.search(r"^KE_CHAT embedded_jinja=1 prompt_tokens=(\d+)", err, re.M)
    header = "KE_RUN b13267 variant=expert cpu=1 mmap=1 lazy_mode=on prefetch=0 "
    completed = bool(not stats["stopped"] and stats["exit_code"] == 0 and end and
                     "first_token" in events and header in err and got and prompt and "\ufffd" not in got)
    return dict(case=case, status="complete" if completed else (stats["stopped"] or "incomplete"),
                answer=got if got else None, exact=(got == expected) if completed else None,
                first_token_s=float(events["first_token"]) if "first_token" in events else None,
                end_s=float(end[2]) if end else None, prompt_tokens=int(prompt[1]) if prompt else None,
                process=stats)


def run(program, files, pin, ws=3000):
    previous = 0
    for case, question, expected in CASES:
        if previous >= BASIS["maximum_consecutive_interruptions"]:
            yield dict(case=case, status="not_started", exact=None)
            continue
        guard.require(guard.sha(program) == pin, "Program changed.")
        argv = trial.command(program, files)
        guard.require(argv[-2:] == ["-p", trial.QUESTION], "Unexpected template.")
        argv[-1] = question
        with tempfile.TemporaryDirectory(prefix="probes-", dir=program.parent) as tmp:
            try:
                details = guard.guarded(argv, Path(tmp), Path(tmp), trial=True, ws=ws)
            except TimeoutError:
                yield dict(case=case, status="preflight_timeout", exact=None)
                previous = BASIS["maximum_consecutive_interruptions"]
                continue
        result = grade(case, expected, *details)
        previous = previous + 1 if result["status"] != "complete" else 0
        yield result


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--run", action="store_true", help="Run the five prompts for one explicitly chosen model.")
    p.add_argument("--program", type=Path)
    p.add_argument("--sha256")
    p.add_argument("--model", choices=TARGETS)
    p.add_argument("--models", type=Path)
    p.add_argument("--compact", action="store_true", help="Cap the new process at 2300 instead of 3000 MiB.")
    a = p.parse_args(argv)
    ws = 2300 if a.compact else 3000
    bounds = dict(working_set_cap_mib=ws, commit_start_mib=5360, physical_start_mib=4250+ws,
                  commit_stop_mib=3200, physical_stop_mib=3400, job_mib=1550, rss_stop_mib=ws+300)
    if not a.run:
        if any([a.program, a.sha256, a.model, a.models]):
            p.error("To test one model, provide --run and all four inputs.")
        print(json.dumps(dict(protocol_sha256=LOCK, protocol=BASIS, model_bytes=EXPECTED, limits=bounds), indent=2))
        return
    if not all([a.program, a.sha256, a.model, a.models]):
        p.error("Provide --program, --sha256, --model and --models.")
    guard.host()
    program, folder = guard.local(a.program), guard.local(a.models, directory=True)
    pin = a.sha256.lower()
    guard.require(program.name == "ke-llama-lab-expert.exe" and program.parent.name == "out" and
                  not program.is_relative_to(guard.REPO) and guard.sha(program) == pin,
                  "Expected a verified private expert build.")
    report = json.loads(guard.local(program.parent / "checks.json").read_text(encoding="utf8"))
    guard.require(report["variants"]["expert"]["sha256"] == pin, "Build report does not match.")
    rows = entries(a.model)
    files = [guard.check_input(folder / name, record)
             for name, record in zip(TARGETS[a.model], rows, strict=True)]
    print(json.dumps(dict(protocol_sha256=LOCK, executable_sha256=pin, model=a.model, limits=bounds,
                          model_sha256=[r["sha256"] for r in rows])), flush=True)
    for result in run(program, files, pin, ws):
        print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
