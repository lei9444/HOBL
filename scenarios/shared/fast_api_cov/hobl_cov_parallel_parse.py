# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Parallel coverage source parsing across already-warm xdist workers."""
from __future__ import annotations

from contextlib import contextmanager
import marshal
import os
import queue
import time
from typing import Any


def worker_parse_loop(interactor: Any) -> None:
    """Wait for one parse batch from the controller after worker tests finish."""
    if os.environ.get("HOBL_COV_PARALLEL_PARSE", "off").lower() != "on":
        return
    parse_queue = getattr(interactor, "_cov_parse_queue", None)
    if parse_queue is None:
        return
    try:
        item = parse_queue.get(timeout=30.0)
    except queue.Empty:
        return
    if item is None:
        return
    files, exclude = item
    from coverage.parser import PythonParser

    parsed: dict[str, tuple[int, int, tuple[int, ...], tuple[int, ...], dict[int, int]]] = {}
    for fname in files:
        try:
            st = os.stat(fname)
            parser = PythonParser(filename=fname, exclude=exclude)
            parser.parse_source()
            parsed[fname] = (
                st.st_mtime_ns,
                st.st_size,
                tuple(parser.statements),
                tuple(parser.excluded),
                parser.multiline_map,
            )
        except Exception:
            # Skip any problematic file so controller falls back cleanly and preserves exact errors.
            continue
    blob = marshal.dumps(parsed, 4)
    try:
        interactor.sendevent("cov_parse_result", payload=blob)
    except OSError:
        pass


def _release_workers(nm: Any, nodes: list[Any]) -> None:
    signal = getattr(nm, "signal_teardown", None)
    if signal is not None:
        signal()
        return
    for node in nodes:
        try:
            if not node.channel.isclosed():
                node.sendcommand("cov_parse_done")
        except OSError:
            pass


def _live_nodes(nm: Any) -> list[Any]:
    return [
        gw.node
        for gw in list(nm.group)
        if hasattr(gw, "node") and hasattr(gw.node, "channel") and not gw.node.channel.isclosed()
    ]


@contextmanager
def parallel_parse_context(session: Any, cov_controller: Any):
    """Distribute PythonFileReporter parsing across warm xdist workers before summary()."""
    if os.environ.get("HOBL_COV_PARALLEL_PARSE", "off").lower() != "on":
        yield
        return

    dsession = session.config.pluginmanager.getplugin("dsession")
    nm = getattr(dsession, "nodemanager", None)
    nodes = _live_nodes(nm) if nm is not None else []
    released = False
    cov_python = None

    def release() -> None:
        nonlocal released
        if not released and nm is not None:
            released = True
            _release_workers(nm, nodes)

    try:
        cov = getattr(cov_controller, "cov", None)
        parse_queue = getattr(nm, "_hobl_cov_parse_queue", None) if nm is not None else None
        if nodes and parse_queue is not None and cov is not None and getattr(cov, "_data", None) is not None:
            start = time.perf_counter()
            import coverage.python as cov_python_mod
            from coverage.python import PythonFileReporter

            cov_python = cov_python_mod
            cache = getattr(cov_python, "_HOBL_PREPARSED", None)
            if cache is not None:
                cache.clear()
                exclude = cov._exclude_regex("exclude")
                try:
                    reporters = cov._get_file_reporters(None)
                except Exception:
                    reporters = []
                seen: set[str] = set()
                sized: list[tuple[int, str]] = []
                for fr, _morf in reporters:
                    if isinstance(fr, PythonFileReporter) and fr.filename not in seen:
                        try:
                            if os.path.isfile(fr.filename):
                                sized.append((os.path.getsize(fr.filename), fr.filename))
                                seen.add(fr.filename)
                        except OSError:
                            continue
                sized.sort(key=lambda pair: pair[0], reverse=True)
                chunks: list[list[str]] = [[] for _ in nodes]
                for idx, (_, fname) in enumerate(sized):
                    chunks[idx % len(nodes)].append(fname)
                expected: set[Any] = set()
                for node, chunk in zip(nodes, chunks):
                    if chunk:
                        try:
                            node.sendcommand("parse_cov_files", files=chunk, exclude=exclude)
                            expected.add(node)
                        except OSError:
                            pass
                    else:
                        try:
                            node.sendcommand("cov_parse_done")
                        except OSError:
                            pass
                sent_count = len(expected)
                deadline = time.monotonic() + 30.0
                while expected:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    try:
                        node, blob = parse_queue.get(timeout=remaining)
                    except queue.Empty:
                        break
                    if node not in expected:
                        continue
                    expected.discard(node)
                    if blob:
                        try:
                            parsed = marshal.loads(blob)
                        except Exception:
                            continue
                        for fname, entry in parsed.items():
                            cache[(fname, exclude)] = entry
                cov_controller._hobl_parallel_parse_stats = {
                    "workers": sent_count,
                    "files": len(cache),
                    "requested_files": len(sized),
                    "time_s": round(time.perf_counter() - start, 6),
                }
        release()
        yield
    finally:
        release()
        if cov_python is not None:
            cache = getattr(cov_python, "_HOBL_PREPARSED", None)
            if cache is not None:
                cache.clear()
