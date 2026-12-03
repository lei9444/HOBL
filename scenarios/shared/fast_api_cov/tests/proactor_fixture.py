# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Native IOCP checks executed only in an isolated overlay-enabled subprocess."""
import asyncio
from asyncio import proactor_events, windows_events
import os
import signal
import socket
import subprocess
import threading
import time
import unittest
from unittest.mock import Mock, patch


class ProactorTests(unittest.TestCase):
    def run_thread(self, action):
        failures = []
        def guarded():
            try:
                action()
            except BaseException as error:
                failures.append(error)
        thread = threading.Thread(target=guarded)
        thread.start()
        thread.join(10)
        self.assertFalse(thread.is_alive(), "IOCP worker hung")
        if failures:
            raise failures[0]

    def test_background_loops_use_no_sockets_and_process_threadsafe_bursts(self):
        ready = threading.Event()
        loop_ready = []
        count = []
        failures = []
        def worker():
            try:
                loop = asyncio.ProactorEventLoop()
                loop_ready.append(loop)
                self.assertIsNone(loop._ssock)
                self.assertIsNone(loop._csock)
                self.assertEqual(loop._internal_fds, 0)
                loop._loop_self_reading()  # Safe when no self-pipe exists.
                ready.set()
                loop.run_forever()
                loop.close()
                loop._close_self_pipe()
                self.assertEqual(loop._internal_fds, 0)
            except BaseException as error:
                failures.append(error)
                ready.set()
        with patch.object(socket, "socket", wraps=socket.socket) as make_socket, \
                patch.object(socket, "socketpair", side_effect=AssertionError("TCP wakeup attempted")):
            thread = threading.Thread(target=worker)
            thread.start()
            self.assertTrue(ready.wait(5))
            if failures:
                raise failures[0]
            loop = loop_ready[0]
            try:
                producers = [threading.Thread(target=lambda: [loop.call_soon_threadsafe(count.append, 1)
                                                               for _ in range(500)]) for _ in range(4)]
                for producer in producers:
                    producer.start()
                for producer in producers:
                    producer.join(5)
                    self.assertFalse(producer.is_alive())
            finally:
                loop.call_soon_threadsafe(loop.stop)
                thread.join(10)
            self.assertFalse(thread.is_alive())
            self.assertEqual(len(count), 2000)
            make_socket.assert_not_called()
        if failures:
            raise failures[0]

    def test_sentinel_is_non_null_and_wakeups_coalesce_reset_and_recover_errors(self):
        proactor = windows_events.IocpProactor()
        self.addCleanup(proactor.close)
        proactor.set_loop(Mock(get_debug=Mock(return_value=True)))
        native = windows_events._overlapped.PostQueuedCompletionStatus
        with patch.object(windows_events._overlapped, "PostQueuedCompletionStatus", wraps=native) as post:
            for _ in range(1000):
                proactor.wakeup()
            self.assertEqual(post.call_count, 1)
            self.assertEqual(post.call_args.args[-1], 1)
            self.assertTrue(proactor._wakeup_posted)
            proactor._poll(0)
            self.assertFalse(proactor._wakeup_posted)
            proactor.wakeup()
            self.assertEqual(post.call_count, 2)
            proactor._poll(0)
        with patch.object(windows_events._overlapped, "PostQueuedCompletionStatus", side_effect=OSError("test failure")), \
                patch.object(windows_events.logger, "debug") as logged:
            proactor.wakeup()
            self.assertFalse(proactor._wakeup_posted)
            logged.assert_called_once()
        proactor.wakeup()
        proactor._poll(0)

    def test_post_and_close_synchronize_without_use_after_close(self):
        for _ in range(20):
            proactor = windows_events.IocpProactor()
            entered, release, closed = threading.Event(), threading.Event(), threading.Event()
            native = windows_events._overlapped.PostQueuedCompletionStatus
            errors = []
            def post(*args):
                entered.set()
                if not release.wait(5):
                    raise AssertionError("post was not released")
                return native(*args)
            def wake():
                try:
                    proactor.wakeup()
                except BaseException as error:
                    errors.append(error)
            def close():
                try:
                    proactor.close()
                except BaseException as error:
                    errors.append(error)
                finally:
                    closed.set()
            with patch.object(windows_events._overlapped, "PostQueuedCompletionStatus", side_effect=post):
                producer = threading.Thread(target=wake)
                producer.start()
                self.assertTrue(entered.wait(5))
                closer = threading.Thread(target=close)
                closer.start()
                try:
                    self.assertFalse(closed.wait(.01), "close bypassed in-flight wakeup lock")
                finally:
                    release.set()
                producer.join(5)
                closer.join(5)
                self.assertFalse(producer.is_alive() or closer.is_alive())
            self.assertFalse(errors, errors)
            self.assertIsNone(proactor._iocp)
            self.assertFalse(proactor._wakeup_posted)
            proactor.wakeup()  # No operation after close.

    def test_main_thread_udp_signal_wakes_poll_and_background_close_keeps_wakeup_fd(self):
        loop = asyncio.ProactorEventLoop()
        self.addCleanup(loop.close)
        self.assertTrue(loop._wakeup_fd_installed)
        self.assertEqual(loop._ssock.type, socket.SOCK_DGRAM)
        original_handler = signal.getsignal(signal.SIGINT)
        handled = []
        def handler(signum, frame):
            handled.append(signum)
            loop.stop()
        signal.signal(signal.SIGINT, handler)
        self.addCleanup(signal.signal, signal.SIGINT, original_handler)
        background = []
        self.run_thread(lambda: background.append(asyncio.ProactorEventLoop()))
        with patch.object(signal, "set_wakeup_fd", wraps=signal.set_wakeup_fd) as set_fd:
            background[0].close()
            set_fd.assert_not_called()
        self.assertTrue(loop._wakeup_fd_installed)
        sender = threading.Thread(target=lambda: (time.sleep(.1), signal.raise_signal(signal.SIGINT)))
        loop.call_later(3, loop.stop)
        sender.start()
        loop.run_forever()
        sender.join(5)
        self.assertEqual(handled, [signal.SIGINT])
        loop.close()
        self.assertFalse(loop._wakeup_fd_installed)

    def test_cross_thread_close_never_changes_main_signal_fd(self):
        loop = asyncio.ProactorEventLoop()
        self.assertTrue(loop._wakeup_fd_installed)
        with patch.object(signal, "set_wakeup_fd", wraps=signal.set_wakeup_fd) as set_fd:
            self.run_thread(loop.close)
            set_fd.assert_not_called()
        self.assertFalse(loop._wakeup_fd_installed)
        # This test owns the main-thread wakeup descriptor setting.
        signal.set_wakeup_fd(-1)

    def test_custom_proactor_retains_stock_self_pipe(self):
        class CustomProactor:
            def set_loop(self, loop):
                self.loop = loop
            def close(self):
                pass
        def exercise():
            a, b = socket.socketpair()
            try:
                with patch.object(socket, "socketpair", return_value=(a, b)) as pair:
                    loop = proactor_events.BaseProactorEventLoop(CustomProactor())
                    self.assertEqual(loop._internal_fds, 1)
                    self.assertFalse(loop._wakeup_fd_installed)
                    loop._write_to_self()
                    self.assertEqual(a.recv(1), b"\0")
                    loop.close()
                    pair.assert_called_once()
                    self.assertEqual(loop._internal_fds, 0)
            finally:
                a.close()
                b.close()
        self.run_thread(exercise)

    def test_udp_ipv6_and_stock_fallback_close_partial_sockets(self):
        native = socket.socket
        created = []
        def ipv6_only(family, kind):
            if family == socket.AF_INET:
                raise OSError("IPv4 unavailable")
            value = native(family, kind)
            created.append(value)
            return value
        with patch.object(socket, "socket", side_effect=ipv6_only):
            a, b = proactor_events.BaseProactorEventLoop._make_udp_self_pipe()
        try:
            self.assertEqual(a.family, socket.AF_INET6)
            self.assertFalse(a.getblocking())
            self.assertFalse(b.getblocking())
            a.send(b"x")
            self.assertEqual(b.recv(1), b"x")
        finally:
            a.close()
            b.close()
        sockets = [Mock(bind=Mock(side_effect=OSError("bind failed"))), Mock(),
                   Mock(bind=Mock(side_effect=OSError("bind failed"))), Mock()]
        pair = (Mock(), Mock())
        with patch.object(socket, "socket", side_effect=sockets), patch.object(socket, "socketpair", return_value=pair):
            self.assertEqual(proactor_events.BaseProactorEventLoop._make_udp_self_pipe(), pair)
        for value in sockets:
            value.close.assert_called_once()
        for value in pair:
            value.setblocking.assert_called_once_with(False)

    def test_repeated_loops_create_no_tcp_time_wait_for_owned_endpoints(self):
        def time_wait():
            output = subprocess.check_output(["netstat", "-ano", "-p", "tcp"], text=True)
            return {(columns[1], columns[2]) for line in output.splitlines()
                    if len(columns := line.split()) >= 4 and columns[3] == "TIME_WAIT"}
        before = time_wait()
        pairs = set()
        native = socket.socket
        def datagram_only(*args, **kwargs):
            kind = args[1] if len(args) > 1 else kwargs.get("type", socket.SOCK_STREAM)
            self.assertEqual(kind, socket.SOCK_DGRAM, "Repeated loops created TCP sockets")
            return native(*args, **kwargs)
        with patch.object(socket, "socket", side_effect=datagram_only), \
                patch.object(socket, "socketpair", side_effect=AssertionError("Unexpected TCP fallback")):
            for _ in range(100):
                loop = asyncio.ProactorEventLoop()
                src, dst = loop._ssock.getsockname(), loop._csock.getsockname()
                endpoint = lambda address: f"{address[0]}:{address[1]}"
                pairs.add((endpoint(src), endpoint(dst)))
                pairs.add((endpoint(dst), endpoint(src)))
                loop.run_until_complete(asyncio.sleep(0))
                loop.close()
            def repeat_background():
                for _ in range(100):
                    loop = asyncio.ProactorEventLoop()
                    loop.run_until_complete(asyncio.sleep(0))
                    loop.close()
            self.run_thread(repeat_background)
        self.assertFalse((time_wait() - before) & pairs, "Owned wakeup sockets created TIME_WAIT entries")


if __name__ == "__main__":
    unittest.main()
