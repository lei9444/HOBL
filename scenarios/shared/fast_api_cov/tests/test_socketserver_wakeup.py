# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Unit and subprocess tests for socketserver_wakeup immediate shutdown wakeup."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("cov_lab_ss", ROOT / "hobl_cov_lab.py")
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)


class SocketserverWakeupTests(unittest.TestCase):
    def test_patch_anchors_fail_loudly_when_missing_or_duplicated(self):
        with self.assertRaisesRegex(ValueError, "Expected 1 occurrence"):
            lab.patch_socketserver_source("class BaseServer:\n    pass\n")
        stdlib_text = lab._stdlib_socketserver_path().read_text(encoding="utf-8")
        patched = lab.patch_socketserver_source(stdlib_text)
        # Re-patching already patched source must fail loudly.
        with self.assertRaisesRegex(ValueError, "Expected 1 occurrence"):
            lab.patch_socketserver_source(patched)

    def test_prepare_and_verify_detects_tampering(self):
        with tempfile.TemporaryDirectory(prefix="hobl-ss-overlay-") as tmp:
            overlay = Path(tmp)
            digest = lab.prepare_socketserver(overlay)
            self.assertEqual(lab.verify_socketserver_overlay(overlay), digest)
            (overlay / "socketserver.py").write_text("# tampered\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Unexpected source"):
                lab.verify_socketserver_overlay(overlay)

    def test_immediate_shutdown_repeated_cycles_early_race_service_actions_and_subprocess(self):
        with tempfile.TemporaryDirectory(prefix="hobl-ss-runtime-") as tmp:
            overlay = Path(tmp)
            lab.prepare_socketserver(overlay)
            probe = r"""
import http.server, json, os, pathlib, socket, socketserver, subprocess, sys, threading, time, urllib.request

expected = pathlib.Path(sys.argv[1]).resolve()
loaded = pathlib.Path(socketserver.__file__).resolve()
assert loaded == expected, (loaded, expected)

class QuietHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")
    def log_message(self, *args):
        pass

class CountingServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.actions = 0
    def service_actions(self):
        self.actions += 1

# 1. Serve a real request and verify shutdown() completes in << 500ms across repeated cycles.
shutdown_ms = []
with CountingServer(("127.0.0.1", 0), QuietHandler) as srv:
    port = srv.server_address[1]
    for cycle in range(3):
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True)
        t.start()
        if cycle == 0:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
                assert resp.read() == b"ok"
        time.sleep(0.03)
        t0 = time.perf_counter()
        srv.shutdown()
        dt_ms = (time.perf_counter() - t0) * 1000.0
        t.join(timeout=2)
        assert not t.is_alive()
        shutdown_ms.append(round(dt_ms, 3))

# 2. Early-shutdown race: shutdown() called BEFORE serve_forever() enters select().
with CountingServer(("127.0.0.1", 0), QuietHandler) as srv:
    done = threading.Event()
    def call_shutdown():
        srv.shutdown()
        done.set()
    t_shut = threading.Thread(target=call_shutdown, daemon=True)
    t_shut.start()
    time.sleep(0.02)
    t_srv = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True)
    t_srv.start()
    assert done.wait(timeout=2.0), "early shutdown race deadlocked"
    t_shut.join(timeout=2.0)
    t_srv.join(timeout=2.0)

# 3. service_actions() cadence still fires on poll_interval when idle.
with CountingServer(("127.0.0.1", 0), QuietHandler) as srv:
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    t.start()
    time.sleep(0.09)
    srv.shutdown()
    t.join(timeout=2.0)
    service_actions_count = srv.actions

# 4. OSError fallback when wakeup creation fails still shuts down cleanly via stock polling.
orig_pair = getattr(socket, "socketpair", None)
orig_pipe = getattr(os, "pipe", None)
try:
    if os.name == "nt":
        socket.socketpair = lambda *a, **kw: (_ for _ in ()).throw(OSError("emulated failure"))
    else:
        os.pipe = lambda *a, **kw: (_ for _ in ()).throw(OSError("emulated failure"))
    with CountingServer(("127.0.0.1", 0), QuietHandler) as srv:
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        t.start()
        time.sleep(0.01)
        srv.shutdown()
        t.join(timeout=2.0)
        assert not t.is_alive()
finally:
    if orig_pair is not None:
        socket.socketpair = orig_pair
    if orig_pipe is not None:
        os.pipe = orig_pipe

# 5. Child subprocess inherits patched socketserver via PYTHONPATH.
child = subprocess.run(
    [sys.executable, "-c", "import pathlib, socketserver; print(pathlib.Path(socketserver.__file__).resolve())"],
    capture_output=True, text=True, timeout=15,
)
assert child.returncode == 0, child.stderr
child_path = pathlib.Path(child.stdout.strip()).resolve()
assert child_path == expected, (child_path, expected)

print(json.dumps({
    "shutdown_ms": shutdown_ms,
    "service_actions": service_actions_count,
    "child_path": str(child_path),
}))
"""
            env = {**os.environ, "PYTHONPATH": str(overlay)}
            res = subprocess.run(
                [sys.executable, "-B", "-c", probe, str(overlay / "socketserver.py")],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            data = json.loads(res.stdout.strip())
            self.assertTrue(all(ms < 100.0 for ms in data["shutdown_ms"]), data)
            self.assertGreaterEqual(data["service_actions"], 2, data)
            self.assertEqual(Path(data["child_path"]).resolve(), (overlay / "socketserver.py").resolve())


if __name__ == "__main__":
    unittest.main()
