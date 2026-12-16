# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Parity and overlap tests for coverage-parser-fast.patch and xdist_fast_discover."""
import importlib.util
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
FASTAPI_LOCAL = Path(r"G:\HOBL\FastAPI")


def _has_coverage_7172():
    try:
        from importlib.metadata import distribution
        return distribution("coverage").version == "7.17.2"
    except Exception:
        return False


def _has_xdist_380():
    try:
        from importlib.metadata import distribution
        return distribution("pytest-xdist").version == "3.8.0"
    except Exception:
        return False


def _load_patched_parser(tmp_dir: Path):
    import coverage.parser as stock_parser

    git = shutil.which("git")
    assert git, "git is required"
    dst = tmp_dir / "coverage"
    dst.mkdir(parents=True)
    src_file = Path(stock_parser.__file__).resolve(strict=True)
    target = dst / "parser.py"
    target.write_bytes(src_file.read_bytes().replace(b"\r\n", b"\n"))
    res = subprocess.run(
        [git, "apply", "--unsafe-paths", "-p1", "--directory", str(tmp_dir),
         str((ROOT / "coverage-parser-fast.patch").resolve())],
        capture_output=True, text=True,
    )
    assert res.returncode == 0, res.stderr
    spec = importlib.util.spec_from_file_location("_hobl_fast_parser_mod", target)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return stock_parser, mod


@unittest.skipUnless(_has_coverage_7172(), "Requires coverage 7.17.2")
class CovFastParserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="hobl-fast-parser-")
        cls.stock_mod, cls.fast_mod = _load_patched_parser(Path(cls._tmp.name))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _assert_same_parse(self, source: str, exclude: str | None = None, check_arcs: bool = True, label: str = "case"):
        sp = self.stock_mod.PythonParser(text=source, filename=f"{label}.py", exclude=exclude)
        fp = self.fast_mod.PythonParser(text=source, filename=f"{label}.py", exclude=exclude)
        s_err = f_err = None
        try:
            sp.parse_source()
        except Exception as exc:
            s_err = (type(exc).__name__, str(exc))
        try:
            fp.parse_source()
        except Exception as exc:
            f_err = (type(exc).__name__, str(exc))
        if s_err is not None or f_err is not None:
            self.assertIsNotNone(s_err, f"{label}: fast raised {f_err} but stock succeeded")
            self.assertIsNotNone(f_err, f"{label}: stock raised {s_err} but fast succeeded")
            self.assertEqual(s_err[0], f_err[0], f"{label}: error type mismatch {s_err} vs {f_err}")
            return
        self.assertEqual(fp.statements, sp.statements, f"{label}: statements mismatch")
        self.assertEqual(fp.excluded, sp.excluded, f"{label}: excluded mismatch")
        self.assertEqual(fp.raw_statements, sp.raw_statements, f"{label}: raw_statements mismatch")
        self.assertEqual(fp.raw_docstrings, sp.raw_docstrings, f"{label}: raw_docstrings mismatch")
        self.assertEqual(fp.multiline_map, sp.multiline_map, f"{label}: multiline_map mismatch")
        if check_arcs:
            self.assertEqual(fp.arcs(), sp.arcs(), f"{label}: arcs mismatch")
        if exclude:
            self.assertEqual(fp.lines_matching(exclude), sp.lines_matching(exclude), f"{label}: lines_matching mismatch")
        self.assertEqual(self.fast_mod.multiline_map_from_text(source), self.stock_mod.multiline_map_from_text(source),
                         f"{label}: multiline_map_from_text mismatch")

    def test_edge_cases_match_stock_parser_exactly(self):
        exclude = r"(?:#\s*pragma[:\s]*no\s*cover|if\s+TYPE_CHECKING:)"
        cases = {
            "empty": "",
            "comments_only": "# just a comment\n   # another\n",
            "no_trailing_nl": "x = 1",
            "multiline_and_fstring": (
                "a = (\n"
                "    1 +\n"
                "    2\n"
                ")\n"
                "b = f\"{a:02d}\"\n"
                "c = \"\"\"\n"
                "line1\n"
                "line2\n"
                "\"\"\"\n"
                "d = 1 + \\\n"
                "    2\n"
            ),
            "pragmas_and_suites": (
                "if True:  # pragma: no cover\n"
                "    a = 1\n"
                "    if False:\n"
                "        b = 2\n"
                "c = 3\n"
                "if a == (\n"
                "    1\n"
                "):  # pragma: no cover\n"
                "    d = 4\n"
                "if c: e = 5  # pragma: no cover\n"
                "f = 6\n"
            ),
            "decorators_and_docstrings": (
                "\"\"\"Module\n"
                "docstring.\"\"\"\n"
                "def deco(fn): return fn\n"
                "@deco  # pragma: no cover\n"
                "def skipped(x):\n"
                "    \"\"\"Fn doc.\"\"\"\n"
                "    return x + 1\n"
                "@deco\n"
                "async def kept(x):\n"
                "    \"\"\"Async doc.\"\"\"\n"
                "    return x\n"
                "class C:\n"
                "    \"\"\"Class doc.\"\"\"\n"
                "    if TYPE_CHECKING:\n"
                "        val: int\n"
                "    def m(self):\n"
                "        return 1\n"
            ),
            "match_case_irrefutable": (
                "def classify(v):\n"
                "    match v:\n"
                "        case 1:\n"
                "            return 'one'\n"
                "        case 2:\n"
                "            return 'two'  # pragma: no cover\n"
                "        case _:\n"
                "            return 'other'  # pragma: no cover\n"
            ),
            "match_case_refutable_and_guarded": (
                "def classify2(v):\n"
                "    match v:\n"
                "        case x if x > 0:\n"
                "            return x  # pragma: no cover\n"
                "        case other:\n"
                "            y = 1\n"
                "            return y\n"
            ),
            "syntax_error": "def broken(:\n    pass\n",
            "indentation_error": "if True:\n  a = 1\n b = 2\n",
            "unclosed_paren": "x = (\n    1 +\n    2\n",
        }
        for name, src in cases.items():
            with self.subTest(case=name):
                self._assert_same_parse(src, exclude=exclude, label=name)
                self._assert_same_parse(src, exclude=None, label=f"{name}_no_excl")

    def test_fallback_when_show_tokens_or_no_c_tokenizer(self):
        src = "x = (\n    1\n)\n"
        fp = self.fast_mod.PythonParser(text=src, filename="fb.py")
        fp.show_tokens = True
        with patch("sys.stdout", new_callable=io.StringIO):
            fp.parse_source()
        self.assertEqual(fp.statements, {1})
        with patch.object(self.fast_mod, "_TokenizerIter", None):
            fp2 = self.fast_mod.PythonParser(text=src, filename="fb2.py")
            fp2.parse_source()
            self.assertEqual(fp2.statements, {1})
            self.assertEqual(self.fast_mod.multiline_map_from_text(src), {1: 1, 2: 1, 3: 1})

    @unittest.skipUnless(FASTAPI_LOCAL.is_dir(), "Requires local G:\\HOBL\\FastAPI checkout")
    def test_zero_mismatches_across_local_fastapi_repo(self):
        exclude = r"(?:#\s*pragma[:\s]*no\s*cover|if\s+TYPE_CHECKING:)"
        files = sorted(
            p for p in FASTAPI_LOCAL.rglob("*.py")
            if ".venv" not in p.parts and ".git" not in p.parts
        )
        self.assertGreater(len(files), 500)
        for path in files:
            src = path.read_text(encoding="utf-8", errors="ignore")
            self._assert_same_parse(src, exclude=exclude, check_arcs=False, label=str(path))


class XdistFastDiscoverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("hobl_fd_mod", ROOT / "hobl_xdist_file_dispatch.py")
        cls.fd = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.fd)

    def _make_config(self, base: Path, args, ignores=(), ignore_globs=()):
        return SimpleNamespace(
            invocation_params=SimpleNamespace(dir=base),
            rootpath=base,
            args=list(args),
            getini=lambda k: ["test_*.py", "*_test.py"] if k == "python_files" else [".*", "__pycache__", "build", "dist", ".venv"],
            getoption=lambda k, d=None: ignores if k == "ignore" else (ignore_globs if k == "ignore_glob" else d),
        )

    def test_fast_discover_matches_stock_exactly_on_fixture_tree(self):
        with tempfile.TemporaryDirectory(prefix="hobl-fast-disc-") as td:
            root = Path(td)
            tests = root / "tests"
            sub = tests / "sub"
            sub.mkdir(parents=True)
            (root / "tests" / "helpers.py").write_text(
                "import pytest\nmy_lock = pytest.mark.xdist_group('shared_lock')\n", encoding="utf-8"
            )
            (sub / "_slow_helper.py").write_text("import subprocess\n", encoding="utf-8")
            (tests / "test_a.py").write_text("@my_lock\ndef test_1(): pass\n", encoding="utf-8")
            (tests / "test_b.py").write_text("@my_lock\ndef test_2(): pass\n", encoding="utf-8")
            (sub / "test_c.py").write_text("def test_3(): pass\n", encoding="utf-8")
            (tests / "test_ignored.py").write_text("def test_skip(): pass\n", encoding="utf-8")
            (tests / "test_glob_skip.py").write_text("def test_skip2(): pass\n", encoding="utf-8")
            venv = tests / "local_venv"
            venv.mkdir()
            (venv / "pyvenv.cfg").write_text("home = x\n", encoding="utf-8")
            (venv / "test_inside_venv.py").write_text("def test_v(): pass\n", encoding="utf-8")

            cfg = self._make_config(
                root, ["tests"],
                ignores=[str(tests / "test_ignored.py")],
                ignore_globs=["*glob_skip*"],
            )
            with patch.dict(os.environ, {"HOBL_XDIST_FAST_DISCOVER": "off"}):
                off_units = self.fd.discover_file_units_with_hints(cfg)
            with patch.dict(os.environ, {"HOBL_XDIST_FAST_DISCOVER": "on"}):
                on_units = self.fd.discover_file_units_with_hints(cfg)
            self.assertEqual(on_units, off_units)
            self.assertEqual(len(on_units), 2)
            self.assertEqual(on_units[0], (("tests/test_a.py", "tests/test_b.py"), False))
            self.assertEqual(on_units[1], (("tests/sub/test_c.py",), True))

    def test_fast_discover_propagates_slow_hints_from_local_imports_without_false_positives(self):
        with tempfile.TemporaryDirectory(prefix="hobl-fast-imp-") as td:
            root = Path(td)
            tests = root / "tests"
            pkg = root / "app_pkg" / "auth"
            tests.mkdir(parents=True)
            pkg.mkdir(parents=True)
            (pkg / "hasher.py").write_text("from pwdlib import PasswordHash\n", encoding="utf-8")
            (pkg / "light.py").write_text("def ok(): return 1\n", encoding="utf-8")
            (tests / "test_static_from.py").write_text(
                "from app_pkg.auth import hasher\ndef test_1(): pass\n", encoding="utf-8"
            )
            (tests / "test_dynamic_hit.py").write_text(
                "import importlib\nPARAMS = ['hasher']\n"
                "def get_mod(p): return importlib.import_module(f'app_pkg.auth.{p}')\n"
                "def test_2(): pass\n",
                encoding="utf-8",
            )
            (tests / "test_dynamic_miss.py").write_text(
                "import importlib\nPARAMS = ['light']\n"
                "def get_mod(p): return importlib.import_module(f'app_pkg.auth.{p}')\n"
                "def test_3(): pass\n",
                encoding="utf-8",
            )
            (tests / "test_plain.py").write_text(
                "from app_pkg.auth import light\ndef test_4(): pass\n", encoding="utf-8"
            )
            cfg = self._make_config(root, ["tests"])
            with patch.dict(os.environ, {"HOBL_XDIST_FAST_DISCOVER": "off"}):
                off_units = self.fd.discover_file_units_with_hints(cfg)
            with patch.dict(os.environ, {"HOBL_XDIST_FAST_DISCOVER": "on"}):
                on_units = self.fd.discover_file_units_with_hints(cfg)
            self.assertTrue(all(not slow for _, slow in off_units))
            self.assertEqual({u for u, _ in on_units}, {u for u, _ in off_units})
            by_unit = dict(on_units)
            self.assertTrue(by_unit[("tests/test_static_from.py",)])
            self.assertTrue(by_unit[("tests/test_dynamic_hit.py",)])
            self.assertFalse(by_unit[("tests/test_dynamic_miss.py",)])
            self.assertFalse(by_unit[("tests/test_plain.py",)])

    @unittest.skipUnless(FASTAPI_LOCAL.is_dir(), "Requires local G:\\HOBL\\FastAPI checkout")
    def test_fast_discover_matches_stock_on_local_fastapi_repo(self):
        cfg = self._make_config(FASTAPI_LOCAL, ["tests"])
        with patch.dict(os.environ, {"HOBL_XDIST_FAST_DISCOVER": "off"}):
            off_units = self.fd.discover_file_units_with_hints(cfg)
        with patch.dict(os.environ, {"HOBL_XDIST_FAST_DISCOVER": "on"}):
            on_units = self.fd.discover_file_units_with_hints(cfg)
        self.assertEqual({u for u, _ in on_units}, {u for u, _ in off_units})
        self.assertGreater(len(on_units), 200)
        tut5 = [(i, s) for i, (u, s) in enumerate(on_units) if "tests/test_tutorial/test_security/test_tutorial005.py" in u]
        self.assertTrue(tut5 and tut5[0][1] and tut5[0][0] < 25, tut5)
        fastapi_uv = Path(r"G:\HOBL\fastapi-0.162.5-uv\FastAPI")
        if fastapi_uv.is_dir():
            cfg_uv = self._make_config(fastapi_uv, ["tests"])
            with patch.dict(os.environ, {"HOBL_XDIST_FAST_DISCOVER": "on"}):
                uv_units = self.fd.discover_file_units_with_hints(cfg_uv)
            for target in ("tests/test_tutorial/test_security/test_tutorial004.py",
                           "tests/test_tutorial/test_security/test_tutorial005.py"):
                pos_slow = [(i, s) for i, (u, s) in enumerate(uv_units) if target in u]
                self.assertTrue(pos_slow and pos_slow[0][1] and pos_slow[0][0] < 25, (target, pos_slow))

    @unittest.skipUnless(_has_xdist_380(), "Requires pytest-xdist 3.8.0")
    def test_dsession_overlaps_discovery_with_setup_nodes_and_handles_empty_units(self):
        import xdist.dsession as stock_dsession

        git = shutil.which("git")
        assert git
        with tempfile.TemporaryDirectory(prefix="hobl-dsession-overlap-") as td:
            td = Path(td)
            xdist_src = Path(stock_dsession.__file__).resolve().parent
            shutil.copytree(xdist_src, td / "xdist", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            for name in ("dsession.py", "workermanage.py", "remote.py"):
                p = td / "xdist" / name
                p.write_bytes(p.read_bytes().replace(b"\r\n", b"\n"))
            r = subprocess.run(
                [git, "apply", "--unsafe-paths", "-p1", "--directory", str(td),
                 str((ROOT / "xdist-file-dispatch.patch").resolve())],
                capture_output=True, text=True,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            shutil.copyfile(ROOT / "hobl_xdist_file_dispatch.py", td / "xdist" / "_hobl_file_dispatch.py")

            # Verify discovery starts on a background thread before setup_nodes completes.
            code = (
                "import os, threading, time\n"
                "from types import SimpleNamespace\n"
                "from unittest.mock import patch\n"
                "import xdist.dsession as ds\n"
                "import xdist._hobl_file_dispatch as fd\n"
                "os.environ['HOBL_XDIST_FAST_DISCOVER'] = 'on'\n"
                "disc_started = threading.Event()\n"
                "setup_entered = threading.Event()\n"
                "overlapped = []\n"
                "def fake_discover(cfg):\n"
                "    disc_started.set()\n"
                "    overlapped.append(setup_entered.wait(2.0))\n"
                "    return [(('tests/test_a.py',), False)]\n"
                "class FakeNM:\n"
                "    def __init__(self, cfg):\n"
                "        assert cfg._hobl_lazy_file_dispatch is True\n"
                "    def setup_nodes(self, putevent):\n"
                "        setup_entered.set()\n"
                "        assert disc_started.wait(2.0)\n"
                "        return ['node0']\n"
                "sess = SimpleNamespace()\n"
                "d = ds.DSession.__new__(ds.DSession)\n"
                "d.config = SimpleNamespace()\n"
                "d.queue = SimpleNamespace(put=lambda *a, **k: None)\n"
                "d._active_nodes = set()\n"
                "with patch.object(fd, 'can_use_file_dispatch', return_value=True), \\\n"
                "     patch.object(fd, 'discover_file_units_with_hints', side_effect=fake_discover), \\\n"
                "     patch.object(ds, 'NodeManager', FakeNM):\n"
                "    d.pytest_sessionstart(sess)\n"
                "assert overlapped == [True], overlapped\n"
                "assert d._hobl_file_units == [(('tests/test_a.py',), False)]\n"
                "assert d.config._hobl_lazy_file_dispatch is True\n"
                "# Empty units reset _hobl_lazy_file_dispatch to False so EXIT_NOTESTSCOLLECTED still works.\n"
                "d2 = ds.DSession.__new__(ds.DSession)\n"
                "d2.config = SimpleNamespace()\n"
                "d2.queue = SimpleNamespace(put=lambda *a, **k: None)\n"
                "d2._active_nodes = set()\n"
                "with patch.object(fd, 'can_use_file_dispatch', return_value=True), \\\n"
                "     patch.object(fd, 'discover_file_units_with_hints', return_value=[]), \\\n"
                "     patch.object(ds, 'NodeManager', FakeNM):\n"
                "    d2.pytest_sessionstart(sess)\n"
                "assert d2._hobl_file_units is None\n"
                "assert d2.config._hobl_lazy_file_dispatch is False\n"
            )
            env = {**os.environ, "PYTHONPATH": str(td)}
            proc = subprocess.run([sys.executable, "-B", "-c", code], env=env,
                                  capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
