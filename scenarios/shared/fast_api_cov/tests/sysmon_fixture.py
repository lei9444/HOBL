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
