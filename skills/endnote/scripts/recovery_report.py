"""Report a verified recovery through the existing Endnote Client, once.

Run on the authorized controller with its existing private account credentials.
The outbox is private. A create timeout is intentionally NOT retried blindly.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import time


def report(snapshot, directory, recipient, check=False):
    from run_control import atomic
    directory = Path(directory).resolve()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix" and directory.stat().st_mode & 0o077:
        raise ValueError("private outbox required")
    # O_EXCL is portable and fail-closed across controller processes. A crashed
    # lock needs operator inspection; do not steal it based only on its age.
    lock = directory / "report.lock"
    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        os.close(fd)
        action = snapshot["actions"][-1]
        if action["status"] not in {"verified", "verification_failed", "blocked"}:
            raise ValueError("reconcile recovery before reporting")
        aid = action["action_id"]
        if not isinstance(aid, str) or len(aid) != 32 or any(c not in "0123456789abcdef" for c in aid):
            raise ValueError("invalid action ID")
        path = directory / (aid + ".json")
        state = json.loads(path.read_text()) if path.exists() else {}
        if state.get("status") == "event_accepted" and not check:
            return {"action_id": aid, "status": "event_accepted", "duplicate": True, "inbox_delivery": "unknown"}
        if state.get("status") == "create_unknown":
            return {"action_id": aid, "status": "create_unknown", "resubmitted": False}
        module = importlib.util.spec_from_file_location("endnote_skill_client", Path(__file__).with_name("endnote.py"))
        client_module = importlib.util.module_from_spec(module)
        module.loader.exec_module(client_module)
        client = client_module.Client()
        # Fixed public templates cannot contain a full operation report. Do not
        # silently create a guest or trigger an extra binding email.
        if not client.key:
            return {"action_id": aid, "status": "blocked", "reason": "existing_private_account_credentials_required"}
        credentials = json.loads((Path.home() / ".config/endnote/credentials.json").read_text())
        if credentials.get("email") != recipient or credentials.get("api_key") != client.key or credentials.get("url", "").rstrip("/") != client.url:
            return {"action_id": aid, "status": "blocked", "reason": "recipient_does_not_match_existing_account"}
        if check:
            if not state.get("task"):
                return {"action_id": aid, "status": "report_not_created", "resubmitted": False}
            # Private-account detail requires the account key, not task_key.
            detail = client.request("/v1/tasks/" + state["task"]["id"])
            notices = [{k: n.get(k) for k in ("kind", "state", "attempts", "sent", "error")}
                       for n in detail.get("notifications", [])]
            state["last_notifications"] = notices
            state["checked_at"] = time.time()
            atomic(path, state)
            return {"action_id": aid, "task_id": state["task"]["id"], "notifications": notices,
                    "inbox_delivery": "unknown", "resubmitted": False}
        message = json.dumps({"run_id": snapshot["run_id"], "incident_id": action["incident_id"],
                              "action_id": aid, "cause": snapshot.get("original_exit", {}).get("reason") or "original process group stopped; original exit cause unknown",
                              "operation": "resume verified checkpoint with approved unchanged configuration",
                              "result": action["status"], "exit_code": action.get("exit_code"),
                              "result_reason": action.get("reason", "unknown"),
                              "original_exit_code": snapshot.get("original_exit", {}).get("value"),
                              "budget_exceeded": action.get("budget_exceeded", False),
                              "progress_verified": action.get("progress_verified", False),
                              "evidence_collected_at": snapshot["collected_at"]}, ensure_ascii=False)
        if not state:
            state = {"action_id": aid, "status": "create_unknown", "created_at": time.time()}
            atomic(path, state)
            task = client.request("/v1/tasks", {"name": "检查点恢复报告 " + snapshot["run_id"][:60],
                                  "notify_start": False, "notify_on": ["succeeded", "failed"],
                                  "body": "实验：$name\n恢复报告：$message\n状态：$status\n时间：$time"})
            state.update(status="task_created", task=task)
            atomic(path, state)
        task = state["task"]
        # Persisted stable event_id makes a timed-out event safe to retry.
        eid = hashlib.sha256((aid + ":report").encode()).hexdigest()[:32]
        client.request("/v1/tasks/" + task["id"] + "/events",
                       {"event_id": eid, "type": "succeeded" if action["status"] == "verified" else "failed",
                        "message": message, "metrics": {}}, key=task["task_key"], retries=2)
        state.update(status="event_accepted", accepted_at=time.time())
        atomic(path, state)
        return {"action_id": aid, "status": "event_accepted", "task_id": task["id"], "inbox_delivery": "unknown"}
    finally:
        lock.unlink()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--snapshot", required=True)
    p.add_argument("--private-outbox", required=True)
    p.add_argument("--recipient", required=True, help="must match the existing private account")
    p.add_argument("--check", action="store_true", help="read notification state; never send again")
    a = p.parse_args()
    path = Path(a.snapshot)
    if path.stat().st_size > 65536:
        raise ValueError("snapshot too large")
    print(json.dumps(report(json.loads(path.read_text()), a.private_outbox, a.recipient, a.check), ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print(json.dumps({"status": "report_not_confirmed", "instruction": "inspect private outbox; do not retry task creation blindly"}))
        sys.exit(2)
