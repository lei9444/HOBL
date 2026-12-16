# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Private-overlay tests for xdist dynamic file-unit discovery and splitting."""
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from xdist._hobl_file_dispatch import (
    FileUnitScheduling,
    can_use_file_dispatch,
    discover_file_units,
    discover_file_units_with_hints,
)
from xdist.remote import Marker, WorkerInteractor


class _FakeConfig:
    def __init__(self, root: Path, args, dist="loadgroup", **opts):
        self.rootpath = root
        self.invocation_params = SimpleNamespace(dir=root)
        self.args = list(args)
        self._dist = dist
        self.option = SimpleNamespace(
            collectonly=opts.get("collectonly", False),
            lf=opts.get("lf", False),
            ff=opts.get("ff", False),
            stepwise=opts.get("stepwise", False),
            pyargs=opts.get("pyargs", False),
            doctestmodules=opts.get("doctestmodules", False),
            keepduplicates=opts.get("keepduplicates", False),
            collect_in_virtualenv=opts.get("collect_in_virtualenv", False),
            ignore=opts.get("ignore", []),
            ignore_glob=opts.get("ignore_glob", []),
        )
        self._ini = {
            "python_files": opts.get("python_files", ["test_*.py", "*_test.py"]),
            "norecursedirs": opts.get("norecursedirs", [".*", "build", "dist"]),
        }

    def getvalue(self, name):
        if name == "dist":
            return self._dist
        return getattr(self.option, name, None)

    def getoption(self, name, default=None):
        return getattr(self.option, name, default)

    def getini(self, name):
        return self._ini.get(name, [])


class _FakeNode:
    def __init__(self, name):
        self.name = name
        self.shutting_down = False
        self.commands = []
        self.shutdown_calls = 0

    def sendcommand(self, name, **kwargs):
        self.commands.append((name, kwargs))

    def shutdown(self):
        self.shutting_down = True
        self.shutdown_calls += 1


class FileDispatchTests(unittest.TestCase):
    def test_can_use_file_dispatch_fallbacks(self):
        with tempfile.TemporaryDirectory(prefix="hobl-fd-check-") as tmp:
            root = Path(tmp)
            tests = root / "tests"
            tests.mkdir()
            (tests / "test_a.py").write_text("def test_a(): pass\n", encoding="utf-8")

            for dist in ("loadgroup", "loadfile", "loadscope"):
                self.assertTrue(can_use_file_dispatch(_FakeConfig(root, ["tests"], dist=dist)))
            for dist in ("each", "load", "worksteal", "no"):
                self.assertFalse(can_use_file_dispatch(_FakeConfig(root, ["tests"], dist=dist)))
            for flag in ("collectonly", "lf", "ff", "stepwise", "pyargs", "doctestmodules", "keepduplicates"):
                self.assertFalse(can_use_file_dispatch(_FakeConfig(root, ["tests"], **{flag: True})))
            self.assertFalse(can_use_file_dispatch(_FakeConfig(root, ["tests/test_a.py::test_a"])))
            self.assertFalse(can_use_file_dispatch(_FakeConfig(root, ["tests/missing.py"])))
            self.assertFalse(can_use_file_dispatch(_FakeConfig(root, [])))
            with patch.dict(os.environ, {"HOBL_XDIST_FILE_DISPATCH": "off"}):
                self.assertFalse(can_use_file_dispatch(_FakeConfig(root, ["tests"])))

    def test_discovery_bundles_direct_and_ancestor_aliases_and_orders_slow_hints(self):
        with tempfile.TemporaryDirectory(prefix="hobl-fd-disc-") as tmp:
            root = Path(tmp)
            tests = root / "tests"
            sub = tests / "sub"
            slow_dir = sub / "slow_pkg"
            ignored_dir = sub / "ignored_dir"
            venv_dir = sub / "fake_venv"
            for d in (sub, slow_dir, ignored_dir, venv_dir):
                d.mkdir(parents=True)

            # Ancestor helper file defines an xdist_group alias outside the arg subdir!
            (tests / "utils.py").write_text(
                'import pytest\nworkdir_lock = pytest.mark.xdist_group("workdir_lock")\n',
                encoding="utf-8",
            )
            (sub / "test_alias_1.py").write_text(
                "from tests.utils import workdir_lock\n@workdir_lock\ndef test_1(): pass\n",
                encoding="utf-8",
            )
            (sub / "test_alias_2.py").write_text(
                "from tests.utils import workdir_lock\n@workdir_lock\ndef test_2(): pass\n",
                encoding="utf-8",
            )
            (sub / "test_direct_a.py").write_text(
                'import pytest\n@pytest.mark.xdist_group("db")\ndef test_a(): pass\n',
                encoding="utf-8",
            )
            (sub / "test_direct_b.py").write_text(
                'import pytest\n@pytest.mark.xdist_group(name="db")\ndef test_b(): pass\n',
                encoding="utf-8",
            )
            # Sibling non-test helper triggers slow-hint propagation for tests in slow_pkg.
            (slow_dir / "helper.py").write_text("import subprocess\n", encoding="utf-8")
            (slow_dir / "test_small_slow.py").write_text("def test_s(): pass\n", encoding="utf-8")
            (sub / "test_fast_big.py").write_text("# " + ("x" * 2000) + "\ndef test_big(): pass\n", encoding="utf-8")
            (sub / "test_fast_small.py").write_text("def test_sm(): pass\n", encoding="utf-8")
            (sub / "test_skip_glob.py").write_text("def test_ig(): pass\n", encoding="utf-8")
            (ignored_dir / "test_ignored.py").write_text("def test_ig2(): pass\n", encoding="utf-8")
            (venv_dir / "pyvenv.cfg").write_text("home = /x\n", encoding="utf-8")
            (venv_dir / "test_in_venv.py").write_text("def test_v(): pass\n", encoding="utf-8")

            cfg = _FakeConfig(
                root,
                ["tests/sub"],
                ignore=["tests/sub/ignored_dir"],
                ignore_glob=["*skip_glob*"],
            )
            units = discover_file_units(cfg)
            flat = [p for u in units for p in u]
            self.assertNotIn("tests/sub/ignored_dir/test_ignored.py", flat)
            self.assertNotIn("tests/sub/test_skip_glob.py", flat)
            self.assertNotIn("tests/sub/fake_venv/test_in_venv.py", flat)

            # Both alias-bundled and direct-bundled groups are atomic multi-file units at the front.
            multi = [set(u) for u in units if len(u) > 1]
            self.assertIn({"tests/sub/test_alias_1.py", "tests/sub/test_alias_2.py"}, multi)
            self.assertIn({"tests/sub/test_direct_a.py", "tests/sub/test_direct_b.py"}, multi)
            self.assertEqual(len(units[0]), 2)
            self.assertEqual(len(units[1]), 2)
            # Slow-hinted file (via sibling helper.py) comes right after multi-file bundles, before big fast file.
            self.assertEqual(units[2], ("tests/sub/slow_pkg/test_small_slow.py",))
            self.assertEqual(units[3], ("tests/sub/test_fast_big.py",))
            self.assertEqual(units[4], ("tests/sub/test_fast_small.py",))
            hinted = discover_file_units_with_hints(cfg)
            self.assertEqual([u for u, _ in hinted], units)
            self.assertTrue(hinted[2][1])
            self.assertFalse(hinted[3][1])
            self.assertFalse(hinted[4][1])

    def test_slow_and_multi_file_units_never_hoard_more_than_one_per_worker(self):
        units = [
            (("bundle_a.py", "bundle_b.py"), False),
            (("slow_0.py",), True),
            (("slow_1.py",), True),
            (("slow_2.py",), True),
            (("fast_0.py",), False),
            (("fast_1.py",), False),
            (("fast_2.py",), False),
        ]
        sched = FileUnitScheduling(None, None, units)
        nodes = [_FakeNode(f"gw{i}") for i in range(5)]
        for n in nodes:
            sched.add_node(n)
        # First 4 workers each receive strictly 1 heavy unit (multi-file bundle or slow-hinted);
        # 5th worker receives 2 normal fast units!
        self.assertEqual([len(n.commands) for n in nodes], [1, 1, 1, 1, 2])
        self.assertEqual(nodes[0].commands[0][1]["paths"], ["bundle_a.py", "bundle_b.py"])
        self.assertFalse(nodes[0].commands[0][1]["pre_split"])
        for i in range(1, 4):
            self.assertEqual(nodes[i].commands[0][1]["paths"], [f"slow_{i - 1}.py"])
            self.assertTrue(nodes[i].commands[0][1]["pre_split"])
        self.assertEqual([c[1]["paths"] for c in nodes[4].commands], [["fast_0.py"], ["fast_1.py"]])
        self.assertTrue(all(not c[1]["pre_split"] for c in nodes[4].commands))

        # If gw1 crashes while running slow_0.py, slow_0.py is requeued with is_slow=True
        # and gw4 (still busy with fast_0/fast_1) does NOT hoard it until idle.
        sched.remove_node(nodes[1])
        self.assertEqual(len(nodes[4].commands), 2)
        sched.mark_file_unit_complete(nodes[4], nodes[4].commands[0][1]["unit_id"])
        # Still has 1 pending fast unit -> does NOT pull slow_0.py yet!
        self.assertEqual(len(nodes[4].commands), 2)
        sched.mark_file_unit_complete(nodes[4], nodes[4].commands[1][1]["unit_id"])
        # Now idle -> pulls slow_0.py with pre_split=True and depth=1 (does not also pull fast_2.py).
        self.assertEqual(len(nodes[4].commands), 3)
        self.assertEqual(nodes[4].commands[2][1]["paths"], ["slow_0.py"])
        self.assertTrue(nodes[4].commands[2][1]["pre_split"])

    def test_scheduler_idle_slow_dispatch_and_crash_requeue(self):
        units = [(f"t{i}.py",) for i in range(4)]
        sched = FileUnitScheduling(None, None, units)
        n0, n1 = _FakeNode("gw0"), _FakeNode("gw1")
        sched.add_node(n0)
        sched.add_node(n1)
        # Each worker buffers 2 normal units when slow queue is empty.
        self.assertEqual(len(n0.commands), 2)
        self.assertEqual(len(n1.commands), 2)

        # Enqueue 2 slow slices while both nodes have pending work -> neither receives a slow slice yet.
        sched.enqueue_slices("slow.py", [(1, 2), (2, 3)])
        self.assertEqual(len(n0.commands), 2)
        self.assertEqual(len(n1.commands), 2)

        # Finish 1 unit on n0 (still has 1 pending) -> still does NOT take a slow slice.
        uid0_a = n0.commands[0][1]["unit_id"]
        uid0_b = n0.commands[1][1]["unit_id"]
        sched.mark_file_unit_complete(n0, uid0_a)
        self.assertEqual(len(n0.commands), 2)

        # Finish 2nd unit on n0 (now idle: len(pend) == 0) -> takes exactly 1 slow slice!
        sched.mark_file_unit_complete(n0, uid0_b)
        self.assertEqual(len(n0.commands), 3)
        self.assertEqual(n0.commands[2][1]["paths"], ["slow.py"])
        self.assertEqual((n0.commands[2][1]["sl_start"], n0.commands[2][1]["sl_end"]), (1, 2))

        # Crash n0 while running slice (1, 2): slice is requeued to front of _slow_queue.
        self.assertIsNone(sched.remove_node(n0))
        self.assertNotIn(n0, sched.nodes)
        # Drain n1's 2 initial units -> n1 becomes idle and picks up requeued (1, 2), then (2, 3), then shuts down.
        uid1_a = n1.commands[0][1]["unit_id"]
        uid1_b = n1.commands[1][1]["unit_id"]
        sched.mark_file_unit_complete(n1, uid1_a)
        sched.mark_file_unit_complete(n1, uid1_b)
        self.assertEqual((n1.commands[2][1]["sl_start"], n1.commands[2][1]["sl_end"]), (1, 2))
        sched.mark_file_unit_complete(n1, n1.commands[2][1]["unit_id"])
        self.assertEqual((n1.commands[3][1]["sl_start"], n1.commands[3][1]["sl_end"]), (2, 3))
        sched.mark_file_unit_complete(n1, n1.commands[3][1]["unit_id"])
        self.assertTrue(n1.shutting_down)
        self.assertTrue(sched.tests_finished)
        self.assertFalse(sched.has_pending)

    def test_worker_time_adaptive_splitting_thresholds_and_guards(self):
        def run_case(paths, item_count, item_duration, grouped=False, pre_split=False):
            events = []
            teardowns = []
            items = [
                SimpleNamespace(
                    nodeid=f"test_f.py::test_{i}" + ("@grp" if grouped else ""),
                    get_closest_marker=lambda name: (object() if grouped and name == "xdist_group" else None),
                )
                for i in range(item_count)
            ]
            session = SimpleNamespace(
                items=[],
                shouldfail=False,
                shouldstop=False,
                testscollected=0,
                _fixturemanager=None,
                _setupstate=SimpleNamespace(stack=[object()], teardown_exact=lambda target: teardowns.append(target)),
                perform_collect=lambda args, genitems: list(items),
            )
            clock = [0.0]

            def run_proto(item, nextitem):
                events.append(("run_item", {"nodeid": item.nodeid}))
                clock[0] += item_duration

            reporter = SimpleNamespace(tests_count=0)
            pm = SimpleNamespace(getplugin=lambda name: reporter if name == "terminalreporter" else None)
            interactor = WorkerInteractor.__new__(WorkerInteractor)
            interactor.config = SimpleNamespace(
                pluginmanager=pm,
                hook=SimpleNamespace(pytest_runtest_protocol=run_proto),
            )
            interactor._lazy_file_dispatch = True
            interactor._all_items = []
            interactor._dir_collector_cache = {}
            queue = [("runfiles", 7, paths, None, None, pre_split), Marker.SHUTDOWN]
            interactor.torun = SimpleNamespace(get=lambda: queue.pop(0))
            interactor.sendevent = lambda name, **kw: events.append((name, kw))
            with patch("xdist.remote.time.perf_counter", side_effect=lambda: clock[0]):
                interactor._run_lazy_file_loop(session)
            return events, teardowns, reporter.tests_count, len(interactor._all_items)

        # Pre-split: small slow-hinted ungrouped file (<= 12 items) splits BEFORE item #0 executes!
        events, teardowns, sugar, kept = run_case(["test_cancel.py"], 4, 0.01, pre_split=True)
        names = [name for name, _ in events]
        self.assertLess(names.index("file_unit_split"), names.index("run_item"))
        splits = [kw for name, kw in events if name == "file_unit_split"]
        self.assertEqual(len(splits), 1)
        self.assertEqual(splits[0]["slices"], [(1, 2), (2, 3), (3, 4)])
        # No negative item_count adjustment needed when pre-splitting.
        self.assertEqual([kw["item_count"] for name, kw in events if name == "file_unit_collected"], [1])
        self.assertEqual((sugar, kept), (1, 1))

        # Large slow-hinted file (> 12 items) does NOT pre-split; falls back cleanly to post-item adaptive split.
        events, _, sugar, kept = run_case(["test_large_slow.py"], 14, 0.10, pre_split=True)
        names = [name for name, _ in events]
        self.assertLess(names.index("run_item"), names.index("file_unit_split"))
        splits = [kw for name, kw in events if name == "file_unit_split"]
        self.assertEqual(splits[0]["slices"], [(1, 5), (5, 9), (9, 13), (13, 14)])
        self.assertEqual([kw["item_count"] for name, kw in events if name == "file_unit_collected"], [14, -13])
        self.assertEqual((sugar, kept), (1, 1))

        # >= 0.25s post-item: splits remaining items 1-by-1.
        events, teardowns, sugar, kept = run_case(["test_f.py"], 6, 0.28)
        splits = [kw for name, kw in events if name == "file_unit_split"]
        self.assertEqual(len(splits), 1)
        self.assertEqual(splits[0]["slices"], [(1, 2), (2, 3), (3, 4), (4, 5), (5, 6)])
        collected_deltas = [kw["item_count"] for name, kw in events if name == "file_unit_collected"]
        self.assertEqual(collected_deltas, [6, -5])
        self.assertEqual((sugar, kept), (1, 1))
        self.assertEqual(len(teardowns), 2)  # keep_session teardown on split + None on shutdown

        # 0.08s <= dur < 0.25s: splits remaining items in chunks of 4.
        events, _, sugar, kept = run_case(["test_f.py"], 10, 0.12)
        splits = [kw for name, kw in events if name == "file_unit_split"]
        self.assertEqual(len(splits), 1)
        self.assertEqual(splits[0]["slices"], [(1, 5), (5, 9), (9, 10)])
        self.assertEqual((sugar, kept), (1, 1))

        # < 0.08s: no split.
        events, _, sugar, kept = run_case(["test_f.py"], 6, 0.05)
        self.assertFalse([kw for name, kw in events if name == "file_unit_split"])
        self.assertEqual((sugar, kept), (6, 6))

        # Grouped file: no pre-split and no post-item split even if pre_split=True and >= 0.25s.
        events, _, sugar, kept = run_case(["test_f.py"], 4, 0.60, grouped=True, pre_split=True)
        self.assertFalse([kw for name, kw in events if name == "file_unit_split"])
        self.assertEqual((sugar, kept), (4, 4))

        # Multi-file unit: no pre-split and no post-item split even if >= 0.25s.
        events, _, sugar, kept = run_case(["test_a.py", "test_b.py"], 4, 0.60, pre_split=True)
        self.assertFalse([kw for name, kw in events if name == "file_unit_split"])
        self.assertEqual((sugar, kept), (4, 4))


if __name__ == "__main__":
    unittest.main()
