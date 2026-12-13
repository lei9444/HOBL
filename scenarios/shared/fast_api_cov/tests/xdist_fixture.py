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


class _FakeWorker:
    def __init__(self, worker_id):
        self.gateway = SimpleNamespace(id=worker_id)
        self.shutting_down = False
        self.batches = []
        self.shutdown_calls = 0

    def send_runtest_some(self, indexes):
        self.batches.append(list(indexes))

    def shutdown(self):
        self.shutting_down = True
        self.shutdown_calls += 1


def _has_fast_loadgroup():
    import inspect
    from xdist.scheduler.loadscope import LoadScopeScheduling
    return "_node_index_maps" in inspect.getsource(LoadScopeScheduling.__init__)


@unittest.skipUnless(_has_fast_loadgroup(), "Fast loadgroup overlay not enabled")
class FastLoadGroupTests(unittest.TestCase):
    def make_scheduler(self, cls, num_nodes, reorder=True):
        tx = ["popen"] * num_nodes
        config = SimpleNamespace(
            option=SimpleNamespace(tx=tx, loadscopereorder=reorder),
            getvalue=lambda name: tx if name == "tx" else None,
            hook=SimpleNamespace(pytest_collectreport=Mock()),
        )
        return cls(config)

    def assert_pending_parity(self, sched):
        for node, workload in sched.assigned_work.items():
            self.assertEqual(sched._pending_counts[node], sched._pending_of(workload))
        expected_has_pending = bool(sched.workqueue) or any(sched._pending_of(w) > 0 for w in sched.assigned_work.values())
        expected_finished = (sched.collection_is_completed and not sched.workqueue
                             and all(sched._pending_of(w) < 2 for w in sched.assigned_work.values()))
        self.assertEqual(sched.has_pending, expected_has_pending)
        self.assertEqual(sched.tests_finished, expected_finished)

    def test_exact_stock_1by1_parity_o1_hotpaths_and_xdist_group_atomicity(self):
        from xdist.scheduler.loadgroup import LoadGroupScheduling
        # 200 standalone items + 3 multi-item @xdist_group units across 4 workers.
        collection = [f"tests/test_mod.py::test_item_{i}" for i in range(200)]
        for group in ("db", "cache", "auth"):
            for i in range(5):
                collection.append(f"tests/test_grp.py::test_{group}_{i}@{group}")
        sched = self.make_scheduler(LoadGroupScheduling, 4)
        workers = [_FakeWorker(f"gw{i}") for i in range(4)]
        for w in workers:
            sched.add_node(w)
            sched.add_node_collection(w, collection)

        # Ensure O(1) paths never fall back to O(N) list.index() or O(scopes) _pending_of().
        class _NoIndexList(list):
            def index(self, *args, **kwargs):
                raise AssertionError("O(N) worker_collection.index() was called")

        for w in workers:
            sched.registered_collections[w] = _NoIndexList(sched.registered_collections[w])

        with patch.object(sched, "_pending_of", side_effect=AssertionError("O(scopes) _pending_of() was called")):
            sched.schedule()
        self.assert_pending_parity(sched)

        # Initial distribution matches stock: each worker gets 1 unit + 1 unit from #277 reschedule.
        # (First 3 units are the 5-item groups, so those 3 workers have pending=5 > 2 and keep 1 batch;
        # the 4th worker got a 1-item unit so #277 adds a 2nd 1-item unit.)
        self.assertEqual([len(w.batches) for w in workers], [1, 1, 1, 2])
        self.assertEqual([len(w.batches[0]) for w in workers], [5, 5, 5, 1])
        self.assertEqual(len(workers[3].batches[1]), 1)

        # Simulate executing all tests to completion without ever touching _pending_of or list.index.
        queues = {w: [idx for batch in w.batches for idx in batch] for w in workers}
        executed = []
        group_owners = {}
        while any(queues.values()):
            for w in workers:
                if not queues[w]:
                    continue
                idx = queues[w].pop(0)
                nodeid = collection[idx]
                executed.append(nodeid)
                if "@" in nodeid:
                    gname = nodeid.split("@")[-1]
                    group_owners.setdefault(gname, set()).add(w.gateway.id)
                before_batches = len(w.batches)
                with patch.object(sched, "_pending_of", side_effect=AssertionError("O(scopes) _pending_of() was called")):
                    sched.mark_test_complete(w, idx)
                    _ = sched.has_pending
                    _ = sched.tests_finished
                self.assert_pending_parity(sched)
                for new_batch in w.batches[before_batches:]:
                    queues[w].extend(new_batch)

        # Every test ran exactly once; every @xdist_group stayed on a single worker.
        self.assertEqual(sorted(executed), sorted(collection))
        self.assertEqual(len(executed), len(collection))
        for gname, owners in group_owners.items():
            self.assertEqual(len(owners), 1, f"Group {gname} split across {owners}")

        # Exact stock 1-by-1 work-unit dispatch: 203 units -> exactly 203 send_runtest_some calls.
        all_batches = [b for w in workers for b in w.batches]
        self.assertEqual(len(all_batches), 203)
        self.assertEqual(sorted(len(b) for b in all_batches), [1] * 200 + [5] * 3)
        self.assertTrue(all(w.shutting_down for w in workers))
        self.assertFalse(sched.has_pending)
        self.assertTrue(sched.tests_finished)

    def test_duplicate_nodeid_first_index_extra_nodes_and_single_worker(self):
        from xdist.scheduler.loadscope import LoadScopeScheduling
        # Duplicate nodeid preserves list.index() first-occurrence semantics.
        dup_collection = ["t.py::a", "t.py::b", "t.py::a"]
        sched = self.make_scheduler(LoadScopeScheduling, 1)
        w = _FakeWorker("gw0")
        sched.add_node(w)
        sched.add_node_collection(w, dup_collection)
        self.assertEqual(sched._node_index_maps[w]["t.py::a"], 0)
        self.assertEqual(sched._node_index_maps[w]["t.py::b"], 1)
        sched.schedule()
        self.assertEqual(w.batches, [[0, 1]])
        self.assert_pending_parity(sched)
        # Double mark_test_complete does not underflow pending count.
        sched.mark_test_complete(w, 0)
        sched.mark_test_complete(w, 0)
        self.assertEqual(sched._pending_counts[w], 1)
        self.assert_pending_parity(sched)
        sched.mark_test_complete(w, 1)
        self.assertFalse(sched.has_pending)
        self.assertTrue(sched.tests_finished)

        # Fewer work units than workers shuts down extra nodes cleanly.
        from xdist.scheduler.loadgroup import LoadGroupScheduling
        few = self.make_scheduler(LoadGroupScheduling, 4)
        workers = [_FakeWorker(f"gw{i}") for i in range(4)]
        for worker in workers:
            few.add_node(worker)
            few.add_node_collection(worker, ["a.py::t1", "b.py::t2"])
        few.schedule()
        self.assertEqual(len(few.nodes), 2)
        self.assertEqual(set(few._pending_counts.keys()), set(few.nodes))
        self.assertEqual(set(few._node_index_maps.keys()), set(few.nodes))
        self.assertTrue(workers[2].shutting_down and workers[3].shutting_down)
        self.assert_pending_parity(few)

    def test_remove_node_crash_recovery_mid_batch(self):
        from xdist.scheduler.loadgroup import LoadGroupScheduling
        # 20 items: 1 group of 3 + 17 standalone across 2 workers.
        collection = [f"m.py::g_{i}@grp" for i in range(3)] + [f"m.py::t_{i}" for i in range(17)]
        sched = self.make_scheduler(LoadGroupScheduling, 2)
        w0, w1 = _FakeWorker("gw0"), _FakeWorker("gw1")
        for w in (w0, w1):
            sched.add_node(w)
            sched.add_node_collection(w, collection)
        sched.schedule()
        self.assert_pending_parity(sched)

        # Complete first item on w0, then crash w0 mid-batch.
        w0_items = [idx for b in w0.batches for idx in b]
        self.assertGreaterEqual(len(w0_items), 3)
        sched.mark_test_complete(w0, w0_items[0])
        self.assert_pending_parity(sched)
        expected_crash = collection[w0_items[1]]
        crashitem = sched.remove_node(w0)
        self.assertEqual(crashitem, expected_crash)
        self.assertNotIn(w0, sched._pending_counts)
        self.assertNotIn(w0, sched._node_index_maps)
        self.assert_pending_parity(sched)

        # Drain all remaining items on w1 (including rescheduled uncompleted items from w0).
        w1_queue = [idx for b in w1.batches for idx in b]
        ran = [collection[w0_items[0]]]
        while w1_queue:
            idx = w1_queue.pop(0)
            ran.append(collection[idx])
            before = len(w1.batches)
            sched.mark_test_complete(w1, idx)
            self.assert_pending_parity(sched)
            for new_batch in w1.batches[before:]:
                w1_queue.extend(new_batch)
        # Every single test (including the crashed/uncompleted ones) was scheduled on w1, and none duplicated.
        self.assertEqual(sorted(ran), sorted(collection))
        self.assertEqual(len(ran), len(collection))
        self.assertFalse(sched.has_pending)
        self.assertTrue(sched.tests_finished)


if __name__ == "__main__":
    unittest.main()
