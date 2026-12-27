"""Synthetic loopback responses only. These tests never launch or contact a model."""

from collections import Counter
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import Mock, patch


PROJECT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ke_eval", PROJECT / "scripts" / "ke_eval.py")
EVAL = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(EVAL)
ARCHIVE = PROJECT / "package" / "resources" / "manuals"
LOCAL = "http://127.0.0.1:49876"


def read_rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def reply(answer, reason="stop"):
    return {"choices": [{"message": {"content": answer, "reasoning_content": "do-not-copy"},
                         "finish_reason": reason}]}


class EvalTests(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.base = Path(sandbox.name).resolve()
        self.root = self.base / "盲验 盘"
        self.out = self.base / "评审 01"
        shutil.copytree(PROJECT / "core", self.root / "core")
        self.finder = self.root / "find.html"
        self.finder.write_bytes(EVAL.SEARCH.render(self.root).encode("utf-8"))
        self.network = patch.object(EVAL, "HTTPConnection", side_effect=AssertionError("No network"))
        self.connection = self.network.start()
        self.addCleanup(self.network.stop)

    def install_fixture(self, count):
        # Synthetic validated metadata keeps this suite runnable in a clean, data-free checkout.
        items = []
        for key, (_, source, _) in EVAL.SEARCH.ORIGINALS.items():
            if count == 4 and source != "cdc":
                continue
            ext = "pdf" if source == "cdc" else "html"
            items.append(dict(id=key, title="模拟资料 " + key, issuer=source, status="available",
                              href=f"originals/{key}.{ext}", date="2026-11-10", language="简体中文",
                              scope="仅供测试，不含原件正文。"))
        (self.root / "resources" / "manuals").mkdir(parents=True)
        catalog = patch.object(EVAL.SEARCH, "_verified_catalog", return_value={"items": items})
        catalog.start()
        self.addCleanup(catalog.stop)
        self.finder.write_bytes(EVAL.SEARCH.render(self.root).encode("utf-8"))

    def test_fixed_questions_and_selection(self):
        tasks = EVAL.load_tasks()[0]["tasks"]
        self.assertEqual(len({t["question"] for t in tasks}), 20)
        self.assertEqual(Counter(t["kind"] for t in tasks),
                         {"direct": 8, "cross": 4, "region": 4, "absent": 4})
        self.assertEqual([t["id"] for t in EVAL.load_tasks("Q04,q01")[0]["tasks"]], ["Q04", "Q01"])
        for invalid in ("Q21", "Q01,Q01", "", "Q06,", "../Q01"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                EVAL.load_tasks(invalid)

    def test_core_only_reproducible_and_no_private_reads(self):
        for name in ("user", "logs", "work", "models"):
            (self.root / name).mkdir()
            (self.root / name / "private.txt").write_text("private-marker", encoding="utf-8")
        original = Path.open
        opened = set()

        def observed(path, *args, **kwargs):
            if path.is_relative_to(self.root):
                opened.add(path.relative_to(self.root).as_posix())
            return original(path, *args, **kwargs)

        second = self.base / "第二轮"
        with patch.object(Path, "open", observed):
            report = EVAL.run(self.root, self.out)
            EVAL.run(self.root, second)
        # v0.3 core/ also contains the verified neutral China locale companion card.
        self.assertEqual(opened, {"core/KE.txt", "core/index.html", "core/locale-cn-card.html", "find.html"})
        self.assertIsNone(report["service"])
        self.assertEqual(report["summary"]["state"], {"baseline": 12, "missing": 8})
        self.assertEqual(report["summary"]["retrieval"], {"passed": 8, "scored": 8})
        self.assertEqual(report["summary"]["format"]["scored"], 0)
        self.assertIsNone(report["summary"]["manual_correctness"])
        self.assertEqual({p.name for p in self.out.iterdir()},
                         {"cases.jsonl", "rubric.jsonl", "review.jsonl", "report.json"})
        for path in self.out.iterdir():
            self.assertEqual(path.read_bytes(), (second / path.name).read_bytes())
            self.assertNotIn(b"private-marker", path.read_bytes())
        self.connection.assert_not_called()

    def test_full_task_contexts_and_no_answer_key_in_prompt(self):
        self.install_fixture(9)
        report = EVAL.run(self.root, self.out)
        self.assertEqual(report["summary"]["retrieval"], {"passed": 16, "scored": 16})
        cases = read_rows(self.out / "cases.jsonl")
        rubrics = read_rows(self.out / "rubric.jsonl")
        self.assertEqual(len(cases), 20)
        for case, rubric in zip(cases, rubrics):
            self.assertEqual(case["id"], rubric["id"])
            self.assertLessEqual(len(case["context"]), 3)
            self.assertLessEqual(len(case["prompt"]), 1000)
            self.assertEqual(case["prompt_sha256"], sha256(case["prompt"].encode()).hexdigest())
            self.assertTrue(set(rubric["required"]) <= {c["key"] for c in case["context"]})
            self.assertTrue(all(s not in case["prompt"] for s in rubric["criteria"]))
            self.assertFalse(set(case) & {"kind", "criteria", "expected_tag", "required", "model"})
            for card in case["context"]:
                self.assertEqual(card["sha256"], sha256(card["text"].encode()).hexdigest())
                self.assertIn(card["text"], case["prompt"])
        self.assertEqual([c["key"] for c in cases[1]["context"]], ["ledger", "calculate", "source"])
        self.assertIn("差额 = 实点数", cases[1]["prompt"])
        self.assertEqual(cases[15]["context"], [])
        self.assertEqual(sum(m["retrieval_hit"] is None for m in report["metrics"]), 4)

    def test_pdf_only_and_uninstalled_questions(self):
        self.install_fixture(4)
        report = EVAL.run(self.root, self.out)
        self.assertEqual(report["summary"]["state"], {"baseline": 14, "missing": 6})
        self.assertEqual(report["summary"]["retrieval"], {"passed": 10, "scored": 10})
        empty = EVAL.run(self.root, self.base / "缺件", ids="Q07,Q11", server=LOCAL)
        self.assertEqual(empty["summary"]["state"], {"missing": 2})
        self.connection.assert_not_called()

    @unittest.skipUnless(ARCHIVE.is_dir(), "Optional verified originals are not in the repository")
    def test_real_cards_without_model(self):
        shutil.copytree(ARCHIVE, self.root / "resources" / "manuals")
        self.finder.write_bytes(EVAL.SEARCH.render(self.root).encode("utf-8"))
        report = EVAL.run(self.root, self.out)
        count = 16 if (ARCHIVE / "evidence").is_dir() else 10
        self.assertEqual(report["summary"]["retrieval"], {"passed": count, "scored": count})
        cases = read_rows(self.out / "cases.jsonl")
        self.assertIn("华氏温标", cases[2]["prompt"])
        if count == 16:
            self.assertEqual(cases[9]["prompt"].count("获取于 2026-11-10"), 2)
        self.connection.assert_not_called()

    def test_bad_inputs_fail_before_contact_or_writes(self):
        with self.assertRaises(ValueError):
            EVAL.run(self.root, self.root / "inside", server=LOCAL)
        with self.assertRaises(FileExistsError):
            EVAL.run(self.root, self.base, server=LOCAL)
        self.finder.write_text("stale index", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "find.html"):
            EVAL.run(self.root, self.out, server=LOCAL)
        (self.root / "core" / "KE.txt").write_text("changed", encoding="utf-8")
        with self.assertRaises(ValueError):
            EVAL.run(self.root, self.out, server=LOCAL)
        self.assertFalse(self.out.exists())
        self.connection.assert_not_called()

    def test_only_exact_explicit_loopback_url(self):
        self.assertEqual(EVAL.local_port(LOCAL + "/"), 49876)
        for url in ("http://localhost:8080", "http://127.0.0.1", "http://127.0.0.1:0",
                    "http://127.0.0.1:65536", "https://127.0.0.1:8080", LOCAL + "/other",
                    LOCAL + "?token=fake", LOCAL + "#frag", LOCAL + "@example.invalid", "",
                    "http://user@127.0.0.1:80", "http://[::1]:8080", "http://127.0.0.2:8080"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                EVAL.run(self.root, self.out, server=url)
        self.assertFalse(self.out.exists())
        self.connection.assert_not_called()

    def test_mocked_transport_does_not_follow_redirects_or_accept_oversize_replies(self):
        for code, size in ((302, 0), (200, 65537)):
            with self.subTest(code=code), patch.object(EVAL, "HTTPConnection") as mock:
                conn = mock.return_value
                conn.getresponse.return_value = Mock(status=code, read=Mock(return_value=b"X" * size))
                with self.assertRaises(ValueError):
                    EVAL.request(49001, 20)
                mock.assert_called_once_with("127.0.0.1", 49001, timeout=20)
                conn.request.assert_called_once_with("GET", "/v1/models")
                conn.close.assert_called_once()

    def test_direct_post_uses_fixed_route_and_utf8(self):
        with patch.object(EVAL, "HTTPConnection") as mock:
            conn = mock.return_value
            conn.getresponse.return_value = Mock(status=200, read=Mock(return_value=b"{}"))
            body = {"messages": [{"role": "user", "content": "纸笔课"}]}
            self.assertEqual(EVAL.request(49001, 30, body), {})
            mock.assert_called_once_with("127.0.0.1", 49001, timeout=30)
            method, path, encoded, headers = conn.request.call_args.args
            self.assertEqual((method, path), ("POST", "/v1/chat/completions"))
            self.assertEqual(headers, {"Content-Type": "application/json"})
            self.assertEqual(json.loads(encoded.decode("utf-8")), body)
            conn.close.assert_called_once()

    def test_mocked_model_does_not_grade_its_own_facts(self):
        wrong = "有据|A,B|够用一千天。"
        with patch.object(EVAL, "request", side_effect=[
                {"data": [{"id": "private-model-label"}]}, reply(wrong), reply("缺据|-|没有记录。"),
                reply("有据|A|未完成", "length"), reply("没有格式")]) as stub:
            report = EVAL.run(self.root, self.out, ids="Q02,Q03,Q04,Q01,Q05", server=LOCAL)
        self.assertEqual(stub.call_count, 5)  # model discovery + four eligible questions
        prediction = stub.call_args_list[1].args[2]
        self.assertEqual(prediction["messages"][0]["content"], read_rows(self.out / "cases.jsonl")[0]["prompt"])
        self.assertEqual(prediction["temperature"], 0)
        self.assertFalse(prediction["stream"])
        summary = report["summary"]
        self.assertEqual(summary["state"], {"complete": 3, "missing": 1, "incomplete": 1})
        self.assertEqual(summary["format"], {"passed": 2, "scored": 3})
        self.assertEqual(summary["citations"], {"passed": 1, "scored": 1})
        self.assertEqual(summary["abstention"], {"passed": 1, "scored": 1})
        blind = read_rows(self.out / "review.jsonl")
        self.assertEqual(blind[0]["answer"], wrong)
        self.assertTrue(all(r["manual_score"] is None for r in blind))
        self.assertTrue(all(m["manual_score"] is None for m in report["metrics"]))
        for path in self.out.iterdir():
            self.assertNotRegex(path.read_text(encoding="utf-8"), "private-model-label|do-not-copy")

    def test_mechanical_scoring_distinguishes_format_references_and_abstention(self):
        case, rubric, _ = EVAL.prepare(EVAL.load_tasks("Q02")[0]["tasks"][0],
                                       EVAL.public_cards(self.root, EVAL.load_tasks()[0]["booklet_sha256"])[0])
        for answer in ("有据|A|少引", "有据|A,B,C|多引", "有据|X|虚构", "有据|A,A|重复"):
            result = EVAL.assess(answer, case["context"], rubric)
            self.assertTrue(result["format_ok"])
            self.assertFalse(result["citation_hit"])
        self.assertTrue(EVAL.assess("异地|B,A|判断错误", case["context"], rubric)["citation_hit"])
        self.assertFalse(EVAL.assess("有据|\nA,B|跨行", case["context"], rubric)["format_ok"])
        self.assertFalse(EVAL.assess("缺据|A|无法确认", case["context"],
                                     {"expected_tag": "缺据", "required": []})["abstain_ok"])

    def test_service_error_preserves_partial_run_without_retry(self):
        with patch.object(EVAL, "request", side_effect=[
                {"data": [{"id": "local"}]}, reply("有据|A|示例"), TimeoutError("sensitive-marker")]) as stub:
            report = EVAL.run(self.root, self.out, ids="Q01,Q02,Q04", server=LOCAL)
        self.assertEqual(stub.call_count, 3)
        self.assertEqual(report["summary"]["state"], {"complete": 1, "error": 1, "not_run": 1})
        self.assertEqual(report["service"]["error"], "TimeoutError")
        self.assertNotIn("sensitive-marker", (self.out / "report.json").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
