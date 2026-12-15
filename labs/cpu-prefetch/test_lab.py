"""Fast checks of the offline driver. No compiler, execution or external inputs."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build
import guard
import trial


class LabTests(unittest.TestCase):
    def test_locks(self):
        self.assertEqual(build.kit_lock()["sha256"], build.KIT_LOCK)
        self.assertEqual([len(trial.model_entries(m)) for m in ("9b", "35b")], [1, 3])
        self.assertEqual(build.tree_id({}).hex(), "4b825dc642cb6eb9a060e54bf8d69288fbee4904")

    def test_unsafe_paths(self):
        for name in ("../../a", "bin/../x", "bin/CON.txt", "x:stream", "\\\\host\\s", "a/b.", "aux./x"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                guard.fs._key(name)

    def test_patch_rejects_unknown_input(self):
        for name in build.PATCHES:
            with self.assertRaises(ValueError):
                build.patch(name, b"unknown revision\n")

    def test_compact_logging_only_gates_expert_diagnostics(self):
        source = (build.LAB / "ke-expert-prefetch.h").read_text(encoding="utf-8").encode()
        private = build.expert_header(source)
        flag = b"int ke_lab_expert_details = 1;\n"
        gate = b"if (ke_lab_expert_details) "
        self.assertEqual(private.count(flag), 1)
        self.assertEqual(private.count(gate + b'fprintf(stderr, "KE_EXPERT '), 2)
        self.assertEqual(private.replace(flag, b"").replace(gate, b""), source)
        with self.assertRaises(ValueError):
            build.expert_header(source.replace(b"KE_EXPERT tick_ms=", b"other ", 1))

    def test_tar_output_separator_and_invalid_members(self):
        listing = "w64devkit/\r\nw64devkit/bin/\r\nw64devkit/bin/gcc.exe\r\n\n"
        self.assertEqual(build.listing_digest(listing), build.listing_digest(listing.rstrip()))
        build.listing_digest("w64devkit/share/nsis/Bin/\nw64devkit/share/nsis/bin/")
        for name in ("w64devkit/BIN", "w64devkit/../x", "extra/x", "", "w64devkit/CON.txt"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                build.listing_digest(listing.rstrip() + "\r\n" + name + "\r\nw64devkit/g++\r\n")

    def test_cli_requires_explicit_mode(self):
        with patch.object(sys, "argv", ["build.py"]), patch.object(build, "build") as compile_lab, \
             patch("builtins.print"):
            build.main()
            compile_lab.assert_not_called()
        with patch.object(sys, "argv", ["trial.py"]), patch("sys.stderr"), \
             patch.object(trial, "guarded") as start, self.assertRaises(SystemExit):
            trial.main()
        start.assert_not_called()

    def test_stability_restarts_after_one_dip(self):
        good, bad = (5360, 7250), (5360, 7249)
        readings = [good] * 4 + [bad] + [good] * 5
        with patch.object(guard, "memory", side_effect=readings) as probe, patch("time.sleep"):
            self.assertEqual(guard.stable(5360, 7250, 5), good)
            self.assertEqual(probe.call_count, 10)

    def test_only_the_exact_no_model_probe_uses_its_own_start_gate(self):
        self.assertEqual(guard.trial_start(["--test-guard"]), (4770, 4950, 5, 100))
        for args in (["-m", "a.gguf"], ["-m", "a.gguf", "-p", "--test-guard"]):
            self.assertEqual(guard.trial_start(args), (5360, 7250, 5, 480))
        for args in ([], ["--test-guard", "-m", "a.gguf"], ["--test-guard", "extra"]):
            with self.assertRaises(ValueError):
                guard.trial_start(args)

    def test_fixed_trial(self):
        args = trial.command("app", ["a", "b", "c"])
        self.assertEqual(args[1:7], ["-m", "a", "--split", "b", "--split", "c"])
        for key, value in (("-b", "64"), ("-ub", "64"), ("-t", "3"), ("-tb", "3"), ("-c", "512"),
                           ("-n", "8"), ("--prefetch", "off"), ("--lazy-mode", "on")):
            self.assertEqual(args[args.index(key) + 1], value)
        with self.assertRaises(ValueError):
            trial.command("app", ["a", "b"])

    def test_incomplete_answer_is_not_success(self):
        stats = dict(exit_code=0, stopped=None)
        stderr = ("KE_RUN b13267 variant=expert cpu=1 mmap=1 lazy_mode=on prefetch=0 "
                  "warmup=0\nKE_END output_tokens=1 stop=eog partial_utf8=0 t=1\n")
        self.assertTrue(trial.summarize(stats, "5", stderr, "expert")["complete_and_correct"])
        for err in ("", stderr.replace("eog", "limit"), stderr.replace("expert", "sched4")):
            self.assertFalse(trial.summarize(stats, "5", err, "expert")["complete_and_correct"])
        self.assertFalse(trial.summarize(dict(exit_code=4, stopped="memory"), "5", stderr,
                                         "expert")["complete_and_correct"])


if __name__ == "__main__":
    unittest.main()
