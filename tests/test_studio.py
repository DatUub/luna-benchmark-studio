"""Unit tests and Power-of-10 static checks for Benchmark Studio."""
import ast
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import bench_core as core


def import_bundled_kit(temp_root):
    with mock.patch.object(core, "DATA", temp_root):
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message=".*is_reserved.*", category=DeprecationWarning)
            return core.import_kit(core.BUNDLE, "Bundled")


class FakeResponse:
    def __init__(self, payload_bytes):
        self._stream = io.BytesIO(payload_bytes)

    def read(self, amt=-1):
        return self._stream.read(amt)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


class StudioTests(unittest.TestCase):
    def test_is_activity_review_url(self):
        self.assertTrue(core.is_activity_review_url("https://activity.wtf/review"))
        self.assertTrue(core.is_activity_review_url("https://activity.wtf/review/"))
        self.assertTrue(core.is_activity_review_url("http://activity.wtf/review"))
        self.assertTrue(core.is_activity_review_url("activity.wtf/review"))
        self.assertFalse(core.is_activity_review_url("https://activity.wtf/builds"))
        self.assertFalse(core.is_activity_review_url("https://github.com/user/repo"))
        self.assertFalse(core.is_activity_review_url(""))

    def test_fetch_activity_review_parses_and_filters_unsafe(self):
        sample = {
            "syncedAt": "2026-12-13T01:44:15Z",
            "repos": [
                {"owner": "good-owner", "repo": "good.repo_1", "position": 1, "openedAt": "2026-12-10T01:00:00Z"},
                {"owner": "../evil", "repo": "repo", "position": 2},
                {"owner": "owner", "repo": "..", "position": 3},
                {"owner": "owner/sub", "repo": "repo", "position": 4},
            ],
        }
        raw = json.dumps(sample).encode("utf-8")
        builds_raw = json.dumps({"builds": [{"repoUrl": "https://github.com/good-owner/good.repo_1", "vendors": ["amd"]}]}).encode("utf-8")

        def fake_open(req, timeout=10):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            return FakeResponse(builds_raw if "api/builds" in url else raw)

        with mock.patch("urllib.request.urlopen", side_effect=fake_open):
            result = core.fetch_activity_review()
        self.assertEqual(result["synced_at"], "2026-12-13T01:44:15Z")
        self.assertEqual(len(result["repos"]), 1)
        self.assertEqual(result["repos"][0]["name"], "good-owner/good.repo_1")
        self.assertEqual(result["repos"][0]["url"], "https://github.com/good-owner/good.repo_1")
        self.assertEqual(result["repos"][0]["gpu"], "AMD")

    def test_fetch_activity_review_rejects_oversized_payload(self):
        oversized = b"x" * (core.MAX_REVIEW_BYTES + 10)
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(oversized)):
            with self.assertRaisesRegex(RuntimeError, "size limit"):
                core.fetch_activity_review()

    def test_activity_sha_manifest_from_bundled_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = import_bundled_kit(Path(tmp))
            manifest = core.activity_sha_manifest(Path(project["root"]))
            self.assertEqual(len(manifest["runtime_files"]), 13)
            self.assertEqual(len(manifest["archives"]), 3)
            self.assertEqual(len(manifest["presentmon"]), 64)
            self.assertIn("SDL3.dll", manifest["runtime_files"])

    def test_add_catalog_source_and_sha_pinning(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = import_bundled_kit(Path(tmp))
            valid_sha = "a" * 64
            with self.assertRaises(ValueError):
                core.add_catalog_source(project, "https://activity.wtf/review")
            with self.assertRaises(ValueError):
                core.add_catalog_source(project, "https://github.com/test/demo", expected_sha="badsha")
            slug = core.add_catalog_source(
                project, "https://github.com/test-org/demo-build", ref="v1.2.3",
                display_name="Demo Build", expected_sha=valid_sha,
            )
            self.assertEqual(project["expected_sha256"][f"build:{slug}"], valid_sha.upper())
            again = core.add_catalog_source(project, "https://github.com/test-org/demo-build.git", ref="v1.2.3")
            self.assertEqual(slug, again)

    def test_file_sha256_record_and_verify_project_shas(self):
        with tempfile.TemporaryDirectory() as tmp:
            temp_root = Path(tmp)
            project = import_bundled_kit(temp_root)
            kit_root = Path(project["root"])
            work = temp_root / "work"
            work.mkdir()
            project["build_dir"] = str(work)

            # Set up PresentMon and one runtime DLL matching official manifest hashes
            manifest = core.activity_sha_manifest(kit_root)
            tools = kit_root / "tools"
            tools.mkdir(exist_ok=True)
            pm = tools / "PresentMon.exe"
            pm.write_bytes(b"fake-presentmon")
            pm_sha = hashlib.sha256(b"fake-presentmon").hexdigest().upper()
            project.setdefault("expected_sha256", {})["presentmon"] = pm_sha

            # Add an installed build and verify record_build_sha + tampering detection
            slug = core.add_catalog_source(project, "https://github.com/test-org/sample-port", ref="v1.0")
            run_dir = work / f"{slug}-run"
            run_dir.mkdir(parents=True)
            exe = run_dir / "sample.exe"
            exe.write_bytes(b"compiled-binary-v1")
            exe_sha = hashlib.sha256(b"compiled-binary-v1").hexdigest().upper()

            build_info_dir = work / "build-info"
            build_info_dir.mkdir(parents=True)
            core.write_json(build_info_dir / f"{slug}.json", {
                "name": slug, "ready": True, "runExe": "sample.exe", "commit": "1" * 40,
            })
            # Mismatch expected SHA raises
            with self.assertRaisesRegex(RuntimeError, "SHA-256 mismatch"):
                core.record_build_sha(work, slug, "f" * 64)
            recorded = core.record_build_sha(work, slug, exe_sha)
            self.assertEqual(recorded, exe_sha)

            # Game executable unpinned -> unpinned status
            game_exe = temp_root / "game.exe"
            game_exe.write_bytes(b"game-data")
            project["game"] = str(game_exe)

            checks = core.verify_project_shas(project, slugs=[slug])
            by_key = {item["key"]: item for item in checks}
            self.assertEqual(by_key["presentmon"]["status"], "verified")
            self.assertEqual(by_key[f"build:{slug}"]["status"], "verified")
            self.assertEqual(by_key["game"]["status"], "unpinned")
            self.assertEqual(by_key["runtime:SDL3.dll"]["status"], "missing")

            # Tamper with build exe (without pinned expected_sha256 -> "modified")
            exe.write_bytes(b"tampered-binary")
            checks_after = core.verify_project_shas(project, slugs=[slug])
            by_key_after = {item["key"]: item for item in checks_after}
            self.assertEqual(by_key_after[f"build:{slug}"]["status"], "modified")

            # Tamper with PresentMon (with pinned expected_sha256 -> "mismatch")
            pm.write_bytes(b"tampered-pm")
            checks_pm = core.verify_project_shas(project, slugs=[slug])
            by_key_pm = {item["key"]: item for item in checks_pm}
            self.assertEqual(by_key_pm["presentmon"]["status"], "mismatch")

            # Check copied runtime DLL tampering detection inside build run dir
            sdl_copy = run_dir / "SDL3.dll"
            sdl_copy.write_bytes(b"wrong-sdl")
            checks_dll = core.verify_project_shas(project, slugs=[slug])
            by_key_dll = {item["key"]: item for item in checks_dll}
            self.assertEqual(by_key_dll[f"build_dll:{slug}:SDL3.dll"]["status"], "mismatch")

            # Check VirusTotal URL helper
            self.assertEqual(
                core.virustotal_hash_url(exe_sha),
                f"https://www.virustotal.com/gui/file/{exe_sha.lower()}",
            )
            self.assertEqual(manifest["presentmon"], manifest["presentmon"].upper())

    def test_scan_malware_defender_states(self):
        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "test.exe"
            sample.write_bytes(b"MZ")
            fake_def = Path(tmp) / "MpCmdRun.exe"

            with mock.patch.object(core, "find_defender", return_value=None):
                res = core.scan_malware_defender(sample)
                self.assertEqual(res["status"], "unavailable")

            with mock.patch.object(core, "find_defender", return_value=fake_def):
                missing_res = core.scan_malware_defender(Path(tmp) / "nope.exe")
                self.assertEqual(missing_res["status"], "error")

                clean_proc = subprocess.CompletedProcess([], 0, stdout="Scan finished.\nfound no threats.", stderr="")
                with mock.patch("subprocess.run", return_value=clean_proc):
                    self.assertEqual(core.scan_malware_defender(sample)["status"], "clean")

                threat_proc = subprocess.CompletedProcess([], 2, stdout="CmdTool: found 1 threat(s)", stderr="")
                with mock.patch("subprocess.run", return_value=threat_proc):
                    self.assertEqual(core.scan_malware_defender(sample)["status"], "threat")

                err_proc = subprocess.CompletedProcess([], 2, stdout="Access denied", stderr="")
                with mock.patch("subprocess.run", return_value=err_proc):
                    self.assertEqual(core.scan_malware_defender(sample)["status"], "error")

    def test_gpu_detection_inference_and_filtering(self):
        self.assertEqual(core.detect_gpu_vendors("AMD Radeon RX 7900 XTX"), ["AMD"])
        self.assertEqual(core.detect_gpu_vendors("NVIDIA GeForce RTX 4070"), ["NVIDIA"])
        self.assertEqual(core.detect_gpu_vendors("Intel Arc A770, AMD Radeon"), ["AMD", "Intel"])
        self.assertEqual(core.detect_gpu_vendors(""), [])

        self.assertEqual(core.infer_gpu_support("iceboerg00/larp-amd"), "AMD")
        self.assertEqual(core.infer_gpu_support("Supports NVIDIA RTX 4070 and AMD Radeon FSR"), "NVIDIA, AMD")
        self.assertEqual(core.infer_gpu_support("NVIDIA-only port with DLSS"), "NVIDIA")
        self.assertEqual(core.infer_gpu_support("AMD-only port for Radeon"), "AMD")
        self.assertEqual(core.infer_gpu_support("generic gta6 port"), "?")

        self.assertTrue(core.gpu_matches_filter("NVIDIA, AMD", "AMD"))
        self.assertFalse(core.gpu_matches_filter("NVIDIA", "AMD"))
        self.assertFalse(core.gpu_matches_filter("?", "AMD", include_unknown=False))
        self.assertTrue(core.gpu_matches_filter("?", "AMD", include_unknown=True))
        self.assertTrue(core.gpu_matches_filter("NVIDIA", "All"))

    def test_probe_readme_and_catalog_gpu_updates(self):
        with self.assertRaises(ValueError):
            core.probe_github_readme_gpu("../bad", "repo")
        readme_bytes = b"# My Port\nTested on AMD Radeon RX 6800 XT."
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(readme_bytes)):
            self.assertEqual(core.probe_github_readme_gpu("user", "port"), "AMD")
        with mock.patch("urllib.request.urlopen", side_effect=OSError("offline")):
            self.assertEqual(core.probe_github_readme_gpu("user", "larp-amd"), "AMD")

        with tempfile.TemporaryDirectory() as tmp:
            temp_root = Path(tmp)
            project = import_bundled_kit(temp_root)
            slug = core.add_catalog_source(
                project, "https://github.com/test-org/amd-port", display_name="AMD Port", gpu="?",
            )
            self.assertTrue(core.update_catalog_gpu(Path(project["root"]), slug, "AMD"))
            rows = {r[0]: r for r in core.catalog(Path(project["root"]))}
            self.assertEqual(rows[slug][4], "AMD")
            work = temp_root / "work"
            src = work / f"{slug}-src"
            src.mkdir(parents=True)
            (src / "README.md").write_text("Runs on AMD Radeon and NVIDIA RTX", encoding="utf-8")
            self.assertEqual(core.detect_local_source_gpu(work, slug), "NVIDIA, AMD")

    def test_p10_static_compliance_on_new_functions(self):
        core_targets = {
            "is_activity_review_url", "fetch_activity_review", "normalize_sha256",
            "file_sha256", "virustotal_hash_url", "activity_sha_manifest",
            "add_catalog_source", "add_source", "build_executable",
            "record_build_sha", "_sha_record", "_check_file_sha",
            "_check_presentmon_shas", "_check_runtime_shas", "_check_git_commit_sha",
            "_check_build_runtime_dlls", "_check_build_shas", "verify_project_shas",
            "find_defender", "_classify_defender_result", "scan_malware_defender",
            "detect_gpu_vendors", "infer_gpu_support", "gpu_matches_filter",
            "fetch_activity_builds_vendors", "probe_github_readme_gpu", "_parse_review_repo",
            "update_catalog_gpu", "detect_local_source_gpu",
        }
        core_tree = ast.parse(core.read_text(ROOT / "bench_core.py"))
        checked = set()
        for node in ast.walk(core_tree):
            if isinstance(node, ast.FunctionDef) and node.name in core_targets:
                checked.add(node.name)
                lines = (node.end_lineno or node.lineno) - node.lineno + 1
                self.assertLessEqual(lines, 60, f"bench_core.{node.name} has {lines} lines (>60)")
                for sub in ast.walk(node):
                    self.assertNotIsInstance(sub, ast.While, f"Unbounded while loop in bench_core.{node.name}")
                    if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name):
                        self.assertNotEqual(sub.func.id, node.name, f"Recursion in bench_core.{node.name}")
        self.assertEqual(checked, core_targets)

        studio_targets = {
            "confirm_run_integrity", "detected_gpu_vendor", "gpu_filter_options",
            "parse_gpu_filter", "visible_build_records", "queue_visible_builds",
            "_start_batch_build", "_run_batch_build",
        }
        desk_tree = ast.parse(core.read_text(ROOT / "benchdesk.py"))
        desk_checked = set()
        for node in ast.walk(desk_tree):
            if isinstance(node, ast.ClassDef) and node.name in ("AddSourceDialog", "IntegrityDialog"):
                for item in node.body:
                    if isinstance(item, ast.FunctionDef):
                        desk_checked.add(f"{node.name}.{item.name}")
                        lines = (item.end_lineno or item.lineno) - item.lineno + 1
                        self.assertLessEqual(lines, 60, f"{node.name}.{item.name} has {lines} lines (>60)")
                        for sub in ast.walk(item):
                            self.assertNotIsInstance(sub, ast.While, f"Unbounded while loop in {node.name}.{item.name}")
            elif isinstance(node, ast.FunctionDef) and node.name in studio_targets:
                desk_checked.add(f"Studio.{node.name}")
                lines = (node.end_lineno or node.lineno) - node.lineno + 1
                self.assertLessEqual(lines, 60, f"Studio.{node.name} has {lines} lines (>60)")
                for sub in ast.walk(node):
                    self.assertNotIsInstance(sub, ast.While, f"Unbounded while loop in Studio.{node.name}")
        for name in studio_targets:
            self.assertIn(f"Studio.{name}", desk_checked)
        self.assertGreaterEqual(len(desk_checked), 28)


if __name__ == "__main__":
    unittest.main()
