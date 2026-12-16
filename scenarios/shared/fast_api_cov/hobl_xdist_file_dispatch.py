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
_IMPORT_MODULE_PKG_RE = re.compile(
    rb"""\bimport_module\s*\(\s*[fFrRuUbB]*['"]([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)(?:\.|['"])"""
)
_FROM_IMPORT_PKG_RE = re.compile(
    rb"""^\s*(?:from|import)\s+([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)\b""",
    re.MULTILINE,
)


def _slow_interleave_enabled() -> bool:
    return os.environ.get("HOBL_XDIST_SLOW_INTERLEAVE", "off").lower() == "on"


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


def discover_file_units_with_hints(config: Any) -> list[tuple[tuple[str, ...], bool]]:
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
    interleave = _slow_interleave_enabled()
    ref_pkg_cache: dict[tuple[str, str], bool] = {}
    local_top_dirs: dict[str, Path] = {}
    if interleave:
        try:
            with os.scandir(rootpath) as it:
                for entry in it:
                    if entry.is_dir(follow_symlinks=True) and entry.name.isidentifier():
                        ep = Path(entry.path)
                        if not is_ignored(ep, True):
                            local_top_dirs[entry.name] = ep
        except OSError:
            pass

    def _pkg_dir_has_slow_hint(pkg_dir: Path) -> bool:
        stack = [pkg_dir]
        visited: set[Path] = set()
        while stack:
            cur = stack.pop()
            try:
                rcur = cur.resolve()
            except OSError:
                continue
            if rcur in visited or is_ignored(cur, True):
                continue
            visited.add(rcur)
            try:
                with os.scandir(cur) as it:
                    for entry in it:
                        ep = Path(entry.path)
                        if entry.is_dir(follow_symlinks=True):
                            stack.append(ep)
                        elif entry.is_file(follow_symlinks=True) and entry.name.endswith(".py"):
                            try:
                                if _SLOW_HINT_RE.search(ep.read_bytes()):
                                    return True
                            except OSError:
                                pass
            except OSError:
                pass
        return False

    def _ref_pkg_is_slow(top: str, sub: str) -> bool:
        key = (top, sub)
        cached = ref_pkg_cache.get(key)
        if cached is not None:
            return cached
        top_dir = local_top_dirs.get(top)
        if top_dir is None:
            ref_pkg_cache[key] = False
            return False
        sub_dir = top_dir / sub
        result = False
        if sub_dir.is_dir():
            result = _pkg_dir_has_slow_hint(sub_dir)
        else:
            sub_file = top_dir / f"{sub}.py"
            if sub_file.is_file():
                try:
                    result = bool(_SLOW_HINT_RE.search(sub_file.read_bytes()))
                except OSError:
                    result = False
        ref_pkg_cache[key] = result
        return result

    def _has_slow_referenced_pkg(data: bytes) -> bool:
        if not interleave or not local_top_dirs or not data:
            return False
        for regex in (_IMPORT_MODULE_PKG_RE, _FROM_IMPORT_PKG_RE):
            for match in regex.finditer(data):
                top = match.group(1).decode("utf-8", "replace")
                if top not in local_top_dirs:
                    continue
                sub = match.group(2).decode("utf-8", "replace")
                if _ref_pkg_is_slow(top, sub):
                    return True
        return False

    slow_dirs: set[Path] = set()
    for pyf, data in file_bytes_cache.items():
        if pyf not in seen_test and (_SLOW_HINT_RE.search(data) or _has_slow_referenced_pkg(data)):
            slow_dirs.add(pyf.parent.resolve())
    slow_flags = [
        1 if (
            _SLOW_HINT_RE.search(file_bytes_cache.get(tf, b""))
            or tf.parent.resolve() in slow_dirs
            or _has_slow_referenced_pkg(file_bytes_cache.get(tf, b""))
        ) else 0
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
        self._interleave = _slow_interleave_enabled()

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

    @staticmethod
    def _is_slow_exec_pending(pend: dict[int, tuple[list[str], int | None, int | None, bool]]) -> bool:
        return any(p[1] is not None or p[3] for p in pend.values())

    def _active_slow_nodes(self) -> int:
        return sum(1 for pend in self._node2pending.values() if self._is_slow_exec_pending(pend))

    def _slow_cap(self) -> int:
        return max(2, len(self._nodes) // 2)

    def _has_normal_work(self) -> bool:
        return any(not item[4] and len(item[1]) == 1 for item in self._workqueue)

    def _pop_normal_work(self) -> tuple[int, list[str], int | None, int | None, bool] | None:
        for idx, item in enumerate(self._workqueue):
            if not item[4] and len(item[1]) == 1:
                del self._workqueue[idx]
                return item
        return None

    def _reschedule(self, node: Any) -> None:
        if getattr(node, "shutting_down", False):
            return
        pend = self._node2pending.get(node)
        if pend is None:
            return
        if self._interleave:
            # Do not queue additional work behind an active slow/sliced or multi-file unit.
            if any(p[1] is not None or p[3] or len(p[0]) > 1 for p in pend.values()):
                return
            has_normal = self._has_normal_work()
            slow_capped = has_normal and (self._active_slow_nodes() >= self._slow_cap())
            if self._slow_queue and len(pend) == 0 and not slow_capped:
                uid, paths, sl_start, sl_end = self._slow_queue.popleft()
                pend[uid] = (paths, sl_start, sl_end, False)
                node.sendcommand("runfiles", unit_id=uid, paths=paths, sl_start=sl_start, sl_end=sl_end, pre_split=False)
                return
            target_depth = 1 if self._slow_queue else 2
            while len(pend) < target_depth and self._workqueue:
                has_normal = self._has_normal_work()
                slow_capped = has_normal and (self._active_slow_nodes() >= self._slow_cap())
                _, next_paths, _, _, next_slow = self._workqueue[0]
                is_heavy = next_slow or len(next_paths) > 1
                if slow_capped and next_slow:
                    item = self._pop_normal_work()
                    if item is None:
                        break
                    uid, paths, sl_start, sl_end, is_slow = item
                    pend[uid] = (paths, sl_start, sl_end, is_slow)
                    node.sendcommand("runfiles", unit_id=uid, paths=paths, sl_start=sl_start, sl_end=sl_end, pre_split=False)
                    continue
                if is_heavy and len(pend) > 0:
                    if has_normal:
                        item = self._pop_normal_work()
                        if item is None:
                            break
                        uid, paths, sl_start, sl_end, is_slow = item
                        pend[uid] = (paths, sl_start, sl_end, is_slow)
                        node.sendcommand("runfiles", unit_id=uid, paths=paths, sl_start=sl_start, sl_end=sl_end, pre_split=False)
                        continue
                    break
                uid, paths, sl_start, sl_end, is_slow = self._workqueue.popleft()
                pend[uid] = (paths, sl_start, sl_end, is_slow)
                node.sendcommand("runfiles", unit_id=uid, paths=paths, sl_start=sl_start, sl_end=sl_end, pre_split=bool(is_slow))
                if is_heavy:
                    break
            if not self._slow_queue and not self._workqueue and not pend:
                node.shutdown()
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
