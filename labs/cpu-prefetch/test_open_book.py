"""Exercise evidence trial bookkeeping without a model or Windows process."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import open_book as book

OK = dict(exit_code=0, stopped=None)
LOG = (book.HEADER + "\r\nKE_CHAT embedded_jinja=1 prompt_tokens=360\r\n"
       "KE_EVENT first_token t=13.104232\r\nKE_END output_tokens=35 stop=eog partial_utf8=0 t=35.145653\r\n")
JUDGE = dict(required=["test"], expected_tag="有据")
ANSWER = "有据|A|原件"
ROWS = [(dict(id=k, prompt_sha256=h, prompt="stub", context=[dict(ref="A", key="test")]), JUDGE, {})
        for k, h in book.PROMPTS.items()]


class BookTests(unittest.TestCase):
    def test_plan_does_not_run(self):
        with patch.object(book.guard, "guarded") as call, patch("builtins.print") as capture:
            book.main([])
        call.assert_not_called()
        meta = json.loads(capture.call_args.args[0])
        self.assertEqual(meta["protocol_sha256"], "0d32611ddae3ff311dde000275a7e0ebefc5c7dd157325e0029e4c1108456121")
        self.assertEqual(book.trial.LIMITS[book.trial.LIMITS.index("-n")+1], "8")
        tasks, sha = book.suite.load_tasks(",".join(book.PROMPTS))
        self.assertEqual(sha, book.PLAN["tasks_sha256"])
        self.assertEqual([r["kind"] for r in tasks["tasks"]], ["direct", "cross", "region", "absent"])

    def test_only_mechanical_checks(self):
        actual = book.record(ROWS[0], OK, ANSWER, LOG)
        self.assertEqual(actual["status"], "complete")
        self.assertEqual(actual["answer"], ANSWER)
        self.assertTrue(actual["mechanical"]["citation_hit"])
        self.assertEqual(actual["prompt_tokens"], 360)
        self.assertIsNone(actual["manual_score"])
        prose = book.record(ROWS[0], OK, "没有标记", LOG)
        self.assertEqual(prose["status"], "complete")
        self.assertFalse(prose["mechanical"]["format_ok"])

    def test_interrupted_or_truncated_prose_is_not_scored(self):
        for crit, data in [(dict(exit_code=4, stopped="memory"), LOG), (dict(exit_code=3, stopped=None), LOG),
                           (OK, LOG.replace("stop=eog", "stop=limit")), (OK, LOG.replace("=360", "=2018")),
                           (OK, LOG.replace("ctx=2048", "ctx=512")), (OK, LOG.replace("utf8=0", "utf8=1")),
                           (OK, LOG.replace("first_token", "other"))]:
            result = book.record(ROWS[1], crit, ANSWER, data)
            self.assertNotEqual(result["status"], "complete")
            self.assertIsNone(result["mechanical"])
            self.assertIsNone(result["answer"])
            self.assertEqual(result["partial_sha256"], book.suite.digest(ANSWER))

    def test_preflight_and_repeat_interruptions(self):
        failed = (dict(exit_code=4, stopped="timeout"), "", "")
        for values, statuses in [([TimeoutError()], ["preflight_timeout"] + ["not_started"]*3),
                                 ([(OK, ANSWER, LOG), failed, failed], ["complete", "timeout", "timeout", "not_started"])]:
            with tempfile.TemporaryDirectory() as temp, patch.object(book.guard, "sha", return_value="fixed"), \
                    patch.object(book.guard, "guarded", side_effect=values) as launch:
                result = list(book.run(Path(temp)/"lab", "fixed", ["model"], ROWS))
            self.assertEqual(launch.call_count, len(values))
            self.assertEqual([r["status"] for r in result], statuses)
            self.assertTrue(launch.call_args.kwargs["trial"])
            self.assertEqual(launch.call_args.kwargs["ws"], 2300)
            cmd = launch.call_args.args[0]
            self.assertEqual((cmd[cmd.index("-c")+1], cmd[cmd.index("-n")+1]), ("2048", "192"))
            self.assertEqual(cmd[-1], "stub")

    def test_reject_changed_prompt_or_rubric(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(book.suite, "public_cards", return_value=({}, "hash")):
            with patch.object(book.suite, "prepare", side_effect=[(c, r, {"missing": []}) for c, r, _ in ROWS]):
                with self.assertRaisesRegex(ValueError, "original prompts"):
                    book.inputs(Path(temp))
            with patch.object(book.suite, "prepare", side_effect=[(dict(c, prompt=h), r, {"missing": []})
                                                                  for (c, r, _), h in zip(ROWS, book.PROMPTS.values())]), \
                    patch.object(book.suite, "digest", side_effect=lambda x: x):
                with self.assertRaisesRegex(ValueError, "Rubric"):
                    book.inputs(Path(temp))


if __name__ == "__main__":
    unittest.main()
