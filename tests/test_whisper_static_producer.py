"""Small offline regressions for the pinned static Whisper producer."""

import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile


TEST_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = TEST_ROOT.parent
SPEC = importlib.util.spec_from_file_location(
    "prepare_whisper_static_tested", PROJECT_ROOT / "scripts" / "prepare-whisper-static.py"
)
PRODUCER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PRODUCER)
PREVIOUS = PRODUCER.load_existing_producer()
BUILDER = PREVIOUS.builder_module()


def assert_test_path(path):
    resolved = Path(path).resolve()
    if resolved == TEST_ROOT or not resolved.is_relative_to(TEST_ROOT):
        raise AssertionError(f"Test path escapes the dedicated tests directory: {resolved}")
    return resolved


class CheckedTemporaryDirectory(tempfile.TemporaryDirectory):
    def __init__(self, *args, **kwargs):
        directory = Path(kwargs["dir"]).resolve()
        if directory != TEST_ROOT:
            assert_test_path(directory)
        super().__init__(*args, **kwargs)

    def cleanup(self):
        # Check the absolute target immediately before recursive cleanup.
        assert_test_path(self.name)
        super().cleanup()


def write_fixture(path, contents):
    path = assert_test_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(contents)
    return path


class StaticProducerTestCase(unittest.TestCase):
    def setUp(self):
        self.temporary = CheckedTemporaryDirectory(dir=TEST_ROOT, prefix="whisper-static-unit-")
        self.addCleanup(self.temporary.cleanup)
        self.work = assert_test_path(self.temporary.name)
        self.staging = self.work / "staging"
        self.staging.mkdir()


class BuildEnvironmentTests(StaticProducerTestCase):
    def test_uppercase_systemroot_builds_isolated_environment(self):
        system_root = self.work / "Windows fixture"
        toolchain = self.work / "toolchain"
        compiler_variables = [
            "CC", "CXX", "CFLAGS", "CXXFLAGS", "CPPFLAGS", "LDFLAGS", "CPATH", "LIBRARY_PATH",
            "INCLUDE", "LIB", "PKG_CONFIG_PATH", "CMAKE_GENERATOR", "CMAKE_TOOLCHAIN_FILE", "MAKEFLAGS",
        ]
        inherited = {
            "SYSTEMROOT": str(system_root), "PATH": "inherited tools",
            "TMP": "inherited temporary", "TEMP": "inherited temporary",
            "TMPDIR": "inherited temporary", "SOURCE_DATE_EPOCH": "123456",
            "CMAKE_BUILD_PARALLEL_LEVEL": "8", "KEEP_TEST_VALUE": "preserved",
        }
        inherited.update(dict.fromkeys(compiler_variables, "inherited compiler configuration"))
        with patch.dict(PRODUCER.os.environ, inherited, clear=True):
            self.assertNotIn("SystemRoot", PRODUCER.os.environ.copy())
            environment = PRODUCER.build_environment(toolchain, self.staging)
            self.assertEqual(dict(PRODUCER.os.environ), inherited)
        self.assertEqual(environment["SYSTEMROOT"], str(system_root))
        self.assertEqual(
            environment["PATH"],
            os.pathsep.join(str(path) for path in [toolchain / "bin", system_root / "System32", system_root]),
        )
        temporary = assert_test_path(self.staging / "tmp")
        self.assertTrue(temporary.is_dir())
        for key in ["TMP", "TEMP", "TMPDIR"]:
            self.assertEqual(environment[key], str(temporary))
        for key in compiler_variables:
            self.assertNotIn(key, environment)
        self.assertEqual(environment["SOURCE_DATE_EPOCH"], "0")
        self.assertEqual(environment["CMAKE_BUILD_PARALLEL_LEVEL"], "1")
        self.assertEqual(environment["KEEP_TEST_VALUE"], "preserved")


class CompileAuditTests(StaticProducerTestCase):
    def audit(self, extra_flags=(), command=None, architecture="-march=x86-64"):
        source = write_fixture(self.work / "sample.cpp", b"int answer() { return 42; }\n")
        entry = {"directory": str(self.work), "file": str(source)}
        if command is None:
            entry["arguments"] = [
                "g++.exe", architecture, "-mtune=generic", "-mno-avx", "-mno-avx2",
                *extra_flags, "-c", str(source),
            ]
        else:
            entry["command"] = command
        commands = write_fixture(
            self.work / "compile_commands.json", json.dumps([entry]).encode("utf-8")
        )
        return PRODUCER.audit_compile_commands(commands, BUILDER)

    def test_baseline_arguments_pass(self):
        result = self.audit()
        self.assertEqual(result["entries"], 1)
        self.assertEqual(result["baseline"], "x86-64")
        self.assertEqual(result["sha256"], BUILDER.digest(self.work / "compile_commands.json"))

    def test_baseline_command_with_quoted_compiler_passes(self):
        result = self.audit(command='"C:\\Toolchain\\bin\\g++.exe" -march=x86-64 -mtune=generic -mno-avx -c sample.cpp')
        self.assertEqual(result["entries"], 1)

    def test_quoted_avx_flag_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Non-baseline"):
            self.audit(command='g++.exe -march=x86-64 "-mavx2" -c sample.cpp')

    def test_sse42_flag_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Non-baseline"):
            self.audit(extra_flags=["-msse4.2"])

    def test_aes_flag_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Non-baseline"):
            self.audit(extra_flags=["-maes"])

    def test_response_file_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unexpanded compiler configuration"):
            self.audit(extra_flags=["@machine-options.rsp"])

    def test_native_architecture_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Non-baseline"):
            self.audit(architecture="-march=native")

    def test_compiler_plugin_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unexpanded compiler configuration"):
            self.audit(extra_flags=["-fplugin=untrusted.dll"])


class PeAuditTests(StaticProducerTestCase):
    def setUp(self):
        super().setUp()
        self.executable = write_fixture(self.work / "whisper-cli.exe", b"synthetic PE fixture\n")
        self.objdump = self.work / "objdump.exe"
        window_flag = patch.object(PRODUCER.subprocess, "CREATE_NO_WINDOW", 0, create=True)
        window_flag.start()
        self.addCleanup(window_flag.stop)

    def audit(self, output):
        completed = subprocess.CompletedProcess([], 0, stdout=output.encode("utf-8"))
        with patch.object(PRODUCER.subprocess, "run", return_value=completed) as run:
            result = PRODUCER.audit_imports(
                self.executable, self.objdump, {}, self.staging, BUILDER
            )
        self.assertEqual(run.call_args.args[0], [str(self.objdump), "-p", str(self.executable)])
        self.assertEqual((self.staging / "objdump-imports.txt").read_text(encoding="utf-8"), output)
        return result

    def test_system_imports_pass(self):
        result = self.audit(
            "whisper-cli.exe: file format pei-x86-64\n"
            "DLL Name: KERNEL32.dll\n"
            "DLL Name: msvcrt.dll\n"
            "DLL Name: KERNEL32.dll\n"
            "DLL Name: api-ms-win-core-synch-l1-2-0.dll\n"
        )
        self.assertTrue(result["windows_system_dlls_only"])
        self.assertEqual(len(result["imports"]), 3)
        self.assertEqual(result["sha256"], BUILDER.digest(self.executable))

    def test_non_system_import_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "non-system DLLs"):
            self.audit(
                "file format pei-x86-64\nDLL Name: KERNEL32.dll\nDLL Name: libstdc++-6.dll\n"
            )

    def test_empty_imports_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "expected Windows loader dependency"):
            self.audit("file format pei-x86-64\n")

    def test_missing_kernel32_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "expected Windows loader dependency"):
            self.audit("file format pei-x86-64\nDLL Name: msvcrt.dll\n")

    def test_wrong_architecture_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "not an x64 PE image"):
            self.audit("file format pei-i386\nDLL Name: KERNEL32.dll\n")


class ToolchainPreparationTests(StaticProducerTestCase):
    TOOLCHAIN_FILES = {
        "bin/gcc.exe": b"synthetic gcc executable\n",
        "bin/g++.exe": b"synthetic g++ executable\n",
        "bin/objdump.exe": b"synthetic objdump executable\n",
        "bin/cmake.exe": b"synthetic CMake executable\n",
        "bin/ninja.exe": b"synthetic Ninja executable\n",
        "share/cmake-4.4/Modules/CMake.cmake": b"# synthetic CMake module\n",
        "COPYING.MinGW-w64-runtime.txt": b"synthetic runtime license fixture\n",
        "VERSION.txt": b"2.11.0\n",
        "lib/gcc/x86_64-w64-mingw32/16.2.0/libgcc.a": b"synthetic libgcc archive\n",
        "lib/libstdc++.a": b"synthetic libstdc++ archive\n",
        "lib/libwinpthread.a": b"synthetic winpthread archive\n",
    }

    def setUp(self):
        super().setUp()
        self.archive = write_fixture(self.work / "toolchain.asset", b"synthetic toolchain archive\n")
        self.asset = {
            "id": "synthetic-toolchain", "sha256": BUILDER.digest(self.archive),
            "bytes": self.archive.stat().st_size,
        }
        self.archive_tool = self.work / "tar.exe"
        self.listed_files = list(self.TOOLCHAIN_FILES)
        self.target = self.staging / "toolchain" / "w64devkit"
        self.receipt = self.staging / "toolchain-receipt.json"
        extractor = patch.object(PRODUCER, "run_logged", side_effect=self.extract_fixture)
        self.extractor = extractor.start()
        self.addCleanup(extractor.stop)
        temporary = patch.object(PRODUCER.tempfile, "TemporaryDirectory", CheckedTemporaryDirectory)
        temporary.start()
        self.addCleanup(temporary.stop)
        space = patch.object(BUILDER, "check_space")
        space.start()
        self.addCleanup(space.stop)

    def extract_fixture(self, command, log, environment, cwd=None):
        self.assertEqual(command[0], self.archive_tool)
        self.assertEqual(command[2], self.archive)
        self.assertIsInstance(environment, dict)
        if command[1] == "-tf":
            self.assertIsNone(cwd)
            listing = "\n".join("w64devkit/" + name for name in self.listed_files) + "\n"
            write_fixture(log, listing.encode("utf-8"))
            return
        self.assertEqual(command[1], "-xf")
        extraction_root = assert_test_path(cwd)
        self.assertTrue(extraction_root.is_relative_to(self.staging.resolve()))
        for name, contents in self.TOOLCHAIN_FILES.items():
            write_fixture(extraction_root / "w64devkit" / name, contents)
        write_fixture(log, b"synthetic extraction completed\n")

    def prepare(self):
        return PRODUCER.prepare_toolchain(
            BUILDER, PREVIOUS, self.archive, self.asset, self.archive_tool, self.staging
        )

    def assert_complete_receipt(self):
        record = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertEqual(record["archive_sha256"], self.asset["sha256"])
        self.assertEqual({item["path"] for item in record["files"]}, set(self.TOOLCHAIN_FILES))
        for item in record["files"]:
            path = self.target / item["path"]
            self.assertTrue(BUILDER.verify(path, item["sha256"], item["bytes"]))
            self.assertEqual(path.read_bytes(), self.TOOLCHAIN_FILES[item["path"]])

    def test_first_preparation_creates_receipt_and_reuse_skips_extraction(self):
        self.assertEqual(self.prepare(), self.target)
        self.assert_complete_receipt()
        receipt_before = self.receipt.read_bytes()
        self.assertEqual(self.prepare(), self.target)
        self.assertEqual(self.receipt.read_bytes(), receipt_before)
        self.assertEqual(self.extractor.call_count, 2)
        self.assertEqual([call.args[0][1] for call in self.extractor.call_args_list], ["-tf", "-xf"])
        self.assertFalse(list(self.staging.glob("toolchain-extract-*")))

    def test_changed_gcc_is_rejected_without_reextracting(self):
        self.prepare()
        write_fixture(self.target / "bin/gcc.exe", b"changed gcc contents\n")
        with self.assertRaisesRegex(ValueError, "extracted file changed"):
            self.prepare()
        self.assertEqual(self.extractor.call_count, 2)

    def test_unrecorded_extra_file_is_rejected(self):
        extra = write_fixture(self.target / "unexpected.dll", b"unrecorded extra fixture\n")
        with self.assertRaisesRegex(ValueError, "unrecorded extraction contains extra files"):
            self.prepare()
        self.assertFalse(self.receipt.exists())
        self.assertEqual(extra.read_bytes(), b"unrecorded extra fixture\n")
        self.assertEqual(self.extractor.call_count, 2)
        self.assertFalse(list(self.staging.glob("toolchain-extract-*")))

    def test_partial_existing_tree_is_completed(self):
        write_fixture(self.target / "bin/gcc.exe", self.TOOLCHAIN_FILES["bin/gcc.exe"])
        self.assertEqual(self.prepare(), self.target)
        self.assert_complete_receipt()
        self.assertEqual(self.prepare(), self.target)
        self.assertEqual(self.extractor.call_count, 2)

    def test_archive_missing_cmake_is_rejected_before_extraction(self):
        self.listed_files.remove("bin/cmake.exe")
        with self.assertRaisesRegex(ValueError, "declared CMake and Ninja"):
            self.prepare()
        self.extractor.assert_called_once()
        self.assertEqual(self.extractor.call_args.args[0][1], "-tf")
        self.assertFalse(self.target.exists())
        self.assertFalse(self.receipt.exists())
        self.assertFalse(list(self.staging.glob("toolchain-extract-*")))

    def test_archive_missing_ninja_is_rejected_before_extraction(self):
        self.listed_files.remove("bin/ninja.exe")
        with self.assertRaisesRegex(ValueError, "declared CMake and Ninja"):
            self.prepare()
        self.extractor.assert_called_once()
        self.assertEqual(self.extractor.call_args.args[0][1], "-tf")
        self.assertFalse(self.target.exists())
        self.assertFalse(self.receipt.exists())
        self.assertFalse(list(self.staging.glob("toolchain-extract-*")))


class ToolVersionTests(StaticProducerTestCase):
    VERSION_OUTPUTS = {
        "gcc": b"gcc.exe (GCC) 16.2.0\nsynthetic copyright fixture\n",
        "g++": b"g++.exe (GCC) 16.2.0\nsynthetic copyright fixture\n",
        "objdump": b"GNU objdump (GNU Binutils) 2.47\nsynthetic copyright fixture\n",
        "cmake": b"cmake version 4.4.4\n\nsynthetic CMake footer\n",
        "ninja": b"1.13.2\n",
    }

    def setUp(self):
        super().setUp()
        self.toolchain = self.work / "toolchain"
        self.outputs = self.VERSION_OUTPUTS.copy()
        self.environment = {"SYNTHETIC_VERSION_TEST": "1"}
        for name in self.outputs:
            write_fixture(self.toolchain / "bin" / (name + ".exe"), name.encode("ascii"))
        for name in ["CREATE_NO_WINDOW", "BELOW_NORMAL_PRIORITY_CLASS"]:
            window_flag = patch.object(PRODUCER.subprocess, name, 0, create=True)
            window_flag.start()
            self.addCleanup(window_flag.stop)

    def version_fixture(self, command, **options):
        program = Path(command[0])
        self.assertEqual(command[1:], ["--version"])
        self.assertEqual(program.parent, self.toolchain / "bin")
        self.assertIs(options["env"], self.environment)
        self.assertTrue(options["check"])
        self.assertTrue(options["capture_output"])
        return subprocess.CompletedProcess(command, 0, stdout=self.outputs[program.stem])

    def test_all_pinned_versions_pass_and_record_file_hashes(self):
        with patch.object(PRODUCER.subprocess, "run", side_effect=self.version_fixture) as run:
            tools = PRODUCER.tool_versions(BUILDER, self.toolchain, self.environment)
        self.assertEqual(run.call_count, 5)
        self.assertEqual(set(tools), set(self.VERSION_OUTPUTS))
        for name, record in tools.items():
            self.assertEqual(record["version_output"], self.VERSION_OUTPUTS[name].decode("utf-8"))
            self.assertEqual(record["sha256"], BUILDER.digest(self.toolchain / "bin" / (name + ".exe")))
            self.assertEqual(record["distribution"], "w64devkit-2.11.0-x64")

    def test_each_incorrect_tool_version_is_rejected(self):
        incorrect_versions = {
            "gcc": b"gcc.exe (GCC) 16.1.0\n",
            "g++": b"g++.exe (GCC) 16.2.1\n",
            "objdump": b"GNU objdump (GNU Binutils) 2.46\n",
            "cmake": b"cmake version 4.4.5\n",
            "ninja": b"1.13.1\n",
        }
        for name, output in incorrect_versions.items():
            with self.subTest(tool=name):
                self.outputs = self.VERSION_OUTPUTS.copy()
                self.outputs[name] = output
                with patch.object(PRODUCER.subprocess, "run", side_effect=self.version_fixture):
                    with self.assertRaisesRegex(ValueError, "pinned tool version did not match"):
                        PRODUCER.tool_versions(BUILDER, self.toolchain, self.environment)

    def test_non_utf8_version_output_is_rejected(self):
        self.outputs["gcc"] = b"gcc.exe \xff\n"
        with patch.object(PRODUCER.subprocess, "run", side_effect=self.version_fixture):
            with self.assertRaises(UnicodeDecodeError):
                PRODUCER.tool_versions(BUILDER, self.toolchain, self.environment)


class ZipPreparationTests(StaticProducerTestCase):
    ZIP_FILES = {
        "bundle/bin/tool.exe": b"synthetic ZIP executable\n",
        "bundle/LICENSE.txt": b"synthetic ZIP license\n",
    }

    def setUp(self):
        super().setUp()
        self.archive = self.work / "sample.zip"
        self.asset = {"id": "synthetic-zip"}
        self.target = self.staging / "zip-output"
        self.receipt = self.staging / "synthetic-zip-receipt.json"
        temporary = patch.object(PRODUCER.tempfile, "TemporaryDirectory", CheckedTemporaryDirectory)
        temporary.start()
        self.addCleanup(temporary.stop)
        space = patch.object(BUILDER, "check_space")
        space.start()
        self.addCleanup(space.stop)

    def make_archive(self, entries):
        with zipfile.ZipFile(assert_test_path(self.archive), "w", compression=zipfile.ZIP_STORED) as archive:
            for name, contents in entries:
                archive.writestr(name, contents)
        self.asset.update({"sha256": BUILDER.digest(self.archive), "bytes": self.archive.stat().st_size})

    def prepare(self):
        return PRODUCER.prepare_zip_tree(
            BUILDER, PREVIOUS, self.archive, self.asset, self.target, self.staging
        )

    def test_first_preparation_flattens_root_and_publishes_complete_tree(self):
        self.make_archive(self.ZIP_FILES.items())
        with patch.object(
            BUILDER, "atomic_copy",
            side_effect=AssertionError("First publication must rename the complete tree"),
        ):
            self.prepare()
        record = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertEqual(record["archive_sha256"], self.asset["sha256"])
        self.assertEqual({item["path"] for item in record["files"]}, {"bin/tool.exe", "LICENSE.txt"})
        for item in record["files"]:
            output = self.target / item["path"]
            self.assertTrue(BUILDER.verify(output, item["sha256"], item["bytes"]))
            self.assertEqual(output.read_bytes(), self.ZIP_FILES["bundle/" + item["path"]])
        self.assertFalse([path for path in self.staging.glob("synthetic-zip-*") if path.is_dir()])

    def test_reuse_verifies_receipt_without_reopening_zip(self):
        self.make_archive(self.ZIP_FILES.items())
        self.prepare()
        receipt_before = self.receipt.read_bytes()
        with patch.object(
            PRODUCER.zipfile, "ZipFile",
            side_effect=AssertionError("Verified receipt must skip extraction"),
        ):
            self.prepare()
        self.assertEqual(self.receipt.read_bytes(), receipt_before)

    def test_flat_archive_keeps_its_layout(self):
        files = {"tool.exe": b"flat executable\n", "LICENSE.txt": b"flat license\n"}
        self.make_archive(files.items())
        self.prepare()
        self.assertEqual({path.name for path in self.target.iterdir()}, set(files))
        for name, contents in files.items():
            self.assertEqual((self.target / name).read_bytes(), contents)

    def test_unsafe_paths_are_rejected_before_extraction(self):
        unsafe_names = [
            "../escape.txt", "/escape.txt", "bundle/../../escape.txt",
            "bundle\\..\\escape.txt", "C:/escape.txt",
        ]
        for name in unsafe_names:
            with self.subTest(name=name):
                self.make_archive([(name, b"unsafe ZIP fixture\n")])
                with patch.object(zipfile.ZipFile, "extractall") as extract:
                    with self.assertRaises(ValueError):
                        self.prepare()
                extract.assert_not_called()
                self.assertFalse(self.target.exists())
                self.assertFalse(self.receipt.exists())

    def test_symbolic_link_is_rejected_before_extraction(self):
        link = zipfile.ZipInfo("bundle/link")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        self.make_archive([(link, b"../outside\n")])
        with patch.object(zipfile.ZipFile, "extractall") as extract:
            with self.assertRaisesRegex(ValueError, "symbolic link"):
                self.prepare()
        extract.assert_not_called()
        self.assertFalse(self.target.exists())
        self.assertFalse(self.receipt.exists())

    def test_corrupt_crc_is_rejected_without_publishing(self):
        payload = b"unique CRC fixture payload 013579\n"
        self.make_archive([("bundle/data.txt", payload)])
        damaged = bytearray(self.archive.read_bytes())
        self.assertEqual(damaged.count(payload), 1)
        # Alter stored payload bytes while preserving the ZIP's recorded CRC.
        damaged[damaged.index(payload)] ^= 1
        write_fixture(self.archive, damaged)
        self.asset["sha256"] = BUILDER.digest(self.archive)
        with self.assertRaisesRegex(zipfile.BadZipFile, "CRC"):
            self.prepare()
        self.assertFalse(self.target.exists())
        self.assertFalse(self.receipt.exists())
        self.assertFalse([path for path in self.staging.glob("synthetic-zip-*") if path.is_dir()])

    def test_case_insensitive_duplicate_paths_are_rejected(self):
        self.make_archive([("bundle/BIN/tool.exe", b"first\n"), ("bundle/bin/TOOL.exe", b"second\n")])
        with self.assertRaisesRegex(ValueError, "duplicate paths"):
            self.prepare()
        self.assertFalse(self.target.exists())
        self.assertFalse(self.receipt.exists())

    def test_changed_extracted_file_is_rejected_before_reopening_zip(self):
        self.make_archive(self.ZIP_FILES.items())
        self.prepare()
        write_fixture(self.target / "bin/tool.exe", b"changed executable\n")
        with patch.object(
            PRODUCER.zipfile, "ZipFile",
            side_effect=AssertionError("Changed extraction must be rejected first"),
        ):
            with self.assertRaisesRegex(ValueError, "extracted file changed"):
                self.prepare()

    def test_partial_existing_tree_is_completed(self):
        self.make_archive(self.ZIP_FILES.items())
        write_fixture(self.target / "bin/tool.exe", self.ZIP_FILES["bundle/bin/tool.exe"])
        self.prepare()
        for name, contents in self.ZIP_FILES.items():
            self.assertEqual((self.target / name.removeprefix("bundle/")).read_bytes(), contents)
        self.assertTrue(self.receipt.is_file())
        self.prepare()


if __name__ == "__main__":
    unittest.main(verbosity=2)
