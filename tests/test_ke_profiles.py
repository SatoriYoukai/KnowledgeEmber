"""Offline checks for the media plans, model locks and profile boundaries."""
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT=Path(__file__).resolve().parents[1]


def module(name):
    spec=importlib.util.spec_from_file_location(name,ROOT / "scripts" / (name + ".py"))
    mod=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


release=module("ke_release")
ke=release.prep
frontier=module("ke_frontier")


class Profiles(unittest.TestCase):
    def test_each_profile_has_matching_pins(self):
        all_assets=ke.load_assets(True)
        profiles=frontier.read("config/profiles.json")
        for name, keys in profiles.items():
            with self.subTest(name=name):
                self.assertEqual(len(set(keys)),len(keys))
                self.assertEqual(len(ke.load_assets(False,keys)),len(keys))
                self.assertTrue(all(a["platforms"]==["windows-x64"] or a["kind"]=="file" for a in all_assets if a["id"] in keys))
                self.assertTrue(frontier.footprint(name)[0]>0)
        self.assertEqual(set(profiles["archive"])-set(profiles["community"]),{"qwen-27b","qwen-27b-mmproj"})
        self.assertEqual(frontier.footprint("qwen4"),(35106849274,34341179163))

    def test_pinned_shards(self):
        assets=ke.load_assets(False,frontier.read("config/profiles.json")["qwen4"])
        audit=frontier.read("config/qwen4-source-checks.json")
        paths={a["target"] for a in assets if a["kind"]=="file"}
        self.assertEqual(len(paths),4)
        for index in (1,2,3):
            self.assertIn(f"models/qwen4-35b-a3b/Qwen4-35B-A3B-Q4_K_M-{index:05}-of-00003.gguf",paths)
        for row in assets:
            if row["kind"]=="file":
                pin=audit["git_lfs"][Path(row["target"]).name]
                self.assertEqual((row["sha256"],row["bytes"]),(pin["lfs_sha256"],pin["lfs_bytes"]))
                self.assertIn(audit["revision"],row["url"])
            else:
                self.assertIn("qwen4-windows-x64-",row["target"])

    def test_runtime_file_lock(self):
        runtimes = frontier.read("config/runtime-files.json")
        keys = frontier.read("config/profiles.json")["archive"]
        archive = [r for r in ke.load_assets(False,keys) if r["kind"]=="archive"]
        self.assertEqual(set(runtimes),{r["sha256"] for r in archive})
        for asset in archive:
            rows = runtimes[asset["sha256"]]
            self.assertEqual(len(rows),len({r["path"].casefold() for r in rows}))
            for row in rows:
                ke.safe_path(row["path"])
                self.assertRegex(row["sha256"],r"^[a-f0-9]{64}$")
            if "cudart" not in asset["id"]:
                self.assertIn("llama-server.exe",{r["path"] for r in rows})
        for profile in frontier.read("config/profiles.json"):
            with self.subTest(profile=profile):
                actual = sum(sum(item["bytes"] for item in runtimes[r["sha256"]]) if r["kind"]=="archive"
                             else r["bytes"] for r in ke.load_assets(False,frontier.read("config/profiles.json")[profile]))
                self.assertEqual(actual,frontier.footprint(profile)[0])

    def test_evaluation_is_separate(self):
        self.assertGreaterEqual(len(ke.evaluation_options()),8)
        for name in ke.evaluation_options():
            self.assertTrue(ke.evaluation_assets(name))
        with self.assertRaises(ValueError):
            ke.evaluation_assets("../assets")

    def test_budget_refuses_before_download(self):
        with patch.object(sys,"argv",["prepare-ke.py","--profile","qwen4","--budget-bytes","1"]), \
                patch("sys.stderr",new_callable=io.StringIO), patch.object(ke.subprocess,"run") as run:
            with self.assertRaises(SystemExit):
                ke.main()
            run.assert_not_called()

    def test_new_runtime_is_extracted(self):
        with tempfile.TemporaryDirectory() as temp:
            base=Path(temp)
            z=base/"run.zip"
            with zipfile.ZipFile(z,"w") as f:
                f.writestr("llama/llama-server.exe",b"fake")
            asset=dict(id="trial",target="runtimes/qwen4-windows-x64-cpu",kind="archive",
                       url="https://github.com/ggml-org/llama.cpp/releases/download/test/run.zip",
                       bytes=z.stat().st_size,sha256=ke.digest(z))
            (base/"stage").mkdir()
            with patch.object(ke,"cached_asset",return_value=z):
                ke.prepare_asset(asset,base/"dest",base/"stage","curl",base/"cache")
            self.assertEqual((base/"dest"/asset["target"]/"llama-server.exe").read_bytes(),b"fake")

    def test_frontier(self):
        for row in frontier.frontier():
            self.assertLessEqual(row["projected_bytes"],row["ceiling_gb"]*10**9)
            self.assertGreater(row["unallocated_bytes"],0)
            self.assertLessEqual(row["ceiling_gb"]*10**9,ke.LIMIT)
        with self.assertRaises(ValueError):
            frontier.frontier([(8,1,"rescue",(),1,1)])

    def test_profile_lock_private_data_and_stale_search(self):
        with tempfile.TemporaryDirectory() as temp:
            base=Path(temp)
            (base/"package").mkdir()
            (base/"preview").mkdir()
            p=base/"preview"
            (p/"Start-KE.exe").write_bytes(b"fake")
            a=ke.load_assets(False,{"llama-windows-x64-cpu","spark-1.7b"})
            for row in a:
                target=p/row["target"]
                if row["kind"]=="archive":
                    target.mkdir(parents=True)
                    (target/"llama-server.exe").write_bytes(b"test")
                else:
                    target.parent.mkdir(parents=True)
                    target.write_bytes(b"test")
                    row["bytes"]=4
            (p/"assets.json").write_text(json.dumps(dict(schema=1,assets=a)),encoding="utf8")
            import shutil
            shutil.copytree(ROOT/"core",p/"core")
            for name in ("guide.html","LICENSE","THIRD-PARTY.md"):
                (p/name).write_text("test",encoding="utf8")
            (p/"find.html").write_bytes(ke.search_bytes(p))
            with patch.object(ke,"load_assets",return_value=a):
                self.assertEqual(release.check_preview(p,"rescue"),a)
                (p/"user").mkdir()
                with self.assertRaises(ValueError):
                    release.check_preview(p,"rescue")
                (p/"user").rmdir()
                (p/"find.html").write_text("old",encoding="utf8")
                with self.assertRaises(ValueError):
                    release.check_preview(p,"rescue")


if __name__=="__main__":
    unittest.main()
