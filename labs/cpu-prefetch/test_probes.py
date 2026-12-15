"""Check the pinned questions, scoring and run cap without inference."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import probes

LOG = ("KE_RUN b13267 variant=expert cpu=1 mmap=1 lazy_mode=on prefetch=0 warmup=0\n"
       "KE_CHAT embedded_jinja=1 prompt_tokens=39\n"
       "KE_EVENT first_token t=10.433802\n"
       "KE_END output_tokens=1 stop=eog partial_utf8=0 t=13.485181\n")
OK = dict(exit_code=0, stopped=None)


class ProbeTests(unittest.TestCase):
    def test_compact_reserves_the_same_system_margin(self):
        for cap in (2300, 3000):
            current = probes.guard.trial_start(["-m", "model"], cap)
            self.assertEqual(current, (5360, 4250+cap, 5, 480))
        for cap in (1000, 3100, -1, True):
            with self.assertRaises(ValueError):
                probes.guard.trial_start(["-m", "model"], cap)
        with self.assertRaises(ValueError):
            probes.guard.trial_start(["--test-guard"], 2300)

    def test_read_only(self):
        with patch("builtins.print") as out, patch.object(probes.guard, "guarded") as start:
            probes.main([])
            self.assertEqual(json.loads(out.call_args.args[0])["protocol_sha256"],
                             "995c44e44028286a031218bec0734f4e38290a445a0531e2d686adfca50d34da")
            start.assert_not_called()
        self.assertEqual([len(probes.entries(k)) for k in probes.TARGETS], [1, 1, 1, 1, 3])
        self.assertEqual(len(set(row[0] for row in probes.CASES)), 5)

    def test_exact_text_is_distinct_from_interruption(self):
        for output, score in [("5\n", True), (" 5 ", True), ("５", False), ("5。", False), ("", None)]:
            self.assertIs(probes.grade("paper", "5", OK, output, LOG)["exact"], score)
        self.assertIsNone(probes.grade("paper", "5", OK, "5", LOG.replace("stop=eog", "stop=limit"))["exact"])
        self.assertIsNone(probes.grade("paper", "5", dict(exit_code=4, stopped="memory"), "5", LOG)["exact"])

    def test_no_redraw(self):
        fail = (dict(exit_code=4, stopped="memory"), "", "")
        with patch.object(probes.guard, "sha", return_value="pin"), \
                patch.object(probes.guard, "guarded", side_effect=[(OK, "6", LOG), fail, fail]) as launch:
            import tempfile
            with tempfile.TemporaryDirectory() as temp:
                rows = list(probes.run(Path(temp) / "app", ["model"], "pin"))
        self.assertEqual(launch.call_count, 3)
        self.assertIs(rows[0]["exact"], False)
        self.assertEqual([row["status"] for row in rows],
                         ["complete", "memory", "memory", "not_started", "not_started"])

    def test_no_launch_when_memory_unavailable(self):
        with patch.object(probes.guard, "sha", return_value="pin"), \
                patch.object(probes.guard, "guarded", side_effect=TimeoutError) as launch:
            import tempfile
            with tempfile.TemporaryDirectory() as temp:
                rows = list(probes.run(Path(temp) / "app", ["model"], "pin"))
        self.assertEqual(launch.call_count, 1)
        self.assertEqual([row["status"] for row in rows], ["preflight_timeout"] + ["not_started"]*4)


if __name__ == "__main__":
    unittest.main()
