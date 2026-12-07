# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Direct monitoring lifecycle checks, run in the patched overlay subprocess."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

import coverage
from coverage.config import CoverageConfig
from coverage.core import Core
import coverage.sysmon as sysmon


class MonitoringTests(unittest.TestCase):
    def test_dirty_callbacks_track_identity_without_hashing_code_objects(self):
        class HashForbiddenCode:
            def __hash__(self):
                raise AssertionError("Line callbacks must not hash code objects")

        for stats in (False, True):
            monitoring = Mock(COVERAGE_ID=1)
            with self.subTest(stats=stats), patch.object(sysmon, "COLLECT_STATS", stats), \
                    patch.object(sysmon, "sys_monitoring", monitoring):
                tracer = sysmon.SysMonitor()
                tracer.data = {}
                codes = [HashForbiddenCode(), HashForbiddenCode()]
                lines = set()
                for code in codes:
                    tracer._line_data[id(code)] = lines
                    tracer.code_infos[id(code)] = sysmon.CodeInfo(
                        tracing=True, file_data=lines, byte_to_line=None, branch_resolver=None)
                tracer.start()
                try:
                    callback = tracer.sysmon_line_lines if stats else tracer._fast_line_cb
                    callback(codes[0], 10)
                    callback(codes[0], 11)
                    callback(codes[1], 20)
                    self.assertEqual(lines, {10, 11, 20})
                    self.assertEqual(set(tracer._dirty_codes), {id(code) for code in codes})
                    for code in codes:
                        self.assertIs(tracer._dirty_codes[id(code)], code)
                    self.assertTrue(tracer.activity())
                    monitoring.restart_events.reset_mock()
                    tracer.reset_activity()
                    monitoring.restart_events.assert_not_called()
                    rearmed = monitoring.set_local_events.call_args_list
                    self.assertEqual(len(rearmed), 4)
                    for index, code in enumerate(codes):
                        disable, enable = rearmed[index * 2:index * 2 + 2]
                        self.assertIs(disable.args[1], code)
                        self.assertIs(enable.args[1], code)
                        self.assertEqual((disable.args[2], enable.args[2]), (0, sys.monitoring.events.LINE))
                    self.assertFalse(tracer._dirty_codes)
                    self.assertFalse(tracer.activity())
                    callback(codes[0], 12)
                    self.assertIs(tracer._dirty_codes[id(codes[0])], codes[0])
                finally:
                    tracer.stop()

    def test_unsupported_features_preserve_the_stock_core(self):
        for options, dynamic, expected in (
            ({"branch": True}, False, "CTracer"),
            ({}, True, "CTracer"),
            ({"plugins": ["fixture"]}, False, "CTracer"),
            ({"timid": True}, False, "PyTracer"),
            *[({"concurrency": [name]}, False, "CTracer") for name in ("greenlet", "eventlet", "gevent")],
            ({}, False, "SysMonitor"),
        ):
            config = CoverageConfig()
            config.core = "ctrace"
            for name, value in options.items():
                setattr(config, name, value)
            core = Core(warn=Mock(), debug=None, config=config, dynamic_contexts=dynamic)
            self.assertEqual(core.tracer_class.__name__, expected)
        cov = coverage.Coverage(config_file=False, branch=True, source=["subject"])
        cov.start()
        try:
            self.assertEqual(cov._collector.tracer_name(), "CTracer")
            import subject
            subject.multi(1)
        finally:
            cov.stop()
        self.assertTrue(cov.get_data().has_arcs())

    def test_dirty_rearm_stats_and_pause_resume_keep_contexts(self):
        for stats in (False, True):
            with self.subTest(stats=stats), patch.object(sysmon, "COLLECT_STATS", stats):
                cov = coverage.Coverage(config_file=False, source=["subject"], data_file=None)
                cov.start()
                try:
                    import subject
                    tracer = cov._collector.tracers[0]
                    self.assertEqual(type(tracer).__name__, "SysMonitor")
                    for context in ("one", "two", "three"):
                        with patch.object(sys.monitoring, "restart_events", side_effect=AssertionError("global restart in context switch")):
                            cov.switch_context(context)
                            subject.exercise()
                    cov._collector.pause()
                    self.assertFalse(tracer.code_infos or tracer.code_objects or tracer._dirty_codes
                                     or tracer._line_data or tracer._single_line_codes)
                    subject.exercise()  # Must not be assigned to a paused context.
                    cov._collector.resume()
                    cov.switch_context("resumed")
                    subject.exercise()
                    cov.switch_context("cross")
                    self.assertEqual(subject.cross_context(cov.switch_context), 9)
                finally:
                    cov.stop()
                data = cov.get_data()
                location = str(Path(subject.__file__).resolve())
                contexts = data.contexts_by_lineno(location)
                for function in (subject.single, subject.decode, subject.factory):
                    line = function.__code__.co_firstlineno
                    self.assertTrue({"one", "two", "three", "resumed"}.issubset(contexts[line]), (line, contexts))
                self.assertIn("inside", data.measured_contexts())


if __name__ == "__main__":
    unittest.main()
