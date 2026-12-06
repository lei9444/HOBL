# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Unit checks for patched pytest-cov and acknowledgment-gated worker exit."""
import atexit
import os
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from pytest_cov.plugin import CovPlugin
from xdist import remote


class WorkerLifecycleTests(unittest.TestCase):
    def test_worker_initialization_is_deferred_but_controller_still_starts(self):
        for worker in ("", "gw0"):
            options = SimpleNamespace(numprocesses=2, dist="loadgroup", no_cov=False, cov_report=["term"], cov_source=[True])
            with patch.dict(os.environ, {"PYTEST_XDIST_WORKER": worker}), patch.object(CovPlugin, "start") as start:
                plugin = CovPlugin(options, Mock())
                self.assertEqual(start.call_count, 0 if worker else 1)
                self.assertIsNone(plugin.cov_controller)

    def test_early_signal_is_after_combine_before_report_and_not_on_worker(self):
        for worker, failure in ((False, False), (True, False), (False, True)):
            events = []
            plugin = CovPlugin.__new__(CovPlugin)
            plugin._disabled = False
            plugin.options = SimpleNamespace(cov_report=["term"], cov_fail_under=None, cov_precision=0)
            plugin.cov_report = None
            plugin._should_report = lambda: True
            def finish():
                events.append("combine")
                if failure:
                    raise RuntimeError("combine failed")
            def report(stream):
                events.append("report")
                return 100
            plugin.cov_controller = SimpleNamespace(finish=finish, summary=report)
            manager = SimpleNamespace(signal_teardown=lambda: events.append("signal"))
            config = SimpleNamespace(pluginmanager=Mock())
            config.pluginmanager.getplugin.return_value = SimpleNamespace(nodemanager=manager)
            if worker:
                config.workerinput = {"workerid": "gw0"}
            hook = plugin.pytest_runtestloop(SimpleNamespace(config=config, testsfailed=0))
            next(hook)
            if failure:
                with self.assertRaisesRegex(RuntimeError, "combine failed"):
                    hook.send(None)
            else:
                with self.assertRaises(StopIteration):
                    hook.send(None)
            self.assertEqual(events, ["combine"] if failure or worker else ["combine", "signal", "report"])

    def test_ack_exit_handlers_flush_then_native_exit_without_wrapped_os_exit(self):
        native = __import__(os.name)
        events = []
        channel = SimpleNamespace(waitclose=lambda: events.append("ack"))
        out = SimpleNamespace(flush=lambda: events.append("stdout"))
        err = SimpleNamespace(flush=lambda: events.append("stderr"))
        with patch.object(atexit, "_run_exitfuncs", side_effect=lambda: events.append("atexit")), \
                patch.object(sys, "stdout", out), patch.object(sys, "stderr", err), \
                patch.object(os, "_exit", side_effect=AssertionError("coverage-wrapped exit called")), \
                patch.object(native, "_exit", side_effect=lambda code: events.append(("raw_exit", code))):
            remote._finish_worker(channel)
        self.assertEqual(events, ["ack", "atexit", "stdout", "stderr", ("raw_exit", 0)])
        channel.waitclose = Mock(side_effect=RuntimeError("lost ack"))
        with patch.object(atexit, "_run_exitfuncs") as handlers, patch.object(native, "_exit") as exit_process:
            with self.assertWarnsRegex(RuntimeWarning, "normal finalization"):
                remote._finish_worker(channel)
            handlers.assert_not_called()
            exit_process.assert_not_called()

    def test_exit_handler_failure_does_not_report_raw_success(self):
        native = __import__(os.name)
        with patch.object(atexit, "_run_exitfuncs", side_effect=RuntimeError("handler failure")), \
                patch.object(native, "_exit") as exit_process:
            with self.assertRaisesRegex(RuntimeError, "handler failure"):
                remote._finish_worker(Mock())
            exit_process.assert_not_called()


if __name__ == "__main__":
    unittest.main()
