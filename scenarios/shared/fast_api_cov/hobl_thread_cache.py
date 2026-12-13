# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Idle LIFO OS-thread reuse for AnyIO jobs, without retaining a job's context."""
import contextvars
import os
import sys
import threading

IDLE_TIMEOUT = 10.0
_lock = threading.Lock()
_idle = []


class Job:
    def __init__(self, function, name):
        self.function = function
        self.name = name
        self.done = threading.Event()
        self.thread = None

    def join(self, timeout=None):
        if threading.current_thread() is self.thread:
            raise RuntimeError("cannot join current thread")
        self.done.wait(timeout)

    def is_alive(self):
        return not self.done.is_set()


class _Worker:
    def __init__(self):
        self.wake = threading.Event()
        self.job = None
        self.thread = threading.Thread(target=self.run, name="AnyIO cached thread", daemon=True)

    def run(self):
        default_name = self.thread.name
        while True:
            with _lock:
                job, self.job = self.job, None
                self.wake.clear()
            self.thread.name = job.name or default_name
            try:
                contextvars.Context().run(job.function)
            except BaseException as exc:
                threading.excepthook(threading.ExceptHookArgs((type(exc), exc, exc.__traceback__, self.thread)))
            finally:
                job.function = None
                job.name = None
                # AnyIO clears its own threadlocals in claim_worker_thread; discard loop policy state too.
                asyncio = sys.modules.get("asyncio")
                retire = False
                try:
                    if asyncio is not None:
                        asyncio.set_event_loop(None)
                except BaseException as exc:
                    retire = True
                    threading.excepthook(threading.ExceptHookArgs((type(exc), exc, exc.__traceback__, self.thread)))
                finally:
                    self.thread.name = default_name
                    with _lock:
                        if not retire:
                            _idle.append(self)
                        job.done.set()
                    del job
                if retire:
                    return
            self.wake.wait(IDLE_TIMEOUT)
            with _lock:
                if self.job is None:
                    _idle.remove(self)
                    return


def submit(function, name=None):
    job = Job(function, name)
    with _lock:
        worker = _idle.pop() if _idle else _Worker()
        worker.job = job
        job.thread = worker.thread
        if worker.thread.ident is None:
            try:
                worker.thread.start()
            except BaseException:
                worker.job = None
                job.function = None
                raise
        else:
            worker.wake.set()
    return job


def _after_fork():
    global _lock, _idle
    _lock = threading.Lock()
    _idle = []


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)
