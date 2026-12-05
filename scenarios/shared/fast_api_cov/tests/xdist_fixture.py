# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Run against the private xdist overlay, never the installed package."""
import os
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import execnet
import pluggy
import pytest
from xdist.dsession import DSession
from xdist import workermanage as wm


@unittest.skipUnless(hasattr(DSession, "_worker_coverage_env"), "No-duplicate coverage overlay not enabled")
class WorkerCoverageStartupTests(unittest.TestCase):
    def test_initial_and_replacement_workers_preserve_environment_on_success_and_failure(self):
        names = ("COVERAGE_PROCESS_CONFIG", "COVERAGE_PROCESS_START")
        for plugin in (None, SimpleNamespace(cov_controller=None), SimpleNamespace(cov_controller=object())):
            active = plugin is not None and plugin.cov_controller is not None
            for values in ({}, {names[0]: "", names[1]: "config.ini"}, {names[0]: "serialized-config"}):
                for restart in (False, True):
                    for fail in (False, True):
                        with self.subTest(active=active, values=values, restart=restart, fail=fail), \
                                patch.dict(os.environ, values, clear=True):
                            session = DSession.__new__(DSession)
                            session.config = Mock()
                            session.config.pluginmanager.getplugin.return_value = plugin
                            session.queue = Mock()
                            old, new = Mock(), Mock()
                            session._active_nodes = {old} if restart else set()
                            session.sched = Mock()
                            session.sched.remove_node.return_value = None
                            session._failed_nodes_count = 0
                            session._max_worker_restart = 1
                            session.report_line = Mock()
                            manager = Mock()
                            session.nodemanager = manager
                            def setup(*args, **kwargs):
                                self.assertEqual(dict(os.environ), {} if active else values)
                                if fail:
                                    raise RuntimeError("spawn failed")
                                return new if restart else [new]
                            manager.setup_nodes.side_effect = setup
                            manager.setup_node.side_effect = setup
                            with patch("xdist.dsession.NodeManager", return_value=manager):
                                def invoke():
                                    if restart:
                                        session.worker_errordown(old, "crash")
                                    else:
                                        session.pytest_sessionstart(object())
                                if fail:
                                    with self.assertRaisesRegex(RuntimeError, "spawn failed"):
                                        invoke()
                                else:
                                    invoke()
                                    self.assertEqual(session._active_nodes, {new})
                            self.assertEqual(dict(os.environ), values)
                            (manager.setup_node if restart else manager.setup_nodes).assert_called_once()


@unittest.skipUnless(hasattr(wm, "ThreadPoolExecutor"), "Parallel startup overlay not enabled")
class ParallelStartupTests(unittest.TestCase):
    def manager(self, specs):
        manager = wm.NodeManager.__new__(wm.NodeManager)
        manager.specs = [execnet.XSpec(value) for value in specs]
        manager.group = execnet.Group(execmodel="main_thread_only")
        self.addCleanup(manager.group.terminate, 1)
        manager.config = SimpleNamespace(hook=SimpleNamespace(pytest_xdist_setupnodes=Mock(), pytest_xdist_newgateway=Mock()))
        manager.trace = Mock()
        manager.rsync_roots = Mock()
        return manager

    def test_ineligible_specs_use_stock_sequential_setup(self):
        for specs in (["popen"], [], ["popen", "popen//chdir=tmp"], ["popen", "popen//via=proxy"],
                      ["popen", "ssh=host"]):
            with self.subTest(specs=specs):
                manager = self.manager(specs)
                manager.setup_node = Mock(side_effect=lambda spec, event: spec)
                with patch.object(wm, "ThreadPoolExecutor", side_effect=AssertionError("parallel fallback violated")):
                    self.assertEqual(manager.setup_nodes("event"), manager.specs)
                self.assertEqual([call.args for call in manager.setup_node.call_args_list],
                                 [(spec, "event") for spec in manager.specs])

    def test_parallel_spawn_but_deterministic_main_thread_registration_and_hooks(self):
        manager = self.manager(["popen//env:FOO=bar", "popen", "popen", "popen"])
        main = threading.get_ident()
        barrier = threading.Barrier(4)
        events = []
        class Gateway:
            def __init__(self, io, spec):
                self.id, self.spec, self._io = spec.id, spec, io
            def _rinfo(self):
                assert threading.get_ident() != main
                assert self.spec.execmodel == "main_thread_only"
                barrier.wait(timeout=5)
            def remote_exec(self, source):
                return Mock()
            def exit(self):
                self._group._unregister(self)
            def join(self):
                pass
        class Node:
            def __init__(self, manager, gw, config, event):
                assert threading.get_ident() == main
                self.gw = gw
            def setup(self):
                events.append(("setup", self.gw.id))
        def hook(gateway):
            self.assertEqual(threading.get_ident(), main)
            events.append(("hook", gateway.id))
        def sync(gateway):
            self.assertEqual(threading.get_ident(), main)
            events.append(("rsync", gateway.id))
        manager.config.hook.pytest_xdist_newgateway.side_effect = hook
        manager.rsync_roots.side_effect = sync
        with patch.object(wm.gateway_io, "create_io", side_effect=lambda *a, **k: Mock()), \
                patch.object(wm.gateway_bootstrap, "bootstrap", side_effect=Gateway), \
                patch.object(wm, "WorkerController", Node):
            nodes = manager.setup_nodes("event")
        self.assertEqual([node.gw.id for node in nodes], ["gw0", "gw1", "gw2", "gw3"])
        self.assertEqual(events, [(kind, f"gw{i}") for i in range(4) for kind in ("hook", "rsync", "setup")])
        self.assertEqual([gw.id for gw in manager.group], ["gw0", "gw1", "gw2", "gw3"])

    def test_failed_real_bootstrap_reaps_successful_and_partial_processes(self):
        manager = self.manager(["popen", "popen"])
        native_create, native_bootstrap = wm.gateway_io.create_io, wm.gateway_bootstrap.bootstrap
        ios = []
        lock = threading.Lock()
        barrier = threading.Barrier(2)
        def create(*args, **kwargs):
            io = native_create(*args, **kwargs)
            with lock:
                ios.append(io)
            return io
        def bootstrap(io, spec):
            barrier.wait(timeout=5)
            if spec.id == "gw1":
                raise RuntimeError("injected bootstrap failure")
            return native_bootstrap(io, spec)
        with patch.object(wm.gateway_io, "create_io", side_effect=create), \
                patch.object(wm.gateway_bootstrap, "bootstrap", side_effect=bootstrap):
            with self.assertRaisesRegex(RuntimeError, "bootstrap failure"):
                manager.setup_nodes(Mock())
        self.assertEqual(len(ios), 2)
        self.assertTrue(all(io.popen.poll() is not None for io in ios))
        self.assertTrue(all(io.infile.closed and io.outfile.closed for io in ios))
        self.assertEqual(len(manager.group), 0)
        self.assertFalse(manager.group._gateways_to_join)
        manager.config.hook.pytest_xdist_newgateway.assert_not_called()

@unittest.skipUnless(hasattr(wm.NodeManager, "signal_teardown"), "Early teardown overlay not enabled")
class EarlyExitTests(unittest.TestCase):
    def test_early_signal_empty_group_reaps_all_real_processes(self):
        manager = wm.NodeManager.__new__(wm.NodeManager)
        manager.group = execnet.Group(execmodel="main_thread_only")
        self.addCleanup(manager.teardown_nodes)
        gateways = [manager.group.makegateway("popen") for _ in range(3)]
        for gateway in gateways:
            gateway._rinfo()
        processes = [gateway._io.popen for gateway in gateways]
        self.assertTrue(all(process.poll() is None for process in processes))
        manager.signal_teardown()
        self.assertEqual(len(manager.group), 0)
        self.assertEqual(manager.group._gateways_to_join, gateways)
        manager.teardown_nodes()
        self.assertFalse(manager.group._gateways_to_join)
        self.assertTrue(all(process.poll() is not None for process in processes))
        manager.teardown_nodes()  # Idempotent after the queue is drained.

    def test_signal_skips_via_and_does_not_wait(self):
        manager = wm.NodeManager.__new__(wm.NodeManager)
        direct = SimpleNamespace(spec=SimpleNamespace(via=None), exit=Mock())
        via = SimpleNamespace(spec=SimpleNamespace(via="proxy"), exit=Mock())
        manager.group = [direct, via]
        manager.signal_teardown()
        direct.exit.assert_called_once_with()
        via.exit.assert_not_called()

    def test_sessionfinish_wraps_report_and_cleans_up_on_exception(self):
        events = []
        class Spec:
            @pytest.hookspec
            def pytest_sessionfinish(self):
                """Finish session."""
        class Session:
            pytest_sessionfinish = DSession.pytest_sessionfinish
        class Report:
            @pytest.hookimpl
            def pytest_sessionfinish(self):
                events.append("report")
                if fail:
                    raise ValueError("report failed")
        session = Session()
        session.nodemanager = SimpleNamespace(signal_teardown=lambda: events.append("signal"),
                                              teardown_nodes=lambda: events.append("reap"))
        manager = pluggy.PluginManager("pytest")
        manager.add_hookspecs(Spec)
        manager.register(session)
        manager.register(Report())
        for fail in (False, True):
            events.clear()
            session._session = object()
            if fail:
                with self.assertRaisesRegex(ValueError, "report failed"):
                    manager.hook.pytest_sessionfinish()
            else:
                manager.hook.pytest_sessionfinish()
            self.assertEqual(events, ["signal", "report", "reap"])
            self.assertIsNone(session._session)
        session.nodemanager.teardown_nodes = Mock(side_effect=RuntimeError("reap failed"))
        fail = False
        session._session = object()
        with self.assertRaisesRegex(RuntimeError, "reap failed"):
            manager.hook.pytest_sessionfinish()
        self.assertIsNone(session._session)
        del session.nodemanager
        manager.hook.pytest_sessionfinish()  # Session setup failed before a node manager existed.
        self.assertIsNone(session._session)


if __name__ == "__main__":
    unittest.main()
