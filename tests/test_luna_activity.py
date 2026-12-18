"""Offline tests for the actiVIty 11-page integration: opt-in settings,
stdlib client gating, transparency gate, claimed assignments, per-console
claim runs, on-device scrubbed drafts, and send/quarantine handling.

No test here opens a real socket: every HTTP call goes through a fake opener.
"""
import hashlib
import io
import json
import sys
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import activity_client as client
import bench_core as core
import benchdesk


class FakeResponse:
    def __init__(self, status=200, payload=None, raw=None):
        self.status = status
        self._raw = raw if raw is not None else json.dumps(payload or {}).encode("utf-8")

    def read(self, amt=-1):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


class RecordingOpener:
    """Fake urlopen: records requests, replays queued responses/exceptions."""

    def __init__(self, *results):
        self.results = list(results)
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        if not self.results:
            raise AssertionError("unexpected network call")
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    @property
    def calls(self):
        return len(self.requests)

    def body(self, index=-1):
        return json.loads(self.requests[index].data.decode("utf-8"))


class ForbiddenOpener:
    def __init__(self):
        self.calls = 0

    def __call__(self, request, timeout=None):
        self.calls += 1
        raise AssertionError("network must not be touched while opt-in is OFF")


def on_settings(**overrides):
    settings = core.default_activity_settings()
    settings.update({
        "connect_activity": True,
        "api_base_url": "http://activity.test",
        "paired_token": "tok-123",
        "paired_discord_id": "4242",
    })
    settings.update(overrides)
    return {"activity_settings": settings}


def make_run_zip(path):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("logs/runtime.log",
                         "boot C:\\Users\\Ari\\Games\\build\\run.log "
                         "mail ari@example.com module foo.dll 0x887A0005 DXGI_ERROR_DEVICE_REMOVED\n"
                         "avgFps 120.5 frames 1000\n")
        archive.writestr("pc-info.json", json.dumps({
            "gpu": "RTX 4070", "cpu": "Ryzen", "os": "Windows 11",
            "username": "Ari", "pcname": "ARIPC", "serial_number": "SN123",
        }))
        archive.writestr("results_screen.json", json.dumps({"results": {"avgFps": 120.5}}))
        archive.writestr("shot.png", b"\x89PNG fake screenshot")
        archive.writestr("crash.dmp", b"fake memory dump")
    return path


def make_crash_folder(path):
    (path / "logs").mkdir(parents=True)
    (path / "logs" / "crash.log").write_text(
        "fault at C:\\Users\\Ari\\build\\x.log in bar.dll 0xC0000005\n", encoding="utf-8")
    (path / "crash.mdmp").write_bytes(b"fake minidump")
    (path / "trace.etl").write_bytes(b"fake trace")
    (path / "CANCELLED.json").write_text(json.dumps({"overallStatus": "CANCELLED"}), encoding="utf-8")
    return path


class FakeVar:
    def __init__(self, value=""):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class SettingsDefaultsTests(unittest.TestCase):
    def test_all_opt_ins_default_off(self):
        settings = core.default_activity_settings()
        for key in ("connect_activity", "send_screenshots", "auto_send_runs", "check_github_updates"):
            self.assertIs(settings[key], False, key)
        self.assertEqual(settings["api_base_url"], "")
        self.assertEqual(settings["paired_token"], "")
        self.assertEqual(settings["paired_discord_id"], "")
        self.assertEqual(settings["device_label"], "Luna Desktop")
        self.assertIs(settings["transparency_accepted"], False)

    def test_activity_settings_migrates_older_state(self):
        state = {}
        merged = core.activity_settings(state)
        self.assertIs(merged["connect_activity"], False)
        self.assertIs(state["activity_settings"], merged)

    def test_activity_settings_coerces_string_bools(self):
        merged = core.activity_settings({"activity_settings": {
            "connect_activity": "false", "check_github_updates": "true"}})
        self.assertIs(merged["connect_activity"], False)
        self.assertIs(merged["check_github_updates"], True)

    def test_github_updates_gate_defaults_off(self):
        self.assertFalse(core.github_updates_enabled({}))
        self.assertFalse(core.github_updates_enabled({"activity_settings": {}}))
        self.assertTrue(core.github_updates_enabled(on_settings(check_github_updates=True)))


class ClientOptInTests(unittest.TestCase):
    def assert_refused_before_socket(self, call):
        opener = ForbiddenOpener()
        with self.assertRaises(client.OptInRequired):
            call(opener)
        self.assertEqual(opener.calls, 0)

    def test_health_refused_when_off(self):
        self.assert_refused_before_socket(
            lambda op: client.health("http://x.test", connect_activity=False, opener=op))

    def test_pair_refused_when_off(self):
        self.assert_refused_before_socket(
            lambda op: client.pair("http://x.test", "123456", "Luna Desktop",
                                   connect_activity=False, transparency_accepted=True, opener=op))

    def test_pair_refused_without_transparency(self):
        opener = ForbiddenOpener()
        with self.assertRaises(client.TransparencyRequired):
            client.pair("http://x.test", "123456", "Luna Desktop",
                        connect_activity=True, transparency_accepted=False, opener=opener)
        self.assertEqual(opener.calls, 0)

    def test_unlink_and_fetch_and_upload_refused_when_off(self):
        self.assert_refused_before_socket(
            lambda op: client.unlink("http://x.test", "tok", connect_activity=False, opener=op))
        self.assert_refused_before_socket(
            lambda op: client.fetch_assignments("http://x.test", "tok", connect_activity=False, opener=op))
        self.assert_refused_before_socket(
            lambda op: client.upload_draft("http://x.test", "tok", {"run_code": "AV-1"},
                                            connect_activity=False, opener=op))

    def test_settings_dict_off_also_refuses(self):
        opener = ForbiddenOpener()
        with self.assertRaises(client.OptInRequired):
            client.fetch_assignments("http://x.test", "tok",
                                     settings=core.default_activity_settings(), opener=opener)
        self.assertEqual(opener.calls, 0)


class ClientContractTests(unittest.TestCase):
    def test_health_ok(self):
        opener = RecordingOpener(FakeResponse(200, {"ok": True}))
        self.assertTrue(client.health("http://x.test/", connect_activity=True, opener=opener)["ok"])
        self.assertTrue(opener.requests[0].full_url.endswith("/health"))

    def test_pair_success_posts_code_and_label(self):
        opener = RecordingOpener(FakeResponse(200, {
            "token": "tok-9", "discord_id": "77", "transparency": {"collected": []}}))
        payload = client.pair("http://x.test", "123456", "Luna Desktop", connect_activity=True,
                              transparency_accepted=True, opener=opener)
        self.assertEqual(payload["token"], "tok-9")
        self.assertEqual(opener.body(), {"code": "123456", "device_label": "Luna Desktop"})
        self.assertTrue(opener.requests[0].full_url.endswith("/luna/pair"))

    def test_pair_401_raises_with_status(self):
        opener = RecordingOpener(FakeResponse(401, {"error": "invalid_or_expired_code"}))
        with self.assertRaises(client.ActivityClientError) as caught:
            client.pair("http://x.test", "bad", "Luna Desktop", connect_activity=True,
                        transparency_accepted=True, opener=opener)
        self.assertEqual(caught.exception.status, 401)

    def test_unlink_sends_bearer_token(self):
        opener = RecordingOpener(FakeResponse(200, {"unlinked": True}))
        client.unlink("http://x.test", "tok-9", connect_activity=True, opener=opener)
        self.assertEqual(opener.requests[0].get_header("Authorization"), "Bearer tok-9")
        self.assertTrue(opener.requests[0].full_url.endswith("/luna/unlink"))

    def test_fetch_assignments_success_and_401(self):
        opener = RecordingOpener(FakeResponse(200, {"discord_id": "7", "assignments": []}))
        self.assertEqual(client.fetch_assignments("http://x.test", "tok",
                                                  connect_activity=True, opener=opener)["discord_id"], "7")
        opener = RecordingOpener(FakeResponse(401, {"error": "invalid_or_revoked_token"}))
        with self.assertRaises(client.ActivityClientError):
            client.fetch_assignments("http://x.test", "tok", connect_activity=True, opener=opener)


class UploadDraftTests(unittest.TestCase):
    PAYLOAD = {"run_code": "AV-1", "console": "S", "crashed": False, "pc_info": {}, "payload": {"files": {}}}

    def upload(self, opener, **kwargs):
        kwargs.setdefault("connect_activity", True)
        return client.upload_draft("http://x.test", "tok", dict(self.PAYLOAD), opener=opener, **kwargs)

    def test_success_200(self):
        opener = RecordingOpener(FakeResponse(200, {"accepted": True, "draft_id": 5}))
        result = self.upload(opener)
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], 200)
        self.assertEqual(result["attempts"], 1)

    def test_quarantine_422_maps_pii_counts(self):
        opener = RecordingOpener(FakeResponse(422, {"quarantined": True, "pii_counts": {"emails": 1}}))
        result = self.upload(opener, auto_retry=True,
                             settings={"connect_activity": True, "auto_send_runs": True},
                             sleep=lambda _s: None)
        self.assertFalse(result["ok"])
        self.assertTrue(result["quarantined"])
        self.assertEqual(result["pii_hits"], {"emails": 1})
        self.assertEqual(result["attempts"], 1)

    def test_401_409_422_not_retried(self):
        for status, payload in ((401, {"error": "invalid_or_revoked_token"}),
                                (409, {"error": "claim_not_accepting_drafts"}),
                                (422, {"error": "hardware_profile_mismatch", "field": "os"})):
            opener = RecordingOpener(FakeResponse(status, payload))
            result = self.upload(opener, auto_retry=True,
                                 settings={"connect_activity": True, "auto_send_runs": True},
                                 sleep=lambda _s: None)
            self.assertFalse(result["ok"])
            self.assertEqual(result["status"], status)
            self.assertEqual(opener.calls, 1)

    def test_network_error_manual_single_attempt(self):
        opener = RecordingOpener(urllib.error.URLError("down"))
        result = self.upload(opener, auto_retry=False, sleep=lambda _s: None)
        self.assertFalse(result["ok"])
        self.assertEqual(result["attempts"], 1)
        self.assertEqual(opener.calls, 1)

    def test_network_error_auto_retry_only_inside_auto_send_opt_in(self):
        opener = RecordingOpener(*[urllib.error.URLError("down")] * 5)
        result = self.upload(opener, auto_retry=True,
                             settings={"connect_activity": True, "auto_send_runs": False},
                             sleep=lambda _s: None)
        self.assertEqual(result["attempts"], 1)

        opener = RecordingOpener(*[urllib.error.URLError("down")] * 5)
        sleeps = []
        result = self.upload(opener, auto_retry=True,
                             settings={"connect_activity": True, "auto_send_runs": True},
                             sleep=sleeps.append, backoff_seconds=0.25)
        self.assertEqual(result["attempts"], 3)
        self.assertEqual(opener.calls, 3)
        self.assertEqual(len(sleeps), 2)

    def test_transient_failure_recovers_with_auto_retry(self):
        opener = RecordingOpener(urllib.error.URLError("blip"), FakeResponse(200, {"accepted": True}))
        result = self.upload(opener, auto_retry=True,
                             settings={"connect_activity": True, "auto_send_runs": True},
                             sleep=lambda _s: None)
        self.assertTrue(result["ok"])
        self.assertEqual(result["attempts"], 2)


class LinkUnlinkCoreTests(unittest.TestCase):
    def test_link_requires_transparency_before_socket(self):
        state = on_settings(transparency_accepted=False)
        opener = ForbiddenOpener()
        with self.assertRaises(client.TransparencyRequired):
            core.link_activity(state, "123456", opener=opener)
        self.assertEqual(opener.calls, 0)

    def test_link_requires_connect_before_socket(self):
        state = on_settings(connect_activity=False)
        opener = ForbiddenOpener()
        with self.assertRaises(client.OptInRequired):
            core.link_activity(state, "123456", transparency_accepted=True, opener=opener)
        self.assertEqual(opener.calls, 0)

    def test_link_success_stores_token(self):
        state = on_settings()
        opener = RecordingOpener(FakeResponse(200, {"token": "tok-new", "discord_id": "99", "transparency": {}}))
        payload = core.link_activity(state, "123456", transparency_accepted=True, opener=opener)
        self.assertEqual(payload["discord_id"], "99")
        settings = state["activity_settings"]
        self.assertEqual(settings["paired_token"], "tok-new")
        self.assertTrue(settings["transparency_accepted"])

    def test_unlink_off_clears_locally_without_socket(self):
        state = on_settings(connect_activity=False)
        opener = ForbiddenOpener()
        result = core.unlink_activity(state, opener=opener)
        self.assertTrue(result["local_only"])
        self.assertEqual(opener.calls, 0)
        self.assertEqual(state["activity_settings"]["paired_token"], "")

    def test_unlink_on_calls_server_then_clears(self):
        state = on_settings()
        opener = RecordingOpener(FakeResponse(200, {"unlinked": True}))
        result = core.unlink_activity(state, opener=opener)
        self.assertFalse(result["local_only"])
        self.assertEqual(opener.calls, 1)
        self.assertEqual(state["activity_settings"]["paired_token"], "")
        self.assertEqual(state["activity_settings"]["paired_discord_id"], "")


class ClaimedAssignmentTests(unittest.TestCase):
    RAW = {"claim_id": 3, "build_id": 4, "owner": "octo", "repo": "game", "repo_url": "https://github.com/octo/game",
           "console": "BOTH", "run_code": "AV-AAAA-1111", "snapshot_tag": "v1.2.3",
           "snapshot_commit": "abc123", "expires_at": 1893456000}

    def test_console_expansion(self):
        self.assertEqual(core.expand_claim_consoles("S"), ["S"])
        self.assertEqual(core.expand_claim_consoles("X"), ["X"])
        self.assertEqual(core.expand_claim_consoles("BOTH"), ["S", "X"])
        self.assertEqual(core.expand_claim_consoles("S+X"), ["S", "X"])
        self.assertEqual(core.expand_claim_consoles(["X", "S"]), ["X", "S"])
        self.assertEqual(core.expand_claim_consoles("PS5"), [])
        self.assertEqual(core.claim_console_label("BOTH"), "S+X")

    def test_normalize_assignment(self):
        item = core.normalize_assignment(self.RAW)
        self.assertEqual(item["build_label"], "octo/game")
        self.assertEqual(item["console_label"], "S+X")
        self.assertEqual(item["consoles"], ["S", "X"])
        self.assertIsNotNone(item["expires_at_iso"])

    def test_countdown_text(self):
        self.assertIn("expired", core.claim_countdown_text({"expires_at": 1000}, now=2000))
        self.assertIn("expires in", core.claim_countdown_text({"expires_at": 2000 + 3661}, now=2000))
        self.assertEqual(core.claim_countdown_text({}), "no expiry set")

    def test_fetch_assignments_claimed_only_and_gated(self):
        opener = ForbiddenOpener()
        with self.assertRaises(client.OptInRequired):
            core.fetch_claimed_assignments(on_settings(connect_activity=False), opener=opener)
        self.assertEqual(opener.calls, 0)
        opener = RecordingOpener(FakeResponse(200, {"discord_id": "4242", "assignments": [self.RAW]}))
        items = core.fetch_claimed_assignments(on_settings(), opener=opener)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["run_code"], "AV-AAAA-1111")


class PrepareClaimRunTests(unittest.TestCase):
    def assignment(self, console):
        return {**ClaimedAssignmentTests.RAW, "console": console}

    def test_per_console_profiles(self):
        self.assertEqual(core.prepare_claim_run(self.assignment("S"))["profile_names"], ["series-s"])
        self.assertEqual(core.prepare_claim_run(self.assignment("X"))["profile_names"], ["series-x"])
        both = core.prepare_claim_run(self.assignment("S+X"))
        self.assertEqual(both["profile_names"], ["series-s", "series-x"])
        self.assertEqual(both["environment"]["ACTIVITY_RUN_CODE"], "AV-AAAA-1111")
        self.assertEqual(both["snapshot"]["ref"], "abc123")

    def test_unknown_console_raises(self):
        with self.assertRaises(ValueError):
            core.prepare_claim_run(self.assignment("PS5"))

    def test_sha256_verify_pass_and_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            artifact = Path(directory) / "build.exe"
            artifact.write_bytes(b"claimed-build-bytes")
            expected = hashlib.sha256(b"claimed-build-bytes").hexdigest()
            result = core.verify_sha256(artifact, expected)
            self.assertTrue(result["ok"])
            self.assertEqual(result["status"], "verified")
            wrong = core.verify_sha256(artifact, "0" * 64)
            self.assertEqual(wrong["status"], "mismatch")
            prepared = core.prepare_claim_run(self.assignment("S"), artifact, expected)
            self.assertTrue(prepared["sha256"]["ok"])
            with self.assertRaises(ValueError):
                core.prepare_claim_run(self.assignment("S"), artifact, "0" * 64)

    def test_defender_command_builder(self):
        defender = Path("C:/ProgramData/Microsoft/Windows Defender/Platform/4.18/MpCmdRun.exe")
        with mock.patch.object(core, "find_defender", return_value=defender):
            command = core.build_defender_scan_command("build.exe")
        self.assertEqual(command[1:5], ["-Scan", "-ScanType", "3", "-File"])
        self.assertEqual(command[5], "build.exe")

    def test_defender_skipped_off_windows(self):
        with mock.patch.object(core, "WINDOWS", False):
            result = core.run_defender_scan("build.exe")
        self.assertEqual(result["status"], "skipped")

    def test_defender_runner_clean_and_threat(self):
        defender = Path("C:/Defender/MpCmdRun.exe")
        with mock.patch.object(core, "WINDOWS", True), \
                mock.patch.object(core, "find_defender", return_value=defender):
            clean = core.run_defender_scan("build.exe", defender_runner=lambda cmd: (0, "clean"))
            self.assertEqual(clean["status"], "clean")
            with tempfile.TemporaryDirectory() as directory:
                artifact = Path(directory) / "build.exe"
                artifact.write_bytes(b"x")
                expected = hashlib.sha256(b"x").hexdigest()
                with self.assertRaises(ValueError):
                    core.prepare_claim_run(
                        self.assignment("S"), artifact, expected,
                        defender_runner=lambda cmd: {"status": "threat", "detail": "bad", "output": ""})


class ScrubbedDraftTests(unittest.TestCase):
    def build_zip_draft(self, directory, **kwargs):
        source = make_run_zip(Path(directory) / "run.zip")
        return core.build_scrubbed_draft(
            source, run_code="AV-AAAA-1111", console="S", claimed_console="S",
            data_dir=str(Path(directory) / "data"), **kwargs)

    def test_clean_zip_scrubbed_draft(self):
        with tempfile.TemporaryDirectory() as directory:
            draft = self.build_zip_draft(directory)
            log = draft["files"]["logs/runtime.log"]
            self.assertGreaterEqual(log["count"], 2)
            self.assertIn("[folder]", log["content"])
            self.assertNotIn("example.com", log["content"])
            self.assertNotIn("C:\\Users", log["content"])
            # Log lines, module names, and error codes survive scrubbing.
            self.assertIn("foo.dll", log["content"])
            self.assertIn("0x887A0005", log["content"])
            self.assertEqual(draft["pc_info"]["gpu"], "RTX 4070")
            pc_text = draft["files"]["pc-info.json"]["content"]
            self.assertNotIn("Ari", pc_text)
            self.assertNotIn("ARIPC", pc_text)
            self.assertNotIn("SN123", pc_text)
            for private in ("username", "pcname", "serial_number"):
                self.assertNotIn(private, draft["pc_info"])
            self.assertNotIn("shot.png", draft["files"])
            self.assertNotIn("crash.dmp", draft["files"])
            self.assertIn("shot.png", draft["stripped_files"])
            self.assertIn("crash.dmp", draft["stripped_files"])
            self.assertGreater(draft["total_replacements"], 0)
            self.assertIn("paths redacted", core.draft_replacement_summary(draft))
            self.assertEqual(draft["pre_send_pii_hits"], {})
            saved = core.load_draft(draft["draft_id"], data_dir=str(Path(directory) / "data"))
            self.assertEqual(saved["draft_id"], draft["draft_id"])
            self.assertTrue((Path(directory) / "data" / "drafts" / draft["draft_id"] / "draft.zip").is_file())

    def test_screenshots_only_when_explicitly_enabled(self):
        with tempfile.TemporaryDirectory() as directory:
            draft = self.build_zip_draft(directory, settings={"send_screenshots": True})
            self.assertIn("shot.png", draft["files"])
            self.assertNotIn("crash.dmp", draft["files"])

    def test_crash_folder_draft(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = make_crash_folder(Path(directory) / "failed_run")
            draft = core.build_scrubbed_draft(folder, crashed=True, draft_id="crash-a",
                                              data_dir=str(Path(directory) / "data"))
            self.assertTrue(draft["crashed"])
            content = draft["files"]["logs/crash.log"]["content"]
            self.assertIn("[folder]", content)
            self.assertIn("bar.dll", content)
            self.assertNotIn("crash.mdmp", draft["files"])
            self.assertNotIn("trace.etl", draft["files"])

    def test_expired_draft_is_dead_and_list_flips(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "run.zip"
            make_run_zip(source)
            data_dir = str(Path(directory) / "data")
            draft = core.build_scrubbed_draft(source, run_code="AV-1", console="X",
                                              expires_at="2999-01-01T00:00:00+00:00", data_dir=data_dir)
            self.assertEqual(draft["status"], "pending")
            listed = core.list_drafts(data_dir, now="2999-01-02T00:00:00+00:00")
            self.assertEqual(listed[0]["status"], "dead_expired")
            dead_at_build = core.build_scrubbed_draft(
                source, run_code="AV-2", console="X", expires_at="2000-01-01T00:00:00+00:00",
                data_dir=data_dir)
            self.assertEqual(dead_at_build["status"], "dead_expired")

    def test_ensure_crash_drafts_from_failed_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            kit = Path(directory) / "kit"
            make_crash_folder(kit / "failed_runs" / "fairbench_bad_1")
            data_dir = str(Path(directory) / "data")
            drafts = core.ensure_crash_drafts(root=kit, data_dir=data_dir)
            crash = [d for d in drafts if d["crashed"]]
            self.assertEqual(len(crash), 1)
            again = core.ensure_crash_drafts(root=kit, data_dir=data_dir)
            self.assertEqual(len([d for d in again if d["crashed"]]), 1)


class SendDraftTests(unittest.TestCase):
    def build(self, directory, **kwargs):
        source = make_run_zip(Path(directory) / "run.zip")
        return core.build_scrubbed_draft(source, run_code="AV-AAAA-1111", console="S",
                                         claimed_console="S", data_dir=str(Path(directory) / "data"), **kwargs)

    def test_send_success_and_sent_log(self):
        with tempfile.TemporaryDirectory() as directory:
            draft = self.build(directory)
            data_dir = str(Path(directory) / "data")
            opener = RecordingOpener(FakeResponse(200, {"accepted": True, "draft_id": 9}))
            result = core.send_draft(draft, on_settings(), data_dir=data_dir, opener=opener)
            self.assertTrue(result["ok"])
            self.assertEqual(result["draft"]["status"], "sent")
            sent = core.read_sent_log(data_dir)
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0]["run_code"], "AV-AAAA-1111")
            self.assertEqual(opener.calls, 1)
            body = opener.body()
            self.assertEqual(body["run_code"], "AV-AAAA-1111")
            self.assertEqual(body["console"], "S")

    def test_send_blocked_when_connect_off(self):
        with tempfile.TemporaryDirectory() as directory:
            draft = self.build(directory)
            opener = ForbiddenOpener()
            result = core.send_draft(draft, on_settings(connect_activity=False),
                                     data_dir=str(Path(directory) / "data"), opener=opener)
            self.assertEqual(result["blocked"], "connect_activity_off")
            self.assertEqual(opener.calls, 0)

    def test_dead_expired_send_blocked_before_socket(self):
        with tempfile.TemporaryDirectory() as directory:
            draft = self.build(directory, expires_at="2000-01-01T00:00:00+00:00")
            self.assertEqual(draft["status"], "dead_expired")
            opener = ForbiddenOpener()
            result = core.send_draft(draft, on_settings(),
                                     data_dir=str(Path(directory) / "data"), opener=opener)
            self.assertEqual(result["blocked"], "dead_expired")
            self.assertIn("late-draft override", result["error"])
            self.assertEqual(opener.calls, 0)

    def test_quarantine_response_marks_draft(self):
        with tempfile.TemporaryDirectory() as directory:
            draft = self.build(directory)
            opener = RecordingOpener(FakeResponse(422, {"quarantined": True, "pii_counts": {"emails": 2}}))
            result = core.send_draft(draft, on_settings(), data_dir=str(Path(directory) / "data"), opener=opener)
            self.assertTrue(result["quarantined"])
            self.assertEqual(result["draft"]["status"], "quarantined")
            self.assertEqual(result["pii_hits"], {"emails": 2})
            self.assertEqual(core.read_sent_log(str(Path(directory) / "data")), [])

    def test_late_response_needs_override(self):
        with tempfile.TemporaryDirectory() as directory:
            draft = self.build(directory)
            opener = RecordingOpener(FakeResponse(202, {"late": True, "awaiting_lead_override": True}))
            result = core.send_draft(draft, on_settings(), data_dir=str(Path(directory) / "data"), opener=opener)
            self.assertEqual(result["draft"]["status"], "override_needed")

    def test_conflict_keeps_pending(self):
        with tempfile.TemporaryDirectory() as directory:
            draft = self.build(directory)
            opener = RecordingOpener(FakeResponse(409, {"error": "claim_not_accepting_drafts"}))
            result = core.send_draft(draft, on_settings(), data_dir=str(Path(directory) / "data"), opener=opener)
            self.assertEqual(result["status"], 409)
            self.assertEqual(result["draft"]["status"], "pending")

    def test_pre_send_scan_blocks_pii_before_socket(self):
        with tempfile.TemporaryDirectory() as directory:
            draft = self.build(directory)
            draft = json.loads(json.dumps(draft))
            draft["payload"]["files"]["evil.log"] = "contact ari@example.com"
            opener = ForbiddenOpener()
            result = core.send_draft(draft, on_settings(), data_dir=str(Path(directory) / "data"), opener=opener)
            self.assertEqual(result["blocked"], "pii_pre_send")
            self.assertEqual(opener.calls, 0)

    def test_batch_send_pending(self):
        with tempfile.TemporaryDirectory() as directory:
            self.build(directory)
            source = Path(directory) / "run.zip"
            core.build_scrubbed_draft(source, run_code="AV-2", console="X", claimed_console="X",
                                      data_dir=str(Path(directory) / "data"))
            core.build_scrubbed_draft(source, run_code="AV-3", console="X", claimed_console="X",
                                      expires_at="2000-01-01T00:00:00+00:00",
                                      data_dir=str(Path(directory) / "data"))
            data_dir = str(Path(directory) / "data")
            opener = RecordingOpener(FakeResponse(200, {"accepted": True}), FakeResponse(200, {"accepted": True}))
            result = core.batch_send_pending(on_settings(), data_dir=data_dir, opener=opener)
            self.assertEqual(result["sent"], 2)
            self.assertEqual(result["failed"], 0)
            self.assertEqual(len(core.read_sent_log(data_dir)), 2)


class StudioGateTests(unittest.TestCase):
    def bare_studio(self, state):
        studio = object.__new__(benchdesk.Studio)
        studio.state = state
        return studio

    def test_transparency_text_lists_schema_and_scrub(self):
        text = benchdesk.transparency_screen_text()
        self.assertIn("TELEMETRY-SCHEMA.md", text)
        self.assertIn("scrub.py", text)
        self.assertIn("[folder]", text)
        self.assertIn("NEVER SENT", text)
        self.assertIn("Windows usernames", text)

    def test_activity_status_text(self):
        self.assertEqual(benchdesk.activity_status_text({}), "Disconnected")
        self.assertEqual(benchdesk.activity_status_text(
            {"paired_token": "t", "paired_discord_id": "42"}), "Linked (42)")

    def test_periodic_update_check_gated_off(self):
        studio = self.bare_studio(on_settings(check_github_updates=False))
        studio.auto_update = True
        studio.app_update_timer = "pending"
        calls = []
        studio.check_app_update = lambda manual=False: calls.append(manual)
        studio.maybe_check_app_update()
        self.assertEqual(calls, [])
        self.assertIsNone(studio.app_update_timer)

    def test_periodic_update_check_runs_when_opted_in(self):
        studio = self.bare_studio(on_settings(check_github_updates=True))
        studio.auto_update = True
        calls = []
        studio.check_app_update = lambda manual=False: calls.append(manual)
        studio.after = lambda *args, **kwargs: "timer"
        studio.maybe_check_app_update()
        self.assertEqual(calls, [False])

    def test_manual_update_check_gated_off_makes_no_thread(self):
        studio = self.bare_studio(on_settings(check_github_updates=False))
        studio.app_update_checking = False
        studio.app_update_downloading = False
        studio.app_update_file = None
        studio.status = FakeVar("")
        with mock.patch.object(benchdesk.threading, "Thread") as thread:
            studio.check_app_update(manual=True)
            thread.assert_not_called()
        self.assertIn("OFF", studio.status.get())

    def test_core_check_app_update_gate_returns_none_without_network(self):
        opener = ForbiddenOpener()
        with mock.patch.object(core.urllib.request, "urlopen", opener):
            self.assertIsNone(core.check_app_update(github_updates_enabled=False))
        self.assertEqual(opener.calls, 0)

    def test_link_flow_requires_master_switch_before_dialog_or_socket(self):
        studio = self.bare_studio(on_settings(connect_activity=False))
        studio.act_connect_var = FakeVar(False)
        studio.act_screenshots_var = FakeVar(False)
        studio.act_auto_send_var = FakeVar(False)
        studio.act_github_updates_var = FakeVar(False)
        studio.act_url_var = FakeVar("http://activity.test")
        studio.act_device_var = FakeVar("Luna Desktop")
        studio.act_code_var = FakeVar("123456")
        studio.act_status_var = FakeVar("")
        confirm_calls = []
        opener = ForbiddenOpener()
        result = studio._link_activity_with_code(
            "123456", confirm=lambda: confirm_calls.append(1) or True, opener=opener)
        self.assertIsNone(result)
        self.assertEqual(confirm_calls, [])
        self.assertEqual(opener.calls, 0)
        self.assertIn("OFF", studio.act_status_var.get())

    def test_link_flow_transparency_decline_sends_nothing(self):
        studio = self.bare_studio(on_settings())
        studio.act_connect_var = FakeVar(True)
        studio.act_screenshots_var = FakeVar(False)
        studio.act_auto_send_var = FakeVar(False)
        studio.act_github_updates_var = FakeVar(False)
        studio.act_url_var = FakeVar("http://activity.test")
        studio.act_device_var = FakeVar("Luna Desktop")
        studio.act_code_var = FakeVar("123456")
        studio.act_status_var = FakeVar("")
        opener = ForbiddenOpener()
        result = studio._link_activity_with_code("123456", confirm=lambda: False, opener=opener)
        self.assertIsNone(result)
        self.assertEqual(opener.calls, 0)
        self.assertIn("cancelled", studio.act_status_var.get().lower())


class StaticArtifactTests(unittest.TestCase):
    def test_telemetry_schema_doc(self):
        text = (ROOT / "docs" / "TELEMETRY-SCHEMA.md").read_text(encoding="utf-8")
        for needle in ("[folder]", "[user]", "[redacted]", "quarantine", "pc_info",
                       "Hardware class info", "connect_activity", "check_github_updates"):
            self.assertIn(needle, text)
        for never in ("Windows usernames", "Serial numbers", "Memory dumps"):
            self.assertIn(never, text)

    def test_spec_bundles_scrubber_client_and_schema(self):
        spec = (ROOT / "Benchmark Studio.spec").read_text(encoding="utf-8")
        self.assertIn('("scrub.py", ".")', spec)
        self.assertIn('("activity_client.py", ".")', spec)
        self.assertIn('("docs/TELEMETRY-SCHEMA.md", "docs")', spec)
        self.assertIn('"scrub", "activity_client"', spec)

    def test_fairbench_ps1_scrubs_both_paths(self):
        text = (ROOT / "assets" / "fairbench-kit" / "run_fairbench.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("function Invoke-ScrubArtifact", text)
        self.assertIn("crash_draft.zip", text)
        self.assertIn("python not found in PATH", text)
        scrub_clean = text.index("Invoke-ScrubArtifact $finalOutZip $scrubbedTmp")
        mirror = text.index("Copy-AtomicFile $finalOutZip $finalStudioZip")
        self.assertLess(scrub_clean, mirror)

    def test_scrub_copy_in_kit_and_manual_zip(self):
        self.assertEqual((ROOT / "scrub.py").read_text(encoding="utf-8"),
                         (ROOT / "assets" / "fairbench-kit" / "scrub.py").read_text(encoding="utf-8"))
        with zipfile.ZipFile(ROOT / "assets" / "activity-bench-kit.zip") as archive:
            self.assertIn("activity-bench-kit/scrub.py", archive.namelist())

    def test_benchdesk_has_no_ungated_startup_update_call(self):
        text = (ROOT / "benchdesk.py").read_text(encoding="utf-8")
        self.assertIn("core.github_updates_enabled(self.state)", text)


if __name__ == "__main__":
    unittest.main()
