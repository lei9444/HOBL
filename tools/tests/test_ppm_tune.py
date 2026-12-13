# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""PPM tool callbacks with actual Params resolution and mocked DUT RPC."""
import ast
import base64
import collections
import configparser
import importlib.util
import logging
from pathlib import Path
import re
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[2]


class PpmTuneTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(ROOT))
        self.addCleanup(sys.path.remove, str(ROOT))
        # Execute the real Params class without unrelated host RPC dependencies.
        source = ROOT / "core" / "parameters.py"
        tree = ast.parse(source.read_text(encoding="utf-8-sig"))
        cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Params")
        namespace = dict(collections=collections, configparser=configparser, logging=logging, re=re)
        exec(compile(ast.Module(body=[cls], type_ignores=[]), str(source), "exec"), namespace)
        self.params = namespace["Params"]
        modules = {"core.parameters": SimpleNamespace(Params=self.params),
                   "core.app_scenario": SimpleNamespace(Scenario=object)}
        spec = importlib.util.spec_from_file_location("tools.ppm_tune", ROOT / "tools" / "ppm_tune.py")
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, modules), patch.object(self.params, "get", side_effect=AssertionError("import-time parameter read")):
            spec.loader.exec_module(module)
        self.Tool = module.Tool
        self.tool = self.make_tool()

    def make_tool(self, platform="windows"):
        tool = self.Tool()
        tool.platform = platform
        tool.dut_exec_path = r"R:\hobl bin"
        tool.dut_data_path = r"R:\hobl data"
        tool._upload = Mock()
        tool._call = Mock()
        return tool

    def test_defaults_and_late_cli_overrides_are_read_in_init(self):
        self.assertEqual(self.params.defaults["ppm_tune"],
                         {"cp_min_cores": "100", "epp": "0", "sched_policy": "2",
                          "cp_min_cores1": "", "epp1": "", "boost_policy": "", "hetero_containment": "",
                          "min_state": "", "min_state1": "", "idle_disable": ""})
        self.assertNotIn("global", self.params.defaults)
        self.params.setOverrides(["ppm_tune:cp_min_cores=75", "ppm_tune:epp=23", "ppm_tune:sched_policy=5"])
        self.tool.initCallback(object())
        self.tool._upload.assert_called_once_with(r"utilities\open_source\ppm_tune.ps1",
                                                  r"R:\hobl bin", check_modified=False)
        self.tool._call.assert_not_called()
        self.tool.testBeginCallback()
        command = self.tool._call.call_args.args[0]
        self.assertEqual(command[0], "powershell.exe")
        self.assertIn('-File "R:\\hobl bin\\ppm_tune.ps1"', command[1])
        self.assertIn('-Action Apply -DataDir "R:\\hobl data\\ppm_tune"', command[1])
        self.assertTrue(command[1].endswith("-CpMinCores 75 -Epp 23 -SchedPolicy 5 -Verify 1"), command[1])
        self.params.setOverrides(["ppm_tune:epp=12"])
        other = self.make_tool()
        other.initCallback(object())
        self.assertEqual(other._ppm.settings["Epp"], 12)

    def test_optional_fine_grained_parameters_forward_on_apply_and_omit_on_restore(self):
        self.params.setOverrides([
            "ppm_tune:cp_min_cores=0", "ppm_tune:cp_min_cores1=100",
            "ppm_tune:epp=50", "ppm_tune:epp1=0",
            "ppm_tune:sched_policy=2", "ppm_tune:boost_policy=100", "ppm_tune:hetero_containment=0",
            "ppm_tune:min_state=5", "ppm_tune:min_state1=100", "ppm_tune:idle_disable=1",
        ])
        tool = self.make_tool()
        tool.initCallback(object())
        tool.testBeginCallback()
        apply_cmd = tool._call.call_args.args[0][1]
        self.assertIn(
            "-CpMinCores 0 -Epp 50 -SchedPolicy 2 -Verify 1 -CpMinCores1 100 -Epp1 0 -BoostPolicy 100 -HeteroContainment 0 -MinState 5 -MinState1 100 -IdleDisable 1",
            apply_cmd,
        )
        tool.testEndCallback()
        restore_cmd = tool._call.call_args.args[0][1]
        self.assertIn("-Action Restore", restore_cmd)
        for flag in ("-CpMinCores1", "-Epp1", "-BoostPolicy", "-HeteroContainment", "-MinState", "-MinState1", "-IdleDisable"):
            self.assertNotIn(flag, restore_cmd)

    def test_validation_precedes_upload_or_remote_mutations(self):
        for name, maximum in (("cp_min_cores", 100), ("epp", 100), ("sched_policy", 5)):
            for value in ("0", str(maximum)):
                self.params.setOverrides([f"ppm_tune:{name}={value}"])
                tool = self.make_tool()
                tool.initCallback(object())
            for value in ("", "-1", str(maximum + 1), "1.5", "bad", "2 -Other", "True"):
                with self.subTest(name=name, value=value):
                    self.params.setOverrides([f"ppm_tune:{name}={value}"])
                    tool = self.make_tool()
                    with self.assertRaisesRegex(ValueError, "ppm_tune:" + name):
                        tool.initCallback(object())
                    tool._upload.assert_not_called()
                    tool._call.assert_not_called()
            self.params.setOverrides([f"ppm_tune:{name}=0"])
        for name, maximum in (("cp_min_cores1", 100), ("epp1", 100), ("boost_policy", 100), ("hetero_containment", 1),
                              ("min_state", 100), ("min_state1", 100), ("idle_disable", 1)):
            for value in ("", "0", str(maximum)):
                self.params.setOverrides([f"ppm_tune:{name}={value}"])
                tool = self.make_tool()
                tool.initCallback(object())
            for value in ("-1", str(maximum + 1), "1.5", "bad", "1 -Other", "True"):
                with self.subTest(name=name, value=value):
                    self.params.setOverrides([f"ppm_tune:{name}={value}"])
                    tool = self.make_tool()
                    with self.assertRaisesRegex(ValueError, "ppm_tune:" + name):
                        tool.initCallback(object())
                    tool._upload.assert_not_called()
                    tool._call.assert_not_called()
            self.params.setOverrides([f"ppm_tune:{name}="])

    def test_successful_lifecycle_restores_once_and_cleanup_is_idempotent(self):
        self.tool.initCallback(object())
        self.tool.testBeginCallback()
        self.tool.testBeginCallback()
        self.assertEqual(self.tool._call.call_count, 1)
        self.tool.testEndCallback()
        self.tool.testEndCallback()
        self.tool.cleanup()
        self.tool.cleanup()
        self.assertEqual(self.tool._call.call_count, 2)
        self.assertIn("-Action Restore", self.tool._call.call_args.args[0][1])
        self.assertFalse(self.tool._ppm.pending or self.tool._ppm.applied)
        self.tool.dataReadyCallback()

    def test_partial_apply_and_failed_restore_remain_retryable(self):
        self.tool.initCallback(object())
        self.tool._call.side_effect = TimeoutError("Apply RPC interrupted")
        with self.assertRaises(TimeoutError):
            self.tool.testBeginCallback()
        self.assertTrue(self.tool._ppm.pending)
        self.assertFalse(self.tool._ppm.applied)
        self.tool._call.side_effect = OSError("Restore RPC failed")
        with self.assertRaises(OSError):
            self.tool.cleanup()
        self.assertTrue(self.tool._ppm.pending)
        self.tool._call.side_effect = None
        self.tool.cleanup()
        self.assertFalse(self.tool._ppm.pending)
        count = self.tool._call.call_count
        self.tool.cleanup()
        self.assertEqual(self.tool._call.call_count, count)

    def test_fresh_cleanup_recovers_persisted_state_without_untrusted_quoting(self):
        self.tool.dut_exec_path = r"R:\HOBL's bin"
        self.tool._call.side_effect = OSError("offline")
        with self.assertRaises(OSError):
            self.tool.cleanup()
        self.tool._call.side_effect = None
        self.tool.cleanup()
        command = self.tool._call.call_args.args[0][1]
        decoded = base64.b64decode(command.split()[-1]).decode("utf-16-le")
        self.assertIn("Test-Path -LiteralPath 'R:\\HOBL''s bin\\ppm_tune.ps1'", decoded)
        self.assertIn("-Action Restore", decoded)
        self.assertNotIn("-Action Apply", decoded)
        count = self.tool._call.call_count
        self.tool.cleanup()
        self.assertEqual(self.tool._call.call_count, count)

    def test_non_windows_is_noop_in_every_callback_including_fresh_cleanup(self):
        for platform in ("macos", "linux", ""):
            tool = self.make_tool(platform)
            tool.cleanup()
            with patch.object(self.params, "get", side_effect=AssertionError("Non-Windows parameter read")):
                tool.initCallback(object())
            tool.testBeginCallback()
            tool.testEndCallback()
            tool.cleanup()
            tool._upload.assert_not_called()
            tool._call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
