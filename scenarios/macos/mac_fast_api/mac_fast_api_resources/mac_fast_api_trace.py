# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Bounded, external macOS diagnostics; never imports or instruments the workload."""
import argparse
from collections import Counter
from contextlib import contextmanager
import csv
from datetime import datetime, timedelta, timezone
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import re
import signal
import subprocess
import sys
import threading
import time


INTERVAL = 0.5
MAX_SECONDS = 7200
MAX_FILE_BYTES = 32 * 1024 * 1024
CATEGORIES = ("uv_build", "build_python", "pytest_ctrl", "xdist_workers", "test_subprocs", "security", "other")
SECURITY = re.compile(r"wdavdaemon|xprotect|mrt|mds_stores|endpointsecurity|syspolicyd|trustd", re.I)
PS = ["/bin/ps", "-axo", "pid=,ppid=,pcpu=,time=,rss=,state=,command="]


def stamp():
    return {"monotonic": time.monotonic(), "utc": datetime.now(timezone.utc).isoformat()}


def save_json(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def load_json(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def log(directory, message):
    with (directory / "trace.log").open("a", encoding="utf-8") as output:
        output.write(f"{stamp()['utc']} {message}\n")


@contextmanager
def locked(directory):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".control.lock").open("a+b") as handle:
        handle.seek(0, 2)
        if not handle.tell():
            handle.write(b"0")
            handle.flush()
        deadline = time.monotonic() + 30
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except (BlockingIOError, PermissionError):
                if time.monotonic() >= deadline:
                    raise TimeoutError("trace controller lock timed out")
                time.sleep(0.05)
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def state(directory, value=None):
    path = directory / "trace_state.txt"
    if value is not None:
        path.write_text(value + "\n", encoding="utf-8")
    return path.read_text(encoding="utf-8").strip() if path.exists() else ""


def run(command, **kwargs):
    return subprocess.run(command, capture_output=True, text=True, timeout=10, **kwargs)


def identity(pid):
    result = run(["/bin/ps", "-p", str(pid), "-o", "lstart=,command="], env={**os.environ, "LC_ALL": "C"})
    return " ".join(result.stdout.split()) if result.returncode == 0 else ""


def signal_owned(entry, sig, sudo=None):
    """Never signal a reused PID or a process not recorded by this controller."""
    pid = entry["pid"]
    if not entry.get("identity") or identity(pid) != entry["identity"]:
        return False
    try:
        os.kill(pid, sig)
    except ProcessLookupError:
        return False
    except PermissionError:
        if not sudo:
            raise
        command, env = sudo
        result = run(command + ["/bin/kill", "-" + signal.Signals(sig).name[3:], str(pid)], env=env)
        if result.returncode:
            raise RuntimeError(f"owned PID {pid} signal failed: {result.stderr.strip()[:1024]}")
    return True


def cpu_seconds(value):
    days, clock = value.split("-", 1) if "-" in value else ("0", value)
    pieces = clock.split(":")
    if len(pieces) not in (2, 3):
        raise ValueError(f"invalid BSD ps CPU time: {value!r}")
    total = 0.0
    for piece in pieces:
        total = total * 60 + float(piece)
    return int(days) * 86400 + total


def parse_ps(text):
    records = {}
    for line in text.splitlines():
        fields = line.split(None, 6)
        if not fields:
            continue
        if len(fields) != 7:
            raise ValueError(f"unrecognized ps row: {line[:160]}")
        pid, ppid, pcpu, cputime, rss, status, command = fields
        records[int(pid)] = dict(pid=int(pid), ppid=int(ppid), pcpu=float(pcpu),
                                 cpu=cpu_seconds(cputime), rss=int(rss), state=status, command=command)
    return records


def descendants(records, roots):
    found = set(roots)
    while True:
        more = {pid for pid, row in records.items() if row["ppid"] in found}
        if more <= found:
            return found
        found.update(more)


def category(command, workload=False, phase=""):
    lower = command.lower()
    if SECURITY.search(Path(command.split()[0]).name if command.split() else ""):
        return "security"
    if not workload:
        return "other"
    if re.search(r"(?:^|[/\s])uv\s+build(?:\s|$)", lower):
        return "uv_build"
    if "-m pytest" in lower:
        return "pytest_ctrl"
    if "exec(eval(sys.stdin.readline()))" in lower:
        return "xdist_workers"
    if "builds-v0" in lower or (phase == "build" and "python" in lower):
        return "build_python"
    return "test_subprocs" if phase == "test" else "other"


def file_stats(path):
    try:
        info = path.stat()
        return {"size": info.st_size, "mtime_ns": info.st_mtime_ns}
    except FileNotFoundError:
        return {"size": 0, "mtime_ns": 0}


def coverage_stats(checkout, directory):
    coverage = checkout / "coverage"
    shards = sum(1 for path in coverage.glob(".coverage.*") if path.is_file())
    main = file_stats(coverage / ".coverage")
    testlog = file_stats(directory / "mac_fast_api_test.log")
    return dict(coverage_shards=shards, coverage_size=main["size"], coverage_mtime_ns=main["mtime_ns"],
                test_log_size=testlog["size"], test_log_mtime_ns=testlog["mtime_ns"])


def path_bucket(path):
    lower = path.lower()
    leaf = lower.rsplit("/", 1)[-1]
    if leaf == ".coverage":
        return ".coverage"
    if leaf.startswith(".coverage."):
        return ".coverage.<shard>"
    if leaf == "mac_fast_api_test.log":
        return "mac_fast_api_test.log"
    if "/uv/" in lower or "/uv-cache/" in lower or "/builds-v0/" in lower:
        return "uv/cache"
    for needle, bucket in (("/site-packages/", "site-packages"), ("/fastapi/tests/", "fastapi/tests"),
                           ("/fastapi/docs_src/", "fastapi/docs_src"), ("/fastapi/fastapi/", "fastapi/fastapi")):
        if needle in lower:
            return bucket
    if "pytest-of-" in lower or "/pytest-" in lower:
        return "tmp/pytest"
    return "other"


FS_LINE = re.compile(r"^\s*(\d{2}:\d{2}:\d{2}(?:\.\d+)?)\s+(\S+)\s+(.*?)\s+"
                     r"(\d+\.\d+)\s+(?:W\s+)?(\S+)\s*$")


def parse_fs_usage(line):
    match = FS_LINE.match(line)
    if not match:
        return None
    clock, syscall, body, duration, process = match.groups()
    # fs_usage's numeric suffix is a THREAD ID, not a process ID.
    name = re.sub(r"\.\d+$", "", process)
    path_at = body.find("/")
    path = body[path_at:].strip() if path_at >= 0 else ""
    call = syscall.lower()
    group = ("unlink" if any(word in call for word in ("unlink", "remove", "rmdir")) else
             "write" if any(word in call for word in ("write", "pwrite", "wrdata", "fsync", "truncate")) else
             "read" if any(word in call for word in ("read", "pread", "rddata", "pagein")) else
             "open" if "open" in call else "metadata")
    return dict(clock=clock, syscall=group, process=name, path=path, bucket=path_bucket(path),
                duration=float(duration))


def fs_event_time(clock, received=None):
    received = received or datetime.now().astimezone()
    hours, minutes, seconds = clock.split(":")
    whole, _, fraction = seconds.partition(".")
    event = received.replace(hour=int(hours), minute=int(minutes), second=int(whole),
                             microsecond=int((fraction + "000000")[:6]))
    if event - received > timedelta(hours=12):
        event -= timedelta(days=1)
    elif received - event > timedelta(hours=12):
        event += timedelta(days=1)
    return event.astimezone(timezone.utc)


class FileIO:
    def __init__(self, directory, classify):
        self.directory, self.classify = directory, classify
        self.totals, self.paths, self.current = Counter(), Counter(), Counter()
        self.boundaries = {}
        self.second = None
        self.lines = self.unparsed = self.dropped_paths = 0
        self.capped = False
        self.lock = threading.Lock()
        self.output = (directory / "fs_usage_by_second.csv").open("w", newline="", encoding="utf-8")
        self.writer = csv.writer(self.output)
        self.writer.writerow(["event_utc_second", "process_category", "syscall_group", "path_bucket", "count"])

    def consume(self, line):
        with self.lock:
            self.lines += 1
            event = parse_fs_usage(line)
            if not event:
                self.unparsed += 1
                return
            event_time = fs_event_time(event["clock"])
            second = event_time.isoformat(timespec="seconds")
            if second != self.second:
                self.flush()
                self.second = second
            key = (self.classify(event["process"]), event["syscall"], event["bucket"])
            self.current[key] += 1
            self.totals[key] += 1
            path = event["path"][:512]
            if path in self.paths or len(self.paths) < 2048:
                self.paths[path] += 1
            else:
                self.dropped_paths += 1
            if event["bucket"] in (".coverage", ".coverage.<shard>", "mac_fast_api_test.log"):
                boundary = self.boundaries.setdefault(event["bucket"] + ":" + event["syscall"], {})
                observed = dict(stamp(), event_clock=event["clock"], event_utc=event_time.isoformat())
                boundary.setdefault("first", observed)
                boundary["last"] = observed

    def flush(self):
        if self.output.tell() < MAX_FILE_BYTES:
            for key, count in sorted(self.current.items()):
                self.writer.writerow([self.second, *key, count])
            self.output.flush()
        else:
            self.capped = True
        self.current.clear()

    def close(self):
        with self.lock:
            if self.output.closed:
                return
            self.flush()
            self.output.close()
            save_json(self.directory / "fs_usage_summary.json", {
                "lines": self.lines, "unparsed_lines": self.unparsed, "csv_capped": self.capped,
                "counts": [{"category": key[0], "syscall_group": key[1], "path_bucket": key[2], "count": count}
                           for key, count in self.totals.items()],
                "top_paths": self.paths.most_common(100), "untracked_path_events": self.dropped_paths,
                "file_boundaries": self.boundaries,
                "attribution": "Name-based, matched to live ps names only if unambiguous. fs_usage suffixes are thread IDs.",
                "seconds": "Event local clock mapped to nearest calendar day and converted to UTC; sum repeated second/key rows.",
            })


def sudo_command(askpass):
    env = os.environ.copy()
    env["LC_ALL"] = "C"
    passwordless = run(["/usr/bin/sudo", "-n", "/usr/bin/true"], env=env)
    if passwordless.returncode == 0:
        return (["/usr/bin/sudo", "-n"], env), ""
    if askpass and Path(askpass).is_file() and os.access(askpass, os.X_OK):
        env["SUDO_ASKPASS"] = askpass
        result = run(["/usr/bin/sudo", "-A", "/usr/bin/true"], env=env)
        if result.returncode == 0:
            return (["/usr/bin/sudo", "-A"], env), ""
        return None, f"sudo -A exited {result.returncode}: {result.stderr.strip()[:1024]}"
    return None, f"sudo -n exited {passwordless.returncode}: {passwordless.stderr.strip()[:1024]}; no executable askpass"


def metadata(config):
    data = {"captured": stamp(), "uname": list(platform.uname()), "python": sys.version.split()[0], "versions": {}}
    for package in ("pytest", "coverage", "pytest-xdist"):
        try:
            data["versions"][package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            data["versions"][package] = "not installed in monitor interpreter"
    commands = {"sw_vers": ["/usr/bin/sw_vers"], "uv": [config["uv"], "--version"]}
    for key in ("hw.ncpu", "hw.physicalcpu", "hw.logicalcpu", "hw.memsize", "machdep.cpu.brand_string"):
        commands[key] = ["/usr/sbin/sysctl", "-n", key]
    for name, command in commands.items():
        try:
            result = run(command)
            data[name] = {"exit_code": result.returncode, "output": result.stdout.strip()[:2048],
                          "error": result.stderr.strip()[:1024]}
        except (OSError, subprocess.SubprocessError) as error:
            data[name] = {"error": str(error)}
    return data


class Monitor:
    def __init__(self, directory, config):
        self.directory, self.config = directory, config
        self.stop = threading.Event()
        self.tools, self.owned, self.seen, self.previous = [], {}, {}, {}
        self.current_seen = {}
        self.names, self.sampled = {}, set()
        self.sudo = None
        self.errors = []
        self.summary = {"started": stamp(), "samples": {}, "fs_usage": {}, "observations": [],
                        "timeline_units": {"interval_target_seconds": INTERVAL, "cpu": "interval CPU seconds",
                                           "pcpu": "ps cumulative CPU percent", "rss": "KiB"},
                        "limits": {"duration_seconds": MAX_SECONDS, "csv_and_sample_bytes": MAX_FILE_BYTES,
                                   "process_history": 10000, "distinct_file_paths": 2048},
                        "limitations": [
                            "External observations are not exact build substeps or pytest T1-T5 boundaries.",
                            "2 Hz snapshots miss short processes. First observations have no CPU delta.",
                            "Log observations may be delayed by buffering; cumulative ps %CPU is a fallback, not interval CPU.",
                            "Sampling and fs_usage perturb the traced loop; compare with untraced later loops.",
                            "Native sample targets are limited to uv, controller and first two workers, up to 600 seconds each.",
                        ]}
        self.fileio = FileIO(directory, self.fs_category)
        self.log_offset = 0
        self.log_tail = b""

    def fs_category(self, name):
        if SECURITY.search(name):
            return "security"
        categories = self.names.get(name.lower(), set())
        return next(iter(categories)) if len(categories) == 1 else "other"

    def persist_children(self):
        save_json(self.directory / "children.json", list(self.owned.values()))

    def register(self, pid, purpose):
        fingerprint = identity(pid)
        if fingerprint:
            self.owned[pid] = {"pid": pid, "identity": fingerprint, "purpose": purpose}
            self.persist_children()

    def launch(self, name, command, report=None, privileged=False):
        env = os.environ.copy()
        env["LC_ALL"] = "C"
        if privileged:
            prefix, env = self.sudo
            command = prefix + command
        proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                                stdin=subprocess.DEVNULL)
        tool = dict(name=name, process=proc, report=report, errors="", output="", threads=[], privileged=privileged,
                    command=command, status="running")
        self.tools.append(tool)
        self.register(proc.pid, name)
        for stream, field in ((proc.stdout, "output"), (proc.stderr, "errors")):
            def read(pipe=stream, label=field, entry=tool):
                try:
                    while True:
                        chunk = pipe.readline(16384)
                        if not chunk:
                            break
                        text = chunk.decode("utf-8", errors="replace")
                        if entry["name"] == "fs_usage" and label == "output":
                            self.fileio.consume(text)
                        else:
                            entry[label] = (entry[label] + text)[-16384:]
                except (OSError, ValueError) as error:
                    entry["reader_error"] = str(error)
                finally:
                    pipe.close()
            thread = threading.Thread(target=read, daemon=True)
            thread.start()
            tool["threads"].append(thread)
        return tool

    def start_fileio(self):
        try:
            self.sudo, error = sudo_command(self.config["askpass"])
            if not self.sudo:
                raise RuntimeError(error)
            self.launch("fs_usage", ["/usr/bin/fs_usage", "-e", "-w", "-f", "filesys", str(os.getpid())], privileged=True)
            self.summary["fs_usage"] = {"status": "running"}
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            self.summary["fs_usage"] = {"status": "unavailable", "error": str(error)}
            log(self.directory, f"WARNING FileIO unavailable: {error}")

    def sample(self, row, kind):
        name = {"uv_build": "uv_build", "pytest_ctrl": "pytest_ctrl"}.get(kind)
        if kind == "xdist_workers":
            workers = [key for key in self.summary["samples"] if key.startswith("worker_")]
            if len(workers) < 2 and row["pid"] not in self.sampled:
                name = f"worker_{len(workers) + 1}"
        if not name or name in self.summary["samples"]:
            return
        self.sampled.add(row["pid"])
        report = self.directory / f"{name}.sample.txt"
        report.touch(mode=0o600)
        record = {"target_pid": row["pid"], "target_identity": identity(row["pid"]), "status": "starting"}
        self.summary["samples"][name] = record
        try:
            self.launch(name, ["/usr/bin/sample", str(row["pid"]), "600", "10", "-mayDie", "-file", str(report)], report)
            record["status"] = "running"
        except OSError as error:
            record.update(status="unavailable", error=str(error))
            log(self.directory, f"WARNING sample {name} unavailable: {error}")

    def sample_retries(self):
        for tool in list(self.tools):
            if tool["name"] == "fs_usage" or tool.get("retried") or tool["privileged"]:
                continue
            result = tool["process"].poll()
            if result is None or result == 0 or file_stats(tool["report"])["size"]:
                continue
            tool["retried"] = True
            record = self.summary["samples"][tool["name"]]
            if self.sudo and record["target_identity"] and identity(record["target_pid"]) == record["target_identity"]:
                tool["status"] = "direct_failed_retrying_sudo"
                try:
                    self.launch(tool["name"], ["/usr/bin/sample", str(record["target_pid"]), "600", "10",
                                              "-mayDie", "-file", str(tool["report"])], tool["report"], True)
                except OSError as error:
                    record.update(status="unavailable", error=str(error))

    def observe_log(self):
        path = self.directory / "mac_fast_api_test.log"
        if not path.exists():
            return
        with path.open("rb") as stream:
            stream.seek(self.log_offset)
            chunk = stream.read(65536)
            self.log_offset = stream.tell()
        lines = (self.log_tail + chunk).split(b"\n")
        self.log_tail = lines.pop()[-4096:]
        for line in lines:
            text = line.decode("utf-8", errors="replace")
            if len(self.summary["observations"]) < 200 and re.search(
                    r"created:|collecting|collected |workers \[|coverage:|coverage report|=+ .* (passed|failed)", text, re.I):
                self.summary["observations"].append(dict(stamp(), source="test_log", text=text[:512]))

    def tick(self, records, writer):
        phase = load_json(self.directory / "phase_markers.json", {}).get("current_phase", "")
        owned_tree = descendants(records, {os.getpid()})
        for tool in self.tools:
            if tool["process"].poll() is not None:
                continue
            tree = descendants(records, {tool["process"].pid})
            for pid in tree:
                prior = self.previous.get(pid)
                if pid in records and (pid not in self.owned or not prior or
                                       prior["command"] != records[pid]["command"] or records[pid]["cpu"] < prior["cpu"]):
                    self.register(pid, tool["name"])
        scope = descendants(records, {self.config["runner_pid"]}) - owned_tree - {self.config["runner_pid"]}
        totals = {kind: dict(count=0, cpu=0.0, pcpu=0.0, rss=0) for kind in CATEGORIES}
        active = 0
        names = {}
        for pid, row in records.items():
            if pid in owned_tree:
                continue
            kind = category(row["command"], pid in scope, phase)
            prior = self.previous.get(pid)
            delta = max(0.0, row["cpu"] - prior["cpu"]) if prior and prior["command"] == row["command"] else 0.0
            totals[kind]["count"] += 1
            totals[kind]["cpu"] += delta
            totals[kind]["pcpu"] += row["pcpu"]
            totals[kind]["rss"] += row["rss"]
            active += int(kind == "xdist_workers" and (delta >= 0.025 or row["pcpu"] >= 5.0))
            executable = Path(row["command"].split()[0]).name.lower() if row["command"].split() else ""
            names.setdefault(executable, set()).add(kind)
            if kind != "other" or pid in scope:
                key = self.current_seen.get(pid)
                if not prior or prior["command"] != row["command"] or row["cpu"] < prior["cpu"]:
                    key = None
                if key is None and len(self.seen) < 10000:
                    key = f"{pid}:{time.monotonic()}"
                    self.current_seen[pid] = key
                    self.seen[key] = dict(pid=pid, ppid=row["ppid"], category=kind, command=row["command"][:512],
                                          first=stamp(), cpu_observed=0.0)
                elif key is None:
                    self.summary["process_history_capped"] = True
                if key in self.seen:
                    self.seen[key].update(last=stamp())
                    self.seen[key]["cpu_observed"] += delta
            if pid in scope:
                self.sample(row, kind)
        self.names = names
        self.previous = records
        self.current_seen = {pid: key for pid, key in self.current_seen.items() if pid in records}
        values = stamp()
        values.update(phase=phase, active_workers=active, alive_subprocesses=totals["test_subprocs"]["count"])
        values.update(coverage_stats(Path(self.config["checkout"]), self.directory))
        for kind, total in totals.items():
            values.update({f"{kind}_{field}": round(number, 6) for field, number in total.items()})
        writer.writerow(values)
        self.observe_log()
        self.sample_retries()

    def finish_tools(self):
        for tool in self.tools:
            if tool["name"] == "fs_usage" and tool["process"].poll() is not None:
                tool["early_exit"] = True
        for entry in reversed(list(self.owned.values())):
            sig = signal.SIGTERM if entry["purpose"] == "fs_usage" else signal.SIGINT
            try:
                signal_owned(entry, sig, self.sudo)
            except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                self.errors.append(f"signal PID {entry['pid']}: {error}")
        for tool in self.tools:
            try:
                tool["process"].wait(timeout=15)
            except subprocess.TimeoutExpired:
                for entry in reversed(list(self.owned.values())):
                    if entry["purpose"] == tool["name"]:
                        try:
                            signal_owned(entry, signal.SIGKILL, self.sudo)
                        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                            self.errors.append(f"kill PID {entry['pid']}: {error}")
                tool["process"].wait(timeout=5)
                tool["status"] = "killed_after_flush_timeout"
            for thread in tool["threads"]:
                thread.join(timeout=3)
                if thread.is_alive():
                    self.errors.append(f"{tool['name']} reader did not finish")
            result = dict(exit_code=tool["process"].returncode, stderr=tool["errors"], output=tool["output"],
                          status=tool["status"], privileged=tool["privileged"],
                          forced_termination=tool["status"] == "killed_after_flush_timeout")
            if tool.get("reader_error"):
                result["reader_error"] = tool["reader_error"]
            if tool["name"] == "fs_usage":
                result["status"] = "captured" if self.fileio.totals else "no_parsed_events"
                if tool.get("early_exit"):
                    result["status"] = "exited_before_stop"
                self.summary["fs_usage"] = result
            else:
                report = tool["report"]
                if report.exists() and report.stat().st_uid != os.getuid():
                    if self.sudo:
                        prefix, env = self.sudo
                        changed = run(prefix + ["/usr/sbin/chown", f"{os.getuid()}:{os.getgid()}", str(report)], env=env)
                        if changed.returncode:
                            self.errors.append(f"sample report permissions: {changed.stderr[:1024]}")
                if report.exists() and os.access(report, os.W_OK):
                    if report.stat().st_size > MAX_FILE_BYTES:
                        with report.open("r+b") as output:
                            output.truncate(MAX_FILE_BYTES)
                        result["truncated"] = True
                    report.chmod(0o644)
                result["status"] = "report_saved" if file_stats(report)["size"] else "no_report"
                self.summary["samples"][tool["name"]].setdefault("attempts", []).append(result)
                self.summary["samples"][tool["name"]]["status"] = result["status"]

    def execute(self):
        failed = None
        try:
            with locked(self.directory):
                if state(self.directory) != "Starting":
                    raise RuntimeError("trace startup was aborted")
            self.start_fileio()
            fields = ["monotonic", "utc", "phase", "active_workers", "alive_subprocesses",
                      *coverage_stats(Path(self.config["checkout"]), self.directory)]
            fields += [f"{kind}_{field}" for kind in CATEGORIES for field in ("count", "cpu", "pcpu", "rss")]
            with (self.directory / "process_timeline.csv").open("w", newline="", encoding="utf-8") as output:
                writer = csv.DictWriter(output, fieldnames=fields)
                writer.writeheader()
                with locked(self.directory):
                    if state(self.directory) != "Starting":
                        raise RuntimeError("trace startup was aborted")
                    save_json(self.directory / "trace_summary.json", {**self.summary, "status": "Recording"})
                    state(self.directory, "Recording")
                beginning = time.monotonic()
                next_tick = beginning
                while not self.stop.is_set():
                    if time.monotonic() - beginning > MAX_SECONDS or output.tell() >= MAX_FILE_BYTES:
                        raise RuntimeError("diagnostic duration/output limit reached")
                    result = run(PS, env={**os.environ, "LC_ALL": "C"})
                    if result.returncode:
                        raise RuntimeError(f"ps failed: {result.stderr[:1024]}")
                    records = parse_ps(result.stdout)
                    if self.config["runner_pid"] not in records:
                        raise RuntimeError("runner exited without stopping diagnostics")
                    expected = self.config.get("runner_command")
                    if expected and " ".join(records[self.config["runner_pid"]]["command"].split()) != expected:
                        raise RuntimeError("runner process identity changed")
                    self.tick(records, writer)
                    for tool in self.tools:
                        if tool["name"] == "fs_usage" and tool["process"].poll() is not None:
                            tool["early_exit"] = True
                    output.flush()
                    next_tick += INTERVAL
                    self.stop.wait(max(0, next_tick - time.monotonic()))
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            failed = str(error)
            self.errors.append(failed)
            log(self.directory, f" ERROR - Monitor: {error}")
        finally:
            try:
                self.finish_tools()
            except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                self.errors.append(f"collector shutdown: {error}")
            self.fileio.close()
            save_json(self.directory / "processes_seen.json", list(self.seen.values()))
            self.summary.update(stopped=stamp(), errors=self.errors,
                                phase_markers=load_json(self.directory / "phase_markers.json", {}),
                                status="Failed" if failed or self.errors else "Stopped")
            markers = {event["name"]: event["monotonic"]
                       for event in self.summary["phase_markers"].get("markers", [])}
            self.summary["phase_durations_seconds"] = {
                phase: markers[f"phase.run_{phase}.end"] - markers[f"phase.run_{phase}.start"]
                for phase in ("build", "test")
                if f"phase.run_{phase}.start" in markers and f"phase.run_{phase}.end" in markers}
            self.summary["evidence_guide"] = {
                "build_substeps": "uv/backend process lifetimes, file buckets, build log, uv native stacks",
                "T1_startup_spawn": "first controller/worker observations and worker counts",
                "T2_collection_barrier": "collection log observations and worker CPU; barrier is not explicitly instrumented",
                "T3_execution_subprocesses": "worker CPU deltas, test child lifetimes, test/docs file activity",
                "T4_coverage_report": "coverage shard/main-file events, controller-only CPU and report-log observations",
                "T5_exit_cleanup": "last worker observations, process counts and phase.run_test.end",
                "timing": "Marker durations include helper/logging gaps; use mac_fast_api_results.csv for benchmark timing",
            }
            for name in ("uv_build", "pytest_ctrl", "worker_1", "worker_2"):
                self.summary["samples"].setdefault(name, {"status": "not_observed"})
            if self.summary["fs_usage"].get("status") != "captured" or any(
                    value["status"] != "report_saved" or
                    any(attempt.get("forced_termination") or attempt.get("truncated")
                        for attempt in value.get("attempts", []))
                    for value in self.summary["samples"].values()):
                self.summary["collectors_partial"] = True
            save_json(self.directory / "trace_summary.json", self.summary)
            with locked(self.directory):
                state(self.directory, self.summary["status"])


def start(directory, config):
    with locked(directory):
        if state(directory):
            raise RuntimeError("refusing to reuse a trace directory or start after abort")
        runner_identity = identity(config["runner_pid"])
        if not runner_identity:
            raise RuntimeError("runner PID is no longer alive")
        config["runner_command"] = runner_identity.split(None, 5)[-1]
        state(directory, "Starting")
        save_json(directory / "config.json", config)
        save_json(directory / "phase_markers.json", {"metadata": metadata(config), "markers": [], "current_phase": ""})
        with (directory / "trace.log").open("ab") as output:
            process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--run-monitor", "--dir", str(directory)],
                                       stdin=subprocess.DEVNULL, stdout=output, stderr=output, start_new_session=True)
        (directory / "monitor.pid").write_text(str(process.pid), encoding="utf-8")
        fingerprint = identity(process.pid)
        if not fingerprint:
            process.terminate()
            process.wait(timeout=5)
            state(directory, "Failed")
            raise RuntimeError("could not verify monitor process identity")
        save_json(directory / "monitor.json", {"pid": process.pid, "identity": fingerprint})
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        current = state(directory)
        if current == "Recording":
            log(directory, "Monitor ready; detailed capture enabled.")
            return
        if current in ("Failed", "Stopped", "Aborted") or process.poll() is not None:
            raise RuntimeError(f"monitor startup failed ({current}); see trace.log")
        time.sleep(0.1)
    stop(directory, abort=True)
    raise TimeoutError("monitor startup timed out")


def mark(directory, name):
    if name not in ("phase.run_build.start", "phase.run_build.end", "phase.run_test.start", "phase.run_test.end"):
        raise ValueError("unsupported phase marker")
    with locked(directory):
        if state(directory) != "Recording":
            raise RuntimeError("monitor is not recording")
        data = load_json(directory / "phase_markers.json")
        if any(event["name"] == name for event in data["markers"]):
            raise ValueError("duplicate phase marker")
        data["markers"].append(dict(stamp(), name=name))
        data["current_phase"] = "build" if "build" in name else "test"
        save_json(directory / "phase_markers.json", data)


def stop(directory, abort=False):
    with locked(directory):
        current = state(directory)
        if not current:
            if not abort:
                raise RuntimeError("no trace to stop")
            state(directory, "Aborted")
            return
        if current == "Aborted":
            return
        entry = load_json(directory / "monitor.json", {}) if current != "Stopped" else {}
        if entry and signal_owned(entry, signal.SIGTERM):
            state(directory, "Stopping")
    deadline = time.monotonic() + 120
    while entry and entry.get("identity") and identity(entry["pid"]) == entry["identity"]:
        if state(directory) in ("Stopped", "Failed"):
            break
        if time.monotonic() >= deadline:
            signal_owned(entry, signal.SIGKILL)
            break
        time.sleep(0.2)
    config = load_json(directory / "config.json", {})
    sudo = None
    errors = []
    for child in reversed(load_json(directory / "children.json", [])):
        try:
            if not child.get("identity") or identity(child["pid"]) != child["identity"]:
                continue
            if sudo is None:
                sudo, _ = sudo_command(config.get("askpass", ""))
            signal_owned(child, signal.SIGTERM, sudo)
            end = time.monotonic() + 3
            while identity(child["pid"]) == child["identity"] and time.monotonic() < end:
                time.sleep(0.1)
            if signal_owned(child, signal.SIGKILL, sudo):
                end = time.monotonic() + 3
                while identity(child["pid"]) == child["identity"] and time.monotonic() < end:
                    time.sleep(0.1)
                if identity(child["pid"]) == child["identity"]:
                    errors.append(f"owned PID {child['pid']} did not exit after SIGKILL")
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            errors.append(str(error))
    with locked(directory):
        current = state(directory)
        if errors or current not in ("Stopped", "Aborted"):
            log(directory, " ERROR - Recovery: " + "; ".join(errors or ["monitor did not complete successfully"]))
            state(directory, "Failed")
            if errors or not abort:
                raise RuntimeError("capture/recovery failed; inspect trace.log and trace_summary.json")
    summary = load_json(directory / "trace_summary.json", {})
    if summary.get("collectors_partial"):
        print("WARNING: macOS diagnostics have missing collector evidence; see trace_summary.json.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group(required=True)
    for action in ("start", "stop", "abort", "run-monitor"):
        actions.add_argument("--" + action, action="store_true")
    actions.add_argument("--mark")
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--token")
    parser.add_argument("--runner-pid", type=int)
    parser.add_argument("--checkout", default="/Users/Shared/hobl_bin/fastapi")
    parser.add_argument("--askpass", default=str(Path(__file__).resolve().parents[1] / "get_password.sh"))
    parser.add_argument("--uv", default=str(Path(sys.executable).parent / "uv"))
    args = parser.parse_args()
    directory = args.dir.resolve()
    if args.start:
        if not args.token or not re.fullmatch(r"[0-9a-f]{32}", args.token) or not args.runner_pid:
            parser.error("--start requires a unique token and runner PID")
        if not directory.name.endswith("_" + args.token):
            parser.error("trace directory must end with the instance token")
        config = dict(token=args.token, runner_pid=args.runner_pid, checkout=args.checkout, askpass=args.askpass, uv=args.uv)
        start(directory, config)
    elif args.mark:
        mark(directory, args.mark)
    elif args.stop or args.abort:
        stop(directory, abort=args.abort)
    else:
        monitor = Monitor(directory, load_json(directory / "config.json"))
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: monitor.stop.set())
        monitor.execute()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f" ERROR - macOS diagnostics: {error}", file=sys.stderr)
        sys.exit(1)
