# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.
"""Behavior checks run inside the attested coverage/pytest overlay."""
import atexit
from contextlib import closing
import importlib.util
import os
from pathlib import Path
import runpy
import shutil
import sqlite3
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from coverage import CoverageData
from coverage.data import BulkParallelCombiner, combine_parallel_data
from coverage.exceptions import DataError, NoDataError
from _pytest.stash import Stash
from _pytest import unraisableexception as unraisable
from _pytest import pathlib as pytest_pathlib
import pytest_cov.engine as engine


class Item2Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="hobl-item2-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def data(self, name, *, arcs=False, rows=None, context="", tracer=None):
        data = CoverageData(basename=str(self.root / name))
        self.addCleanup(data.close, force=True)
        data.set_context(context)
        (data.add_arcs if arcs else data.add_lines)(rows or {})
        if tracer:
            data.add_file_tracers(tracer)
        data.write()
        return data

    def snapshot(self, data):
        return {path: (sorted(data.arcs(path) if data.has_arcs() else data.lines(path)),
                       data.contexts_by_lineno(path), data.file_tracer(path))
                for path in data.measured_files()}

    def original_combine(self):
        original = Path(sys.prefix) / ("Lib/site-packages" if os.name == "nt" else f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages") / "coverage/data.py"
        spec = importlib.util.spec_from_file_location("stock_coverage_data", original)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.combine_parallel_data

    def test_bulk_line_arc_context_alias_append_and_duplicate_parity(self):
        for arcs in (False, True):
            with self.subTest(arcs=arcs):
                snapshots = []
                sql_snapshots = []
                messages = []
                for label, combine in (("stock", self.original_combine()), ("bulk", combine_parallel_data)):
                    folder = self.root / f"{label}-{arcs}"
                    folder.mkdir()
                    result = self.data(f"{label}-{arcs}/.coverage", arcs=arcs,
                                       rows={"existing.py": {(1, 3)} if arcs else {1, 3}}, context="append")
                    for i in range(5):
                        shard = self.data(f"{label}-{arcs}/.coverage.{i}", arcs=arcs,
                                          rows={"remote\\subject.py": {(i + 1, i + 2)} if arcs else {i + 1, i + 2}},
                                          context=f"test-{i % 2}")
                        shard.touch_files(["unexecuted.py"])
                        shard.write()
                    shutil.copyfile(folder / ".coverage.0", folder / ".coverage.duplicate")
                    alias = SimpleNamespace(map=lambda name: name.replace("remote", "local"))
                    log = []
                    combine(result, aliases=alias, strict=True, message=log.append)
                    snapshots.append(self.snapshot(result))
                    with result._connect() as db:
                        raw = db.con
                        table = "arc" if arcs else "line_bits"
                        measures = "fromno, tono" if arcs else "numbits"
                        sql_snapshots.append(raw.execute(
                            f"SELECT file.path, context.context, {measures} FROM {table} "
                            f"JOIN file ON file.id={table}.file_id JOIN context ON context.id={table}.context_id "
                            f"ORDER BY file.path, context.context, {measures}").fetchall())
                        sql_snapshots[-1].extend(raw.execute(
                            "SELECT file.path, tracer.tracer FROM tracer JOIN file ON file.id=tracer.file_id ORDER BY file.path"
                        ).fetchall())
                    result.close(force=True)
                    self.assertFalse(list(folder.glob(".coverage.*")))
                    messages.append(log)
                self.assertEqual(snapshots[0], snapshots[1])
                self.assertEqual(sql_snapshots[0], sql_snapshots[1])
                self.assertEqual(messages[0], messages[1])

    def test_empty_source_tracers_atomic_errors_and_schema_warnings(self):
        warnings = []
        result = self.data("main", rows={"common.py": {1}}, tracer={"common.py": "plugin-a"})
        result._warn = warnings.append
        bad = self.data("main.bad", rows={"common.py": {2}, "must-not-leak.py": {9}},
                        context="bad-context", tracer={"common.py": "plugin-b"})
        duplicate = self.root / "main.badcopy"
        shutil.copyfile(bad.data_filename(), duplicate)
        good = self.data("main.good", rows={"common.py": set(), "good.py": {3}}, context="good")
        # Empty, unexecuted source entries must not conflict with an actual tracer.
        combine_parallel_data(result)
        self.assertEqual(result.lines("good.py"), [3])
        self.assertNotIn("must-not-leak.py", result.measured_files())
        self.assertNotIn("bad-context", result.measured_contexts())
        self.assertEqual(result.file_tracer("common.py"), "plugin-a")
        self.assertTrue(Path(bad.data_filename()).exists() and duplicate.exists())
        self.assertEqual(len(warnings), 2)
        self.assertFalse(Path(good.data_filename()).exists())
        invalid = self.root / "main.invalid"
        invalid.write_bytes(b"not SQLite")
        wrong = self.data("main.wrong", rows={"schema.py": {1}})
        wrong.close(force=True)
        with closing(sqlite3.connect(wrong.data_filename())) as db, db:
            db.execute("UPDATE coverage_schema SET version=-1")
        combiner = BulkParallelCombiner(result)
        combiner.add_file(str(invalid))
        combiner.add_file(wrong.data_filename())
        self.assertEqual(combiner.errored, 2)
        self.assertTrue(invalid.exists() and Path(wrong.data_filename()).exists())
        self.assertNotIn("schema.py", result.measured_files())

    def test_bulk_line_bits_are_inserted_in_file_context_index_order(self):
        for append in (False, True):
            with self.subTest(append=append):
                name = f"ordered-{append}"
                result = self.data(name, rows={"existing.py": {7}} if append else {}, context="append")
                shards = [
                    self.data(name + ".worker1", rows={"one.py": {1}, "two.py": {2}, "three.py": {3}}, context="test_b"),
                    self.data(name + ".worker2", rows={"three.py": {4}, "one.py": {5}, "two.py": {6}}, context="test_a"),
                ]
                combiner = BulkParallelCombiner(result)
                for shard in shards:
                    combiner.add_file(shard.data_filename(), keep=True)
                # Exercise genuinely interleaved keys before the final batched insert.
                keys = list(combiner.merged_bits)
                self.assertNotEqual(keys, sorted(keys))
                combiner.finish()
                with result._connect() as db:
                    rows = db.con.execute("SELECT file_id, context_id, numbits FROM line_bits ORDER BY rowid").fetchall()
                self.assertEqual([row[:2] for row in rows], sorted(combiner.merged_bits))
                self.assertEqual({row[:2]: row[2] for row in rows}, combiner.merged_bits)
                self.assertEqual(set(result.lines("one.py")), {1, 5})
                result.set_query_context("test_a")
                self.assertEqual(result.lines("one.py"), [5])

    def test_mode_mismatch_slug_and_invalid_tables_preserve_accumulator(self):
        result = self.data("main", rows={"one.py": {1}})
        branch = self.data("branch", arcs=True, rows={"branch.py": {(1, 2)}})
        combine = BulkParallelCombiner(result)
        combine._ensure_init()
        with self.assertRaises(DataError) as exc:
            combine._ingest_shard(branch.data_filename())
        self.assertEqual(exc.exception.slug, "cant-combine")
        self.assertEqual(set(combine.file_to_id), {"one.py"})
        broken = self.data("broken", rows={"broken.py": {3}})
        broken.close(force=True)
        with closing(sqlite3.connect(broken.data_filename())) as db, db:
            db.execute("DROP TABLE context")
        with self.assertRaisesRegex(DataError, "Couldn't use data file"):
            combine._ingest_shard(broken.data_filename())
        self.assertEqual(set(combine.file_to_id), {"one.py"})

    def test_alias_collision_checks_tracers_before_committing_and_merges_bitmaps(self):
        result = self.data("main")
        combiner = BulkParallelCombiner(result, aliases=SimpleNamespace(map=lambda name: "mapped.py"))
        bad = self.data("bad", rows={"one.py": {1}, "two.py": {2}}, tracer={"one.py": "plugin"})
        combiner._ensure_init()
        with self.assertRaisesRegex(DataError, "Conflicting mapped"):
            combiner._ingest_shard(bad.data_filename())
        self.assertEqual(combiner.file_to_id, {})
        self.assertIs(combiner.has_arcs, False)  # The existing empty target was already in line mode.
        good = self.data("good", rows={"one.py": {1}, "two.py": {3}})
        combiner.add_file(good.data_filename(), keep=True)
        combiner.finish()
        self.assertEqual(result.lines("mapped.py"), [1, 3])

    def test_keep_strict_self_memory_fallback_and_failed_write_retains_shards(self):
        result = self.data("main")
        with self.assertRaisesRegex(NoDataError, "No data"):
            combine_parallel_data(result, strict=True)
        combine_parallel_data(result, data_paths=[result.data_filename()])
        self.assertTrue(Path(result.data_filename()).exists())
        shard = self.data("main.worker", rows={"x.py": {1}})
        combine = BulkParallelCombiner(result)
        combine.add_file(shard.data_filename())
        self.assertTrue(Path(shard.data_filename()).exists(), "Shards must survive until the merged transaction commits")
        with patch.object(result, "_connect", side_effect=DataError("write denied")):
            with self.assertRaisesRegex(DataError, "write denied"):
                combine.finish()
        self.assertTrue(Path(shard.data_filename()).exists())
        combine.finish(keep=True)
        self.assertEqual(result.lines("x.py"), [1])
        # Explicit keep=True is honored when requested at ingestion too.
        kept = self.data("kept", rows={"y.py": {2}})
        combine_parallel_data(result, data_paths=[kept.data_filename()], keep=True)
        self.assertTrue(Path(kept.data_filename()).exists())
        memory = CoverageData(no_disk=True)
        self.addCleanup(memory.close, force=True)
        combine_parallel_data(memory, data_paths=[kept.data_filename()], keep=True)
        self.assertEqual(memory.lines("y.py"), [2])
        bad = self.root / "onlybad"
        bad.write_bytes(b"invalid")
        with self.assertRaisesRegex(NoDataError, "No usable"):
            combine_parallel_data(result, data_paths=[str(bad)], strict=True)
        self.assertTrue(bad.exists())

    def test_master_finish_releases_combiner_on_success_and_failure(self):
        for failure in (False, True):
            master = engine.DistMaster.__new__(engine.DistMaster)
            master.topdir = os.getcwd()
            master.cov = SimpleNamespace(stop=Mock(), save=Mock(), _collector=SimpleNamespace(data={}), _data=None)
            original = master.cov
            master.combining_cov = SimpleNamespace(save=Mock(), _message=Mock())
            combiner = Mock(combined_any=True)
            if failure:
                combiner.finish.side_effect = DataError("injected combine failure")
            master._bulk_combiner = combiner
            if failure:
                with self.assertRaisesRegex(DataError, "injected"):
                    master.finish()
            else:
                master.finish()
                original.save.assert_not_called()
                master.combining_cov.save.assert_called_once()
            self.assertIsNone(master._bulk_combiner)

    def test_unconfigure_avoids_second_full_gc_but_preserves_early_abort_and_hook_cleanup(self):
        for unconfigured in (False, True):
            config = SimpleNamespace(stash=Stash(), add_cleanup=Mock())
            previous = sys.unraisablehook
            try:
                unraisable.pytest_configure(config)
                with patch.object(unraisable.gc, "collect", return_value=0) as collect:
                    if unconfigured:
                        unraisable.pytest_unconfigure(config)
                    callback = config.add_cleanup.call_args.args[0]
                    callback()
                self.assertEqual([c.args for c in collect.call_args_list], [(), (0,)] if unconfigured else [()])
                self.assertIs(sys.unraisablehook, previous)
                self.assertNotIn(unraisable.unraisable_exceptions, config.stash)
                self.assertNotIn(unraisable._unconfigured_gc_ran, config.stash)
            finally:
                sys.unraisablehook = previous

    def test_parallel_rmrf_readonly_trees_links_and_oserror_fallback(self):
        if sys.platform != "win32":
            self.skipTest("Windows-only removal")
        for count in (3, 4, 8):
            root = self.root / f"tree-{count}"
            root.mkdir()
            for i in range(count):
                path = root / str(i) / ".git" / "objects"
                path.mkdir(parents=True)
                file = path / "object"
                file.write_text("readonly")
                file.chmod(stat.S_IREAD)
            outside = self.root / f"outside-{count}"
            outside.mkdir()
            (outside / "preserve").write_text("outside")
            (root / "linked").symlink_to(outside, target_is_directory=True)
            from concurrent.futures import ThreadPoolExecutor
            with patch("concurrent.futures.ThreadPoolExecutor", wraps=ThreadPoolExecutor) as pool:
                pytest_pathlib.rm_rf(root)
            self.assertEqual(pool.call_count, int(count >= 4))
            self.assertFalse(root.exists())
            self.assertTrue((outside / "preserve").exists())
        root = self.root / "fallback"
        root.mkdir()
        actual = os.scandir
        calls = 0
        def once(path):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise OSError("enumeration failure")
            return actual(path)
        with patch.object(pytest_pathlib.os, "scandir", side_effect=once):
            pytest_pathlib.rm_rf(root)
        self.assertFalse(root.exists())

    def test_fast_controller_exit_handlers_flush_guards_and_failure_status(self):
        import pytest
        main = Path(pytest.__file__).with_name("__main__.py")
        class Exited(BaseException):
            pass
        native = __import__("nt" if os.name == "nt" else "posix")
        for trace, profile, worker, code in ((False, False, "", 0), (True, False, "", 0),
                                            (False, True, "", 0), (False, False, "gw0", 0),
                                            (False, False, "", 3)):
            with patch("_pytest.config._console_main", return_value=code), \
                    patch.object(sys, "gettrace", return_value=object() if trace else None), \
                    patch.object(sys, "getprofile", return_value=object() if profile else None), \
                    patch.dict(os.environ, PYTEST_XDIST_WORKER=worker), \
                    patch.object(atexit, "_run_exitfuncs") as handlers, \
                    patch.object(native, "_exit", side_effect=Exited) as raw:
                if trace or profile or worker:
                    with self.assertRaises(SystemExit) as exit_status:
                        runpy.run_path(str(main), run_name="__main__")
                    self.assertEqual(exit_status.exception.code, code)
                    raw.assert_not_called()
                    handlers.assert_not_called()
                else:
                    with self.assertRaises(Exited):
                        runpy.run_path(str(main), run_name="__main__")
                    raw.assert_called_once_with(code)
                    handlers.assert_called_once()
        for failed in (False, True):
            def run_handlers():
                if failed:
                    sys.unraisablehook(SimpleNamespace())
            with patch("_pytest.config._console_main", return_value=0), \
                    patch.object(sys, "gettrace", return_value=None), patch.object(sys, "getprofile", return_value=None), \
                    patch.dict(os.environ, PYTEST_XDIST_WORKER=""), patch.object(sys, "unraisablehook") as error_hook, \
                    patch.object(atexit, "_run_exitfuncs", side_effect=run_handlers), \
                    patch.object(native, "_exit", side_effect=Exited) as raw:
                with self.assertRaises(Exited):
                    runpy.run_path(str(main), run_name="__main__")
                raw.assert_called_once_with(int(failed))
                self.assertEqual(error_hook.call_count, int(failed))
        with patch("_pytest.config._console_main", return_value=2), \
                patch.object(sys, "gettrace", return_value=None), patch.object(sys, "getprofile", return_value=None), \
                patch.dict(os.environ, PYTEST_XDIST_WORKER=""), patch.object(native, "_exit", None), \
                patch.object(atexit, "_run_exitfuncs") as handlers:
            with self.assertRaises(SystemExit) as exit_status:
                runpy.run_path(str(main), run_name="__main__")
            self.assertEqual(exit_status.exception.code, 2)
            handlers.assert_not_called()
        for code in (0, 3):
            with patch("_pytest.config._console_main", return_value=code), \
                    patch.object(sys, "gettrace", return_value=None), patch.object(sys, "getprofile", return_value=None), \
                    patch.dict(os.environ, PYTEST_XDIST_WORKER=""), patch.object(atexit, "_run_exitfuncs"), \
                    patch.object(sys, "stdout", SimpleNamespace(flush=Mock(side_effect=ValueError("closed stream")))), \
                    patch.object(native, "_exit") as raw:
                with self.assertRaises(SystemExit) as exit_status:
                    runpy.run_path(str(main), run_name="__main__")
                self.assertEqual(exit_status.exception.code, code or 1)
                raw.assert_not_called()


if __name__ == "__main__":
    unittest.main()
