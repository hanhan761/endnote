"""Local safety tests: all process/transport observations here are mocks."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/endnote/scripts"
spec = importlib.util.spec_from_file_location("skill_runs", SCRIPTS / "run_control.py")
rc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rc)


class SkillRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = object.__new__(rc.Runs)
        self.store.directory = self.root
        self.store.path = self.root / "state.json"
        # Linux flock has its own real acceptance test, not a Windows imitation.
        import contextlib
        self.store.locked = contextlib.nullcontext
        for name in ("code", "config", "checkpoint", "exe"):
            (self.root / name).write_text(name)
        m = {"run_id": "test", "project_id": "test", "version": "v1", "max_retries": 1,
             "checkpoint_format": "test-json-v1", "resume_argv": [str(self.root / "exe")],
             **{name: str(self.root / name) for name in ("code", "config", "checkpoint", "checkpoint_meta", "progress", "log")}}
        for name in ("code", "config"):
            m[name + "_sha256"] = rc.digest(m[name])
        m["executable_sha256"] = rc.digest(self.root / "exe")
        (self.root / "checkpoint_meta").write_text(json.dumps({"run_id": "test", "version": "v1", "format": "test-json-v1", "complete": True, "step": 2,
                    "sha256": rc.digest(m["checkpoint"]), "load_verified": True, "validated_sha256": rc.digest(m["checkpoint"]),
                    "code_sha256": m["code_sha256"], "config_sha256": m["config_sha256"]}))
        (self.root / "progress").write_text(json.dumps({"run_id": "test", "version": "v1", "step": 2}))
        self.state = {"manifest": m, "original": {"pid": 22, "pgid": 22, "boot": "boot", "ticks": 3},
                      "paused": False, "generation": 0, "actions": [], "audit": []}
        self.store.save(self.state)

    def tearDown(self):
        self.temp.cleanup()

    @patch.object(rc, "stopped", return_value=True)
    def test_valid_plan_does_not_execute(self, _):
        with patch.object(rc.subprocess, "Popen") as launch:
            self.assertTrue(self.store.plan()["allowed"])
            launch.assert_not_called()

    @patch.object(rc, "stopped", return_value=False)
    def test_live_original_blocks(self, _):
        self.assertFalse(self.store.plan()["allowed"])

    @patch.object(rc, "stopped", return_value=True)
    def test_config_and_checkpoint_changes_block(self, _):
        (self.root / "config").write_text("changed")
        (self.root / "checkpoint").write_text("corrupt")
        blockers = self.store.plan()["blockers"]
        self.assertIn("config_changed", blockers)
        self.assertIn("checkpoint_not_verified", blockers)

    @patch.object(rc, "stopped", return_value=True)
    def test_pause_blocks_without_killing(self, _):
        with patch.object(rc.os, "killpg", create=True) as kill:
            self.assertFalse(self.store.pause()["running_process_terminated"])
            self.assertIn("automation_paused", self.store.plan()["blockers"])
            kill.assert_not_called()

    @patch.object(rc, "stopped", return_value=True)
    def test_unknown_spawn_is_durable_and_never_repeated(self, _):
        with patch.object(rc.subprocess, "Popen", side_effect=OSError("unknown")) as launch:
            first = self.store.execute("incident-1")
            second = self.store.execute("incident-1")
            self.assertEqual(first["action_id"], second["action_id"])
            self.assertTrue(second["duplicate"])
            self.assertEqual(launch.call_count, 1)
            self.assertFalse(self.store.execute("incident-2")["submitted"])
            reconciled = self.store.reconcile()["actions"][0]
            self.assertTrue(reconciled["manual_reconciliation_required"])
            self.assertFalse(reconciled["resubmitted"])

    @patch.object(rc, "stopped", return_value=True)
    def test_retry_cap(self, _):
        self.state["actions"] = [{"action_id": "a", "status": "blocked", "incident_id": "old"}]
        self.store.save(self.state)
        self.assertIn("retry_budget_exhausted", self.store.plan()["blockers"])

    def test_no_fabricated_progress(self):
        (self.root / "progress").unlink()
        self.assertEqual(self.store.progress(self.state["manifest"])["kind"], "unknown")

    @patch.object(rc, "stopped", return_value=True)
    def test_hash_alone_is_not_loader_validation(self, _):
        path = self.root / "checkpoint_meta"
        meta = json.loads(path.read_text())
        meta.pop("load_verified")
        path.write_text(json.dumps(meta))
        self.assertFalse(self.store.plan()["allowed"])

    def test_redaction(self):
        raw = 'Authorization: Bearer abc\n{"api_key":"hidden"}\npassword=unsafe\nsk-abcdefghijklmnopqrstuv'
        result = rc.redact(raw)
        for secret in ("abc", "hidden", "unsafe", "abcdefghijklmnopqrstuv"):
            self.assertNotIn(secret, result)

    @patch.object(rc, "stopped", return_value=True)
    def test_logs_bounded_and_provenance(self, _):
        (self.root / "log").write_text("x" * 100000 + "\npassword=secret\n")
        from types import SimpleNamespace
        with patch.object(rc.os, "uname", return_value=SimpleNamespace(nodename="mock-host"), create=True):
            info = self.store.inspect()
        self.assertLessEqual(len(info["logs"]["text"]), 4000)
        self.assertNotIn("secret", info["logs"]["text"])
        self.assertIn("original_exit_reason", info["unknown"])
        self.assertEqual(info["original_process"]["source"], "procfs_process_group")


class RecoveryReportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        sys.path.insert(0, str(SCRIPTS))
        import recovery_report
        self.module = recovery_report
        cred = self.root / ".config/endnote"
        cred.mkdir(parents=True)
        (cred / "credentials.json").write_text(json.dumps({"email": "test@example.invalid", "api_key": "fake", "url": "https://test.invalid"}))
        self.snapshot = {"run_id": "test", "collected_at": 1,
                         "actions": [{"action_id": "a" * 32, "incident_id": "test", "status": "verified", "exit_code": 0, "progress_verified": True}]}
        self.calls = []
        outer = self

        class FakeClient:
            key = "fake"
            url = "https://test.invalid"

            def request(self, route, data=None, **kwargs):
                outer.calls.append((route, data))
                if getattr(outer, "fail_create", False) and route == "/v1/tasks":
                    raise OSError("unknown create result")
                return {"id": "fake-task", "task_key": "fake-key"}

        from types import SimpleNamespace
        self.fake = SimpleNamespace(Client=FakeClient)
        self.fake_spec = SimpleNamespace(loader=SimpleNamespace(exec_module=lambda _: None))

    def tearDown(self):
        sys.path.remove(str(SCRIPTS))
        self.temp.cleanup()

    def send(self, address="test@example.invalid", check=False):
        with patch.object(self.module.Path, "home", return_value=self.root), patch.object(self.module.importlib.util, "spec_from_file_location", return_value=self.fake_spec), patch.object(self.module.importlib.util, "module_from_spec", return_value=self.fake):
            return self.module.report(self.snapshot, self.root / "outbox", address, check)

    def test_report_once_and_body_is_evidence_not_logs(self):
        self.send()
        self.assertTrue(self.send()["duplicate"])
        self.assertEqual(len(self.calls), 2)
        self.assertFalse(self.calls[0][1]["notify_start"])
        message = json.loads(self.calls[1][1]["message"])
        self.assertEqual(message["result"], "verified")
        self.assertIn("unknown", message["cause"])

    def test_create_timeout_never_recreates(self):
        self.fail_create = True
        with self.assertRaises(OSError):
            self.send()
        self.assertEqual(self.send()["status"], "create_unknown")
        self.assertEqual(len(self.calls), 1)

    def test_recipient_mismatch_no_send(self):
        self.assertEqual(self.send("other@example.invalid")["status"], "blocked")
        self.assertEqual(self.calls, [])

    def test_check_only_queries_account_detail(self):
        self.send()
        self.assertFalse(self.send(check=True)["resubmitted"])
        self.assertEqual(len(self.calls), 3)
        self.assertIsNone(self.calls[-1][1])


if __name__ == "__main__":
    unittest.main()
