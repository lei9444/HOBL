# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""General-purpose dynamic file-unit discovery & scheduling for pytest-xdist.

Eliminates N-way redundant full-repo collection across all xdist workers by
discovering candidate test files once on the controller (pure filesystem scan,
zero Python imports), bundling files sharing any @pytest.mark.xdist_group
(including marker aliases like `my_lock = pytest.mark.xdist_group("...")`),
and dynamically dispatching file units to workers on demand.
"""
from __future__ import annotations

from collections import deque
import fnmatch
import os
from pathlib import Path
import re
from typing import Any

from _pytest.pathlib import fnmatch_ex

_ALIAS_DEF_RE = re.compile(
    rb"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*[^\r\n]*\bxdist_group\s*\(\s*(?:name\s*=\s*)?['\"]([^'\"]+)['\"]",
    re.MULTILINE,
)
_DIRECT_GROUP_RE = re.compile(
    rb"\bxdist_group\s*\(\s*(?:name\s*=\s*)?['\"]([^'\"]+)['\"]"
)
_SLOW_HINT_RE = re.compile(
    rb"\b(?:subprocess|Popen|move_on_after|sleep|timeout\s*=|argon2|bcrypt|pwdlib|ProcessPoolExecutor)\b"
)
_FROM_IMPORT_RE = re.compile(
    rb"^[ \t]*from[ \t]+([A-Za-z_][A-Za-z0-9_.]*)[ \t]+import[ \t]+([A-Za-z_][A-Za-z0-9_,\t ]*)"
)
_IMPORT_RE = re.compile(rb"^[ \t]*import[ \t]+([A-Za-z_][A-Za-z0-9_.]*)")
_IMPORT_MODULE_RE = re.compile(
    rb"import_module\([ \t]*[fFrRuU]?['\"]([A-Za-z_][A-Za-z0-9_.]*)(\.|\{)?"
)


def _is_venv_dir(path: Path) -> bool:
    return (path / "pyvenv.cfg").is_file() or (path / "conda-meta").is_dir()


def can_use_file_dispatch(config: Any) -> bool:
    if os.environ.get("HOBL_XDIST_FILE_DISPATCH", "on").lower() == "off":
        return False
    dist = config.getvalue("dist")
    if dist not in ("loadgroup", "loadfile", "loadscope"):
        return False
    opt = config.option
    for flag in ("collectonly", "lf", "ff", "stepwise", "pyargs", "doctestmodules", "keepduplicates"):
        if getattr(opt, flag, False):
            return False
    args = list(config.args or ())
    if not args:
        return False
    base = Path(config.invocation_params.dir)
    for arg in args:
        if "::" in str(arg):
            return False
        p = Path(arg)
        if not p.is_absolute():
            p = base / p
        if not p.exists():
            return False
    return True


def _discover_file_units_fast(config: Any) -> list[tuple[tuple[str, ...], bool]]:
    base = os.path.realpath(str(config.invocation_params.dir))
    rootpath = os.path.realpath(str(config.rootpath))
    python_files = list(config.getini("python_files") or ["test_*.py", "*_test.py"])
    norecurse = list(config.getini("norecursedirs") or [])
    allow_in_venv = bool(config.getoption("collect_in_virtualenv", False))

    ignores: set[str] = set()
    for raw in (config.getoption("ignore", None) or ()):
        raw_s = str(raw)
        ignores.add(os.path.realpath(raw_s if os.path.isabs(raw_s) else os.path.join(base, raw_s)))
    ignore_globs = [str(g) for g in (config.getoption("ignore_glob", None) or ())]

    def is_ignored(rp: str, is_dir: bool) -> bool:
        if rp in ignores:
            return True
        if ignore_globs:
            for g in ignore_globs:
                if fnmatch.fnmatch(rp, g):
                    return True
        if is_dir:
            if not allow_in_venv:
                if os.path.isfile(os.path.join(rp, "pyvenv.cfg")) or os.path.isdir(os.path.join(rp, "conda-meta")):
                    return True
            if norecurse:
                p = Path(rp)
                for pat in norecurse:
                    if fnmatch_ex(pat, p):
                        return True
        return False

    def matches_test_file(name: str) -> bool:
        for pat in python_files:
            if fnmatch.fnmatch(name, pat):
                return True
        return False

    test_files: list[str] = []
    all_py_files: list[str] = []
    seen_test: set[str] = set()
    seen_py: set[str] = set()

    def walk_dir(d: str) -> None:
        if is_ignored(d, True):
            return
        try:
            with os.scandir(d) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            return
        subdirs: list[str] = []
        for entry in entries:
            try:
                is_sym = entry.is_symlink()
                is_dir = entry.is_dir(follow_symlinks=True)
            except OSError:
                continue
            ep = os.path.realpath(entry.path) if is_sym else os.path.normpath(entry.path)
            if is_dir:
                subdirs.append(ep)
            elif entry.name.endswith(".py"):
                try:
                    is_file = entry.is_file(follow_symlinks=True)
                except OSError:
                    continue
                if not is_file:
                    continue
                if ep not in seen_py:
                    seen_py.add(ep)
                    all_py_files.append(ep)
                if matches_test_file(entry.name) and not is_ignored(ep, False):
                    if ep not in seen_test:
                        seen_test.add(ep)
                        test_files.append(ep)
        for sd in subdirs:
            walk_dir(sd)

    for arg in config.args:
        arg_s = str(arg)
        rp = os.path.realpath(arg_s if os.path.isabs(arg_s) else os.path.join(base, arg_s))
        if os.path.isdir(rp):
            walk_dir(rp)
        elif os.path.isfile(rp):
            if rp not in seen_py and rp.endswith(".py"):
                seen_py.add(rp)
                all_py_files.append(rp)
            if rp not in seen_test and not is_ignored(rp, False):
                seen_test.add(rp)
                test_files.append(rp)

    visited_anc: set[str] = set()
    for arg in config.args:
        arg_s = str(arg)
        cur = os.path.realpath(arg_s if os.path.isabs(arg_s) else os.path.join(base, arg_s))
        if os.path.isfile(cur):
            cur = os.path.dirname(cur)
        while cur not in visited_anc:
            visited_anc.add(cur)
            try:
                with os.scandir(cur) as it:
                    for entry in it:
                        if not entry.name.endswith(".py"):
                            continue
                        try:
                            if not entry.is_file(follow_symlinks=True):
                                continue
                            is_sym = entry.is_symlink()
                        except OSError:
                            continue
                        ep = os.path.realpath(entry.path) if is_sym else os.path.normpath(entry.path)
                        if ep not in seen_py:
                            seen_py.add(ep)
                            all_py_files.append(ep)
            except OSError:
                pass
            parent_dir = os.path.dirname(cur)
            if cur == rootpath or parent_dir == cur:
                break
            cur = parent_dir

    aliases: dict[bytes, str] = {}
    file_bytes_cache: dict[str, bytes] = {}
    if len(all_py_files) > 64:
        from concurrent.futures import ThreadPoolExecutor

        def _read_py(path: str) -> tuple[str, bytes | None]:
            try:
                with open(path, "rb") as f:
                    return path, f.read()
            except OSError:
                return path, None

        with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 4)) as ex:
            for pyf, data in ex.map(_read_py, all_py_files):
                if data is not None:
                    file_bytes_cache[pyf] = data
    else:
        for pyf in all_py_files:
            try:
                with open(pyf, "rb") as f:
                    file_bytes_cache[pyf] = f.read()
            except OSError:
                continue
    for pyf in all_py_files:
        data = file_bytes_cache.get(pyf)
        if data is not None and b"xdist_group" in data:
            for m in _ALIAS_DEF_RE.finditer(data):
                aliases[m.group(1)] = m.group(2).decode("utf-8", "replace")

    alias_re = None
    if aliases:
        alias_re = re.compile(b"\\b(" + b"|".join(re.escape(k) for k in aliases) + b")\\b")

    parent: dict[int, int] = {i: i for i in range(len(test_files))}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    group_owner: dict[str, int] = {}
    sizes: list[int] = []
    for idx, tf in enumerate(test_files):
        data = file_bytes_cache.get(tf)
        if data is None:
            try:
                with open(tf, "rb") as f:
                    data = f.read()
            except OSError:
                data = b""
        sizes.append(len(data))
        gnames: set[str] = set()
        if b"xdist_group" in data:
            for m in _DIRECT_GROUP_RE.finditer(data):
                gnames.add(m.group(1).decode("utf-8", "replace"))
        if alias_re is not None:
            for m in alias_re.finditer(data):
                gnames.add(aliases[m.group(1)])
        for g in gnames:
            if g in group_owner:
                union(group_owner[g], idx)
            else:
                group_owner[g] = idx

    bundles: dict[int, list[int]] = {}
    for idx in range(len(test_files)):
        r = find(idx)
        bundles.setdefault(r, []).append(idx)

    rel_paths: list[str] = []
    for tf in test_files:
        try:
            rel = os.path.relpath(tf, base)
        except ValueError:
            rel_paths.append(tf)
        else:
            if rel == ".." or rel.startswith(".." + os.sep):
                rel_paths.append(tf)
            else:
                rel_paths.append(rel.replace("\\", "/") if os.sep != "/" else rel)

    slow_dirs: set[str] = set()
    for pyf, data in file_bytes_cache.items():
        if pyf not in seen_test and _SLOW_HINT_RE.search(data):
            slow_dirs.add(os.path.dirname(pyf))

    # Import-aware slow-hint propagation (repo-agnostic, memoized, O(1) filter on local roots).
    search_roots: list[tuple[str, set[str]]] = []
    for sr in (rootpath, base) if rootpath != base else (rootpath,):
        try:
            entries = set(os.listdir(sr))
        except OSError:
            entries = set()
        if entries:
            search_roots.append((sr, entries))

    path_kind: dict[str, int] = {}
    dir_py_cache: dict[str, list[tuple[bytes, str]]] = {}

    def _get_kind(path: str) -> int:
        k = path_kind.get(path)
        if k is not None:
            return k
        if os.path.isfile(path):
            k = 1
        elif os.path.isdir(path):
            k = 2
        else:
            k = 0
        path_kind[path] = k
        return k

    def _dir_py_entries(path: str) -> list[tuple[bytes, str]]:
        cached = dir_py_cache.get(path)
        if cached is not None:
            return cached
        res: list[tuple[bytes, str]] = []
        try:
            with os.scandir(path) as it:
                for entry in it:
                    if entry.name.endswith(".py") and entry.name != "__init__.py" and entry.is_file(follow_symlinks=True):
                        stem = entry.name[:-3].encode("ascii", "ignore")
                        res.append((stem, entry.path))
        except OSError:
            pass
        dir_py_cache[path] = res
        return res

    def _collect_import_targets(data: bytes) -> list[str]:
        if not data or not search_roots or b"import" not in data:
            return []
        cands: list[str] = []
        for line in data.splitlines():
            if b"import" not in line:
                continue
            m = _FROM_IMPORT_RE.match(line)
            if m:
                mod = m.group(1).decode("ascii", "ignore").rstrip(".")
                if not mod:
                    continue
                parts = mod.split(".")
                top, top_py = parts[0], parts[0] + ".py"
                syms = [x.strip().decode("ascii", "ignore") for x in m.group(2).split(b",")]
                for sr, entries in search_roots:
                    if top not in entries and top_py not in entries:
                        continue
                    target = os.path.join(sr, *parts)
                    if _get_kind(target + ".py") == 1:
                        cands.append(target + ".py")
                    elif _get_kind(target) == 2:
                        init_py = os.path.join(target, "__init__.py")
                        if _get_kind(init_py) == 1:
                            cands.append(init_py)
                        for sym in syms:
                            if not sym:
                                continue
                            sub_py = os.path.join(target, sym + ".py")
                            if _get_kind(sub_py) == 1:
                                cands.append(sub_py)
                            else:
                                sub_init = os.path.join(target, sym, "__init__.py")
                                if _get_kind(sub_init) == 1:
                                    cands.append(sub_init)
                continue
            m = _IMPORT_RE.match(line)
            if m:
                mod = m.group(1).decode("ascii", "ignore").rstrip(".")
                if not mod:
                    continue
                parts = mod.split(".")
                top, top_py = parts[0], parts[0] + ".py"
                for sr, entries in search_roots:
                    if top not in entries and top_py not in entries:
                        continue
                    target = os.path.join(sr, *parts)
                    if _get_kind(target + ".py") == 1:
                        cands.append(target + ".py")
                    elif _get_kind(target) == 2:
                        init_py = os.path.join(target, "__init__.py")
                        if _get_kind(init_py) == 1:
                            cands.append(init_py)
                continue
            if b"import_module" in line:
                m = _IMPORT_MODULE_RE.search(line)
                if m:
                    mod = m.group(1).decode("ascii", "ignore").rstrip(".")
                    if not mod:
                        continue
                    dyn = bool(m.group(2)) or m.group(1).endswith(b".")
                    parts = mod.split(".")
                    top, top_py = parts[0], parts[0] + ".py"
                    for sr, entries in search_roots:
                        if top not in entries and top_py not in entries:
                            continue
                        target = os.path.join(sr, *parts)
                        if _get_kind(target + ".py") == 1:
                            cands.append(target + ".py")
                        elif _get_kind(target) == 2:
                            if dyn:
                                py_entries = _dir_py_entries(target)
                                matched = [
                                    fp for stem, fp in py_entries
                                    if stem and ((b'"' + stem + b'"') in data or (b"'" + stem + b"'") in data)
                                ]
                                if matched:
                                    cands.extend(matched)
                                else:
                                    cands.extend(fp for _, fp in py_entries)
                            else:
                                init_py = os.path.join(target, "__init__.py")
                                if _get_kind(init_py) == 1:
                                    cands.append(init_py)
        return cands

    direct_slow: list[bool] = []
    tf_import_cands: dict[int, list[str]] = {}
    all_import_cands: set[str] = set()
    for idx, tf in enumerate(test_files):
        data = file_bytes_cache.get(tf, b"")
        if _SLOW_HINT_RE.search(data) or os.path.dirname(tf) in slow_dirs:
            direct_slow.append(True)
        else:
            direct_slow.append(False)
            cands = _collect_import_targets(data)
            if cands:
                tf_import_cands[idx] = cands
                all_import_cands.update(cands)

    ext_file_slow: dict[str, bool] = {}
    to_read: list[str] = []
    for cand in all_import_cands:
        raw = file_bytes_cache.get(cand)
        if raw is not None:
            ext_file_slow[cand] = bool(_SLOW_HINT_RE.search(raw))
        else:
            to_read.append(cand)

    if to_read:
        def _read_and_check(path: str) -> tuple[str, bool]:
            try:
                with open(path, "rb") as fh:
                    return path, bool(_SLOW_HINT_RE.search(fh.read()))
            except OSError:
                return path, False

        if len(to_read) > 16:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 4)) as ex:
                for path, is_s in ex.map(_read_and_check, to_read):
                    ext_file_slow[path] = is_s
        else:
            for path in to_read:
                _, is_s = _read_and_check(path)
                ext_file_slow[path] = is_s

    slow_flags = [
        1 if (direct_slow[idx] or any(ext_file_slow.get(c, False) for c in tf_import_cands.get(idx, ()))) else 0
        for idx in range(len(test_files))
    ]

    units_with_weight: list[tuple[int, int, int, tuple[str, ...]]] = []
    for idxs in bundles.values():
        idxs.sort()
        unit = tuple(rel_paths[i] for i in idxs)
        total_bytes = sum(sizes[i] for i in idxs)
        is_multi = 1 if len(idxs) > 1 else 0
        is_slow = 1 if any(slow_flags[i] for i in idxs) else 0
        units_with_weight.append((is_multi, is_slow, total_bytes, unit))

    units_with_weight.sort(key=lambda t: (t[0], t[1], t[2]), reverse=True)
    return [(u, bool(is_slow)) for _, is_slow, _, u in units_with_weight]


def discover_file_units_with_hints(config: Any) -> list[tuple[tuple[str, ...], bool]]:
    if os.environ.get("HOBL_XDIST_FAST_DISCOVER", "off").lower() == "on":
        return _discover_file_units_fast(config)
    base = Path(config.invocation_params.dir).resolve()
    python_files = list(config.getini("python_files") or ["test_*.py", "*_test.py"])
    norecurse = list(config.getini("norecursedirs") or [])
    allow_in_venv = bool(config.getoption("collect_in_virtualenv", False))

    ignores: set[Path] = set()
    for raw in (config.getoption("ignore", None) or ()):
        p = Path(raw)
        ignores.add((p if p.is_absolute() else base / p).resolve())
    ignore_globs = list(config.getoption("ignore_glob", None) or ())

    def is_ignored(p: Path, is_dir: bool) -> bool:
        rp = p.resolve()
        if rp in ignores:
            return True
        sp = str(rp)
        for g in ignore_globs:
            if fnmatch.fnmatch(sp, str(g)):
                return True
        if is_dir:
            if not allow_in_venv and _is_venv_dir(p):
                return True
            for pat in norecurse:
                if fnmatch_ex(pat, p):
                    return True
        return False

    def matches_test_file(name: str) -> bool:
        return any(fnmatch.fnmatch(name, pat) for pat in python_files)

    test_files: list[Path] = []
    all_py_files: list[Path] = []
    seen_test: set[Path] = set()
    seen_py: set[Path] = set()

    def walk_dir(d: Path) -> None:
        if is_ignored(d, True):
            return
        try:
            entries = sorted(os.scandir(d), key=lambda e: e.name)
        except OSError:
            return
        subdirs: list[Path] = []
        for entry in entries:
            p = Path(entry.path)
            if entry.is_dir(follow_symlinks=True):
                subdirs.append(p)
            elif entry.is_file(follow_symlinks=True) and entry.name.endswith(".py"):
                rp = p.resolve()
                if rp not in seen_py:
                    seen_py.add(rp)
                    all_py_files.append(p)
                if matches_test_file(entry.name) and not is_ignored(p, False):
                    if rp not in seen_test:
                        seen_test.add(rp)
                        test_files.append(p)
        for sd in subdirs:
            walk_dir(sd)

    for arg in config.args:
        p = Path(arg)
        if not p.is_absolute():
            p = base / p
        if p.is_dir():
            walk_dir(p)
        elif p.is_file():
            rp = p.resolve()
            if rp not in seen_py and p.suffix == ".py":
                seen_py.add(rp)
                all_py_files.append(p)
            if rp not in seen_test and not is_ignored(p, False):
                seen_test.add(rp)
                test_files.append(p)

    # Include .py files in ancestor dirs up to rootpath (e.g. tests/utils.py when running a subdir).
    rootpath = Path(config.rootpath).resolve()
    visited_anc: set[Path] = set()
    for arg in config.args:
        p = Path(arg)
        cur = (p if p.is_absolute() else base / p).resolve()
        if cur.is_file():
            cur = cur.parent
        while cur not in visited_anc:
            visited_anc.add(cur)
            try:
                for entry in os.scandir(cur):
                    if entry.is_file(follow_symlinks=True) and entry.name.endswith(".py"):
                        ep = Path(entry.path)
                        rp = ep.resolve()
                        if rp not in seen_py:
                            seen_py.add(rp)
                            all_py_files.append(ep)
            except OSError:
                pass
            if cur == rootpath or cur.parent == cur:
                break
            cur = cur.parent

    # Scan for xdist_group marker aliases (e.g. workdir_lock = pytest.mark.xdist_group("workdir_lock")).
    aliases: dict[bytes, str] = {}
    file_bytes_cache: dict[Path, bytes] = {}
    for pyf in all_py_files:
        try:
            data = pyf.read_bytes()
        except OSError:
            continue
        file_bytes_cache[pyf] = data
        if b"xdist_group" in data:
            for m in _ALIAS_DEF_RE.finditer(data):
                aliases[m.group(1)] = m.group(2).decode("utf-8", "replace")

    alias_re = None
    if aliases:
        alias_re = re.compile(b"\\b(" + b"|".join(re.escape(k) for k in aliases) + b")\\b")

    # Union-Find test files sharing any xdist_group name.
    parent: dict[int, int] = {i: i for i in range(len(test_files))}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    group_owner: dict[str, int] = {}
    sizes: list[int] = []
    for idx, tf in enumerate(test_files):
        data = file_bytes_cache.get(tf)
        if data is None:
            try:
                data = tf.read_bytes()
            except OSError:
                data = b""
        sizes.append(len(data))
        gnames: set[str] = set()
        if b"xdist_group" in data:
            for m in _DIRECT_GROUP_RE.finditer(data):
                gnames.add(m.group(1).decode("utf-8", "replace"))
        if alias_re is not None:
            for m in alias_re.finditer(data):
                gnames.add(aliases[m.group(1)])
        for g in gnames:
            if g in group_owner:
                union(group_owner[g], idx)
            else:
                group_owner[g] = idx

    bundles: dict[int, list[int]] = {}
    for idx in range(len(test_files)):
        r = find(idx)
        bundles.setdefault(r, []).append(idx)

    # Convert to relative POSIX strings; multi-file bundles first, then slow-hinted, then largest files (LPT).
    rel_paths = []
    for tf in test_files:
        try:
            rel_paths.append(tf.resolve().relative_to(base).as_posix())
        except ValueError:
            rel_paths.append(str(tf))

    # Propagate slow hints from non-test helper .py files in the same directory.
    slow_dirs: set[Path] = set()
    for pyf, data in file_bytes_cache.items():
        if pyf not in seen_test and _SLOW_HINT_RE.search(data):
            slow_dirs.add(pyf.parent.resolve())
    slow_flags = [
        1 if (_SLOW_HINT_RE.search(file_bytes_cache.get(tf, b"")) or tf.parent.resolve() in slow_dirs) else 0
        for tf in test_files
    ]

    units_with_weight: list[tuple[int, int, int, tuple[str, ...]]] = []
    for idxs in bundles.values():
        idxs.sort()
        unit = tuple(rel_paths[i] for i in idxs)
        total_bytes = sum(sizes[i] for i in idxs)
        is_multi = 1 if len(idxs) > 1 else 0
        is_slow = 1 if any(slow_flags[i] for i in idxs) else 0
        units_with_weight.append((is_multi, is_slow, total_bytes, unit))

    units_with_weight.sort(key=lambda t: (t[0], t[1], t[2]), reverse=True)
    return [(u, bool(is_slow)) for _, is_slow, _, u in units_with_weight]


def discover_file_units(config: Any) -> list[tuple[str, ...]]:
    return [u for u, _ in discover_file_units_with_hints(config)]


class FileUnitScheduling:
    """Dynamic file-unit + time-adaptive sub-file slice scheduler."""

    def __init__(self, config: Any, log: Any, units: list[Any]) -> None:
        self.config = config
        self.log = log
        self._units = units
        self._next_uid = 0
        self._slow_queue: deque[tuple[int, list[str], int, int]] = deque()
        self._workqueue: deque[tuple[int, list[str], int | None, int | None, bool]] = deque()
        for entry in units:
            if (
                isinstance(entry, tuple)
                and len(entry) == 2
                and isinstance(entry[1], bool)
                and isinstance(entry[0], (tuple, list))
            ):
                paths, is_slow = list(entry[0]), entry[1]
            else:
                paths, is_slow = list(entry), False
            self._workqueue.append((self._next_uid, paths, None, None, is_slow))
            self._next_uid += 1
        self._node2pending: dict[Any, dict[int, tuple[list[str], int | None, int | None, bool]]] = {}
        self._nodes: list[Any] = []

    @property
    def nodes(self) -> list[Any]:
        return list(self._nodes)

    @property
    def collection_is_completed(self) -> bool:
        return True

    @property
    def tests_finished(self) -> bool:
        if self._slow_queue or self._workqueue:
            return False
        return all(not pend for pend in self._node2pending.values())

    @property
    def has_pending(self) -> bool:
        return any(bool(pend) for pend in self._node2pending.values())

    def add_node(self, node: Any) -> None:
        if node not in self._node2pending:
            self._nodes.append(node)
            self._node2pending[node] = {}
        self._reschedule(node)

    def add_node_collection(self, node: Any, collection: Any) -> None:
        if node in self._node2pending:
            self._reschedule(node)

    def schedule(self) -> None:
        for node in self._nodes:
            self._reschedule(node)

    def enqueue_slices(self, path: str, slices: list[tuple[int, int]]) -> None:
        for start, end in slices:
            self._slow_queue.append((self._next_uid, [path], start, end))
            self._next_uid += 1
        for node in self._nodes:
            self._reschedule(node)

    def _reschedule(self, node: Any) -> None:
        if getattr(node, "shutting_down", False):
            return
        pend = self._node2pending.get(node)
        if pend is None:
            return
        # Slow split slices: dispatch only to idle workers so one worker never hoards 2 slow slices.
        if self._slow_queue and len(pend) == 0:
            uid, paths, sl_start, sl_end = self._slow_queue.popleft()
            pend[uid] = (paths, sl_start, sl_end, False)
            node.sendcommand("runfiles", unit_id=uid, paths=paths, sl_start=sl_start, sl_end=sl_end, pre_split=False)
            return
        # Do not queue additional work behind an active slow-hinted or multi-file unit.
        if any(p[3] or len(p[0]) > 1 for p in pend.values()):
            return
        target_depth = 1 if self._slow_queue else 2
        while len(pend) < target_depth and self._workqueue:
            _, next_paths, _, _, next_slow = self._workqueue[0]
            is_heavy = next_slow or len(next_paths) > 1
            if is_heavy and len(pend) > 0:
                break
            uid, paths, sl_start, sl_end, is_slow = self._workqueue.popleft()
            pend[uid] = (paths, sl_start, sl_end, is_slow)
            node.sendcommand("runfiles", unit_id=uid, paths=paths, sl_start=sl_start, sl_end=sl_end, pre_split=bool(is_slow))
            if is_heavy:
                break
        if not self._slow_queue and not self._workqueue and not pend:
            node.shutdown()

    def mark_file_unit_complete(self, node: Any, unit_id: int) -> None:
        pend = self._node2pending.get(node)
        if pend is not None:
            pend.pop(unit_id, None)
            self._reschedule(node)

    def mark_test_complete(self, node: Any, item_index: int, duration: float = 0.0) -> None:
        pass

    def remove_pending_tests_from_node(self, node: Any, indices: Any) -> None:
        pass

    def remove_node(self, node: Any) -> str | None:
        pend = self._node2pending.pop(node, None)
        if node in self._nodes:
            self._nodes.remove(node)
        if pend:
            for uid, (paths, sl_start, sl_end, is_slow) in reversed(list(pend.items())):
                if sl_start is not None and sl_end is not None:
                    self._slow_queue.appendleft((uid, paths, sl_start, sl_end))
                else:
                    self._workqueue.appendleft((uid, paths, sl_start, sl_end, is_slow))
            for other in self._nodes:
                self._reschedule(other)
        return None
