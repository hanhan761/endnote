"""Approved isolated CPU acceptance test, Linux only, no mail or scheduler.

Run ONLY inside a newly created private temporary directory. Maximum intended
runtime 15s; original and resumed child are confined to this directory.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

TRAIN = '''import argparse,json,os,time
from pathlib import Path
p=argparse.ArgumentParser()
p.add_argument('--mode');p.add_argument('--checkpoint');p.add_argument('--config');p.add_argument('--progress');p.add_argument('--run-id')
a=p.parse_args()
def write(path,data):
 t=Path(str(path)+'.tmp');t.write_text(json.dumps(data));os.replace(t,path)
if a.mode=='original':
 write(a.checkpoint,{'step':2})
 write(a.progress,{'run_id':a.run_id,'version':'v1','step':2})
 while True:time.sleep(.1)
else:
 with open('launches.log','a') as f:f.write('resume\\n')
 step=json.loads(Path(a.checkpoint).read_text())['step']
 for i in range(step+1,step+3):
  time.sleep(.6)
  write(a.progress,{'run_id':a.run_id,'version':'v1','step':i})
 print('checkpoint resumed')
'''


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", required=True)
    p.add_argument("--helper", required=True)
    a = p.parse_args()
    root = Path(a.root).resolve()
    if not root.is_dir() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise ValueError("new operator-owned 0700 test directory required")
    if (root / "state").exists():
        raise ValueError("never reuse a previous acceptance task")
    helper = Path(a.helper).resolve()
    spec = importlib.util.spec_from_file_location("run_control", helper)
    rc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rc)
    state = root / "state"
    state.mkdir(mode=0o700)
    code = root / "train.py"
    code.write_text(TRAIN)
    config = root / "config.json"
    config.write_text('{"steps":4}')
    checkpoint = root / "checkpoint.json"
    progress = root / "progress.json"
    logpath = root / "train.log"
    runid = "endnote-isolated-" + root.name
    command = [sys.executable, str(code), "--mode", "original", "--checkpoint", str(checkpoint),
               "--config", str(config), "--progress", str(progress), "--run-id", runid]
    started = time.time()
    child = None
    try:
        with logpath.open("ab") as log:
            child = subprocess.Popen(command, cwd=root, stdout=log, stderr=log, start_new_session=True)
        limit = time.time() + 5
        while not progress.exists() and time.time() < limit:
            time.sleep(.05)
        assert progress.exists(), "original failed to create checkpoint"
        meta = root / "checkpoint-meta.json"
        assert json.loads(checkpoint.read_text()) == {"step": 2}, "original JSON loader failed"
        meta.write_text(json.dumps({"run_id": runid, "version": "v1", "step": 2, "complete": True,
                   "load_verified": True, "validated_sha256": rc.digest(checkpoint),
                   "format": "isolated-json-v1", "sha256": rc.digest(checkpoint),
                   "code_sha256": rc.digest(code), "config_sha256": rc.digest(config)}))
        resume = command.copy()
        resume[3] = "resume"
        manifest = {"run_id": runid, "project_id": "endnote-isolated-test", "version": "v1",
                    "cwd": str(root), "code": str(code), "config": str(config), "checkpoint": str(checkpoint),
                    "checkpoint_meta": str(meta), "progress": str(progress), "log": str(logpath),
                    "resume_argv": resume, "original_pid": child.pid, "max_retries": 1,
                    "wall_seconds": 10, "memory_mb": 128, "checkpoint_format": "isolated-json-v1",
                    "submission_kind": "direct_process_no_supervisor",
                    "original_result": str(root / "original-result.json"),
                    "code_sha256": rc.digest(code), "config_sha256": rc.digest(config)}
        runs = rc.Runs(state)
        runs.enroll(manifest)
        assert not runs.plan()["allowed"], "live original not fenced"
        # Only our new isolated child is interrupted, never an existing run.
        os.killpg(child.pid, signal.SIGTERM)
        original_exit = child.wait(timeout=3)
        rc.atomic(root / "original-result.json", {"run_id": runid, "version": "v1", "process": runs.load()["original"],
                                                  "exit_code": original_exit, "reason": "signal"})
        assert runs.plan()["allowed"], runs.plan()
        # Concurrent submissions exercise real flock + persistent dedup. One
        # caller discards its response, then reconciles instead of re-launching.
        cmd = [sys.executable, str(helper), "--state", str(state), "execute", "--incident", "isolated-interruption"]
        calls = [subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)]
        replies = [json.loads(c.communicate(timeout=5)[0]) for c in calls]
        assert replies[0]["action_id"] == replies[1]["action_id"], replies
        deadline = time.time() + 8
        while time.time() < deadline:
            snap = runs.inspect()
            if snap["actions"][0]["status"] != "submission_unknown":
                break
            time.sleep(.05)
        paused = runs.pause()
        assert paused["paused"] and not paused["running_process_terminated"]
        while time.time() < deadline:
            snap = runs.inspect()
            if snap["actions"][0]["status"] in {"verified", "verification_failed", "blocked"}:
                break
            time.sleep(.05)
        assert snap["actions"][0]["status"] == "verified", snap
        replay = runs.execute("isolated-interruption")
        assert replay["duplicate"] and replay["action_id"] == replies[0]["action_id"]
        assert not runs.execute("other-incident")["submitted"]
        assert (root / "launches.log").read_text().splitlines() == ["resume"]
        assert runs.reconcile()["actions"][0]["resubmitted"] is False
        rc.atomic(root / "snapshot.json", snap)
        result = {"actual_execution": True, "run_id": runid, "original_exit_code": original_exit,
                  "action_id": replay["action_id"], "recovery_status": snap["actions"][0]["status"],
                  "progress_before": 2, "progress_after": snap["progress"]["value"],
                  "resume_launches": 1, "concurrent_requests_same_action": True,
                  "discarded_response_reconciled": True, "pause_did_not_kill_running_child": True,
                  "later_action_blocked": True, "elapsed_seconds": round(time.time() - started, 3),
                  "source": "real_linux_processes_and_files", "snapshot": str(root / "snapshot.json")}
        rc.atomic(root / "acceptance.json", result)
        print(json.dumps(result))
    finally:
        if child and child.poll() is None:
            os.killpg(child.pid, signal.SIGTERM)
            child.wait(timeout=3)


if __name__ == "__main__":
    main()
