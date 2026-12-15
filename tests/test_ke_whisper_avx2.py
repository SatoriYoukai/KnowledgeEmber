"""Synthetic regressions only. No real compiler, cache, speech recognition or network."""
from contextlib import redirect_stderr
from hashlib import sha256
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import wave


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/ke_whisper_avx2.py"
SPEC = importlib.util.spec_from_file_location("ke_whisper_avx2", SCRIPT)
lab = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(lab)


class PlanTests(unittest.TestCase):
    def test_immutable_offline_plan_without_subprocess(self):
        with patch.object(lab, "locked", side_effect=AssertionError), \
                patch.object(subprocess, "run", side_effect=AssertionError):
            plan = lab.main(["--plan"])
        self.assertEqual(plan["download_bytes"], 0)
        self.assertFalse(plan["verified"] or plan["release"] or plan["build_launches_program"])
        self.assertEqual(plan["parallel_jobs"], 1)
        self.assertEqual(len(plan["inputs"]), 10)
        self.assertEqual(plan["locked_bytes"], 804293255)
        self.assertEqual(plan["inputs"][-1], lab.PREVIOUS.MODEL)
        self.assertEqual(plan["inputs"][:6], lab.STATIC.ASSETS)
        self.assertNotEqual(plan["program"].casefold(), "whisper-cli.exe")
        self.assertEqual({k for k in lab.STATIC.OFF_OPTIONS if plan["options"][k] == "ON"}, set(lab.ISA_OPTIONS))
        for key in ("GGML_NATIVE", "GGML_AVX512", "GGML_AVX_VNNI", "GGML_OPENMP", "GGML_OPENMP_FETCH",
                    "GGML_CUDA", "WHISPER_CURL", "WHISPER_BUILD_SERVER", "BUILD_SHARED_LIBS"):
            self.assertEqual(plan["options"][key], "OFF")
        self.assertIn("-static", plan["link_flags"].split())

    def test_no_default_action_or_implicit_run(self):
        for args in ([], ["--run"], ["--plan", "--build"], ["--build", "--run"],
                     ["--build", "--threads", "2"], ["--plan", "--repeat", "2"],
                     ["--run", "--threads", "3"], ["--run", "--no-cpu-check"]):
            with self.subTest(args=args), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                lab.main(args)

    def test_cpu_and_os_checks_are_all_required(self):
        ecx = sum(1 << bit for bit in lab.ECX.values())
        ebx = sum(1 << bit for bit in lab.EBX.values())
        windows = {17: 1, 39: 1, 40: 1}
        self.assertTrue(all(lab.cpu_features(ecx, ebx, windows, 6).values()))
        for bit in lab.ECX.values():
            with self.subTest(ecx=bit), self.assertRaises(ValueError):
                lab.cpu_features(ecx ^ (1 << bit), ebx, windows, 6)
        for bit in lab.EBX.values():
            with self.subTest(ebx=bit), self.assertRaises(ValueError):
                lab.cpu_features(ecx, ebx ^ (1 << bit), windows, 6)
        for flag in windows:
            with self.subTest(windows=flag), self.assertRaises(ValueError):
                lab.cpu_features(ecx, ebx, {**windows, flag: 0}, 6)
        for state in (0, 2, 4):
            with self.subTest(state=state), self.assertRaises(ValueError):
                lab.cpu_features(ecx, ebx, windows, state)

    def test_disassembly_requires_each_instruction_class(self):
        lines = ["100:\tc4 e2 7d\tvpermd ymm6,ymm1,ymm2", "110:\tc4 e2 61\tvfmadd213ss xmm1,xmm3,xmm0",
                 "120:\tc4 e2 7d\tvcvtph2ps ymm3,xmm3", "130:\tc4 e2 02\tsarx eax,eax,r15d"]
        self.assertEqual(set(lab.inspect_isa(lines).values()), {1})
        for index in range(4):
            with self.assertRaises(ValueError):
                lab.inspect_isa(lines[:index] + lines[index + 1:])
        for extra in ("140:\t62 01\tvaddps xmm1,xmm2,xmm3", "150:\tc4 82\tadd zmm1,zmm2"):
            with self.assertRaises(ValueError):
                lab.inspect_isa(lines + [extra])


class OfflineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ke-avx2-unit-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.store = self.root / "cache"
        self.store.mkdir()
        self.lab = self.root / "独立 试件"
        self.out = self.root / "trial"
        for name in ("cached_asset", "download"):
            guard = patch.object(lab.BUILDER, name, side_effect=AssertionError("Network path"))
            guard.start()
            self.addCleanup(guard.stop)

    def test_no_cache_mutation_or_output_on_absent_or_changed_input(self):
        good = b"synthetic"
        pin = sha256(good).hexdigest()
        asset = {"id": "fixture", "sha256": pin, "bytes": len(good)}
        path = self.store / (pin + ".asset")
        with patch.object(lab, "INPUTS", [asset]), patch.object(subprocess, "run", side_effect=AssertionError):
            with self.assertRaises(FileNotFoundError):
                lab.build_candidate(self.store, self.lab)
            for content in (good[:-1], b"X" + good[1:]):
                path.write_bytes(content)
                with self.assertRaises(ValueError):
                    lab.build_candidate(self.store, self.lab)
                self.assertEqual(path.read_bytes(), content)
                self.assertFalse(self.lab.exists())
        path.write_bytes(good)
        self.assertEqual(lab.locked(self.store, [asset]), {"fixture": path})

    def test_reject_existing_aliases_and_production_paths(self):
        self.assertEqual(lab.fresh_directory(self.lab), self.lab)
        self.lab.mkdir()
        with self.assertRaises(FileExistsError):
            lab.fresh_directory(self.lab)
        for path in [self.lab / ".." / "other", self.root / "package", Path("relative")]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                lab.fresh_directory(path)
        with self.assertRaises(ValueError):
            lab.FS._separate(self.store, self.store / "nested")
        link = self.root / "alias"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(self.lab), str(link))
        else:
            link.symlink_to(self.lab, target_is_directory=True)
        with self.assertRaises(ValueError):
            lab.fresh_directory(link / "fresh")

    def test_environment_and_configuration(self):
        with patch.dict(os.environ, {"SYSTEMROOT": str(self.root), "PATH": "untrusted", "CFLAGS": "-march=native",
                                     "CMAKE_TOOLCHAIN_FILE": "unexpected", "GGML_CUDA": "1", "WHISPER_MODEL": "x"}):
            env = lab.environment(self.root)
        self.assertNotIn("untrusted", env["PATH"])
        self.assertFalse({"CFLAGS", "CMAKE_TOOLCHAIN_FILE", "GGML_CUDA", "WHISPER_MODEL"} & set(env))
        self.assertEqual(env["CMAKE_BUILD_PARALLEL_LEVEL"], "1")
        cmd = lab.configuration(self.root / "kit", self.root / "source", self.root / "build")
        self.assertIn("-DCMAKE_CXX_FLAGS=" + lab.STATIC.BASELINE_FLAGS, cmd)
        self.assertIn("-DCMAKE_EXE_LINKER_FLAGS=" + lab.STATIC.LINK_FLAGS, cmd)
        self.assertIn("-DGGML_AVX2=ON", cmd)
        self.assertIn("-DFETCHCONTENT_FULLY_DISCONNECTED=ON", cmd)
        self.assertIn("-DGIT_EXECUTABLE:FILEPATH=", cmd)

    def test_only_ggml_cpu_may_use_exact_acceleration_flags(self):
        source, kit = self.root / "source", self.root / "toolkit"
        cpu = source / "ggml/src/ggml-cpu/ops.cpp"
        cpu.parent.mkdir(parents=True)
        generic = source / "cli.cpp"
        for path in (cpu, generic):
            path.write_bytes(b"// fixture")
        base = [str(kit / "bin/g++.exe"), "-O2", "-DNDEBUG"] + lab.STATIC.BASELINE_FLAGS.split()
        ga = {"file": str(generic), "arguments": base}
        ca = {"file": str(cpu), "arguments": base + lab.ISA_FLAGS}
        self.assertEqual(lab.audit_flags([ga, ca], source, kit), (["ggml/src/ggml-cpu/ops.cpp"], [ga]))
        for flag in ("-march=native", "-mavx512f", "-mno-avx", "-msse4.2", "-fplugin=x", "-specs=x", "@extra"):
            with self.subTest(flag=flag), self.assertRaises(ValueError):
                lab.audit_flags([ga, dict(ca, arguments=ca["arguments"] + [flag])], source, kit)
        for args in (base, base + lab.ISA_FLAGS[:-1], base + list(reversed(lab.ISA_FLAGS))):
            with self.assertRaises(ValueError):
                lab.audit_flags([ga, dict(ca, arguments=args)], source, kit)
        with self.assertRaises(ValueError):
            lab.audit_flags([ca, dict(ga, arguments=ca["arguments"])], source, kit)

    def trial_fixture(self):
        self.lab.mkdir()
        candidate = self.lab / lab.EXE
        candidate.write_bytes(b"not an executable")
        pin = lab.BUILDER.digest(candidate)
        lab.write_new(self.lab / "avx2-lab.json",
                      dict(scope=lab.SCOPE, release=False, verified=True, program=lab.EXE, sha256=pin))
        fake = b"synthetic model"
        model = dict(lab.MODEL, sha256=sha256(fake).hexdigest(), bytes=len(fake))
        (self.store / (model["sha256"] + ".asset")).write_bytes(fake)
        wav = self.root / "fixture.wav"
        with wave.open(str(wav), "wb") as output:
            output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            output.writeframes(b"\0\0" * 160)
        return model, [self.store, self.lab, self.out, self.root / "pwsh.exe", pin, wav, 2, 3]

    def test_untrusted_pin_and_unsupported_cpu_stop_before_execution(self):
        model, args = self.trial_fixture()
        with patch.object(lab, "MODEL", model), patch.dict(os.environ, {"SYSTEMROOT": str(self.root)}), \
                patch.object(lab, "check_host", side_effect=ValueError("no FMA")) as gate, \
                patch.object(lab.STATIC, "run_logged", side_effect=AssertionError("no execution")):
            for bad in ("not-a-pin", "0" * 64):
                with self.assertRaises(ValueError):
                    lab.run_candidate(*args[:4], bad, *args[5:])
            gate.assert_not_called()
            self.assertFalse(self.out.exists())
            with self.assertRaisesRegex(ValueError, "no FMA"):
                lab.run_candidate(*args)
            gate.assert_called_once()
            self.assertFalse((self.out / lab.EXE).exists())

    def test_invalid_label_or_corrupt_model_stays_inert(self):
        model, args = self.trial_fixture()
        label = self.lab / "avx2-lab.json"
        pristine = label.read_bytes()
        with patch.object(lab, "MODEL", model), patch.object(lab, "check_host", side_effect=AssertionError), \
                patch.object(lab.STATIC, "run_logged", side_effect=AssertionError):
            for change in ({"scope": "other"}, {"release": True}, {"verified": False}, {"sha256": "0" * 64}):
                label.write_text(json.dumps({**json.loads(pristine), **change}), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "evidence"):
                    lab.run_candidate(*args)
            label.write_bytes(pristine)
            (self.store / (model["sha256"] + ".asset")).write_bytes(b"corrupt")
            with self.assertRaisesRegex(ValueError, "Cache mismatch"):
                lab.run_candidate(*args)
            self.assertFalse(self.out.exists())

    def test_failed_import_audit_cannot_publish_or_execute(self):
        work = self.lab / "work"
        build = work / "build"
        kit = work / "kit"
        commands = []

        def stub(command, log, env, cwd):
            commands.append(command)
            self.assertEqual(command[0], kit / "bin/cmake.exe")
            if "--build" in command:
                self.assertEqual(command[command.index("--parallel") + 1], "1")
                (build / "bin").mkdir()
                (build / "bin/whisper-cli.exe").write_bytes(b"fixture only")
            else:
                build.mkdir()
                (build / "compile_commands.json").write_bytes(b"[]")
                (build / "CMakeCache.txt").write_bytes(b"")

        audit = {"compile_commands_sha256": sha256(b"[]").hexdigest(), "cmake_cache_sha256": sha256(b"").hexdigest()}
        with patch.dict(os.environ, {"SYSTEMROOT": str(self.root)}), patch.object(lab, "locked", return_value={}), \
                patch.object(lab, "prepare_sources", return_value=kit), patch.object(lab.BUILDER, "check_space"), \
                patch.object(lab.STATIC, "tool_versions"), patch.object(lab, "audit_configuration", return_value=audit), \
                patch.object(lab.STATIC, "audit_imports", side_effect=ValueError("unexpected DLL")), \
                patch.object(lab.STATIC, "run_logged", side_effect=stub):
            with self.assertRaisesRegex(ValueError, "unexpected DLL"):
                lab.build_candidate(self.store, self.lab)
        self.assertEqual(len(commands), 2)
        self.assertFalse((self.lab / lab.EXE).exists())
        self.assertFalse((self.lab / "avx2-lab.json").exists())
        self.assertFalse((self.lab / "manifest.json").exists())

    def test_only_explicit_pinned_run_with_isolated_paths(self):
        model, args = self.trial_fixture()

        def stub(command, log, env, cwd):
            self.assertEqual(cwd, self.out)
            self.assertEqual(command[:6], [self.out / lab.EXE, "--no-gpu", "--language", "zh", "--threads", "2"])
            self.assertEqual(command[6:-1], ["--model", lab.MODEL["target"], "--file", "input.wav",
                                             "--output-txt", "--output-file"])
            self.assertNotIn("toolchain", env["PATH"])
            log.write_text("use gpu = 0\nn_threads = 2 / 2 | AVX2 = 1 | BMI2 = 1 | F16C = 1 | FMA = 1",
                           encoding="utf-8")
            (cwd / (command[-1] + ".txt")).write_text("合成例文", encoding="utf-8")

        with patch.object(lab, "MODEL", model), patch.dict(os.environ, {"SYSTEMROOT": str(self.root)}), \
                patch.object(lab, "check_host", return_value={"synthetic": True}), \
                patch.object(lab.BUILDER, "check_space"), patch.object(lab.STATIC, "run_logged", side_effect=stub):
            result = lab.run_candidate(*args)
        self.assertEqual(len(result["runs"]), 3)
        self.assertTrue(result["same_output_bytes"])
        self.assertFalse(result["release"])
        self.assertFalse((self.lab / "manifest.json").exists())
        self.assertEqual(len(list(self.store.iterdir())), 1)


if __name__ == "__main__":
    unittest.main()
