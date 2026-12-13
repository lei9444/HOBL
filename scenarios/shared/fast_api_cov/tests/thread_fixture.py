# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.
"""Real private-overlay tests; never patch installed packages or OS settings."""
import asyncio
import contextvars
import gc
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import weakref

import anyio
from anyio.from_thread import start_blocking_portal
from anyio import to_thread
from anyio import _hobl_thread_cache as cache
import coverage.inorout as inorout
from coverage.config import CoverageConfig
from _pytest import config, main, pathlib
from _pytest import _hobl_collect_cache as collect


class ThreadTests(unittest.TestCase):
    def test_fifty_portals_reuse_threads_context_names_and_nested_workers(self):
        marker = contextvars.ContextVar("marker", default="empty")
        threads = set()
        worker_threads = set()
        for index in range(50):
            with start_blocking_portal(name="named-portal" if index % 2 else None) as portal:
                async def run():
                    threads.add(threading.get_ident())
                    self.assertEqual(marker.get(), "empty")
                    self.assertTrue(threading.current_thread().name.startswith("asyncio-portal-") if not index % 2
                                    else threading.current_thread().name == "named-portal")
                    marker.set("job")
                    def outer():
                        worker_threads.add(threading.get_ident())
                        self.assertEqual(marker.get(), "job")
                        marker.set("worker")
                        async def nested():
                            return await to_thread.run_sync(lambda: marker.get())
                        return anyio.from_thread.run(nested)
                    self.assertEqual(await to_thread.run_sync(outer), "worker")
                    self.assertEqual(marker.get(), "job")
                portal.call(run)
            self.assertEqual(marker.get(), "empty")
        self.assertLessEqual(len(threads | worker_threads), 4)

    def test_concurrent_portals_exceptions_cancellation_and_job_reference_release(self):
        barrier = threading.Barrier(5)
        results = []
        def portal_job(index):
            with start_blocking_portal() as portal:
                barrier.wait(timeout=10)
                results.append(portal.call(to_thread.run_sync, lambda: index))
                with self.assertRaisesRegex(ValueError, "user exception"):
                    portal.call(lambda: (_ for _ in ()).throw(ValueError("user exception")))
                async def cancelled():
                    with anyio.move_on_after(0.01) as scope:
                        await anyio.sleep(5)
                    return scope.cancel_called
                self.assertTrue(portal.call(cancelled))
        callers = [threading.Thread(target=portal_job, args=(i,)) for i in range(5)]
        for thread in callers: thread.start()
        for thread in callers:
            thread.join(15)
            self.assertFalse(thread.is_alive())
        self.assertEqual(sorted(results), list(range(5)))
        class Payload:
            def __call__(self):
                asyncio.set_event_loop(asyncio.new_event_loop())
                asyncio.get_event_loop().close()
        payload = Payload()
        ref = weakref.ref(payload)
        job = cache.submit(payload)
        job.join()
        del payload
        gc.collect()
        self.assertIsNone(ref())
        self.assertIsNone(job.function)
        def loop_cleared():
            with self.assertRaises(RuntimeError):
                asyncio.get_event_loop()
        cache.submit(loop_cleared).join()

    def test_cache_idle_expiry_and_fork_reset(self):
        # Isolate idle pool state from previous tests; no active jobs remain here.
        with cache._lock:
            idle = list(cache._idle)
        for worker in idle:
            worker.wake.set()
        for worker in idle:
            worker.thread.join(5)
        with patch.object(cache, "IDLE_TIMEOUT", 0.02):
            job = cache.submit(lambda: None)
            job.join()
            job.thread.join(3)
            self.assertFalse(job.thread.is_alive())
        old_lock = cache._lock
        cache._after_fork()
        self.assertIsNot(cache._lock, old_lock)
        self.assertFalse(cache._idle)

    def test_cleanup_failure_completes_join_and_retires_thread(self):
        reports = []
        with patch.object(asyncio, "set_event_loop", side_effect=RuntimeError("cleanup failure")), \
                patch.object(threading, "excepthook", side_effect=lambda error: reports.append(str(error.exc_value))):
            job = cache.submit(lambda: None)
            job.join(3)
            self.assertTrue(job.done.is_set())
            job.thread.join(3)
            self.assertFalse(job.thread.is_alive())
        self.assertEqual(reports, ["cleanup failure"])
        self.assertIsNone(job.function)

    def test_collection_caches_are_bounded_nested_and_clear_after_collection(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "package"
            path.mkdir()
            initializer = path / "__init__.py"
            function = Mock(return_value=True)
            token = collect.begin()
            try:
                self.assertIsNone(pathlib.resolve_package_path(path))
                initializer.write_text("")
                self.assertIsNone(pathlib.resolve_package_path(path))  # Immutable only inside this collection scope.
                for _ in range(5): collect.call("probe", path, function)
                function.assert_called_once()
                inner = collect.begin()
                self.assertEqual(pathlib.resolve_package_path(path), path)
                collect.end(inner)
                self.assertIsNone(pathlib.resolve_package_path(path))
                for i in range(4200): collect.call("probe", Path(tmp) / str(i), lambda _: False)
                self.assertLessEqual(len(collect._cache.get()), collect._LIMIT)
            finally:
                collect.end(token)
            self.assertEqual(pathlib.resolve_package_path(path), path)
            initializer.unlink()
            self.assertIsNone(pathlib.resolve_package_path(path))
            item = Path(tmp) / "file.py"
            item.write_text("")
            generator = config.Config.pytest_collection(SimpleNamespace(_validate_config_options=lambda: None))
            next(generator)
            self.assertEqual(config._get_directory(item), item.parent)
            with self.assertRaises(RuntimeError):
                generator.throw(RuntimeError("collection failed"))
            self.assertIsNone(collect._cache.get())
            item.unlink()
            item.mkdir()
            self.assertEqual(config._get_directory(item), item)

    def test_venv_detection_skips_regular_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "test_file.py"
            file.touch()
            conf = SimpleNamespace(_getconftest_pathlist=lambda *a, **k: [], getoption=lambda _: False, getini=lambda _: [])
            with patch.object(main, "_in_venv", return_value=False) as venv:
                main.pytest_ignore_collect(file, conf)
                venv.assert_not_called()
                main.pytest_ignore_collect(file.parent, conf)
                venv.assert_called_once_with(file.parent)

    def test_coverage_matcher_debug_static_paths_and_dynamic_venv_sources(self):
        conf = CoverageConfig()
        conf.source = []
        with tempfile.TemporaryDirectory() as tmp:
            dynamic = Path(tmp) / "dynamic"
            dynamic.mkdir()
            leaf = dynamic / "site-packages"
            leaf.mkdir()
            other = Path(tmp) / "ordinary"
            other.mkdir()
            with patch.object(sys, "path", [str(leaf)]), patch.object(inorout, "_dir_detail", side_effect=AssertionError("debug work")):
                state = inorout.InOrOut(conf, Mock(), None, False)
                original = state.third_match
                with patch.object(inorout, "_add_sysconfig_paths", side_effect=AssertionError("static paths recomputed")):
                    sys.path.append(str(other))
                    state.set_matchers_depending_on_syspath()
                    self.assertIs(state.third_match, original)
                    (dynamic / "pyvenv.cfg").write_text("home=fixture")
                    state.set_matchers_depending_on_syspath()
                    self.assertIn(str(leaf), state.third_paths)
                    self.assertIsNot(state.third_match, original)
                    (dynamic / "pyvenv.cfg").unlink()
                    state.set_matchers_depending_on_syspath()
                    self.assertNotIn(str(leaf), state.third_paths)
                    state.source_pkgs = ["new_pkg"]
                    with patch.object(inorout, "file_and_path_for_module", return_value=(None, [])) as locate:
                        state.set_matchers_depending_on_syspath()
                        locate.assert_called_once_with("new_pkg")
            with patch.object(inorout, "_dir_detail", return_value="details") as detail:
                inorout.InOrOut(conf, Mock(), SimpleNamespace(write=Mock()), False)
                self.assertTrue(detail.called)


@unittest.skipUnless(sys.platform == "win32", "Watchdog is native Windows only")
class WatchdogTests(unittest.TestCase):
    def test_signal_path_remains_stock_and_fork_reset_discards_inherited_state(self):
        import pytest_timeout as timeout
        item = SimpleNamespace()
        settings = SimpleNamespace(method="signal", timeout=5)
        with patch.object(timeout.signal, "SIGALRM", 14, create=True), \
                patch.object(timeout.signal, "ITIMER_REAL", 0, create=True), \
                patch.object(timeout.signal, "signal") as signal, \
                patch.object(timeout.signal, "setitimer", create=True) as timer, \
                patch.object(timeout._hobl_watchdog, "schedule", side_effect=AssertionError("signal used watchdog")):
            timeout.pytest_timeout_set_timer(item, settings)
            timer.assert_called_once_with(0, 5)
            item.cancel_timeout()
            self.assertEqual(timer.call_args.args, (0, 0))
            self.assertEqual(signal.call_count, 2)
        previous = timeout._hobl_watchdog
        timeout._hobl_after_fork()
        self.assertIsNot(timeout._hobl_watchdog, previous)
        self.assertFalse(timeout._hobl_watchdog.active)
        previous.close()

    def test_one_watchdog_reuse_concurrent_deadlines_and_running_cancel_join(self):
        import pytest_timeout as timeout
        watchdog = timeout._Watchdog()
        self.addCleanup(watchdog.close)
        with patch.object(timeout.threading, "Timer", side_effect=AssertionError("per-test Timer")):
            for _ in range(100):
                timer = watchdog.schedule(10, lambda: None, ())
                timer.cancel()
                timer.join()
        self.assertTrue(watchdog.thread.daemon)
        self.assertEqual(watchdog.thread.name, "pytest-timeout-watchdog")
        entered, release, joined = threading.Event(), threading.Event(), threading.Event()
        timer = watchdog.schedule(0.01, lambda: (entered.set(), release.wait(3)), ())
        self.assertTrue(entered.wait(2))
        def cancel():
            timer.cancel()
            timer.join()
            joined.set()
        caller = threading.Thread(target=cancel)
        caller.start()
        self.assertFalse(joined.wait(0.03))
        release.set()
        caller.join(3)
        self.assertTrue(joined.is_set())
        order = []
        timers = [watchdog.schedule(delay, lambda value: order.append(value), (value,)) for delay, value in ((0.04, 2), (0.01, 1))]
        for timer in timers: timer.join()
        self.assertEqual(order, [1, 2])
        self.assertFalse(watchdog.active)
        outer, inner = object(), object()
        fired = threading.Event()
        first = watchdog.schedule(0.02, lambda *_: fired.set(), (SimpleNamespace(config=outer),))
        second = watchdog.schedule(5, lambda *_: None, (SimpleNamespace(config=inner),))
        watchdog.cancel_owner(inner)
        self.assertTrue(second.done.is_set())
        self.assertTrue(fired.wait(2), "Nested session cleanup cancelled an outer timeout")
        first.join()


if __name__ == "__main__":
    unittest.main()
