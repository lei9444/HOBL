# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Run against the private xdist overlay, never the installed package."""
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import execnet
from xdist import workermanage as wm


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


if __name__ == "__main__":
    unittest.main()
