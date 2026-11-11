#!/usr/bin/env python3
"""Run-scoped cancellation and child tracking (Python 3.9+, macOS/POSIX).

Normal stop first requests cooperative shutdown for one immutable run. If the
worker or one of its build children does not exit promptly, the stop client
automatically escalates only against PID/UID/start-time identities recorded by
that run. --force shortens the cooperative grace period. There is no
pkill/killall/gradle --stop and no global cache deletion.
"""
from __future__ import annotations
import datetime as dt
import json
import fcntl
import os
from pathlib import Path
import re
import signal
import subprocess
import threading
import time
import uuid

RUN_ID = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}")
FINISHED = {"succeeded", "checks_passed", "failed", "cancelled", "rejected"}


class ControlError(RuntimeError):
    pass


def timestamp():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def read(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex)
    try:
        with tmp.open("x", encoding="utf-8") as f:
            os.chmod(tmp, 0o600)
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def directory_for(state_dir, rid):
    if not isinstance(rid, str) or not RUN_ID.fullmatch(rid):
        raise ControlError("run-idが不正です")
    root = (Path(state_dir) / "runs").resolve()
    directory = root / rid
    if directory.is_symlink() or (directory.exists() and directory.resolve().parent != root):
        raise ControlError("実行フォルダのパスを安全に確認できません")
    return directory


def prepare(directory):
    directory = Path(directory)
    path = directory / "control.json"
    old = read(path)
    if old:
        if old.get("run_id") != directory.name or not re.fullmatch(r"[0-9a-f]{32}", str(old.get("token", ""))):
            raise ControlError("停止制御ファイルが不正です")
        return old
    data = {"protocol": 1, "run_id": directory.name, "token": uuid.uuid4().hex}
    write(path, data)
    return data


def requested(directory):
    directory = Path(directory)
    ctl = read(directory / "control.json")
    req = read(directory / "stop-request.json")
    if (ctl.get("run_id") == directory.name == req.get("run_id")
            and isinstance(ctl.get("token"), str) and ctl["token"] == req.get("token")):
        return req
    return {}


def process_table():
    # lstart is used only as a PID-reuse guard. LC_ALL guarantees stable parsing.
    result = subprocess.run(
        ["/bin/ps", "-axo", "pid=,ppid=,pgid=,uid=,lstart=,stat="],
        capture_output=True, text=True, timeout=3,
        env={**os.environ, "LC_ALL": "C"},
    )
    if result.returncode:
        raise ControlError("子プロセスの状態を確認できません")
    table = {}
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) < 10:
            continue
        try:
            pid, ppid, pgid, uid = map(int, fields[:4])
        except ValueError:
            continue
        table[pid] = {"pid": pid, "ppid": ppid, "pgid": pgid, "uid": uid,
                      "born": " ".join(fields[4:9]), "state": fields[9]}
    return table


def same_process(saved, actual):
    return (bool(saved) and bool(actual) and all(saved.get(k) == actual.get(k)
            for k in ("pid", "uid", "born")) and not str(actual.get("state", "")).startswith("Z"))


def pid_alive(pid):
    try:
        if isinstance(pid, bool) or int(pid) <= 1:
            return False
        actual = process_table().get(int(pid))
        return bool(actual) and not actual["state"].startswith("Z") and actual["uid"] == os.getuid()
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired, ControlError):
        return False


def _saved_identity(value):
    """Return one well-formed, same-user process identity or None."""
    if not isinstance(value, dict):
        return None
    try:
        pid = int(value.get("pid"))
        uid = int(value.get("uid"))
    except (TypeError, ValueError):
        return None
    born = value.get("born")
    if pid <= 1 or uid != os.getuid() or not isinstance(born, str) or not born:
        return None
    return {**value, "pid": pid, "uid": uid}


def recorded_identities(directory):
    """Read only identities created inside one private run directory."""
    directory = Path(directory)
    result = {}
    for name in ("worker.json", "launch.json"):
        record = read(directory / name)
        if record.get("run_id") != directory.name:
            continue
        saved = _saved_identity(record.get("identity"))
        if saved and saved["pid"] == record.get("pid"):
            result[saved["pid"]] = saved
    for path in directory.glob("children-*.json"):
        if ".stopped." in path.name:
            continue
        record = read(path)
        if record.get("run_id") != directory.name:
            continue
        for value in record.get("processes", []):
            saved = _saved_identity(value)
            if saved:
                result[saved["pid"]] = saved
    return result


def _caller_chain(table):
    """Never signal the stop client or its own ancestors."""
    blocked = set()
    pid = os.getpid()
    while pid > 1 and pid not in blocked:
        blocked.add(pid)
        pid = table.get(pid, {}).get("ppid", 0)
    return blocked


def verified_owned_processes(directory, table=None):
    """Return exact recorded processes plus current same-user descendants."""
    table = table or process_table()
    blocked = _caller_chain(table)
    saved = recorded_identities(directory)
    owned = {pid: table[pid] for pid, identity in saved.items()
             if pid not in blocked and same_process(identity, table.get(pid))}
    live = set(owned)
    while True:
        added = False
        for pid, value in table.items():
            if (pid in live or pid in blocked or pid <= 1 or value["uid"] != os.getuid()
                    or value["state"].startswith("Z")):
                continue
            if value["ppid"] in live:
                owned[pid] = value
                live.add(pid)
                added = True
        if not added:
            break
    return owned


def _depth(pid, table, selected):
    depth, seen = 0, set()
    while pid in selected and pid not in seen:
        seen.add(pid)
        parent = table.get(pid, {}).get("ppid")
        if parent not in selected:
            break
        depth += 1
        pid = parent
    return depth


def signal_verified_processes(directory, sig):
    """Signal only exact run-owned identities; children are signalled first."""
    table = process_table()
    owned = verified_owned_processes(directory, table)
    worker = read(Path(directory) / "worker.json").get("pid")
    launch = read(Path(directory) / "launch.json").get("pid")
    core = {pid for pid in (worker, launch) if isinstance(pid, int)}
    selected = set(owned)
    ordered = sorted(owned, key=lambda pid: (pid in core, -_depth(pid, table, selected), pid))
    sent, errors = [], []
    blocked = _caller_chain(table)
    for pid in ordered:
        actual = process_table().get(pid)
        # `owned[pid]` is the exact identity captured only after ancestry from
        # a verified run process was established.  Re-check that identity so a
        # child remains eligible even if its parent exits and macOS reparents it
        # between the snapshot and this signal.
        safe = same_process(owned.get(pid), actual)
        if not safe or pid in blocked:
            continue
        try:
            os.kill(pid, sig)
            sent.append(pid)
        except ProcessLookupError:
            pass
        except PermissionError as exc:
            errors.append(f"pid {pid}: {exc}")
    return sent, errors


def _wait_owned_exit(directory, timeout):
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        try:
            remaining = verified_owned_processes(directory)
        except (OSError, subprocess.TimeoutExpired, ControlError):
            remaining = {}
        if not remaining or time.monotonic() >= deadline:
            return remaining
        time.sleep(0.1)


def _cancel_report(directory, reason):
    """Record an externally forced cancellation without inventing artifacts."""
    directory = Path(directory)
    report = read(directory / "report.json")
    launch = read(directory / "launch.json")
    if report.get("run_id") != directory.name:
        target = launch.get("target")
        platforms = ["ios", "android"] if target == "both" else ([target] if target in ("ios", "android") else [])
        report = {"run_id": directory.name, "target": target, "started_at": launch.get("started_at"),
                  "platforms": {name: {"status": "skipped"} for name in platforms}}
    report["status"] = "cancelled"
    report["phase"] = "forced_stop"
    report["active_platform"] = None
    report["error"] = reason
    report["finished_at"] = timestamp()
    for details in report.get("platforms", {}).values():
        if not isinstance(details, dict):
            continue
        if details.get("status") in ("checking", "building", "validating", "saving", "running"):
            details["status"] = "cancelled"
        elif details.get("status") in ("pending", "checks_passed"):
            details["status"] = "skipped"
    write(directory / "report.json", report)
    return report


def external_force_stop(state_dir, directory, emit=print, term_wait=2.0, kill_wait=5.0):
    """Escalate one verified run when its Python worker cannot finish cleanup."""
    directory = Path(directory)
    outcome = {"run_id": directory.name, "mode": "external_force", "term_pids": [],
               "kill_pids": [], "remaining_pids": [], "errors": [], "finished_at": None}
    try:
        term, errors = signal_verified_processes(directory, signal.SIGTERM)
        outcome["term_pids"] = term
        outcome["errors"].extend(errors)
    except (OSError, subprocess.TimeoutExpired, ControlError) as exc:
        outcome["errors"].append(str(exc))
    remaining = _wait_owned_exit(directory, term_wait)
    if remaining:
        try:
            killed, errors = signal_verified_processes(directory, signal.SIGKILL)
            outcome["kill_pids"] = killed
            outcome["errors"].extend(errors)
        except (OSError, subprocess.TimeoutExpired, ControlError) as exc:
            outcome["errors"].append(str(exc))
        remaining = _wait_owned_exit(directory, kill_wait)
    outcome["remaining_pids"] = sorted(remaining)
    lock_deadline = time.monotonic() + 3.0
    while not outcome["remaining_pids"] and not _lock_released(state_dir) and time.monotonic() < lock_deadline:
        time.sleep(0.1)
    if not outcome["remaining_pids"] and _lock_released(state_dir):
        if not _finished(directory):
            reason = ("ユーザーの強制停止により中断しました。workerが安全な終了処理を完了できなかったため、"
                      "停止クライアントが終了を記録しました")
            _cancel_report(directory, reason)
            write(directory / "completion.json", {"run_id": directory.name, "status": "cancelled",
                  "exit_code": 130, "forced": True, "finished_at": timestamp()})
        outcome["finished_at"] = timestamp()
        write(directory / "stop-result.json", outcome)
        emit("[強制停止] 対象runのworkerと記録済み子プロセスを終了しました。")
        emit("[強制停止] 安全な後始末を完了できなかった可能性があるため、runログと一時作業領域は残しています。")
        return True, outcome
    outcome["finished_at"] = timestamp()
    write(directory / "stop-result.json", outcome)
    return False, outcome


class ProcessTree:
    """Track one freshly launched, session-isolated command and descendants.

    Previously running/shared daemons are never selected. A process which
    daemonizes and re-parents BEFORE a snapshot cannot reliably be attributed;
    no broad name-based kill is used as a fallback.
    """
    def __init__(self, proc, directory, interval=0.5):
        self.proc = proc
        self.directory = Path(directory)
        self.record = self.directory / ("children-" + uuid.uuid4().hex[:12] + ".json")
        self.interval = interval
        self.known = {}
        self.mutex = threading.RLock()
        self.done = threading.Event()
        self.last_error = None
        self.thread = None
        self.capture()
        self.thread = threading.Thread(target=self._monitor, daemon=True)
        self.thread.start()

    def capture(self):
        table = process_table()
        with self.mutex:
            root = table.get(self.proc.pid)
            if not self.known and self.proc.poll() is None and root and root["uid"] == os.getuid():
                # Popen still owns this child, so it cannot have been PID-reused.
                self.known[root["pid"]] = root
            live = {pid for pid, value in self.known.items() if same_process(value, table.get(pid))}
            # The original group is safe only while an observed member anchors it.
            group_anchor = any(table[pid]["pgid"] == self.proc.pid for pid in live)
            while True:
                added = False
                for pid, value in table.items():
                    if pid in live or pid <= 1 or pid == os.getpid() or value["uid"] != os.getuid() or value["state"].startswith("Z"):
                        continue
                    if value["ppid"] in live or (group_anchor and value["pgid"] == self.proc.pid):
                        self.known[pid] = value
                        live.add(pid)
                        added = True
                if not added:
                    break
            write(self.record, {"run_id": self.directory.name, "root_pid": self.proc.pid,
                                "processes": list(self.known.values()), "updated_at": timestamp()})
            self.last_error = None
            return {pid: table[pid] for pid in live}

    def _monitor(self):
        while not self.done.wait(self.interval):
            try:
                self.capture()
            except (OSError, ValueError, subprocess.TimeoutExpired, ControlError) as exc:
                self.last_error = str(exc)

    def freeze(self):
        self.done.set()
        if self.thread:
            self.thread.join(timeout=4)

    def _signal(self, sig):
        live = self.capture()
        sent = []
        # Re-check birth/UID immediately before each signal, not only at discovery.
        for pid, saved in sorted(live.items(), reverse=True):
            actual = process_table().get(pid)
            if same_process(saved, actual) and pid not in (1, os.getpid()):
                try:
                    os.kill(pid, sig)
                    sent.append(pid)
                except ProcessLookupError:
                    pass
        return sent

    def stop(self, force=lambda: False, grace=8.0, kill_wait=5.0):
        self.freeze()
        errors = []
        try:
            self._signal(signal.SIGTERM)
            deadline = time.monotonic() + grace
            while self.capture():
                if force() or time.monotonic() >= deadline:
                    break
                time.sleep(0.1)
            if self.capture():
                self._signal(signal.SIGKILL)
                deadline = time.monotonic() + kill_wait
                while self.capture() and time.monotonic() < deadline:
                    time.sleep(0.1)
            remaining = list(self.capture())
        except (OSError, ValueError, subprocess.TimeoutExpired, ControlError) as exc:
            # We can always terminate our still-unreaped direct Popen child.
            errors.append(str(exc))
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
            remaining = [self.proc.pid] if self.proc.poll() is None else []
        try:
            self.proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            if self.proc.pid not in remaining:
                remaining.append(self.proc.pid)
        result = {"remaining_pids": remaining, "errors": errors}
        write(self.record.with_suffix(".stopped.json"), {"run_id": self.directory.name, **result})
        return result


class RequestMonitor:
    """Only the owning worker turns its own request into a local SIGTERM."""
    def __init__(self, directory, notify, interval=0.1):
        self.directory = Path(directory)
        self.notify = notify
        self.interval = interval
        self.done = threading.Event()
        self.notified = False
        self.thread = threading.Thread(target=self._watch, daemon=True)

    def start(self):
        self.thread.start()

    def _watch(self):
        while not self.done.wait(self.interval):
            if requested(self.directory) and not self.notified:
                self.notified = True
                self.notify()

    def close(self):
        self.done.set()
        self.thread.join(timeout=1)


def _finished(directory):
    done = read(directory / "completion.json")
    if done.get("run_id") == directory.name and done.get("status") in FINISHED:
        return done
    return {}


def _live_record(directory):
    worker = read(directory / "worker.json")
    launch = read(directory / "launch.json")
    if worker.get("run_id") == directory.name:
        saved = worker.get("identity")
        if saved:
            try:
                return same_process(saved, process_table().get(worker.get("pid")))
            except (OSError, subprocess.TimeoutExpired, ControlError):
                return False
        return pid_alive(worker.get("pid"))
    if launch.get("run_id") == directory.name:
        return pid_alive(launch.get("pid"))
    return False


def choose_run(state_dir, rid=None):
    state_dir = Path(state_dir)
    if rid:
        directory = directory_for(state_dir, rid)
        if not directory.is_dir():
            raise ControlError("指定runの実行履歴がありません")
        return directory
    # Active worker has priority over another start rejected by the build lock.
    for filename in ("active.json", "latest.json", "latest-start.json"):
        data = read(state_dir / filename)
        if not data.get("run_id"):
            continue
        directory = directory_for(state_dir, data["run_id"])
        if _finished(directory):
            continue
        if _live_record(directory):
            return directory
        if filename == "active.json" and read(directory / "worker.json"):
            raise ControlError("前回runのworkerが終了し、停止完了記録がありません。status / logsを確認してください。別プロセスへ信号は送りません")
    return None


def _lock_released(state_dir):
    try:
        with (Path(state_dir) / "build.lock").open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
    except (OSError, BlockingIOError):
        return False


def _force_candidate(state_dir, rid=None):
    """Select a stale/unresponsive run only from immutable private records."""
    state_dir = Path(state_dir)
    candidates = []
    if rid:
        candidates.append(directory_for(state_dir, rid))
    else:
        for filename in ("active.json", "latest.json", "latest-start.json"):
            data = read(state_dir / filename)
            if data.get("run_id"):
                try:
                    candidates.append(directory_for(state_dir, data["run_id"]))
                except ControlError:
                    continue
    seen = set()
    for directory in candidates:
        if directory in seen or not directory.is_dir() or _finished(directory):
            continue
        seen.add(directory)
        ctl = read(directory / "control.json")
        if (ctl.get("run_id") != directory.name
                or not re.fullmatch(r"[0-9a-f]{32}", str(ctl.get("token", "")))):
            continue
        try:
            owned = verified_owned_processes(directory)
        except (OSError, subprocess.TimeoutExpired, ControlError):
            owned = {}
        if owned or not _lock_released(state_dir) or rid:
            return directory
    return None


def _lingering_candidate(state_dir, rid=None):
    """Select a completed/latest run only when exact recorded processes still live.

    This covers the case where the Python worker already wrote completion but an
    EAS/Xcode/Gradle descendant survived cleanup. Exact PID/UID/start-time
    verification prevents a later unrelated process from being selected.
    """
    state_dir = Path(state_dir)
    candidates = []
    if rid:
        candidates.append(directory_for(state_dir, rid))
    else:
        for filename in ("active.json", "latest.json", "latest-start.json"):
            data = read(state_dir / filename)
            if data.get("run_id"):
                try:
                    candidates.append(directory_for(state_dir, data["run_id"]))
                except ControlError:
                    continue
    seen = set()
    for directory in candidates:
        if directory in seen or not directory.is_dir():
            continue
        seen.add(directory)
        ctl = read(directory / "control.json")
        if (ctl.get("run_id") != directory.name
                or not re.fullmatch(r"[0-9a-f]{32}", str(ctl.get("token", "")))):
            continue
        try:
            if verified_owned_processes(directory):
                return directory
        except (OSError, subprocess.TimeoutExpired, ControlError):
            continue
    return None


def stop(state_dir, rid=None, force=False, timeout=60.0, emit=print):
    """Stop exactly one run and verify completion.

    Normal stop first asks the worker to clean up, then automatically escalates
    if the run is still alive. --force uses a shorter grace period. Escalation
    targets only exact PID/UID/start-time identities recorded by that run. If
    SIGKILL is required, private temporary files and logs are deliberately
    retained for inspection.
    """
    if not 0 < timeout <= 600:
        raise ControlError("timeoutは0より大きく600以下で指定してください")
    selection_error = None
    try:
        directory = choose_run(state_dir, rid)
    except ControlError as exc:
        selection_error = exc
        # A stale worker record must not make the stop command useless. The
        # fallback still requires immutable control data plus exact process
        # identities / the tool's own build lock before any signal is sent.
        directory = _force_candidate(state_dir, rid)
        if directory is None:
            directory = _lingering_candidate(state_dir, rid)
        if directory is None:
            raise
    if directory is None and force:
        directory = _force_candidate(state_dir, rid)
    if directory is None:
        directory = _lingering_candidate(state_dir, rid)
    if directory is None:
        emit("実行中の自動ビルドはありません。ファイルは変更していません。")
        return 0
    done = _finished(directory)
    if done:
        try:
            lingering = verified_owned_processes(directory)
        except (OSError, subprocess.TimeoutExpired, ControlError):
            lingering = {}
        if not lingering:
            details = read(directory / "stop-result.json")
            if details.get("remaining_pids") or details.get("errors"):
                emit("対象runは終了済みです。過去の停止警告はありますが、現在このrunに属する生存プロセスは確認されません。")
            else:
                emit("このrunは既に終了しています: " + done["status"])
            return 0
        emit("対象runの本体は終了済みですが、記録済みのビルド子プロセスが残っています。安全照合して終了します。")
        ok, outcome = external_force_stop(state_dir, directory, emit=emit, term_wait=1.0, kill_wait=min(5.0, timeout))
        if ok:
            emit("停止完了: cancelled。完了済みIPA/AABとログは残しています。")
            return 0
        if outcome.get("remaining_pids"):
            emit("終了を確認できないPID: " + ", ".join(map(str, outcome["remaining_pids"])))
        if outcome.get("errors"):
            emit("確認エラー: " + " / ".join(outcome["errors"]))
        return 1
    ctl = read(directory / "control.json")
    if ctl.get("protocol") != 1 or ctl.get("run_id") != directory.name or not re.fullmatch(r"[0-9a-f]{32}", str(ctl.get("token", ""))):
        raise ControlError("このrunは停止制御に対応していません。対象runのログを確認してください")
    live = _live_record(directory)
    if not live:
        try:
            lingering = verified_owned_processes(directory)
        except (OSError, subprocess.TimeoutExpired, ControlError):
            lingering = {}
        if not lingering and not (force and rid):
            raise ControlError("workerまたはこのrunに属する生存プロセスを確認できません。status / logsを確認してください")
        # Explicit --force --run-id is also the recovery path for a stale run
        # record. It may clear the run state, but exact identity checks still
        # prevent signalling a PID that has been reused by another process.
    # Two simultaneous stop clients cannot downgrade an existing force request.
    with (directory / "stop-request.lock").open("a+") as lock:
        os.chmod(directory / "stop-request.lock", 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = requested(directory)
        req = {"run_id": directory.name, "token": ctl["token"], "requested_at": previous.get("requested_at", timestamp()),
               "force": bool(force or previous.get("force"))}
        write(directory / "stop-request.json", req)
    if req["force"]:
        emit("停止要求: " + directory.name + "（短い猶予後、このrunだけを安全照合して強制終了）")
    else:
        emit("停止要求: " + directory.name + "（通常終了を待ち、止まらなければこのrunだけを自動強制終了）")
    emit("終了処理と停止完了を確認しています。元ソース・既存成果物は削除しません。")
    started = time.monotonic()
    deadline = started + timeout
    grace = (min(0.75, max(0.15, timeout * 0.10)) if req["force"]
             else min(3.0, max(0.5, timeout * 0.50)))
    force_at = started + grace
    escalated = False
    while True:
        done = _finished(directory)
        if done and (_lock_released(state_dir) or not _live_record(directory)):
            try:
                live_owned = verified_owned_processes(directory)
            except (OSError, subprocess.TimeoutExpired, ControlError):
                live_owned = {}
            details = read(directory / "stop-result.json")
            if not live_owned:
                if details.get("remaining_pids") or details.get("errors"):
                    emit("停止処理中に警告はありましたが、現在このrunに属する生存プロセスは確認されません。")
                if done["status"] == "cancelled":
                    emit("停止完了: cancelled。完了済みIPA/AABとログは残しています。")
                else:
                    emit("対象runは終了しました: " + done["status"] + "（停止要求と完了が前後した場合を含みます）")
                return 0
            # Worker completion can race ahead of a stubborn xcodebuild/Gradle
            # descendant. Do not return while an exact recorded process remains.
            force_at = min(force_at, time.monotonic())
        now = time.monotonic()
        if not escalated and now >= force_at:
            escalated = True
            emit("[強制停止] 通常終了を確認できないため、run記録のPID・ユーザー・開始時刻を照合して終了します。")
            ok, outcome = external_force_stop(
                state_dir, directory, emit=emit,
                term_wait=min(2.0, max(0.2, deadline - now)),
                kill_wait=min(5.0, max(0.2, deadline - now)),
            )
            if ok:
                emit("停止完了: cancelled。完了済みIPA/AABとログは残しています。")
                return 0
            if outcome.get("remaining_pids"):
                emit("[強制停止] 終了を確認できないPID: " + ", ".join(map(str, outcome["remaining_pids"])))
            if outcome.get("errors"):
                emit("[強制停止] 確認エラー: " + " / ".join(outcome["errors"]))
        if now >= deadline:
            emit("停止要求は保存しましたが、停止完了をまだ確認できません。status / logs を確認してください。")
            emit("同じrunを再確認: ~/bin/animemaps-build stop --run-id " + directory.name + " --force")
            if selection_error:
                emit("開始時の状態確認: " + str(selection_error))
            return 1
        time.sleep(0.2)
