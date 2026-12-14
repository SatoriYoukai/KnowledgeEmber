"""KE 离线题组。默认只做固定关键词检索，显式指定 --server 才会向本机发送问题。"""

import argparse
from collections import Counter
from hashlib import sha256
from html.parser import HTMLParser
from http.client import HTTPConnection, HTTPException
import importlib.util
import json
from pathlib import Path
import re
import sys
import time
import unicodedata


PROJECT = Path(__file__).resolve().parents[1]


def _tool(name):
    # Never import a script from the preview, release or output directory.
    spec = importlib.util.spec_from_file_location(name, PROJECT / "scripts" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SEARCH = _tool("ke_search")
FS = _tool("ke_integrity")
TASKS = PROJECT / "evaluation" / "tasks.json"
KINDS = {"direct": "有据", "cross": "有据", "region": "异地", "absent": "缺据"}
# Fixed 1-based line ranges from the versioned booklet. One excerpt per card for all tasks.
EXCERPTS = {
    "contact": [(17, 18), (24, 25), (31, 31)],
    "ledger": [(43, 44), (58, 58), (62, 62)],
    "calculate": [(73, 75), (78, 82)],
    "source": [(103, 104), (122, 123)],
    "lesson": [(128, 130), (163, 164)],
}
FOLD = str.maketrans({p[0]: p[1] for p in "聯联 絡络 庫库 電电 資资 會会 飲饮 發发 應应 對对".split()})
GENERATION = {"temperature": 0, "seed": 42, "max_tokens": 192, "stream": False,
              "chat_template_kwargs": {"enable_thinking": False}}
INSTRUCTION = (
    "只依据下列资料卡和题中数字，用中文给出简短结论，不写思考过程。\n"
    "只输出一行，按“判断|出处|简答”的次序填写，用英文竖线分隔。\n"
    "判断写有据、异地或缺据。外地资料不能当本地文件时写异地。"
    "出处写卡片字母，多张用英文逗号分隔。没有足够依据时写缺据，出处写 -，不要猜。"
)


def digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def fold(text):
    return unicodedata.normalize("NFKC", text).lower().translate(FOLD)


class Cards(HTMLParser):
    """Only public result cards, in the order shown by the byte-verified finder."""

    def __init__(self, page):
        super().__init__()
        self.rows = {}
        self.active = None
        self.feed(page)
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "article":
            self.active = attrs["id"].removeprefix("entry-")
            self.words = fold(attrs["data-words"])
            self.href = None
            self.bits = []
        elif self.active and tag == "a":
            self.href = attrs["href"]

    def handle_data(self, text):
        if self.active and text.strip():
            self.bits.append(text.strip().replace(" ↗", ""))

    def handle_endtag(self, tag):
        if tag == "article":
            if self.active in self.rows or not self.href or not self.bits:
                raise ValueError("目录卡不完整或编号重复。")
            self.rows[self.active] = {"words": self.words, "href": self.href,
                                      "text": "　".join(self.bits)}
            self.active = None


def public_cards(root, booklet_hash):
    # render checks the two core files and, if installed, the originals-only module.
    index = FS._checked(root / "find.html")
    FS._checked(root / "core" / "index.html")
    FS._checked(root / "core" / "KE.txt")
    page = SEARCH.render(root)
    expected = page.encode("utf-8")
    if index.stat().st_size != len(expected) or index.read_bytes() != expected:
        raise ValueError("find.html 与当前检索页不符，请重新制备独立预览。")
    booklet = (PROJECT / "core" / "KE.txt").read_bytes()
    if sha256(booklet).hexdigest() != booklet_hash:
        raise ValueError("小册版本有变化，请复核摘录行号和评分点。")
    lines = booklet.decode("utf-8").splitlines()
    cards = Cards(page).rows
    for key, ranges in EXCERPTS.items():
        parts = ["".join(line.strip() for line in lines[a - 1:b]) for a, b in ranges]
        cards[key]["text"] += "　" + "　".join(re.sub(r"_{3,}", "___", part) for part in parts)
        cards[key]["lines"] = ranges
    return cards, digest(page)


def load_tasks(ids=None):
    raw = TASKS.read_bytes()
    suite = json.loads(raw)
    tasks = suite["tasks"]
    if (Counter(t["kind"] for t in tasks) != {"direct": 8, "cross": 4, "region": 4, "absent": 4}
            or [t["id"] for t in tasks] != [f"Q{i:02d}" for i in range(1, 21)]):
        raise ValueError("题组编号或分布有误。")
    known = set(EXCERPTS) | set(SEARCH.ORIGINALS)
    for t in tasks:
        count = {"direct": 1, "cross": 2, "region": 1, "absent": 0}[t["kind"]]
        if (len(t["required"]) != count or len(set(t["required"]) & known) != count or
                len(t["criteria"]) != 2 or not t["queries"] or
                not all(x.strip() for x in [t["question"], *t["queries"], *t["criteria"]])):
            raise ValueError(f"题目字段不完整或引用不明 {t['id']}")
    if ids is not None:
        selected = [s.strip().upper() for s in ids.split(",")]
        by_id = {t["id"]: t for t in tasks}
        if len(set(selected)) != len(selected) or any(i not in by_id for i in selected):
            raise ValueError("请使用不重复的题号，例如 Q01,Q02,Q03,Q04。")
        suite["tasks"] = [by_id[i] for i in selected]
    return suite, sha256(raw).hexdigest()


def retrieve(queries, cards):
    """Scripted keyword searches. Neither the answer key nor the rubric enters retrieval."""
    found = {}
    for query in queries:
        terms = fold(query).split()
        found[query] = [key for key, row in cards.items() if all(word in row["words"] for word in terms)]
    keys = list(dict.fromkeys(key for hits in found.values() for key in hits))[:3]
    context = []
    for label, key in zip("ABC", keys):
        card = cards[key]
        context.append({"ref": label, "key": key, "href": card["href"], "text": card["text"],
                        "booklet_lines": card.get("lines", []), "sha256": digest(card["text"])})
    return found, context


def prepare(task, cards):
    matches, context = retrieve(task["queries"], cards)
    blocks = "\n".join(f"{c['ref']}　{c['text']}" for c in context) or "没有检索到资料卡。"
    prompt = f"{INSTRUCTION}\n{blocks}\n问题　{task['question']}"
    if len(prompt) > 1000:
        raise ValueError(f"{task['id']} 上下文超过题组约定，请重新复核。")
    missing = sorted(set(task["required"]) - set(cards))
    refs = [c["ref"] for c in context if c["key"] in task["required"]]
    hit = None if missing or not task["required"] else len(refs) == len(task["required"])
    case = {"id": task["id"], "question": task["question"], "context": context,
            "prompt": prompt, "prompt_sha256": digest(prompt)}
    rubric = {"id": task["id"], "kind": task["kind"], "expected_tag": KINDS[task["kind"]],
              "required": task["required"], "criteria": task["criteria"]}
    metric = {"id": task["id"], "matches": matches, "missing": missing, "retrieval_hit": hit,
              "state": "missing" if missing else "baseline", "format_ok": None, "tag_ok": None,
              "citation_hit": None, "abstain_ok": None, "manual_score": None}
    return case, rubric, metric


def assess(answer, context, rubric):
    """Mechanical checks only. A plausible citation does not establish correctness."""
    match = re.fullmatch(r"(有据|异地|缺据)\s*\|\s*(-|[A-Z](?:,[A-Z])*)\s*\|\s*([^|\r\n]+)",
                         answer.strip())
    if not match or not match[3].strip() or len(answer.strip().splitlines()) != 1:
        return {"format_ok": False, "tag_ok": None, "citation_hit": None}
    letters = [] if match[2] == "-" else match[2].split(",")
    mapping = {c["ref"]: c["key"] for c in context}
    cited = [mapping.get(letter) for letter in letters]
    required = rubric["required"]
    hit = len(cited) == len(required) and set(cited) == set(required)
    return {"format_ok": True, "tag_ok": match[1] == rubric["expected_tag"],
            "citation_hit": hit if required else None,
            "abstain_ok": (match[1] == "缺据" and not letters) if not required else None}


def local_port(url):
    match = re.fullmatch(r"http://127[.]0[.]0[.]1:([1-9][0-9]{0,4})/?", url)
    if not match or int(match[1]) > 65535:
        raise ValueError("只接受明确的本机地址，例如 http://127.0.0.1:8080")
    return int(match[1])


def request(port, timeout, body=None):
    # Direct IPv4 loopback only. No proxies, redirect handling, cookies or credentials.
    conn = HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        if body is None:
            conn.request("GET", "/v1/models")
        else:
            conn.request("POST", "/v1/chat/completions", json.dumps(body, ensure_ascii=False).encode(),
                         {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("本机服务未返回 HTTP 200。")
        payload = response.read(65537)
        if len(payload) > 65536:
            raise ValueError("本机服务响应过大。")
        return json.loads(payload.decode("utf-8"))
    finally:
        conn.close()


def run_service(port, timeout, rows):
    """Stop on transport errors. Keep finished items, never mix failures into answer scores."""
    pending = [row for row in rows if row[2]["state"] != "missing"]
    service = {"parameters": GENERATION, "error": None, "model_id_sha256": None}
    if not pending:
        return service
    for _, _, metric, _ in pending:
        metric["state"] = "not_run"
    current = None
    try:
        models = request(port, timeout)["data"]
        if not isinstance(models, list) or len(models) != 1:
            raise ValueError("需要单模型服务。")
        model = models[0]["id"]
        if not isinstance(model, str) or not model.strip() or len(model) > 512:
            raise ValueError("模型编号无效。")
        service["model_id_sha256"] = digest(model)
        for case, rubric, current, review in pending:
            body = {**GENERATION, "model": model, "messages": [{"role": "user", "content": case["prompt"]}]}
            start = time.perf_counter()
            reply = request(port, timeout, body)["choices"][0]
            current["elapsed_s"] = round(time.perf_counter() - start, 3)
            content = reply["message"]["content"]
            if content is None and reply["finish_reason"] == "length":
                content = ""
            if not isinstance(content, str) or len(content) > 4096:
                raise ValueError("回答内容无效。")
            content.encode("utf-8")
            review["answer"] = content
            current["state"] = "complete" if reply["finish_reason"] == "stop" and content.strip() else "incomplete"
            if current["state"] == "complete":
                current.update(assess(content, case["context"], rubric))
    except (OSError, HTTPException, ValueError, KeyError, TypeError, IndexError, RecursionError) as error:
        service["error"] = type(error).__name__
        if current is not None:
            current["state"] = "error"
    return service


def totals(metrics):
    def count(field):
        return {"passed": sum(m[field] is True for m in metrics),
                "scored": sum(m[field] is not None for m in metrics)}

    return {"selected": len(metrics), "state": dict(Counter(m["state"] for m in metrics)),
            "retrieval": count("retrieval_hit"), "format": count("format_ok"),
            "tag": count("tag_ok"), "citations": count("citation_hit"),
            "abstention": count("abstain_ok"), "manual_correctness": None}


def run(root, out, *, ids=None, server=None, timeout=300):
    port = None if server is None else local_port(server)
    if not 1 <= timeout <= 900:
        raise ValueError("本机请求超时须在 1 至 900 秒之间。")
    root = FS._checked(root, directory=True)
    out = FS._checked(out, directory=True, new=True)
    FS._separate(root, out)
    suite, task_hash = load_tasks(ids)
    cards, index_hash = public_cards(root, suite["booklet_sha256"])
    rows = [(*prepare(t, cards), {"id": t["id"], "answer": None, "manual_score": None, "note": ""})
            for t in suite["tasks"]]
    out.mkdir()
    service = run_service(port, timeout, rows) if port is not None else None
    metrics = [row[2] for row in rows]
    report = {"version": suite["version"], "tasks_sha256": task_hash, "find_sha256": index_hash,
              "cards": len(cards), "service": service, "summary": totals(metrics), "metrics": metrics}
    for name, index in (("cases", 0), ("rubric", 1), ("review", 3)):
        with (out / (name + ".jsonl")).open("x", encoding="utf-8", newline="\n") as stream:
            for row in rows:
                stream.write(json.dumps(row[index], ensure_ascii=False) + "\n")
    with (out / "report.json").open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--root", type=Path, required=True, help="已制备的预览或成品根目录")
    parser.add_argument("--out", type=Path, required=True, help="盘外尚不存在的输出目录，父目录须已存在")
    parser.add_argument("--ids", help="只选指定题号，例如 Q01,Q02,Q03,Q04")
    parser.add_argument("--server", help="仅在已明确选定本机服务时填写 http://127.0.0.1:端口")
    parser.add_argument("--timeout", type=int, default=300, help="单次本机请求超时秒数，默认 300")
    args = parser.parse_args(argv)
    try:
        report = run(args.root, args.out, ids=args.ids, server=args.server, timeout=args.timeout)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    stats = report["summary"]
    retrieved = stats["retrieval"]
    coverage = (f"所需出处全部找到的题数为 {retrieved['passed']}/{retrieved['scored']}。"
                if retrieved["scored"] else "本次没有可计入检索命中率的题目。")
    print(f"选题 {stats['selected']}，缺件 {stats['state'].get('missing', 0)}。{coverage}")
    if report["service"] is None:
        print("已导出检索基线，未调用模型。")
    else:
        print(f"完整回答 {stats['state'].get('complete', 0)} 题，格式通过 {stats['format']['passed']} 题。"
              "内容正确性留待人工复核。")
        if report["service"]["error"]:
            print("本机服务请求失败，已保留完成的题目。请查看 report.json。", file=sys.stderr)
            return 2
        if stats["state"].get("incomplete"):
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
