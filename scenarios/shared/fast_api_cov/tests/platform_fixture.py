# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Registry/fallback checks run only in a private platform-overlay subprocess."""
import builtins
import os
import platform
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import winreg


class PlatformRegistryTests(unittest.TestCase):
    def setUp(self):
        self.assertNotIn("_wmi", sys.modules)
        self.assertIn("_hobl_platform_lab", sys.modules)

    def registry(self, values):
        handles = []
        def open_key(hive, path, reserved, access):
            self.assertEqual(hive, winreg.HKEY_LOCAL_MACHINE)
            self.assertEqual(reserved, 0)
            self.assertEqual(access, winreg.KEY_READ | winreg.KEY_WOW64_64KEY)
            handle = Mock()
            handle.__enter__ = Mock(return_value=path)
            handle.__exit__ = Mock(return_value=False)
            handles.append(handle)
            return handle
        def query(path, name):
            value = values.get((path, name))
            if value is None:
                raise FileNotFoundError(name)
            if isinstance(value, Exception):
                raise value
            return value, winreg.REG_SZ
        return open_key, query, handles

    def test_registry_version_product_type_and_service_pack_format(self):
        key = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
        for product_type in (1, 3):
            for major, minor in ((0, 0), (2, 0), (2, 3)):
                for optional_type in (True, False):
                    with self.subTest(product_type=product_type, sp=(major, minor), optional=optional_type):
                        values = {(key, "CurrentMajorVersionNumber"): 10, (key, "CurrentMinorVersionNumber"): 0,
                                  (key, "CurrentBuildNumber"): "26100"}
                        if optional_type:
                            values[key, "CurrentType"] = "Multiprocessor Free"
                        open_key, query, handles = self.registry(values)
                        version = SimpleNamespace(product_type=product_type, service_pack_major=major, service_pack_minor=minor)
                        with patch.object(winreg, "OpenKeyEx", side_effect=open_key), \
                                patch.object(winreg, "QueryValueEx", side_effect=query), \
                                patch.object(sys, "getwindowsversion", return_value=version), \
                                patch.object(platform, "_wmi_query", side_effect=AssertionError("Unnecessary WMI")):
                            result = platform._win32_ver("old", "old-sp", "custom-type")
                        self.assertEqual(result, ("10.0.26100", f"SP{major}.{minor}" if minor else f"SP{major}",
                                                  "Multiprocessor Free" if optional_type else "custom-type",
                                                  product_type == 1))
                        handles[0].__exit__.assert_called_once()

    def test_registry_native_architecture_and_processor_ignore_environment(self):
        envkey = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
        cpukey = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
        values = {(envkey, "PROCESSOR_ARCHITECTURE"): "ARM64", (cpukey, "Identifier"): "ARMv8 fixture",
                  (cpukey, "VendorIdentifier"): "Fixture Vendor"}
        open_key, query, handles = self.registry(values)
        with patch.object(winreg, "OpenKeyEx", side_effect=open_key), \
                patch.object(winreg, "QueryValueEx", side_effect=query), \
                patch.dict(os.environ, {"PROCESSOR_ARCHITECTURE": "x86", "PROCESSOR_IDENTIFIER": "wrong"}), \
                patch.object(platform, "_wmi_query", side_effect=AssertionError("Unnecessary WMI")):
            self.assertEqual(platform._get_machine_win32(), "ARM64")
            self.assertEqual(platform._Processor.get_win32(), "ARMv8 fixture, Fixture Vendor")
        self.assertEqual(len(handles), 2)
        self.assertTrue(all(handle.__exit__.call_count == 1 for handle in handles))

    def test_registry_errors_missing_keys_and_empty_values_fall_back_to_wmi(self):
        def wmi(table, *keys):
            if table == "OS":
                return ("10.0.22621", "1", "WMI Build", "2", "1")
            if keys == ("Architecture",):
                return ("12",)
            return ("WMI Vendor", "WMI CPU")
        with patch.object(winreg, "OpenKeyEx", side_effect=OSError("registry denied")), \
                patch.object(platform, "_wmi_query", side_effect=wmi) as fallback:
            self.assertEqual(platform._win32_ver("", "", ""), ("10.0.22621", "SP2.1", "WMI Build", True))
            self.assertEqual(platform._get_machine_win32(), "ARM64")
            self.assertEqual(platform._Processor.get_win32(), "WMI CPU, WMI Vendor")
            self.assertEqual(fallback.call_count, 3)
        cvkey = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
        for values in ({}, {(cvkey, "CurrentMajorVersionNumber"): "invalid"}):
            open_key, query, _ = self.registry(values)
            with patch.object(winreg, "OpenKeyEx", side_effect=open_key), \
                    patch.object(winreg, "QueryValueEx", side_effect=query), \
                    patch.object(platform, "_wmi_query", side_effect=wmi) as fallback:
                self.assertEqual(platform._win32_ver("", "", "")[0], "10.0.22621")
                fallback.assert_called_once()
        envkey = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
        cpukey = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
        for ident, vendor in (("", "Vendor"), ("CPU", "")):
            values = {(envkey, "PROCESSOR_ARCHITECTURE"): "", (cpukey, "Identifier"): ident,
                      (cpukey, "VendorIdentifier"): vendor}
            open_key, query, _ = self.registry(values)
            with patch.object(winreg, "OpenKeyEx", side_effect=open_key), \
                    patch.object(winreg, "QueryValueEx", side_effect=query), \
                    patch.object(platform, "_wmi_query", side_effect=wmi):
                self.assertEqual(platform._get_machine_win32(), "ARM64")
                self.assertEqual(platform._Processor.get_win32(), "WMI CPU, WMI Vendor")
        with patch.dict(sys.modules, {"winreg": None}), patch.object(platform, "_wmi_query", side_effect=wmi):
            self.assertEqual(platform._win32_ver("", "", "")[0], "10.0.22621")
            self.assertEqual(platform._get_machine_win32(), "ARM64")
            self.assertEqual(platform._Processor.get_win32(), "WMI CPU, WMI Vendor")

    def test_unavailable_registry_and_wmi_keep_stock_environment_fallback(self):
        with patch.object(winreg, "OpenKeyEx", side_effect=OSError("registry denied")), \
                patch.object(platform, "_wmi_query", side_effect=OSError("WMI unavailable")), \
                patch.object(platform, "_syscmd_ver", return_value=("Windows", "11", "10.0.26100")), \
                patch.dict(os.environ, {"PROCESSOR_ARCHITEW6432": "ARM64", "PROCESSOR_IDENTIFIER": "CPU fallback"}):
            self.assertEqual(platform._win32_ver("", "", "")[0], "10.0.26100")
            self.assertEqual(platform._get_machine_win32(), "ARM64")
            self.assertEqual(platform._Processor.get_win32(), "CPU fallback")

    def test_wmi_is_lazy_and_failed_queries_keep_negative_cache(self):
        native_import = builtins.__import__
        imported = []
        def unavailable(name, *args, **kwargs):
            if name == "_wmi":
                imported.append(name)
                raise ImportError("fixture")
            return native_import(name, *args, **kwargs)
        with patch.object(platform, "_wmi", None), patch.object(platform, "_wmi_initialized", False), \
                patch.object(builtins, "__import__", side_effect=unavailable):
            for _ in range(2):
                with self.assertRaisesRegex(OSError, "not supported"):
                    platform._wmi_query("CPU", "Architecture")
        self.assertEqual(imported, ["_wmi"])
        fake = SimpleNamespace(exec_query=Mock(return_value="Architecture=12\0"))
        with patch.object(platform, "_wmi", None), patch.object(platform, "_wmi_initialized", False), \
                patch.dict(sys.modules, {"_wmi": fake}):
            self.assertEqual(list(platform._wmi_query("CPU", "Architecture")), ["12"])
            fake.exec_query.assert_called_once_with("SELECT Architecture FROM Win32_Processor")
            fake.exec_query.side_effect = OSError("WMI failed")
            with self.assertRaisesRegex(OSError, "not supported"):
                platform._wmi_query("CPU", "Architecture")
            with self.assertRaisesRegex(OSError, "not supported"):
                platform._wmi_query("CPU", "Architecture")
            self.assertEqual(fake.exec_query.call_count, 2)
        self.assertNotIn("_wmi", sys.modules)


if __name__ == "__main__":
    unittest.main()
