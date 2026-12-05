# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Native final-path parity checks inside an activated private overlay."""
import sys
import _hobl_finalpath_lab as helper

assert helper._api is None and "ctypes" not in sys.modules, "Final-path startup must stay lazy"

from concurrent.futures import ThreadPoolExecutor
import ctypes
import ntpath
import os
from pathlib import Path
import shutil
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import _winapi


class FinalPathTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="hobl-finalpath-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "MixedCase"
        self.folder.mkdir()
        self.file = self.folder / "Sample.txt"
        self.file.touch()

    def outcome(self, function, path):
        try:
            return ("path", function(path))
        except (OSError, ValueError, TypeError) as error:
            return (type(error), error.args, getattr(error, "winerror", None), getattr(error, "filename", None))

    def test_concurrent_first_calls_and_thread_local_buffers(self):
        path = str(self.file)
        expected = helper._original(path)
        barrier = threading.Barrier(8)
        def run():
            barrier.wait(timeout=10)
            for _ in range(500):
                self.assertEqual(helper._nt_getfinalpathname(path), expected)
            return id(helper._buffers.value)
        with patch.object(helper, "_api", None), \
                patch.object(helper, "_build_dos_map", wraps=helper._build_dos_map) as build:
            with ThreadPoolExecutor(max_workers=8) as executor:
                buffers = list(executor.map(lambda _: run(), range(8)))
            self.assertEqual(len(set(buffers)), 8)
            self.assertEqual(build.call_count, 1)

    def test_dos_map_skips_subst_network_and_ambiguous_aliases(self):
        targets = {"C:": "\\Device\\HarddiskVolume1", "D:": "\\??\\C:\\folder",
                   "E:": "\\Device\\LanmanRedirector\\server\\share", "F:": "\\Device\\HarddiskVolume2",
                   "G:": "\\device\\harddiskvolume1", "H:": "\\Device\\HarddiskVolume2",
                   "I:": "\\Device\\HarddiskVolume3"}
        def query(drive, buffer, size):
            if drive not in targets:
                return 0
            buffer.value = targets[drive]
            return len(buffer.value) + 2
        api = SimpleNamespace(GetLogicalDrives=lambda: sum(1 << (ord(d[0]) - 65) for d in targets),
                              QueryDosDeviceW=query)
        exact, folded = helper._build_dos_map(api, ctypes.c_wchar * 1024)
        self.assertEqual(exact, {"\\Device\\HarddiskVolume3": "\\\\?\\I:"})
        self.assertEqual(folded, {"\\device\\harddiskvolume3": "\\\\?\\I:"})

    def test_live_normal_case_relative_junction_rename_and_long_paths(self):
        original = helper._original
        before_code = ntpath.realpath.__code__
        junction = self.root / "Junction"
        _winapi.CreateJunction(str(self.folder), str(junction))
        self.addCleanup(junction.rmdir)
        paths = [str(self.file), str(self.file).lower(), str(self.file).upper(),
                 str(self.folder / ".." / "MixedCase" / "Sample.txt"),
                 str(junction / self.file.name), "\\\\?\\" + str(self.file), self.file.drive + "\\"]
        previous = os.getcwd()
        os.chdir(self.root)
        try:
            paths.append("MixedCase\\Sample.txt")
            for path in paths:
                expected = original(path)
                with self.subTest(path=path), patch.object(helper, "_original", side_effect=AssertionError("unexpected DOS fallback")):
                    self.assertEqual(helper._nt_getfinalpathname(path), expected)
            renamed = self.folder / "Renamed.txt"
            self.file.rename(renamed)
            self.assertEqual(helper._nt_getfinalpathname(str(junction / renamed.name)), original(str(renamed)))
            self.assertEqual(self.outcome(helper._nt_getfinalpathname, str(self.file)), self.outcome(original, str(self.file)))
            other = self.root / "Other"
            other.mkdir()
            (other / self.file.name).touch()
            junction.rmdir()
            _winapi.CreateJunction(str(other), str(junction))
            self.assertEqual(helper._nt_getfinalpathname(str(junction / self.file.name)), original(str(other / self.file.name)))
        finally:
            os.chdir(previous)
        deep_base = "\\\\?\\" + str(self.root / "Deep")
        deep = Path(deep_base).joinpath(*["segment" * 8] * 6)
        deep.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, deep_base)
        leaf = deep / "leaf.txt"
        leaf.touch()
        self.assertGreater(len(str(leaf)), 260)
        self.assertEqual(helper._nt_getfinalpathname(str(leaf)), original(str(leaf)))
        self.assertIs(ntpath.realpath.__code__, before_code)

    def test_fallback_preserves_python_errors_and_closes_handles(self):
        original = helper._original
        for path in ("", "\x00", str(self.root / "missing"), os.fsencode(self.file), self.file, "NUL"):
            with self.subTest(path=path):
                expected = self.outcome(original, path)
                self.assertEqual(self.outcome(helper._nt_getfinalpathname, path), expected)
        path = str(self.file)
        expected = original(path)
        helper._initialize()
        for failure in (0, 1024, 1500):
            with patch.object(helper._api, "GetFinalPathNameByHandleW", return_value=failure), \
                    patch.object(helper._api, "CloseHandle", wraps=helper._api.CloseHandle) as close, \
                    patch.object(helper, "_original", wraps=original) as fallback:
                self.assertEqual(helper._nt_getfinalpathname(path), expected)
                close.assert_called_once()
                fallback.assert_called_once_with(path)
        with patch.object(helper._api, "CreateFileW", return_value=helper._invalid_handle), \
                patch.object(helper._api, "CloseHandle") as close, patch.object(helper, "_original", wraps=original) as fallback:
            self.assertEqual(helper._nt_getfinalpathname(path), expected)
            close.assert_not_called()
            fallback.assert_called_once_with(path)
        for final in ("\\\\server\\share\\file", "\\Device\\Mup\\server\\share\\file", "\\Device\\Unmapped\\file"):
            def getfinal(handle, buffer, size, flags):
                self.assertEqual(flags, 2)
                buffer.value = final
                return len(final)
            with patch.object(helper._api, "GetFinalPathNameByHandleW", side_effect=getfinal), \
                    patch.object(helper, "_dos_maps", ({}, {})), \
                    patch.object(helper, "_build_dos_map", return_value=({}, {})) as refresh, \
                    patch.object(helper, "_original", wraps=original) as fallback:
                self.assertEqual(helper._nt_getfinalpathname(path), expected)
                fallback.assert_called_once_with(path)
                self.assertEqual(refresh.call_count, int(final.startswith("\\Device\\")))

    def test_device_map_refresh_and_casefold_lookup(self):
        path = str(self.file)
        expected = helper._original(path)
        helper._initialize()
        maps = helper._dos_maps
        with patch.object(helper, "_dos_maps", ({}, {})), patch.object(helper, "_build_dos_map", return_value=maps) as refresh:
            self.assertEqual(helper._nt_getfinalpathname(path), expected)
            refresh.assert_called_once()
        with patch.object(helper, "_dos_maps", ({}, maps[1])), \
                patch.object(helper, "_build_dos_map", side_effect=AssertionError("unexpected refresh")):
            self.assertEqual(helper._nt_getfinalpathname(path), expected)


if __name__ == "__main__":
    unittest.main()
