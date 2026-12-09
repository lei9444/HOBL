# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Exercise the private buffered coverage overlay, not installed packages."""
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from coverage import CoverageData
from coverage.collector import Collector
from coverage.data import combine_parallel_data
from coverage.exceptions import DataError
from coverage.sqlitedb import SqliteDb


class WatchedSet(set):
    def __init__(self, values=()):
        super().__init__(values)
        self.copies = self.clears = 0

    def copy(self):
        self.copies += 1
        return super().copy()

    def clear(self):
        self.clears += 1
        super().clear()


class BufferedLinesTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="buffered-lines-fixture-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def data(self, name="data", **options):
        data = CoverageData(basename=str(self.root / name), **options)
        self.addCleanup(data.close, force=True)
        return data

    def collector(self, branch=False, packed=False):
        collector = Collector.__new__(Collector)
        collector.data = {"empty.py": WatchedSet()}
        collector.data_lock = None
        collector.tracers = [Mock(activity=Mock(return_value=True))]
        collector.covdata = Mock()
        collector.file_mapper = lambda filename: filename
        collector.file_tracers = {}
        collector.disabled_plugins = set()
        collector.branch = branch
        collector.core = SimpleNamespace(packed_arcs=packed)
        return collector

    def test_empty_collector_sets_are_not_copied_or_cleared(self):
        for branch, packed in ((False, False), (True, False), (True, True)):
            with self.subTest(branch=branch, packed=packed):
                collector = self.collector(branch, packed)
                empty = collector.data["empty.py"]
                self.assertTrue(collector.flush_data())
                self.assertEqual((empty.copies, empty.clears), (0, 0))
                if branch:
                    collector.covdata.add_lines.assert_not_called()
                else:
                    collector.covdata.add_lines.assert_called_once_with({})
                collector.covdata.add_file_tracers.assert_not_called()
                collector.tracers[0].reset_activity.assert_called_once()
                values = [(1, 2)] if branch and not packed else [(2 << 28) | 1] if packed else [1, 2]
                full = collector.data["full.py"] = WatchedSet(values)
                collector.covdata.reset_mock()
                collector.flush_data()
                self.assertEqual((full.copies, full.clears), (1, 1))
                self.assertEqual((empty.copies, empty.clears), (0, 0))
                if branch:
                    recorded = collector.covdata.add_arcs.call_args.args[0]
                    self.assertEqual(set(recorded["full.py"]), {(1, 2)})
                else:
                    collector.covdata.add_lines.assert_called_once_with({"full.py": {1, 2}})

    def test_nonempty_file_tracer_mapping_and_disabled_plugins_are_preserved(self):
        collector = self.collector()
        collector.file_tracers = {"first.py": "plugin", "second.py": "disabled"}
        collector.disabled_plugins = {"disabled"}
        collector.flush_data()
        collector.covdata.add_file_tracers.assert_called_once_with({"first.py": "plugin"})

    def test_empty_controller_can_touch_source_files_before_combining_workers(self):
        collector = self.collector()
        collector.covdata = controller = self.data("controller")
        collector.flush_data()
        controller.touch_files(["unexecuted.py"])
        self.assertEqual(controller.lines("unexecuted.py"), [])
        worker = self.data("worker")
        worker.set_context("test_worker")
        worker.add_lines({"executed.py": {1, 3}})
        controller.update(worker)
        controller.set_query_context("test_worker")
        self.assertEqual(set(controller.lines("executed.py")), {1, 3})

    def test_add_lines_buffers_without_connecting_and_owns_input_sets(self):
        data = self.data()
        supplied = {1, 2}
        with patch.object(data, "_connect", side_effect=AssertionError("Premature SQLite access")):
            data.set_context("test_a")
            data.add_lines({"f.py": supplied, "empty.py": set()})
            supplied.add(99)
            data.add_lines({"f.py": {3}})
            data.set_context("test_b")
            data.add_lines({"f.py": {4}})
        self.assertFalse(Path(data.data_filename()).exists())
        self.assertTrue(data._has_lines)
        self.assertEqual(data._pending_lines, {"test_a": {"f.py": {1, 2, 3}, "empty.py": set()},
                                              "test_b": {"f.py": {4}}})
        data.write()
        self.assertFalse(data._pending_lines)
        self.assertEqual(set(data.lines("f.py")), {1, 2, 3, 4})
        self.assertEqual(data.lines("empty.py"), [])
        self.assertEqual(data.measured_contexts(), {"test_a", "test_b"})
        data.set_query_context("test_a")
        self.assertEqual(set(data.lines("f.py")), {1, 2, 3})

    def test_reads_queries_and_serialization_flush_each_fresh_buffer(self):
        actions = {
            "lines": lambda d: self.assertEqual(set(d.lines("f.py")), {1, 3}),
            "files": lambda d: self.assertEqual(d.measured_files(), {"f.py"}),
            "contexts": lambda d: self.assertEqual(d.measured_contexts(), {"ctx"}),
            "bool": lambda d: self.assertTrue(bool(d)),
            "has_arcs": lambda d: self.assertFalse(d.has_arcs()),
            "read": lambda d: d.read(),
            "query": lambda d: d.set_query_context("ctx"),
            "tracers": lambda d: d.add_file_tracers({"f.py": "plugin"}),
        }
        for name, action in actions.items():
            with self.subTest(action=name):
                data = self.data(name)
                data.set_context("ctx")
                data.add_lines({"f.py": {1, 3}})
                self.assertTrue(data._pending_lines)
                action(data)
                self.assertFalse(data._pending_lines)
                self.assertEqual(set(data.lines("f.py")), {1, 3})
        memory = self.data("memory", no_disk=True)
        memory.set_context("ctx")
        memory.add_lines({"f.py": {1, 3}})
        encoded = memory.dumps()
        self.assertFalse(memory._pending_lines)
        restored = self.data("restored", no_disk=True)
        restored.loads(encoded)
        self.assertEqual(set(restored.lines("f.py")), {1, 3})
        self.assertEqual(restored.measured_contexts(), {"ctx"})

    def test_first_flush_skips_old_line_queries_and_repeated_context_unions(self):
        data = self.data()
        for context in ("a", "b"):
            data.set_context(context)
            data.add_lines({"f.py": {1}})
        statements = []
        native = SqliteDb._execute
        def execute(db, sql, parameters=()):
            statements.append((sql, tuple(parameters)))
            return native(db, sql, parameters)
        with patch.object(SqliteDb, "_execute", execute):
            data.write()
        self.assertFalse([sql for sql, _ in statements if "SELECT" in sql.upper() and "line_bits" in sql])
        data.set_context("a")
        data.add_lines({"f.py": {2}})
        data.set_context("new")
        data.add_lines({"f.py": {3}})
        statements.clear()
        with patch.object(SqliteDb, "_execute", execute):
            data.write()
        queries = [(sql, params) for sql, params in statements if "SELECT" in sql.upper() and "line_bits" in sql]
        self.assertEqual(len(queries), 1)
        self.assertIn("WHERE context_id = ?", queries[0][0])
        data.set_query_context("a")
        self.assertEqual(set(data.lines("f.py")), {1, 2})
        data.set_query_context("new")
        self.assertEqual(data.lines("f.py"), [3])
        data.set_query_context("b")
        self.assertEqual(data.lines("f.py"), [1])

    def test_many_contexts_flush_in_one_data_transaction(self):
        data = self.data()
        data.add_lines({})  # Initialize schema outside the transaction count.
        with patch.object(data, "_connect", side_effect=AssertionError("Context switch wrote SQLite")):
            for i in range(100):
                data.set_context(f"context-{i}")
                data.add_lines({"f.py": {i + 1}})
        exits = []
        original = SqliteDb.__exit__
        def exiting(db, *args):
            exits.append(db.filename)
            return original(db, *args)
        with patch.object(SqliteDb, "__exit__", exiting):
            data.write()
        self.assertEqual(exits, [data.data_filename()])
        self.assertEqual(len(data.measured_contexts()), 100)
        self.assertEqual(set(data.lines("f.py")), set(range(1, 101)))

    def test_save_updates_hash_before_rename_and_workers_can_be_combined(self):
        data = self.data(".coverage", suffix=True)
        data.set_context("ctx")
        data.add_lines({"f.py": {1}})
        before = data._data_hash()
        data.write()
        first = data.data_filename()
        self.assertNotEqual(data._data_hash(), before)
        self.assertTrue(first.endswith(f".H{data._data_hash()}h"))
        self.assertTrue(Path(first).is_file())
        data.add_lines({"f.py": {2}})
        data.write()
        second = data.data_filename()
        self.assertNotEqual(first, second)
        self.assertFalse(Path(first).exists())
        self.assertTrue(second.endswith(f".H{data._data_hash()}h"))
        other = self.data(".coverage", suffix="worker")
        other.add_lines({"f.py": {3}})
        other.write()
        merged = self.data(".coverage")
        combine_parallel_data(merged)
        self.assertFalse(list(self.root.glob(".coverage.*")))
        self.assertEqual(set(merged.lines("f.py")), {1, 2, 3})

    def test_update_flushes_both_and_preserves_contexts_in_memory_and_on_disk(self):
        for memory in (False, True):
            with self.subTest(memory=memory):
                left = self.data(f"left-{memory}", no_disk=memory)
                right = self.data(f"right-{memory}", no_disk=memory)
                left.set_context("left")
                left.add_lines({"f.py": {1}})
                right.set_context("right")
                right.add_lines({"f.py": {2}})
                left.update(right)
                self.assertFalse(left._pending_lines or right._pending_lines)
                self.assertEqual(set(left.lines("f.py")), {1, 2})
                self.assertEqual(left.measured_contexts(), {"left", "right"})

    def test_erase_empty_input_conflicts_readonly_and_fork_guards(self):
        data = self.data()
        data.add_lines({"old.py": {1}})
        data.erase()
        self.assertFalse(data._pending_lines)
        self.assertFalse(bool(data))
        data.add_lines({"new.py": {2}})
        self.assertEqual(data.measured_files(), {"new.py"})
        empty = self.data("empty")
        empty.add_lines({})
        self.assertFalse(empty._pending_lines)
        self.assertTrue(empty._has_lines)
        self.assertTrue(Path(empty.data_filename()).exists())
        for values in ({}, {"f.py": {1}}):
            readonly = self.data("readonly", read_only=True)
            with self.assertRaisesRegex(DataError, "read-only"):
                readonly.add_lines(values)
            self.assertFalse(readonly._pending_lines)
        arcs = self.data("arcs")
        arcs.add_arcs({"f.py": {(1, 2)}})
        with self.assertRaisesRegex(DataError, "line measurements"):
            arcs.add_lines({"f.py": {1}})
        pending = self.data("pending")
        pending.add_lines({"f.py": {1}})
        with self.assertRaisesRegex(DataError, "branch measurements"):
            pending.add_arcs({"f.py": {(1, 2)}})
        forked = self.data("forked", suffix=True)
        forked.add_lines({"parent.py": {1}})
        parent_pid, parent_filename = forked._pid, forked.data_filename()
        with patch("coverage.sqldata.os.getpid", return_value=parent_pid + 1):
            forked.add_lines({"child.py": {2}})
            self.assertEqual(forked._pid, parent_pid + 1)
            self.assertNotEqual(forked.data_filename(), parent_filename)
            self.assertEqual(forked.measured_files(), {"child.py"})
        self.assertFalse(Path(parent_filename).exists())

    def test_failed_flush_keeps_pending_and_threaded_context_batches_are_not_lost(self):
        data = self.data()
        data.add_lines({"first.py": {1}})
        with patch.object(data, "_connect", side_effect=OSError("injected database failure")):
            with self.assertRaisesRegex(OSError, "injected"):
                data.write()
        self.assertEqual(data._pending_lines, {"": {"first.py": {1}}})
        errors = []
        def add_contexts(worker):
            try:
                for i in range(50):
                    with data._lock:
                        data.set_context(f"worker{worker}-{i}")
                        data.add_lines({"f.py": {worker + 1}})
            except BaseException as error:
                errors.append(error)
        threads = [threading.Thread(target=add_contexts, args=(i,)) for i in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
            self.assertFalse(thread.is_alive())
        self.assertFalse(errors, errors)
        data.write()
        self.assertEqual(len(data.measured_contexts()), 201)
        self.assertEqual(set(data.lines("f.py")), {1, 2, 3, 4})


if __name__ == "__main__":
    unittest.main()
