# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.
"""Run in a fresh interpreter with the helper directory on PYTHONPATH."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import hobl_win_stdlib_lab as helper


def fresh(name):
    spec = importlib.util.spec_from_file_location("stock_" + name, Path(os.__file__).with_name(name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@unittest.skipUnless(sys.platform == "win32", "Native Windows only")
class WindowsStdlibTests(unittest.TestCase):
    def test_platform_real_stock_parity_without_wmi(self):
        stock, fast = fresh("platform"), fresh("platform")
        expected = (stock.win32_ver(), tuple(stock.uname()), stock.platform())
        helper._patch_platform(fast)
        with patch.object(fast, "_wmi_query", side_effect=AssertionError("WMI used")):
            self.assertEqual((fast.win32_ver(), tuple(fast.uname()), fast.platform()), expected)
        if fast._wmi is not None and hasattr(fast._wmi, "exec_query"):
            fast._uname_cache = None
            fast._platform_cache.clear()
            with patch.object(fast._wmi, "exec_query", side_effect=AssertionError("COM WMI used")):
                self.assertEqual((fast.win32_ver(), tuple(fast.uname()), fast.platform()), expected)

    def test_platform_servicepack_server_empty_registry_and_fallback(self):
        import winreg
        module = fresh("platform")
        fallback = lambda *args: (*args, True)
        module._win32_ver = fallback
        helper._patch_platform(module)
        with patch.object(winreg, "OpenKeyEx", side_effect=OSError("denied")):
            self.assertEqual(module._win32_ver("v", "c", "p"), ("v", "c", "p", True))
        with patch.object(winreg, "QueryValueEx", return_value=("", winreg.REG_SZ)):
            self.assertEqual(module._win32_ver("v", "c", "p"), ("v", "c", "p", True))
        class Version(tuple):
            platform_version = (6, 1, 7601)
            service_pack_major = 1
            service_pack_minor = 2
            product_type = 3
        with patch.object(sys, "getwindowsversion", return_value=Version((6, 1, 7601))), \
                patch.object(winreg, "QueryValueEx", return_value=("Multiprocessor Free", winreg.REG_SZ)):
            self.assertEqual(module._win32_ver("", "", ""), ("6.1.7601", "SP1.2", "Multiprocessor Free", False))

    def test_mimetype_real_forward_reverse_and_explicit_registry_parity(self):
        stock, fast = fresh("mimetypes"), fresh("mimetypes")
        helper._patch_mimetypes(fast)
        stock.init()
        with patch.object(fast, "_mimetypes_read_windows_registry", side_effect=AssertionError("Eager full scan")):
            fast.init()
            names = ["x" + ext for ext in stock.types_map]
            names.extend(("x.txt", "x.html", "x.jpg", "x.svg", "x.js", "x.css", "x.json", "x.pdf",
                         "x.docx", "x.tgz", "x.TGZ", "x.tar.GZ", "x.tar.gz", "x.hobl_unknown", "no_extension",
                         "https://host/file.html?foo.txt", "data:text/plain,hello.txt", "data:bad"))
            for name in names:
                for strict in (False, True):
                    self.assertEqual(fast.guess_type(name, strict), stock.guess_type(name, strict), name)
                    if hasattr(fast, "guess_file_type"):
                        self.assertEqual(fast.guess_file_type(Path(name.replace(":", "_").replace("?", "_")), strict=strict),
                                         stock.guess_file_type(Path(name.replace(":", "_").replace("?", "_")), strict=strict))
        for mtype in ("text/plain", "text/html", "application/json", "application/x-hobl-custom"):
            self.assertEqual(fast.guess_all_extensions(mtype, False), stock.guess_all_extensions(mtype, False))
            self.assertEqual(fast.guess_extension(mtype), stock.guess_extension(mtype))
        self.assertFalse(fast._db._hobl_winreg_deferred)
        fast.init()
        fast._db.read_windows_registry()
        self.assertFalse(fast._db._hobl_winreg_deferred)

    def test_lazy_queries_threads_overrides_knownfiles_and_reverse_order(self):
        import winreg
        rows = {".txt": ("registry/text", winreg.REG_SZ), ".hobl": ("custom/registry", winreg.REG_SZ),
                ".invalid": (12, winreg.REG_DWORD), ".tar": ("registry/tar", winreg.REG_SZ),
                ".mixedcase": ("registry/mixed", winreg.REG_SZ)}
        queries, scans = [], []
        class Key:
            def __init__(self, ext): self.ext = ext
            def __enter__(self): return self
            def __exit__(self, *args): pass
        def open_key(hive, ext):
            queries.append(ext)
            if ext not in rows: raise FileNotFoundError(ext)
            return Key(ext)
        def full_scan(add):
            scans.append(True)
            for ext, (mtype, kind) in rows.items():
                if kind == winreg.REG_SZ: add(mtype, ".mixedCase" if ext == ".mixedcase" else ext)
        stock, fast = fresh("mimetypes"), fresh("mimetypes")
        stock._mimetypes_read_windows_registry = full_scan
        fast._mimetypes_read_windows_registry = full_scan
        helper._patch_mimetypes(fast)
        with tempfile.TemporaryDirectory() as temp:
            known = Path(temp) / "mime.types"
            known.write_text("known/type txt\n", encoding="utf-8")
            fast.knownfiles = stock.knownfiles = [str(known)]
            stock.init()
            scans.clear()
            with patch.object(winreg, "OpenKeyEx", side_effect=open_key), \
                    patch.object(winreg, "QueryValueEx", side_effect=lambda key, _: rows[key.ext]), \
                    patch.object(helper, "_registry_extension", side_effect=lambda key: ".mixedCase" if key.ext == ".mixedcase" else key.ext):
                fast.init()
                self.assertFalse(scans)
                for module in (stock, fast):
                    module.add_type("user/type", ".hobl")
                    module.add_type("loose/type", ".txt", False)
                    module.add_type("user/uppercase", ".TAR")
                for name in ("x.txt", "x.hobl", "x.tar.gz", "x.tgz", "x.invalid", "x.unknown", "x.mixedCase", "x.mixedcase"):
                    self.assertEqual(fast.guess_type(name, False), stock.guess_type(name, False))
                self.assertNotIn(".txt", queries)
                self.assertNotIn(".hobl", queries)
                queries.clear()
                with ThreadPoolExecutor(max_workers=8) as pool:
                    list(pool.map(fast.guess_type, ["x.threadmissing"] * 40))
                self.assertEqual(queries, [".threadmissing"])
                for mtype in ("registry/text", "known/type", "user/type", "custom/registry", "registry/tar", "registry/mixed", "user/uppercase"):
                    self.assertEqual(fast.guess_all_extensions(mtype, False), stock.guess_all_extensions(mtype, False))
                self.assertEqual(len(scans), 1)
                self.assertEqual(fast.guess_type("x.hobl"), ("user/type", None))
                fast.init()
                fast.add_type("user/type", ".hobl")
                fast._db.read_windows_registry()
                self.assertEqual(fast.guess_type("x.hobl"), ("custom/registry", None))
                fast.init(files=[str(known)])
                self.assertFalse(getattr(fast._db, "_hobl_winreg_deferred", False))
                self.assertEqual(fast.guess_type("x.txt"), ("known/type", None))
                fast.init()
                with patch.object(helper, "_registry_extension", side_effect=OSError("no key information")):
                    self.assertEqual(fast.guess_type("x.hobl"), ("custom/registry", None))
                self.assertFalse(fast._db._hobl_winreg_deferred)

    def test_import_hook_is_lazy_and_attests_selected_wrappers(self):
        # Other tests use separately loaded module objects, not the actual module names.
        sys.modules.pop("platform", None)
        sys.modules.pop("mimetypes", None)
        helper.activate(win_fast_platform=True, win_lazy_mimetypes=True)
        self.assertNotIn("platform", sys.modules)
        self.assertNotIn("mimetypes", sys.modules)
        helper.verify(True, True)
        import platform
        import mimetypes
        helper.verify(True, True)
        with patch.object(platform, "_win32_ver", lambda *_: ("", "", "", True)):
            with self.assertRaisesRegex(RuntimeError, "replaced"):
                helper.verify(True, True)
        self.assertIn("MimeTypes.add_type", helper._patched["mimetypes"])


if __name__ == "__main__":
    unittest.main()
