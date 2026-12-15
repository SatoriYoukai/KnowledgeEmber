"""Test the first four original KE evidence tasks on one explicit Windows CPU lab build."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import probes
from probes import guard, trial
import ke_eval as suite

PROMPTS = {
    "Q01": "4dc22654e30b9cc5d2ac389ef065594b661076d2e97174c00af732507012e740",
    "Q02": "b5999cc98b6622cd7d04da7a205ad11ef0201cce1b9043003f39145a96e7a049",
    "Q03": "83651dc19f38f321f08fa0a6c162f60db9b223286ce827359287e93adfd3b1b9",
    "Q04": "3ea041083b4b06ed88c3dc844e194c17ef724b0ecdc290bdb13a8c3321442b1c",
}
RULES = "15801c249ec57ca91309eace08699614919f0807536e4bda6857f1522f163027"
ARGS = trial.LIMITS.copy()
ARGS[ARGS.index("-c")+1] = "2048"
ARGS[ARGS.index("-n")+1] = "192"
PLAN = dict(schema=1, prompts=PROMPTS, rubric_sha256=RULES,
            tasks_sha256="27c27be8c8006148bda01f9153fa70534997a027c4b49baed1a83b949332a2bf",
            variant="expert", model_bytes=probes.EXPECTED, arguments=ARGS, working_set_mib=2300,
            attempts_per_case=1, consecutive_incomplete_stop=2, maximum_seconds_per_process=300,
            scoring="normal_eog_valid_utf8_then_blind_review_of_two_criteria")
HEADER = ("KE_RUN b13267 variant=expert cpu=1 mmap=1 lazy_mode=on prefetch=0 warmup=0 repack=0 "
          "check_tensors=0 ngl=0 greedy=1 enable_thinking=0 threads=3 threads_batch=3 "
          "ctx=2048 batch=64 ubatch=64 predict=192")


def fingerprint(value):
    raw = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def inputs(root):
    base = suite.FS._checked(Path(root).absolute(), directory=True)
    tasks, sha = suite.load_tasks(",".join(PROMPTS))
    guard.require(sha == PLAN["tasks_sha256"], "Unexpected task file.")
    cards, index = suite.public_cards(base, tasks["booklet_sha256"])
    rows = [suite.prepare(task, cards) for task in tasks["tasks"]]
    for (case, _, metric), (key, pin) in zip(rows, PROMPTS.items(), strict=True):
        guard.require(case["id"] == key and not metric["missing"] and suite.digest(case["prompt"]) == pin,
                      "Need the original prompts with the same sources in the same order.")
    guard.require(fingerprint([r[1] for r in rows]) == RULES, "Rubric changed.")
    return index, rows


def record(row, process, stdout, stderr):
    case, rubric, _ = row
    answer = stdout.strip()
    stderr = stderr.replace("\r\n", "\n")
    tokens = re.search(r"^KE_CHAT embedded_jinja=1 prompt_tokens=(\d+)$", stderr, re.M)
    end = re.search(r"^KE_END output_tokens=(\d+) stop=(\w+) partial_utf8=(\d+) t=(\d+\.\d+)$", stderr, re.M)
    events = dict(re.findall(r"^KE_EVENT (\w+) t=(\d+\.\d+)$", stderr, flags=re.M))
    ok = bool(not process["stopped"] and process["exit_code"] == 0 and HEADER in stderr.splitlines()
              and tokens and 0 < int(tokens[1]) <= 2048-192 and end and 0 < int(end[1]) < 192
              and end[2] == "eog" and end[3] == "0" and "first_token" in events and answer
              and "\ufffd" not in answer)
    return dict(id=case["id"], prompt_sha256=case["prompt_sha256"],
                status="complete" if ok else (process["stopped"] or "incomplete"), process=process,
                prompt_tokens=int(tokens[1]) if tokens else None, output_tokens=int(end[1]) if end else None,
                first_token_s=float(events["first_token"]) if "first_token" in events else None,
                end_s=float(end[4]) if end else None, stop=end[2] if end else None,
                answer=answer if ok else None, partial_sha256=suite.digest(answer) if answer and not ok else None,
                mechanical=suite.assess(answer, case["context"], rubric) if ok else None,
                manual_score=None)


def run(program, pin, files, rows):
    previous = 0
    for row in rows:
        header = dict(id=row[0]["id"], prompt_sha256=row[0]["prompt_sha256"])
        if previous >= PLAN["consecutive_incomplete_stop"]:
            yield dict(header, status="not_started")
            continue
        guard.require(guard.sha(program) == pin, "Program changed.")
        cmd = trial.command(program, files)
        n = cmd.index("--prefetch")
        guard.require(cmd[n:] == trial.LIMITS + ["-p", trial.QUESTION], "Review changed trial arguments.")
        cmd = cmd[:n] + ARGS + ["-p", row[0]["prompt"]]
        with tempfile.TemporaryDirectory(prefix="ke-evidence-", dir=program.parent) as tmp:
            try:
                details = guard.guarded(cmd, Path(tmp), Path(tmp), trial=True, ws=PLAN["working_set_mib"])
            except TimeoutError:
                yield dict(header, status="preflight_timeout")
                previous = PLAN["consecutive_incomplete_stop"]
                continue
        report = record(row, *details)
        previous = 0 if report["status"] == "complete" else previous + 1
        yield report


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--root", type=Path, help="Root of a verified KE reader or static edition with the same cards.")
    p.add_argument("--run", action="store_true", help="Execute all four prompts with one selected CPU model.")
    p.add_argument("--program", type=Path)
    p.add_argument("--sha256")
    p.add_argument("--model", choices=probes.TARGETS)
    p.add_argument("--models", type=Path)
    a = p.parse_args(argv)
    meta = dict(protocol_sha256=fingerprint(PLAN), protocol=PLAN)
    args = [a.program, a.sha256, a.model, a.models]
    if (not a.run and any(args)) or (a.run and not all([a.root, *args])):
        p.error("When testing, pass --run, --root, --program, --sha256, --model and --models together.")
    if a.root:
        meta["find_sha256"], rows = inputs(a.root)
    if not a.run:
        print(json.dumps(meta, indent=2))
        return
    guard.host()
    program, folder = guard.local(a.program), guard.local(a.models, directory=True)
    pin = a.sha256.lower()
    guard.require(program.name == "ke-llama-lab-expert.exe" and program.parent.name == "out" and
                  not program.is_relative_to(guard.REPO) and guard.sha(program) == pin,
                  "A verified private expert executable is required.")
    report = json.loads(guard.local(program.parent / "checks.json").read_text(encoding="utf8"))
    guard.require(report["variants"]["expert"]["sha256"] == pin and report.get("private_expert_header_sha256")
                  and report["lab_sources"]["runner.cpp"] == guard.sha(guard.LAB / "runner.cpp")
                  and report["lab_sources"]["guard.py"] == guard.sha(guard.LAB / "guard.py"),
                  "Recheck the paired build, launcher and guard.")
    assets = probes.entries(a.model)
    files = [guard.check_input(folder / name, r)
             for name, r in zip(probes.TARGETS[a.model], assets, strict=True)]
    print(json.dumps(dict(meta, model=a.model, executable_sha256=pin,
                          model_sha256=[a["sha256"] for a in assets])), flush=True)
    for item in run(program, pin, files, rows):
        print(json.dumps(item), flush=True)


if __name__ == "__main__":
    main()
