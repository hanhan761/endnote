"""One-shot, operator-authorized Linux checkpoint recovery; no scheduler or MCP.

The private manifest fixes the only executable command. Never accept commands
from logs, notifications or remote tool input. State belongs to the experiment
owner, not to an Internet-facing service.
"""
import argparse
import contextlib
import hashlib
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
import uuid


def now():
    return time.time()


def read_json(path):
    path = Path(path)
    if path.stat().st_size > 65536:
        raise ValueError("JSON exceeds 64 KiB")
    return json.loads(path.read_text())


def atomic(path, value):
    path = Path(path)
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(value, stream, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, path)
    if os.name == "posix":
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def redact(text):
    text = re.sub(r"(?i)(authorization\s*[:=]\s*)(?:bearer\s+)?[^\s,;]+", r"\1[REDACTED]", text)
    text = re.sub(r"(?i)([\w-]*(?:key|token|secret|password|cookie)[\w-]*[\"']?\s*[:=]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)", r"\1[REDACTED]", text)
    text = re.sub(r"\b(?:sk-|en_task_|en_)[A-Za-z0-9_-]{12,}", "[REDACTED]", text)
    text = re.sub(r"https?://[^\s]*?(?:dashboard|pause|unsubscribe)/[^\s]+", "[PRIVATE LINK]", text)
    text = re.sub(r"-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|\Z)", "[PRIVATE KEY]", text, flags=re.S)
    return text


def proc(pid):
    """PID identity, including boot and start ticks; zombies are not live."""
    try:
        fields = Path(f"/proc/{int(pid)}/stat").read_text().rsplit(")", 1)[1].split()
        return {"pid": int(pid), "pgid": int(fields[2]), "ticks": int(fields[19]),
                "boot": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                "live": fields[0] not in {"Z", "X"}}
    except FileNotFoundError:
        return None


def stopped(identity):
    if not identity or identity["pid"] != identity["pgid"]:
        return False  # Only a dedicated process group can be fenced.
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    if boot != identity["boot"]:
        return True  # All original processes died during the reboot.
    # Conservative with PGID reuse: any live group member blocks recovery.
    for item in Path("/proc").iterdir():
        if item.name.isdigit():
            info = proc(int(item.name))
            if info and info["pgid"] == identity["pgid"] and info["live"]:
                return False
    return True


class Runs:
    def __init__(self, directory):
        if sys.platform != "linux":
            raise ValueError("real process inspection/recovery requires Linux; use Yun on the selected host")
        self.directory = Path(directory).resolve()
        if not self.directory.is_dir():
            raise ValueError("private state directory must already exist")
        stat = self.directory.stat()
        if stat.st_uid != os.getuid() or stat.st_mode & 0o077:
            raise ValueError("state directory must be owned by the operator and mode 0700")
        self.path = self.directory / "state.json"

    @contextlib.contextmanager
    def locked(self):
        import fcntl
        fd = os.open(self.directory / "lock", os.O_RDWR | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)

    def load(self):
        return read_json(self.path)

    def save(self, state):
        state["updated_at"] = now()
        atomic(self.path, state)

    def enroll(self, manifest):
        """Explicit operator approval; observe the original process while live."""
        with self.locked():
            if self.path.exists():
                raise ValueError("already enrolled; do not overwrite the original approval")
            m = dict(manifest)
            if m.get("submission_kind") != "direct_process_no_supervisor":
                raise ValueError("first version supports only approved direct processes without an auto-restart supervisor")
            for name in ("run_id", "project_id", "version"):
                if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", m[name]):
                    raise ValueError("invalid stable identifier")
            for name in ("cwd", "code", "config", "checkpoint", "checkpoint_meta", "progress", "log"):
                p = Path(m[name])
                if not p.is_absolute():
                    raise ValueError("approved paths must be absolute")
                m[name] = str(p.resolve())
            if m.get("original_result"):
                if not Path(m["original_result"]).is_absolute():
                    raise ValueError("absolute producer result path required")
                m["original_result"] = str(Path(m["original_result"]).resolve())
            argv = m["resume_argv"]
            if not isinstance(argv, list) or not argv or len(argv) > 64 or any(not isinstance(x, str) or len(x) > 4096 for x in argv):
                raise ValueError("invalid approved argv")
            if not Path(argv[0]).is_absolute() or not Path(argv[0]).is_file():
                raise ValueError("absolute existing executable required")
            if Path(argv[0]).name in {"sh", "bash", "dash", "zsh", "fish", "powershell", "pwsh", "cmd"} or "-c" in argv or "-Command" in argv:
                raise ValueError("shell and inline-code launchers are not supported")
            if m["code"] not in argv:
                raise ValueError("approved code file must be in argv; hash all dependencies in an immutable bundle")
            if not isinstance(m["max_retries"], int) or not 1 <= m["max_retries"] <= 3:
                raise ValueError("retry limit must be 1..3")
            if not 1 <= m["wall_seconds"] <= 86400 or not 64 <= m["memory_mb"] <= 1048576:
                raise ValueError("invalid approved resource budget")
            original = proc(m.pop("original_pid"))
            if not original or not original["live"] or original["pid"] != original["pgid"]:
                raise ValueError("observe a live original dedicated process group before enrolling")
            original_argv = Path(f"/proc/{original['pid']}/cmdline").read_bytes().decode(errors="replace").strip("\0").split("\0")
            if m["code"] not in original_argv or m["config"] not in original_argv or m["config"] not in argv:
                raise ValueError("original and resumed argv must reference the approved code/config")
            for name in ("code", "config"):
                if digest(m[name]) != m[name + "_sha256"]:
                    raise ValueError(name + " hash differs from approval")
            m["executable_sha256"] = digest(argv[0])
            state = {"manifest": m, "original": original, "paused": False,
                     "generation": 0, "actions": [], "audit": [{"type": "enrolled", "at": now()}]}
            self.save(state)
            return {"run_id": m["run_id"], "enrolled": True}

    def progress(self, m):
        try:
            data = read_json(m["progress"])
            value = data["step"]
            if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value):
                raise ValueError("invalid progress")
            if data["run_id"] != m["run_id"] or data["version"] != m["version"]:
                raise ValueError("wrong producer identity")
            return {"value": value, "unit": "step", "source": "producer_file",
                    "updated_at": Path(m["progress"]).stat().st_mtime, "kind": "observed"}
        except (OSError, ValueError, KeyError, TypeError):
            return {"value": None, "unit": "step", "source": "producer_file", "updated_at": None, "kind": "unknown"}

    def checks(self, state):
        m = state["manifest"]
        errors = []
        if state["paused"]:
            errors.append("automation_paused")
        if len(state["actions"]) >= m["max_retries"]:
            errors.append("retry_budget_exhausted")
        try:
            if not stopped(state["original"]):
                errors.append("original_process_group_not_stopped")
            for name in ("code", "config"):
                if digest(m[name]) != m[name + "_sha256"]:
                    errors.append(name + "_changed")
            if digest(m["resume_argv"][0]) != m["executable_sha256"]:
                errors.append("executable_changed")
            meta = read_json(m["checkpoint_meta"])
            expected = {"run_id": m["run_id"], "version": m["version"],
                        "code_sha256": m["code_sha256"], "config_sha256": m["config_sha256"],
                        "complete": True, "format": m["checkpoint_format"], "load_verified": True}
            if any(meta.get(k) != v for k, v in expected.items()) or meta.get("sha256") != digest(m["checkpoint"]):
                errors.append("checkpoint_not_verified")
            if meta.get("complete") is not True or meta.get("load_verified") is not True:
                errors.append("checkpoint_completion_or_load_receipt_missing")
            if meta.get("validated_sha256") != meta.get("sha256"):
                errors.append("checkpoint_loader_receipt_missing")
            if type(meta.get("step")) is not int or meta["step"] < 0:
                errors.append("checkpoint_progress_unknown")
        except (OSError, ValueError, KeyError, TypeError):
            errors.append("observation_or_checkpoint_unknown")
        return errors

    def inspect(self):
        with self.locked():
            s = self.load()
            m = s["manifest"]
            timestamp = now()
            try:
                original_stopped = stopped(s["original"])
                process = "stopped" if original_stopped else "running"
            except OSError:
                process = "unknown"
            logs = ""
            log_time = None
            try:
                with open(m["log"], "rb") as stream:
                    stream.seek(0, 2)
                    size = stream.tell()
                    stream.seek(max(0, size - 65536))
                    raw = stream.read(65536)
                # Drop an incomplete first line rather than expose half a secret.
                if size > 65536:
                    raw = raw.partition(b"\n")[2]
                logs = redact(raw.decode("utf8", errors="replace"))[-4000:]
                log_time = Path(m["log"]).stat().st_mtime
            except OSError:
                pass
            actions = [dict(a) for a in s["actions"]]
            for a in actions:
                a.pop("before", None)
                a.pop("worker", None)
                if a.get("process"):
                    try:
                        a["process_stopped"] = stopped(a["process"])
                    except OSError:
                        a["process_stopped"] = None
                a.pop("process", None)
            gates = self.checks(s)
            checkpoint = {"verified": not any("checkpoint" in e or "observation" in e for e in gates),
                          "source": "producer_loader_receipt_and_sha256", "updated_at": timestamp,
                          "loader_reexecuted_by_inspector": False}
            if checkpoint["verified"]:
                meta = read_json(m["checkpoint_meta"])
                checkpoint.update({k: meta[k] for k in ("sha256", "format", "step", "version")})
            exit_info = {"value": None, "reason": None, "source": "producer_exit_receipt", "updated_at": None, "kind": "unknown"}
            try:
                result = read_json(m["original_result"])
                if (result["run_id"] == m["run_id"] and result["version"] == m["version"] and
                        result["process"] == s["original"] and isinstance(result["exit_code"], int) and
                        result["reason"] in {"succeeded", "nonzero_exit", "signal", "budget_exceeded"}):
                    exit_info.update(value=result["exit_code"], reason=result["reason"], kind="observed",
                                     updated_at=Path(m["original_result"]).stat().st_mtime)
            except (OSError, ValueError, KeyError, TypeError):
                pass
            return {"summary": f"{m['run_id']}: original={process}, paused={s['paused']}, attempts={len(actions)}",
                    "run_id": m["run_id"], "project_id": m["project_id"], "version": m["version"],
                    "generation": s["generation"], "collected_at": timestamp,
                    "host": {"value": os.uname().nodename, "source": "uname", "updated_at": timestamp, "kind": "observed"},
                    "original_process": {"value": process, "source": "procfs_process_group", "updated_at": timestamp, "kind": "observed" if process != "unknown" else "unknown"},
                    "progress": self.progress(m), "logs": {"text": logs, "source": "bounded_file_tail", "updated_at": log_time, "kind": "observed" if log_time else "unknown"},
                    "checkpoint": checkpoint,
                    "original_exit": exit_info,
                    "paused": s["paused"], "actions": actions, "recovery_blockers": gates,
                    "unknown": ([] if exit_info["kind"] == "observed" else ["original_exit_code", "original_exit_reason"]) + ([] if self.progress(m)["value"] is not None else ["progress"])}

    def reconcile(self):
        """Read receipts/processes, never submit. Missing receipt stays unknown."""
        with self.locked():
            s = self.load()
            result = []
            for a in s["actions"]:
                worker = a.get("worker")
                identity = proc(worker["pid"]) if worker else None
                worker_alive = bool(identity and identity["live"] and identity["ticks"] == worker["ticks"] and identity["boot"] == worker["boot"])
                result.append({"action_id": a["action_id"], "status": a["status"],
                               "worker_alive": worker_alive,
                               "child_stopped": stopped(a["process"]) if a.get("process") else None,
                               "manual_reconciliation_required": a["status"] in {"submission_unknown", "running"} and not worker_alive,
                               "resubmitted": False})
            return {"actions": result, "source": "durable_journal_and_procfs", "updated_at": now()}

    def pause(self):
        with self.locked():
            s = self.load()
            s["paused"] = True
            s["audit"].append({"type": "paused", "at": now()})
            self.save(s)
        return {"paused": True, "running_process_terminated": False}

    def plan(self):
        with self.locked():
            s = self.load()
            errors = self.checks(s)
            if any(a["status"] in {"submission_unknown", "running", "started"} for a in s["actions"]):
                errors.append("previous_submission_requires_reconciliation")
            return {"action": "checkpoint_resume", "execute": False, "allowed": not errors,
                    "blockers": errors, "risk": "approved command may still fail; producer must guarantee checkpoint format",
                    "expected": "resume same version/config and verify increasing producer step"}

    def execute(self, incident):
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", incident):
            raise ValueError("invalid incident ID")
        with self.locked():
            s = self.load()
            for a in s["actions"]:
                if a["incident_id"] == incident:
                    return {"action_id": a["action_id"], "status": a["status"], "duplicate": True}
            errors = self.checks(s)
            if any(a["status"] != "verified" for a in s["actions"]):
                errors.append("previous_action_not_verified")
            # First version deliberately never resumes an already recovered run.
            if s["generation"]:
                errors.append("new_generation_requires_new_operator_approval")
            if errors:
                return {"submitted": False, "blockers": errors}
            a = {"action_id": uuid.uuid4().hex, "incident_id": incident,
                 "status": "submission_unknown", "created_at": now(), "before": self.progress(s["manifest"])}
            s["actions"].append(a)
            s["audit"].append({"type": "reserved", "action_id": a["action_id"], "at": now()})
            self.save(s)  # Durable intent before spawn; never resubmit on timeout.
            try:
                with open(self.directory / "worker.log", "ab") as log:
                    worker = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--state", str(self.directory), "worker", "--action-id", a["action_id"]],
                                              stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True, close_fds=True)
                a["worker"] = proc(worker.pid)
                self.save(s)
            except OSError:
                # Spawn may have happened. Intent remains unknown, not retryable.
                pass
            return {"action_id": a["action_id"], "status": a["status"], "duplicate": False}

    def worker(self, action_id):
        with self.locked():
            s = self.load()
            a = next(x for x in s["actions"] if x["action_id"] == action_id)
            if a["status"] != "submission_unknown" or a.get("launch_reserved"):
                return
            errors = self.checks(s)
            # This intent itself consumes the retry slot, not an extra attempt.
            errors = [e for e in errors if e != "retry_budget_exhausted"]
            if errors:
                a.update(status="blocked", reason=",".join(errors))
                self.save(s)
                return
            m = s["manifest"]
            a["launch_reserved"] = True
            self.save(s)  # A crash after this point must not relaunch the child.
            import resource

            def limits():
                size = int(m["memory_mb"]) * 1024 * 1024
                resource.setrlimit(resource.RLIMIT_AS, (size, size))
                resource.setrlimit(resource.RLIMIT_CPU, (int(m["wall_seconds"]), int(m["wall_seconds"]) + 1))
                resource.setrlimit(resource.RLIMIT_FSIZE, (8 * 1024 * 1024, 8 * 1024 * 1024))

            with open(m["log"], "ab") as log:
                child = subprocess.Popen(m["resume_argv"], cwd=m["cwd"], stdin=subprocess.DEVNULL,
                                         stdout=log, stderr=log, start_new_session=True, close_fds=True,
                                         preexec_fn=limits, env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "LANG": "C.UTF-8"})
            a.update(status="running", process=proc(child.pid), started_at=now())
            s["generation"] += 1
            self.save(s)
        deadline = now() + m["wall_seconds"]
        budget_exceeded = False
        while now() < deadline:
            live_child = child.poll() is None
            live_group = bool(a["process"] and not stopped(a["process"]))
            if not live_child and not live_group:
                break
            time.sleep(0.1)
        if child.poll() is None or (a["process"] and not stopped(a["process"])):
            budget_exceeded = True
            os.killpg(child.pid, signal.SIGTERM)
            try:
                child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
            if a["process"] and not stopped(a["process"]):
                os.killpg(child.pid, signal.SIGKILL)
        code = child.wait()
        # Verify genuine producer progress, not wrapper heartbeat.
        with self.locked():
            s = self.load()
            a = next(x for x in s["actions"] if x["action_id"] == action_id)
            after = self.progress(m)
            before = a["before"]
            progressed = (after["value"] is not None and before["value"] is not None and
                          after["value"] > before["value"] and after["updated_at"] >= a["started_at"])
            no_children = a["process"] is not None and stopped(a["process"])
            a.update(status="verified" if code == 0 and progressed and no_children else "verification_failed",
                     exit_code=code, finished_at=now(), progress_verified=progressed,
                     group_stopped=no_children, budget_exceeded=budget_exceeded,
                     reason="checkpoint_resume_completed" if code == 0 and progressed and no_children else "exit_or_progress_or_descendants_not_verified")
            s["audit"].append({"type": a["status"], "action_id": action_id, "at": now()})
            self.save(s)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--state", required=True)
    sub = p.add_subparsers(dest="command", required=True)
    q = sub.add_parser("enroll"); q.add_argument("--approved-manifest", required=True)
    for name in ("inspect", "plan", "pause", "reconcile"):
        sub.add_parser(name)
    q = sub.add_parser("execute"); q.add_argument("--incident", required=True)
    q = sub.add_parser("worker"); q.add_argument("--action-id", required=True)
    a = p.parse_args()
    runs = Runs(a.state)
    if a.command == "enroll":
        result = runs.enroll(read_json(a.approved_manifest))
    elif a.command == "execute":
        result = runs.execute(a.incident)
    elif a.command == "worker":
        runs.worker(a.action_id)
        return
    else:
        result = getattr(runs, a.command)()
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, StopIteration, TypeError):
        # Paths/commands/producer exceptions can contain secrets.
        print(json.dumps({"error": "invalid_or_unavailable_observation", "submitted": False}))
        sys.exit(2)
