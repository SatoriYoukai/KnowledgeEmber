"""Optional manual fixed-question trial. Never imported or called by the builder."""
import argparse
import json
from pathlib import Path
import re
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from guard import REPO, check_input, guarded, host, local, require, sha

QUESTION = "有8张纸，送出3张，还剩几张？只回答数字。"
LIMITS = ["--prefetch", "off", "--lazy-mode", "on", "--no-warmup", "--no-repack", "--offline",
          "--device", "none", "--load-mode", "mmap", "-ngl", "0", "--temp", "0", "--reasoning", "off",
          "-t", "3", "-tb", "3", "-c", "512", "-b", "64", "-ub", "64", "-n", "8", "-lv", "5"]
TARGETS = {
    "9b": ["qwen-9b.gguf"],
    "35b": [f"qwen4-35b-a3b/Qwen4-35B-A3B-Q4_K_M-{i:05d}-of-00003.gguf" for i in (1, 2, 3)],
}


def model_entries(model):
    catalog = json.loads((REPO / "assets.json").read_text(encoding="utf-8"))["assets"]
    records = []
    for name in TARGETS[model]:
        found = [a for a in catalog if a["target"] == "models/" + name]
        require(len(found) == 1 and re.fullmatch("[0-9a-f]{64}", found[0]["sha256"]),
                "Missing or ambiguous local model lock.")
        records.append(found[0])
    require(sum(a["bytes"] for a in records) == {"9b": 5_680_522_464, "35b": 32_897_838_496}[model],
            "Review changed model lock.")
    return records


def command(program, files):
    require(len(files) in (1, 3), "Wrong number of GGUF files.")
    result = [program, "-m", files[0]]
    for path in files[1:]:
        result.extend(["--split", path])
    return result + LIMITS + ["-p", QUESTION]


def summarize(stats, stdout, stderr, variant):
    answer = stdout.strip()
    diagnostic = [line for line in stderr.splitlines() if line.startswith(
        ("KE_RUN ", "KE_EVENT ", "KE_END ", "KE_CHAT ", "KE_INIT_MAPPINGS "))]
    events = [dict(token.split("=", 1) for token in line.split()[1:])
              for line in stderr.splitlines() if line.startswith("KE_EXPERT ")]
    correct = bool(stats["exit_code"] == 0 and not stats["stopped"] and answer == "5" and
                   re.search(r"KE_END output_tokens=\d+ stop=eog partial_utf8=0 ", stderr) and
                   f"KE_RUN b13267 variant={variant} cpu=1 mmap=1 lazy_mode=on prefetch=0 " in stderr)
    accepted = sum(int(e.get("accepted_B", 0)) for e in events)
    return dict(variant=variant, summary=stats, answer=answer, complete_and_correct=correct,
                events=diagnostic, expert_calls=events, accepted_hint_bytes=accepted)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--run", action="store_true", help="Run one real CPU model on the fixed question.")
    mode.add_argument("--test-guard", action="store_true", help="Verify Job and working-set limits without a model.")
    p.add_argument("--program", required=True, type=Path)
    p.add_argument("--sha256", required=True, help="Independently saved program SHA-256.")
    p.add_argument("--models", type=Path, help="Local models/ folder with the original KE layout.")
    p.add_argument("--model", choices=TARGETS)
    args = p.parse_args()
    if args.run and not (args.model and args.models):
        p.error("--run requires --models and --model.")
    if args.test_guard and (args.model or args.models):
        p.error("--test-guard does not accept model inputs.")
    host()
    program = local(args.program)
    match = re.fullmatch(r"ke-llama-lab-(sched4|expert)\.exe", program.name)
    pin = args.sha256.lower()
    require(match and re.fullmatch("[0-9a-f]{64}", pin) and sha(program) == pin, "Unexpected program or SHA-256.")
    variant = match.group(1)
    require(not program.is_relative_to(REPO) and program.parent.name == "out", "Use the private output directory.")
    result = json.loads(local(program.parent / "checks.json").read_text(encoding="utf-8"))
    require(result["variants"][variant]["sha256"] == pin, "Local checks do not identify this variant.")
    argv = [program, "--test-guard"]
    if args.run:
        folder = local(args.models, directory=True)
        files = [check_input(folder / name, entry) for name, entry in
                 zip(TARGETS[args.model], model_entries(args.model))]
        argv = command(program, files)
    require(sha(program) == pin, "Program changed.")
    with tempfile.TemporaryDirectory(prefix="trial-", dir=program.parent) as name:
        stats, out, err = guarded(argv, Path(name), Path(name), trial=True)
    if args.test_guard:
        require(stats["exit_code"] == 0 and not stats["stopped"] and
                out.strip() == "Guard OK. No model loaded.", "Runtime guard check failed.")
        print(out.strip())
        return
    record = summarize(stats, out, err, variant)
    record.update(model=args.model, program_sha256=pin)
    print(json.dumps(record, ensure_ascii=True, indent=2))
    if not record["complete_and_correct"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
