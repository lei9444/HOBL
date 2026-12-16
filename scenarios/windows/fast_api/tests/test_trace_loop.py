# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Run the real host trace lifecycle with mocked DUT RPC and tool callbacks."""
import ast
import base64
import csv
import importlib.util
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


class TraceLoopTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[4]
        self.values = {
            ('global', 'platform'): 'windows', ('global', 'collection_enabled'): '1',
            ('global', 'training_mode'): '0', ('global', 'config_check'): '0',
            ('global', 'trace_filemode'): '1',
        }
        self.providers = 'CPU DiskIO FileIO hobl_phases.wprp power_light.wprp CPU'
        params = SimpleNamespace(
            setDefault=lambda section, key, value, **kw: self.values.setdefault((section, key), value),
            get=lambda section, key, **kw: self.values.get((section, key), ''),
            getCalculated=lambda key: self.providers,
            dumpResolved=Mock(),
        )
        # Avoid importing unrelated UI/driver dependencies; execute the actual framework methods.
        tree = ast.parse((root / 'core' / 'app_scenario.py').read_text(encoding='utf-8-sig'))
        cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'Scenario')
        names = ('setUp', 'tearDown', '_start_trace', '_resolve_trace_profiles', 'kill_wrapper')
        methods = [node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name in names]
        namespace = dict(Params=params, logging=logging, os=os, csv=csv, time=time)
        exec(compile(ast.Module(body=methods, type_ignores=[]), str(root / 'core' / 'app_scenario.py'), 'exec'), namespace)
        base = type('Scenario', (unittest.TestCase,), {name: namespace[name] for name in names})
        app = SimpleNamespace(Scenario=base)
        modules = {'core': SimpleNamespace(app_scenario=app), 'core.app_scenario': app,
                   'core.parameters': SimpleNamespace(Params=params)}
        spec = importlib.util.spec_from_file_location('fast_api', Path(__file__).parents[1] / 'fast_api.py')
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, modules):
            spec.loader.exec_module(module)
        self.ppm_default = self.values['fast_api', 'ppm_tune']
        self.defender_default = self.values['fast_api', 'defender_exclude']
        # Existing lifecycle fixtures exercise the explicit untuned baseline.
        self.values['fast_api', 'ppm_tune'] = 'off'
        self.values['fast_api', 'defender_exclude'] = 'off'
        self.scenario = s = module.FastApi()
        temp = tempfile.TemporaryDirectory(prefix='hobl-trace-host-')
        self.addCleanup(temp.cleanup)
        for key, value in dict(
            dut_exec_path=r'E:\hobl bin', dut_data_path=r'E:\hobl data', result_dir=temp.name,
            prep_status_enable=True, tool_failure_reason=None, _module='fast_api', testname='fast_api_001',
            ffmpeg_launched=True, is_prep=False, is_tool=False, is_prep_tool=False, dashboard_url='',
            training_mode='0', collection_enabled='1', drivers=[], dut_conn_timeout=False,
            trace_started=False, scenario_managed_trace=False, stop_soc='0', rundown_mode='0',
        ).items():
            setattr(s, key, value)
        for name in ('_upload', '_remote_make_dir', '_copy_data_from_remote', 'createPrepStatusControlFile',
                     'toolCallBacks', '_callback', '_record_phase_time', '_kill'):
            setattr(s, name, Mock())
        s.checkPrepStatus = Mock(return_value=False)
        s.resolve = lambda path: path
        s._call = Mock(side_effect=self.rpc)

    def rpc(self, command, **kwargs):
        if '-profiles' in command[1]:
            return 'Built-in profiles\nName Description\nCPU CPU\nDiskIO Disk\nFileIO File\nNetwork Network\n'
        if command[0] == 'cmd.exe' and 'defender_exclude_state' in command[1]:
            return 'absent'
        return ''

    def commands(self, text):
        return [call.args[0][1] for call in self.scenario._call.call_args_list if text in call.args[0][1]]

    def test_defender_off_checks_only_recovery_file_without_upload_or_preference_calls(self):
        s = self.scenario
        self.assertEqual(self.values['fast_api', 'defender_exclude'], 'off')
        s.setUp()
        s.runTest()
        s.tearDown()
        probes = self.commands('defender_exclude_state')
        self.assertEqual(len(probes), 1)
        self.assertEqual(probes[0], r'/D /V:OFF /C if exist "E:\hobl bin\defender_exclude_state\saved_state.json" (echo pending) else (echo absent)')
        probe_call, = (call for call in s._call.call_args_list if 'defender_exclude_state' in call.args[0][1])
        self.assertEqual(probe_call.args[0][0], 'cmd.exe')
        self.assertEqual(probe_call.kwargs, {})  # Keep the RPC default exit-code check.
        self.assertFalse(self.commands('-EncodedCommand'))
        self.assertFalse(self.commands('fast_api_defender.ps1'))
        self.assertFalse(any('fast_api_defender' in call.args[0] for call in s._upload.call_args_list))
        s.checkPrepStatus.assert_called_once_with(['fast_api13_py3_13_17'])
        self.assertEqual(s.prep_version, '13')

    def test_defender_invalid_selections_fail_before_remote_operations(self):
        for mode, wsl in (('', 'off'), ('ON', 'off')):
            self.values.update({('fast_api', 'defender_exclude'): mode, ('fast_api', 'wsl'): wsl})
            with self.assertRaisesRegex(ValueError, 'defender_exclude'):
                self.scenario.setUp()
            self.scenario._call.assert_not_called()
            self.scenario._upload.assert_not_called()

    def test_defender_default_on_is_disabled_for_wsl_without_losing_native_recovery(self):
        self.assertEqual(self.defender_default, 'on')
        s = self.scenario
        self.values.update({('fast_api', 'wsl'): 'on', ('fast_api', 'defender_exclude'): self.defender_default})
        def rpc(cmd, **kwargs):
            if 'defender_exclude_state' in cmd[1]:
                return 'pending'
            return self.wsl_rpc(cmd, **kwargs)
        s._call.side_effect = rpc
        with self.assertLogs(level='INFO') as logs:
            s.setUp()
        self.assertEqual(s.defender_exclude, 'off')
        self.assertEqual(self.values['fast_api', 'defender_exclude'], 'on')
        self.assertTrue(any('disabled for WSL2' in line for line in logs.output))
        self.assertTrue(any('-Action Restore' in cmd for cmd in self.commands('fast_api_defender.ps1')))
        self.assertFalse(any('-Action Apply' in cmd for cmd in self.commands('fast_api_defender.ps1')))

    def test_combine_and_pytest_switches_validate_forward_and_disable_native_only_on_wsl(self):
        s = self.scenario
        switches = {'cov_bulk_combine': 'CovBulkCombine', 'pytest_no_double_gc': 'PytestNoDoubleGc',
                    'pytest_fast_ctrl_exit': 'PytestFastCtrlExit', 'pytest_parallel_rmrf': 'PytestParallelRmrf',
                    'win_fast_platform': 'WinFastPlatform', 'win_lazy_mimetypes': 'WinLazyMimetypes',
                    'win_timeout_watchdog': 'WinTimeoutWatchdog', 'win_venv_symlink': 'WinVenvSymlink',
                    'anyio_thread_cache': 'AnyioThreadCache', 'collect_stat_cache': 'CollectStatCache',
                    'xdist_fast_loadgroup': 'XdistFastLoadgroup', 'xdist_file_dispatch': 'XdistFileDispatch',
                    'win_direct_git': 'WinDirectGit', 'python_mimalloc': 'PythonMimalloc'}
        for name, flag in switches.items():
            self.assertEqual(self.values['fast_api', name], 'off' if name == 'python_mimalloc' else 'on')
            self.values['fast_api', name] = 'invalid'
            with self.assertRaisesRegex(ValueError, name):
                s.setUp()
            s._call.assert_not_called()
            s._upload.assert_not_called()
            self.values['fast_api', name] = 'on'
        for wsl in ('off', 'on'):
            for selection in ('off', 'on'):
                self.values['fast_api', 'wsl'] = wsl
                self.values.update({('fast_api', name): selection for name in switches})
                s._call.side_effect = self.wsl_rpc
                s._call.reset_mock()
                s._upload.reset_mock()
                s.setUp()
                s.runTest()
                runs = self.commands('fast_api_wsl_run.ps1' if wsl == 'on' else 'fast_api_run.ps1')
                self.assertEqual(len(runs), 5)
                for name, flag in switches.items():
                    if wsl == 'on' and name in ('pytest_parallel_rmrf', 'win_fast_platform', 'win_lazy_mimetypes', 'win_timeout_watchdog', 'win_venv_symlink', 'win_direct_git'):
                        self.assertEqual(getattr(s, name), 'off')
                        self.assertTrue(all('-' + flag not in cmd for cmd in runs))
                    else:
                        self.assertTrue(all(f'-{flag} {selection}' in cmd for cmd in runs))
                files = {Path(call.args[0]).name for call in s._upload.call_args_list}
                self.assertEqual('hobl_win_stdlib_lab.py' in files, wsl == 'off')
                for patch_name in ('coverage-bulk-combine.patch', 'pytest-cov-inc-combine.patch',
                                   'pytest-no-double-gc.patch', 'pytest-fast-ctrl-exit.patch',
                                   'xdist-fast-loadgroup.patch', 'hobl_xdist_file_dispatch.py',
                                   'xdist-file-dispatch.patch', 'pytest-direct-file-collect.patch'):
                    self.assertIn(patch_name, files)

    def test_mimalloc_is_explicit_optin_independent_of_presets_native_and_wsl(self):
        s = self.scenario
        self.assertEqual(self.values['fast_api', 'python_mimalloc'], 'off')
        s._call.side_effect = self.wsl_rpc
        for wsl in ('off', 'on'):
            for profile in ('custom', 'all', 'windows_only', 'stock'):
                for selection in ('off', 'on'):
                    with self.subTest(wsl=wsl, profile=profile, selection=selection):
                        self.values.update({('fast_api', 'wsl'): wsl, ('fast_api', 'opt_profile'): profile,
                                            ('fast_api', 'python_mimalloc'): selection})
                        s._call.reset_mock()
                        with self.assertLogs(level='INFO') as logs:
                            s.setUp()
                        self.assertEqual(s.python_mimalloc, selection)
                        self.assertEqual(self.values['fast_api', 'python_mimalloc'], selection)
                        self.assertTrue(any('effective switches:' in row and f'python_mimalloc={selection}' in row
                                            for row in logs.output))
                        expected_p1 = 'on' if wsl == 'off' and profile != 'stock' else 'off'
                        self.assertEqual(s.win_fast_platform, expected_p1)
                        self.assertEqual(s.win_lazy_mimetypes, expected_p1)
                        s.runTest()
                        runs = self.commands('fast_api_wsl_run.ps1' if wsl == 'on' else 'fast_api_run.ps1')
                        self.assertEqual(len(runs), 5)
                        self.assertTrue(all(f'-PythonMimalloc {selection}' in cmd for cmd in runs))

    def test_defender_recovery_probe_accepts_only_explicit_status_and_propagates_rpc_failure(self):
        s = self.scenario
        for output in ('pending', 'pending\r\n', 'absent', 'absent\r\n', '', 'Pending',
                       '#< CLIXML\r\n<Objs>Preparing modules for first use.</Objs>',
                       'absent\r\naccess denied', 'pending\r\nabsent'):
            with self.subTest(output=output):
                s._call.reset_mock()
                s._call.side_effect = None
                s._call.return_value = output
                s._defender_pending = False
                with patch.object(s, '_upload_defender') as upload, patch.object(s, '_restore_defender') as restore:
                    if output.strip() in ('pending', 'absent'):
                        s._recover_defender()
                    else:
                        with self.assertRaisesRegex(RuntimeError, 'Unexpected FastAPI Defender recovery check response'):
                            s._recover_defender()
                    self.assertEqual(upload.call_count, int(output.strip() == 'pending'))
                    self.assertEqual(restore.call_count, int(output.strip() == 'pending'))
                s._call.assert_called_once()
                self.assertEqual(s._call.call_args.args[0][0], 'cmd.exe')
                self.assertNotIn('-EncodedCommand', s._call.call_args.args[0][1])
                self.assertFalse(s._call.call_args.kwargs)
        s._call.side_effect = RuntimeError('RPC exit code 5')
        with patch.object(s, '_upload_defender') as upload, self.assertRaisesRegex(RuntimeError, 'RPC exit code 5'):
            s._recover_defender()
        upload.assert_not_called()

    def test_defender_recovery_rejects_cmd_expansion_and_quote_characters_before_rpc(self):
        s = self.scenario
        for character in ('"', '%', '\r', '\n', '\0'):
            with self.subTest(character=character):
                s.dut_exec_path = 'E:\\hobl' + character + 'bin'
                with self.assertRaisesRegex(ValueError, 'recovery state path'):
                    s._recover_defender()
        s._call.assert_not_called()
        s._upload.assert_not_called()

    @unittest.skipUnless(os.name == 'nt' and shutil.which('cmd.exe'), 'Requires Windows cmd.exe')
    def test_defender_recovery_real_cmd_quotes_paths_and_returns_clean_pending_absent(self):
        s = self.scenario
        with tempfile.TemporaryDirectory(prefix="hobl ! & (probe) ' ") as temp:
            s.dut_exec_path = temp
            state = Path(temp) / 'defender_exclude_state' / 'saved_state.json'
            outputs = []
            def rpc(command, **kwargs):
                self.assertEqual(command[0], 'cmd.exe')
                self.assertFalse(kwargs)
                result = subprocess.run(f'"{shutil.which("cmd.exe")}" {command[1]}',
                                        capture_output=True, text=True, timeout=15, check=True)
                self.assertEqual(result.stderr, '')
                outputs.append(result.stdout.strip())
                return result.stdout + result.stderr
            s._call.side_effect = rpc
            with patch.object(s, '_upload_defender') as upload, patch.object(s, '_restore_defender') as restore:
                s._recover_defender()
                upload.assert_not_called()
                restore.assert_not_called()
                state.parent.mkdir()
                state.write_text('{}')
                s._recover_defender()
                upload.assert_called_once()
                restore.assert_called_once()
            self.assertEqual(outputs, ['absent', 'pending'])

    def test_defender_presets_and_resolved_drives_do_not_change_timed_runner_commands(self):
        s = self.scenario
        volume = '11111111-2222-3333-4444-555555555555'
        s._check_remote_file_exists = Mock(return_value=True)
        s._call.side_effect = lambda cmd, **kw: (
            f'\\\\?\\Volume{{{volume}}}\\' if cmd[0] == 'mountvol.exe' else
            f'G: \\\\?\\Volume{{{volume}}}\\' if 'fast_api_dev_drive.ps1' in cmd[1] else self.rpc(cmd, **kw))
        self.values['fast_api', 'defender_exclude'] = 'on'
        for profile in ('custom', 'all', 'windows_only', 'stock'):
            for drive, resolved in (('', ''), ('F:', 'F:'), ('devdrive', 'G:')):
                with self.subTest(profile=profile, drive=drive):
                    self.values.update({('fast_api', 'opt_profile'): profile, ('fast_api', 'workload_drive'): drive,
                                        ('fast_api', 'cpu_only'): 'on', ('fast_api', 'trace_loop'): '2'})
                    s._call.reset_mock()
                    s._upload.reset_mock()
                    with self.assertLogs(level='INFO') as logs:
                        s.setUp()
                    apply, = self.commands('fast_api_defender.ps1')
                    self.assertIn('-Action Apply', apply)
                    self.assertIn('-PythonVersion 3.13.17', apply)
                    self.assertEqual(' -WorkloadDrive ' + resolved in apply, bool(resolved))
                    self.assertEqual(s._defender_drive, resolved)
                    self.assertTrue(any('defender_exclude=on' in line for line in logs.output))
                    self.assertTrue(s._defender_pending)
                    s.runTest()
                    runs = self.commands('fast_api_run.ps1')
                    self.assertEqual(len(runs), 5)
                    self.assertTrue(all('defender' not in cmd and '-CpuOnly on' in cmd for cmd in runs))
                    all_commands = [call.args[0][1] for call in s._call.call_args_list]
                    self.assertLess(all_commands.index(apply), all_commands.index(runs[0]))
                    s.tearDown()
                    restore, = [cmd for cmd in self.commands('fast_api_defender.ps1') if '-Action Restore' in cmd]
                    self.assertNotIn('-WorkloadDrive', restore)  # The journal, not today's selection, owns recovery.
                    self.assertFalse(s._defender_pending)
                    self.assertEqual(sum('fast_api_defender.ps1' in call.args[0] for call in s._upload.call_args_list), 1)
                    s.tearDown()
                    self.assertEqual(len(self.commands('fast_api_defender.ps1')), 2)

    def test_defender_off_recovers_crash_state_before_prep_even_when_switching_to_wsl(self):
        s = self.scenario
        base = type(s).__mro__[1]
        for wsl in ('off', 'on'):
            with self.subTest(wsl=wsl):
                events = []
                self.values['fast_api', 'wsl'] = wsl
                def rpc(cmd, **kw):
                    if cmd[0] == 'cmd.exe' and 'defender_exclude_state' in cmd[1]:
                        events.append('probe')
                        return 'pending'
                    if 'fast_api_defender.ps1' in cmd[1]:
                        self.assertIn('-Action Restore', cmd[1])
                        events.append('restore')
                    return self.wsl_rpc(cmd, **kw)
                s._call.side_effect = rpc
                s.checkPrepStatus.side_effect = lambda *_: events.append('prep-check') or False
                with patch.object(base, 'setUp', side_effect=lambda *_: events.append('base')):
                    s.setUp()
                self.assertEqual(events, ['probe', 'restore', 'prep-check', 'base'])
                self.assertFalse(s._defender_pending)
                self.assertFalse(any('-Action Apply' in cmd for cmd in self.commands('fast_api_defender.ps1')))

    def test_defender_partial_apply_rolls_back_and_restores_ppm_on_setup_failure(self):
        s = self.scenario
        self.values.update({('fast_api', 'defender_exclude'): 'on', ('fast_api', 'ppm_tune'): 'on'})
        events = []
        # Mock the remote preference mutation at the RPC boundary; no local Defender calls.
        exclusions = {'paths': {'existing'}, 'processes': {'existing-python'}}
        def rpc(cmd, **kw):
            if 'fast_api_defender.ps1' in cmd[1]:
                if '-Action Apply' in cmd[1]:
                    events.append('defender.apply')
                    exclusions['paths'].add('owned')
                    exclusions['processes'].add('owned-uv')
                    raise RuntimeError('Defender readback denied')
                events.append('defender.restore')
                exclusions['paths'].discard('owned')
                exclusions['processes'].discard('owned-uv')
            if 'ppm_tune.ps1' in cmd[1] and '-Action Restore' in cmd[1]:
                events.append('ppm.restore')
            return self.rpc(cmd, **kw)
        s._call.side_effect = rpc
        with self.assertRaisesRegex(RuntimeError, 'Defender readback denied'):
            s.setUp()
        self.assertEqual(events, ['defender.apply', 'defender.restore', 'ppm.restore'])
        self.assertEqual(exclusions, {'paths': {'existing'}, 'processes': {'existing-python'}})
        self.assertFalse(s._defender_pending)
        self.assertFalse(s._ppm.pending)
        self.assertFalse(self.commands('fast_api_run.ps1'))

    def test_defender_teardown_and_kill_restore_after_trace_before_ppm_and_base(self):
        s = self.scenario
        base = type(s).__mro__[1]
        self.values.update({('fast_api', 'defender_exclude'): 'on', ('fast_api', 'ppm_tune'): 'on',
                            ('fast_api', 'trace_loop'): '2'})
        events = []
        fail_restore = False
        def rpc(cmd, **kw):
            if 'fast_api_defender.ps1' in cmd[1] and '-Action Restore' in cmd[1]:
                events.append('defender.restore')
                if fail_restore:
                    raise RuntimeError('Defender restore offline')
            elif 'ppm_tune.ps1' in cmd[1] and '-Action Restore' in cmd[1]:
                events.append('ppm.restore')
            return self.rpc(cmd, **kw)
        s._call.side_effect = rpc
        s.setUp()
        fail_restore = True
        with patch.object(s, '_cleanup_selected_trace', side_effect=lambda: events.append('trace')), \
                patch.object(base, 'tearDown', side_effect=lambda *_: events.append('base')):
            with self.assertRaisesRegex(RuntimeError, 'Defender restore offline'):
                s.tearDown()
        self.assertEqual(events, ['trace', 'defender.restore', 'ppm.restore', 'base'])
        self.assertTrue(s._defender_pending)
        fail_restore = False
        with patch.object(base, 'tearDown'):
            s.tearDown()
        self.assertFalse(s._defender_pending)
        s.setUp()
        events.clear()
        with patch.object(s, '_cleanup_selected_trace', side_effect=lambda: events.append('trace')):
            s.kill()
        self.assertEqual(events, ['trace', 'defender.restore', 'ppm.restore'])
        self.assertFalse(s._defender_pending)
        self.values['fast_api', 'trace_loop'] = '0'
        s.setUp()
        events.clear()
        s._kill.side_effect = lambda *_: events.append('kill')
        s.kill()
        self.assertEqual(events, ['kill', 'defender.restore', 'ppm.restore'])

    def test_defender_runtime_failure_and_late_setup_failure_restore_both_preferences(self):
        s = self.scenario
        self.values['fast_api', 'defender_exclude'] = 'on'
        s.setUp()
        s._call.side_effect = lambda cmd, **kw: (
            (_ for _ in ()).throw(RuntimeError('pytest failed')) if 'fast_api_run.ps1' in cmd[1] else self.rpc(cmd, **kw))
        with self.assertRaisesRegex(RuntimeError, 'pytest failed'):
            s.runTest()
        s.tearDown()
        self.assertFalse(s._defender_pending)
        self.assertTrue(any('-Action Restore' in cmd for cmd in self.commands('fast_api_defender.ps1')))
        s._call.side_effect = self.rpc
        measurement = s._set_up_measurement
        def setup_then_fail(*args):
            measurement(*args)
            raise RuntimeError('after Apply')
        s._call.reset_mock()
        with patch.object(s, '_set_up_measurement', side_effect=setup_then_fail), self.assertRaisesRegex(RuntimeError, 'after Apply'):
            s.setUp()
        self.assertEqual(len(self.commands('fast_api_defender.ps1')), 2)
        self.assertFalse(s._defender_pending)

    def test_defender_off_failed_recovery_never_runs_workload_or_discards_pending_state(self):
        s = self.scenario
        s._call.side_effect = lambda cmd, **kw: (
            'pending' if cmd[0] == 'cmd.exe' and 'defender_exclude_state' in cmd[1] else
            (_ for _ in ()).throw(RuntimeError('Defender restore unverified')))
        with self.assertLogs(level='ERROR'), self.assertRaisesRegex(RuntimeError, 'unverified'):
            s.setUp()
        self.assertTrue(s._defender_pending)
        s.checkPrepStatus.assert_not_called()
        self.assertFalse(self.commands('fast_api_run.ps1'))

    def test_defender_recovery_precedes_changed_workload_volume_failure(self):
        self.values['fast_api', 'workload_drive'] = 'devdrive'
        events = []
        def rpc(cmd, **kw):
            if cmd[0] == 'cmd.exe' and 'defender_exclude_state' in cmd[1]:
                return 'pending'
            if 'fast_api_defender.ps1' in cmd[1]:
                events.append('restore')
                return 'verified'
            if 'fast_api_dev_drive.ps1' in cmd[1]:
                events.append('drive-probe')
                raise RuntimeError('new drive unavailable')
            return self.rpc(cmd, **kw)
        self.scenario._call.side_effect = rpc
        with self.assertRaisesRegex(RuntimeError, 'new drive unavailable'):
            self.scenario.setUp()
        self.assertEqual(events, ['restore', 'drive-probe'])
        self.assertFalse(self.scenario._defender_pending)

    def test_wsl_off_keeps_native_calls_uploads_markers_and_teardown(self):
        s = self.scenario
        self.assertEqual(self.values['fast_api', 'wsl'], 'off')
        s.setUp()
        s.runTest()
        s.tearDown()
        calls, uploads = s._call.call_args_list[:], s._upload.call_args_list[:]
        self.assertFalse(any('wsl' in str(call) for call in calls + uploads))
        s._call.reset_mock()
        s._upload.reset_mock()
        self.values['fast_api', 'wsl_distro'] = 'ignored;even when invalid'
        s.setUp()
        s.runTest()
        s.tearDown()
        # startTime is generated each invocation; all other command bytes stay the same.
        normalize = lambda rows: [re.sub(r'-startTime \S+', '-startTime <time>', str(row)) for row in rows]
        self.assertEqual(normalize(calls), normalize(s._call.call_args_list))
        self.assertEqual(uploads, s._upload.call_args_list)
        self.assertEqual(s.prep_version, '13')
        s.checkPrepStatus.assert_called_with(['fast_api13_py3_13_17'])

    def wsl_rpc(self, command, **kwargs):
        if '-CheckReady' in command[1]:
            return 'ready'
        return self.rpc(command, **kwargs)

    def test_wsl_rejects_invalid_modes_and_linux_incompatible_options_before_rpc(self):
        cases = [
            {'wsl': 'ON'}, {'wsl': 'on', 'wsl_distro': 'Ubuntu;whoami'},
            {'wsl': 'on', 'wsl_distro': '-Ubuntu'}, {'wsl': 'on', 'wsl_distro': 'a' * 65},
            {'wsl': 'on', 'wsl_distro': 'Ubuntu 24'}, {'wsl': 'on', 'wsl_distro': 'Ubuntu\n'},
            {'wsl': 'on', 'python_dll_clang': 'on', 'workload_drive': 'devdrive'},
            {'wsl': 'on', 'python_dll_build': 'hybrid_pgo', 'workload_drive': 'devdrive'},
            {'wsl': 'on', 'argon2_neon': 'on'},
            {'wsl': 'on', 'exec_priority': 'high'},
            {'wsl': 'on', 'python_jit': 'on', 'python_version': '3.15.2'},
        ]
        original = self.values.copy()
        for options in cases:
            with self.subTest(options=options):
                self.values.clear()
                self.values.update(original)
                self.values.update({('fast_api', key): value for key, value in options.items()})
                with self.assertRaisesRegex(ValueError, 'wsl'):
                    self.scenario.setUp()
                self.scenario._call.assert_not_called()
                self.scenario._upload.assert_not_called()

    def test_wsl_ignores_devdrive_preserves_version_markers_and_refreshes_missing_receipt(self):
        s = self.scenario
        self.values.update({('fast_api', 'wsl'): 'on', ('fast_api', 'workload_drive'): 'devdrive'})
        s._call.side_effect = self.wsl_rpc
        for distro in ('', 'Ubuntu-26.10'):
            for version in ('3.12.10', '3.13.17', '3.14.10', '3.15.2'):
                with self.subTest(distro=distro, version=version):
                    self.values.update({('fast_api', 'wsl_distro'): distro, ('fast_api', 'python_version'): version})
                    s._call.reset_mock()
                    s._upload.reset_mock()
                    s.createPrepStatusControlFile.reset_mock()
                    with self.assertLogs(level='INFO') as logs:
                        s.setUp()
                    suffix = '13_wsl_pgo' + ('_' + distro if distro else '') + ('_py' + version.replace('.', '_') if version != '3.12.10' else '')
                    s.checkPrepStatus.assert_called_with(['fast_api' + suffix])
                    self.assertTrue(any('ignoring workload_drive=devdrive' in line for line in logs.output))
                    self.assertFalse(self.commands('mountvol'))
                    self.assertFalse(self.commands('fast_api_dev_drive'))
                    names = {Path(call.args[0]).name for call in s._upload.call_args_list}
                    self.assertIn('fast_api_wsl_run.sh', names)
                    self.assertNotIn('fast_api_run.ps1', names)
                    self.assertNotIn('hobl_finalpath_lab.py', names)
                    s.createPrepStatusControlFile.assert_not_called()
                    self.assertIn('-PrepReceipt fast_api' + suffix + '.ready', self.commands('-CheckReady')[0])
        s._call.side_effect = lambda command, **kw: 'missing' if '-CheckReady' in command[1] else self.wsl_rpc(command, **kw)
        s.setUp()
        self.assertEqual(len([c for c in self.commands('fast_api_wsl_prep.ps1') if '-CheckReady' not in c]), 1)
        s.createPrepStatusControlFile.assert_called_once_with('13_wsl_pgo_Ubuntu-26.10_py3_15_2')

    def test_wsl_profiles_forward_only_portable_options_cpu_and_selected_trace(self):
        s = self.scenario
        s._call.side_effect = self.wsl_rpc
        self.values.update({('fast_api', 'wsl'): 'on', ('fast_api', 'trace_loop'): '2', ('fast_api', 'cpu_only'): 'on'})
        for profile in ('custom', 'all', 'stock', 'windows_only'):
            with self.subTest(profile=profile):
                self.values['fast_api', 'opt_profile'] = profile
                s._call.reset_mock()
                s.setUp()
                s.runTest()
                runs = self.commands('fast_api_wsl_run.ps1')
                self.assertEqual(len(runs), 5)
                self.assertEqual([i + 1 for i, cmd in enumerate(runs) if '-TraceConfig ' in cmd], [2])
                for cmd in runs:
                    self.assertIn('-CpuOnly on', cmd)
                    self.assertIn('-CovSysmon ' + ('off' if profile in ('stock', 'windows_only') else 'on'), cmd)
                    self.assertNotRegex(cmd, r'-(CovWinabs|RealpathVariant|ProactorWakeup|WinNtFinalpath|ProtobufUpb|WorkloadDrive|PythonJit|PythonDllClang)\b')
                for name in ('cov_winabs', 'realpath_variant', 'proactor_wakeup', 'win_nt_finalpath', 'protobuf_upb'):
                    self.assertEqual(getattr(s, name), 'off')

    def test_wsl_shutdown_runs_after_trace_and_ppm_before_base_even_on_failure(self):
        s = self.scenario
        base = type(s).__mro__[1]
        self.values.update({('fast_api', 'wsl'): 'on', ('fast_api', 'ppm_tune'): 'on'})
        events = []
        def rpc(command, **kwargs):
            if command[0] == 'wsl.exe':
                events.append('shutdown')
            elif '-Action Restore' in command[1]:
                events.append('restore')
            return self.wsl_rpc(command, **kwargs)
        s._call.side_effect = rpc
        s.setUp()
        with patch.object(s, '_cleanup_selected_trace', side_effect=lambda: events.append('trace')), \
                patch.object(base, 'tearDown', side_effect=lambda *_: events.append('base')):
            s.tearDown()
        self.assertEqual(events, ['trace', 'restore', 'shutdown', 'base'])
        events.clear()
        s.setUp()
        with patch.object(s, '_cleanup_selected_trace', side_effect=RuntimeError('trace failed')), \
                patch.object(base, 'tearDown', side_effect=lambda *_: events.append('base')):
            with self.assertRaisesRegex(RuntimeError, 'trace failed'):
                s.tearDown()
        self.assertEqual(events, ['restore', 'shutdown', 'base'])
        s._call.side_effect = lambda command, **kw: (
            'absent' if command[0] == 'cmd.exe' and 'defender_exclude_state' in command[1]
            else (_ for _ in ()).throw(RuntimeError('WSL unavailable')))
        s.checkPrepStatus.return_value = True
        with self.assertLogs(level='ERROR'), self.assertRaisesRegex(RuntimeError, 'WSL unavailable'):
            s.setUp()
        self.assertFalse(s.wsl_used)
        self.assertEqual(s._call.call_args.args[0], ['wsl.exe', '--shutdown'])

    @unittest.skipUnless(shutil.which('bash'), 'bash required for portable WSL shell syntax tests')
    def test_wsl_shell_syntax_lf_and_rejected_options_before_work(self):
        resources = Path(__file__).parents[1] / 'fast_api_resources'
        for name in ('fast_api_wsl_prep.sh', 'fast_api_wsl_run.sh'):
            path = resources / name
            self.assertNotIn(b'\r', path.read_bytes())
            result = subprocess.run([shutil.which('bash'), '-n', str(path)], capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
        run = resources / 'fast_api_wsl_run.sh'
        for options in (['--unknown', 'on'], ['--cov-sysmon', 'invalid'], ['--workers']):
            result = subprocess.run([shutil.which('bash'), str(run), *options], capture_output=True, text=True, timeout=15)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(' ERROR - ', result.stdout)
        prep = resources / 'fast_api_wsl_prep.sh'
        prep_text = prep.read_text(encoding='utf-8')
        self.assertIn('./configure --prefix="$prefix" --enable-optimizations --with-lto "${ssl_options[@]}"', prep_text)
        self.assertNotIn('./configure --prefix="$prefix" --enable-shared', prep_text)
        self.assertIn("'--enable-optimizations' in cfg and '--with-lto' in cfg and '--enable-shared' not in cfg", prep_text)
        self.assertIn('"$python" -m venv --clear "$venv"', prep_text)
        run_text = run.read_text(encoding='utf-8')
        self.assertIn("pgo={pgo} lto={lto} shared={shared} | CONFIG_ARGS={cfg}", run_text)
        result = subprocess.run([shutil.which('bash'), str(prep), 'root', '3.13.17', 'fast_api13_wsl_pgo_py3_13_17.ready'],
                                capture_output=True, text=True, timeout=15)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Non-root runner required', result.stdout)

    @unittest.skipUnless(shutil.which('bash'), 'bash required for portable allocator-scope test')
    def test_wsl_mimalloc_subshell_scopes_only_pytest_and_preserves_failure(self):
        path = Path(__file__).parents[1] / 'fast_api_resources' / 'fast_api_wsl_run.sh'
        source = path.read_text(encoding='utf-8')
        start = source.index('    ( export PYTHONMALLOC=')
        block = source[start:source.index('    control phase.run_test.end', start)]
        setup = '''
export PYTHONMALLOC=malloc
pytest_allocator="$CHOICE"
test_status=0
measure() { printf '%s' "$PYTHONMALLOC" > allocator.txt; return 7; }
'''
        for choice in ('mimalloc', 'default'):
            with tempfile.TemporaryDirectory() as temp:
                result = subprocess.run([shutil.which('bash'), '-c', setup + block +
                                         '\nprintf "%s|%s" "$test_status" "$PYTHONMALLOC"'],
                                        cwd=temp, env={**os.environ, 'CHOICE': choice},
                                        capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, '7|malloc')
                self.assertEqual((Path(temp) / 'allocator.txt').read_text(), choice)

    @unittest.skipUnless(shutil.which('bash'), 'bash required for WSL parser test')
    def test_wsl_shell_mimalloc_defaults_off_but_accepts_explicit_on(self):
        source = (Path(__file__).parents[1] / 'fast_api_resources' / 'fast_api_wsl_run.sh').read_text(encoding='utf-8')
        parser = source[:source.index('[[ $(id -u)')]
        for selection in ('', 'on', 'off'):
            with self.subTest(selection=selection):
                args = f'--python-mimalloc {selection}' if selection else ''
                result = subprocess.run([shutil.which('bash'), '-c', f'set -- {args}\n' + parser +
                                         '\nprintf "%s\\n" "${options[@]}"'], capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr)
                options = result.stdout.splitlines()
                parsed = dict(zip(options[::2], options[1::2]))
                self.assertEqual(parsed['--python-mimalloc'], selection or 'off')
                self.assertEqual(parsed['--cov-bulk-combine'], 'on')

    def test_ppm_default_on_orders_apply_after_base_and_restore_before_collection(self):
        self.assertEqual(self.ppm_default, 'on')
        s = self.scenario
        base = type(s).__mro__[1]
        for profile in ('custom', 'all', 'windows_only', 'stock'):
            self.values.update({('fast_api', 'ppm_tune'): 'on', ('fast_api', 'opt_profile'): profile,
                                ('fast_api', 'cpu_only'): 'on', ('fast_api', 'ppm_cp_min_cores'): '75',
                                ('fast_api', 'ppm_epp'): '23', ('fast_api', 'ppm_sched_policy'): '5',
                                ('fast_api', 'ppm_verify'): '0'})
            events = []
            def call(command, **kwargs):
                if 'ppm_tune.ps1' in command[1]:
                    events.append('restore' if '-Action Restore' in command[1] else 'apply')
                return self.rpc(command, **kwargs)
            s._call.reset_mock()
            s._call.side_effect = call
            s._upload.side_effect = lambda source, *args, **kwargs: events.append('ppm.upload') if source.endswith('ppm_tune.ps1') else None
            with patch.object(base, 'setUp', side_effect=lambda *_: events.append('base.setup')), \
                    patch.object(base, 'tearDown', side_effect=lambda *_: events.append('base.teardown')):
                s.setUp()
                self.assertEqual(events, ['base.setup', 'ppm.upload', 'apply'])
                self.assertTrue(s._ppm.pending)
                apply, = self.commands('-Action Apply')
                self.assertIn('-CpMinCores 75 -Epp 23 -SchedPolicy 5 -Verify 0', apply)
                self.assertIn('-DataDir "E:\\hobl data\\ppm_tune"', apply)
                s.runTest()
                self.assertTrue(all('-CpuOnly on' in command for command in self.commands('fast_api_run.ps1')))
                s.tearDown()
                self.assertEqual(events[-2:], ['restore', 'base.teardown'])
                self.assertFalse(s._ppm.pending)
                s.tearDown()
                self.assertEqual(len(self.commands('-Action Restore')), 1)

    def test_ppm_off_has_no_extra_copy_or_rpc_and_global_tool_owns_tuning(self):
        s = self.scenario
        s.setUp()
        self.assertFalse(self.commands('ppm_tune.ps1'))
        self.assertFalse(any(call.args[0].endswith('ppm_tune.ps1') for call in s._upload.call_args_list))
        s.tearDown()
        self.assertFalse(self.commands('ppm_tune.ps1'))
        self.values.update({('fast_api', 'ppm_tune'): 'on', ('global', 'tools'): 'power_mode ppm_tune etl_trace'})
        s._call.reset_mock()
        s._upload.reset_mock()
        with self.assertLogs(level='INFO') as captured:
            s.setUp()
        self.assertTrue(any('owned by global:tools' in row for row in captured.output))
        self.assertIsNone(s._ppm)
        s.tearDown()
        self.assertFalse(self.commands('ppm_tune.ps1'))
        self.assertFalse(any(call.args[0].endswith('ppm_tune.ps1') for call in s._upload.call_args_list))

    def test_ppm_invalid_configuration_is_rejected_before_remote_operations(self):
        for key, value in (('ppm_tune', 'ON'), ('ppm_cp_min_cores', '101'), ('ppm_epp', '-1'),
                           ('ppm_sched_policy', '6'), ('ppm_verify', 'true'),
                           ('ppm_cp_min_cores1', '101'), ('ppm_epp1', '-1'),
                           ('ppm_boost_policy', '101'), ('ppm_hetero_containment', '2'),
                           ('ppm_min_state', '101'), ('ppm_min_state1', '-1'), ('ppm_idle_disable', '2')):
            original = self.values['fast_api', key]
            self.values['fast_api', key] = value
            with self.assertRaisesRegex(ValueError, key):
                self.scenario.setUp()
            self.values['fast_api', key] = original
        self.scenario._call.assert_not_called()
        self.scenario._upload.assert_not_called()
        self.scenario.checkPrepStatus.assert_not_called()

    def test_ppm_optional_fine_grained_parameters_forward_only_when_set(self):
        s = self.scenario
        base = type(s).__mro__[1]
        self.values.update({
            ('fast_api', 'ppm_tune'): 'on', ('fast_api', 'cpu_only'): 'on',
            ('fast_api', 'ppm_cp_min_cores'): '0', ('fast_api', 'ppm_cp_min_cores1'): '100',
            ('fast_api', 'ppm_epp'): '50', ('fast_api', 'ppm_epp1'): '0',
            ('fast_api', 'ppm_boost_policy'): '100', ('fast_api', 'ppm_hetero_containment'): '0',
            ('fast_api', 'ppm_min_state'): '5', ('fast_api', 'ppm_min_state1'): '100',
            ('fast_api', 'ppm_idle_disable'): '1',
        })
        with patch.object(base, 'setUp'), patch.object(base, 'tearDown'):
            s.setUp()
            apply_cmd, = self.commands('-Action Apply')
            self.assertIn(
                '-CpMinCores 0 -Epp 50 -SchedPolicy 2 -Verify 1 -CpMinCores1 100 -Epp1 0 -BoostPolicy 100 -HeteroContainment 0 -MinState 5 -MinState1 100 -IdleDisable 1',
                apply_cmd,
            )
            s.tearDown()
            restore_cmd, = self.commands('-Action Restore')
            for flag in ('-CpMinCores1', '-Epp1', '-BoostPolicy', '-HeteroContainment', '-MinState', '-MinState1', '-IdleDisable'):
                self.assertNotIn(flag, restore_cmd)

    def test_ppm_partial_setup_rollback_and_teardown_failure_keep_restore_retryable(self):
        s = self.scenario
        self.values['fast_api', 'ppm_tune'] = 'on'
        base = type(s).__mro__[1]
        events = []
        def partial_apply(command, **kwargs):
            if '-Action Apply' in command[1]:
                events.append('apply')
                raise TimeoutError('partial PPM Apply')
            if '-Action Restore' in command[1]:
                events.append('restore')
            return self.rpc(command, **kwargs)
        s._call.side_effect = partial_apply
        with patch.object(base, 'setUp', side_effect=lambda *_: events.append('base.setup')):
            with self.assertRaisesRegex(TimeoutError, 'partial PPM'):
                s.setUp()
        self.assertEqual(events, ['base.setup', 'apply', 'restore'])
        self.assertFalse(s._ppm.pending)
        s._call.side_effect = self.rpc
        s.setUp()
        def fail_restore(command, **kwargs):
            if '-Action Restore' in command[1]:
                raise OSError('PPM restore offline')
            return self.rpc(command, **kwargs)
        s._call.side_effect = fail_restore
        with patch.object(s, '_cleanup_selected_trace', side_effect=RuntimeError('trace failed')), \
                patch.object(base, 'tearDown') as teardown:
            with self.assertRaisesRegex(OSError, 'PPM restore offline'):
                s.tearDown()
            teardown.assert_called_once_with(s)
        self.assertTrue(s._ppm.pending)
        s._call.side_effect = self.rpc
        with patch.object(base, 'tearDown'):
            s.tearDown()
        self.assertFalse(s._ppm.pending)

    def test_ppm_restores_when_cpu_runner_fails_or_selected_kill_runs(self):
        self.values.update({('fast_api', 'ppm_tune'): 'on', ('fast_api', 'cpu_only'): 'on', ('fast_api', 'trace_loop'): '2'})
        s = self.scenario
        s.setUp()
        def fail_run(command, **kwargs):
            if 'fast_api_run.ps1' in command[1]:
                raise RuntimeError('CPU failed')
            return self.rpc(command, **kwargs)
        s._call.side_effect = fail_run
        with self.assertRaisesRegex(RuntimeError, 'CPU failed'):
            s.runTest()
        s.tearDown()
        self.assertEqual(len(self.commands('-Action Restore')), 1)
        s._call.side_effect = self.rpc
        s.setUp()
        s.kill()
        self.assertFalse(s._ppm.pending)

    def test_optimization_profiles_resolve_exact_values_and_log_forwarded_switches(self):
        cross_platform = {
            'cov_variant': 'combined', 'cov_numbits': 'on', 'cov_sqlite_keepopen': 'on',
            'xdist_parallel_start': 'on', 'xdist_early_exit': 'on', 'cov_buffered_lines': 'on',
            'xdist_no_dup_cov': 'on', 'cov_sysmon': 'on', 'xdist_fast_worker_exit': 'on',
            'cov_bulk_combine': 'on', 'pytest_no_double_gc': 'on', 'pytest_fast_ctrl_exit': 'on',
            'anyio_thread_cache': 'on', 'collect_stat_cache': 'on', 'xdist_fast_loadgroup': 'on',
            'xdist_file_dispatch': 'on',
        }
        windows_only = {'cov_winabs': 'on', 'realpath_variant': 'exact', 'proactor_wakeup': 'iocp',
                        'win_nt_finalpath': 'on', 'protobuf_upb': 'on', 'pytest_parallel_rmrf': 'on',
                        'win_fast_platform': 'on', 'win_lazy_mimetypes': 'on', 'win_timeout_watchdog': 'on',
                        'win_venv_symlink': 'on', 'win_direct_git': 'on'}
        all_on = {**cross_platform, **windows_only}
        stock = {name: 'stock' if name == 'cov_variant' else 'off' for name in all_on}
        self.assertEqual(self.values['fast_api', 'opt_profile'], 'custom')
        self.assertEqual({name: self.values['fast_api', name] for name in all_on}, all_on)
        overrides = {**stock, 'cov_variant': 'reuse', 'realpath_variant': 'stock'}
        for profile in ('custom', 'all', 'windows_only', 'stock', 'custom'):
            for individual in (all_on, overrides):
                with self.subTest(profile=profile, individual=individual):
                    self.values['fast_api', 'opt_profile'] = profile
                    self.values.update({('fast_api', name): value for name, value in individual.items()})
                    expected = {'custom': individual, 'all': all_on, 'windows_only': {**stock, **windows_only},
                                'stock': stock}[profile]
                    self.scenario._call.reset_mock()
                    self.scenario.checkPrepStatus.reset_mock()
                    with self.assertLogs(level='INFO') as captured:
                        self.scenario.setUp()
                    self.assertEqual({name: getattr(self.scenario, name) for name in all_on}, expected)
                    profile_log, = (row for row in captured.output if f'opt_profile={profile};' in row)
                    logged = dict(item.split('=') for item in profile_log.split('effective switches: ')[1].split(', '))
                    self.assertEqual(logged, {**expected, 'socketserver_wakeup': 'off', 'xdist_slow_interleave': 'off', 'argon2_neon': 'off', 'python_dll_build': 'off', 'python_dll_clang': 'off', 'exec_priority': 'off', 'cpu_only': 'off', 'ppm_tune': 'off', 'python_jit': 'off', 'python_mimalloc': 'off', 'wsl': 'off', 'defender_exclude': 'off'})
                    self.assertEqual({name: self.values['fast_api', name] for name in all_on}, individual)
                    self.scenario.checkPrepStatus.assert_called_once_with(['fast_api13_py3_13_17'])
                    self.scenario.runTest()
                    runners = self.commands('fast_api_run.ps1')
                    self.assertEqual(len(runners), 5)
                    for command in runners:
                        for name, value in expected.items():
                            flag = ''.join(part.title() for part in name.split('_'))
                            match = re.search(rf'-{flag} (\S+)(?:\s|$)', command)
                            self.assertIsNotNone(match, command)
                            self.assertEqual(match[1], value)
                        self.assertNotIn('-OptProfile', command)

    def test_argon2_neon_is_independent_of_presets_and_uploads_sources(self):
        s = self.scenario
        self.assertEqual(self.values['fast_api', 'argon2_neon'], 'off')
        for profile in ('custom', 'all', 'windows_only', 'stock'):
            for selection in ('off', 'on'):
                with self.subTest(profile=profile, selection=selection):
                    self.values.update({('fast_api', 'opt_profile'): profile, ('fast_api', 'argon2_neon'): selection})
                    s._call.reset_mock()
                    s._upload.reset_mock()
                    with self.assertLogs(level='INFO') as captured:
                        s.setUp()
                    self.assertEqual(s.argon2_neon, selection)
                    self.assertTrue(any(f'argon2_neon={selection}' in row and f'opt_profile={profile};' in row
                                        for row in captured.output))
                    uploaded = {Path(call.args[0]).name for call in s._upload.call_args_list}
                    for name in ('hobl_argon2_neon.py', 'argon2-blamka-round-neon.h', 'argon2-opt-neon.c'):
                        self.assertIn(name, uploaded)
                    s.runTest()
                    self.assertTrue(all(f'-Argon2Neon {selection}' in cmd for cmd in self.commands('fast_api_run.ps1')))
        for invalid in ('', 'ON', 'invalid', 'off -Other'):
            self.values['fast_api', 'argon2_neon'] = invalid
            s._call.reset_mock()
            s._upload.reset_mock()
            with self.assertRaisesRegex(ValueError, 'argon2_neon'):
                s.setUp()
            s._call.assert_not_called()
            s._upload.assert_not_called()

    def test_python_dll_build_validation_uploads_and_forwarding(self):
        s = self.scenario
        volume = '11111111-2222-3333-4444-555555555555'
        s._check_remote_file_exists = Mock(return_value=True)
        s._call.side_effect = lambda command, **kw: (
            '\\\\?\\Volume{%s}\\' % volume if command[0] == 'mountvol.exe' else
            'F: \\\\?\\Volume{%s}\\' % volume if 'fast_api_dev_drive.ps1' in command[1] else self.rpc(command, **kw))
        self.assertEqual(self.values['fast_api', 'python_dll_build'], 'off')
        for profile in ('custom', 'all', 'windows_only', 'stock'):
            for selection in ('off', 'stock_pgo', 'hybrid_pgo', 'stock_ltcg', 'hybrid_ltcg', 'clang_pgo', 'clang_hybrid_pgo'):
                with self.subTest(profile=profile, selection=selection):
                    self.values.update({('fast_api', 'opt_profile'): profile, ('fast_api', 'python_dll_build'): selection,
                                        ('fast_api', 'python_version'): '3.13.17',
                                        ('fast_api', 'workload_drive'): 'devdrive' if selection != 'off' else ''})
                    s._call.reset_mock()
                    s._upload.reset_mock()
                    with self.assertLogs(level='INFO') as captured:
                        s.setUp()
                    self.assertEqual(s.python_dll_build, selection)
                    self.assertTrue(any(f'python_dll_build={selection}' in row and f'opt_profile={profile};' in row
                                        for row in captured.output))
                    uploaded = {Path(call.args[0]).name for call in s._upload.call_args_list}
                    self.assertIn('hobl_py313_dll_lab.py', uploaded)
                    self.assertIn('cpython-313-win-hybrid-mimalloc-raw.patch', uploaded)
                    s.runTest()
                    self.assertTrue(all(f'-PythonDllBuild {selection}' in cmd for cmd in self.commands('fast_api_run.ps1')))
        for bad in (
            {'python_dll_build': 'invalid', 'python_version': '3.13.17', 'workload_drive': 'devdrive'},
            {'python_dll_build': 'hybrid_pgo', 'python_version': '3.13.17', 'workload_drive': ''},
            {'python_dll_build': 'stock_pgo', 'python_version': '3.14.10', 'workload_drive': 'devdrive'},
            {'python_dll_build': 'hybrid_pgo', 'python_dll_clang': 'on', 'python_version': '3.13.17', 'workload_drive': 'devdrive'},
            {'python_dll_build': 'stock_pgo', 'python_jit': 'on', 'python_version': '3.14.10', 'workload_drive': 'devdrive'},
        ):
            with self.subTest(bad=bad):
                self.values.update({('fast_api', 'python_dll_clang'): 'off', ('fast_api', 'python_jit'): 'off',
                                    ('fast_api', 'python_dll_build'): 'off'})
                self.values.update({('fast_api', k): v for k, v in bad.items()})
                s._call.reset_mock()
                s._upload.reset_mock()
                with self.assertRaisesRegex(ValueError, 'python_dll_build'):
                    s.setUp()
                s._call.assert_not_called()
                s._upload.assert_not_called()

    def test_socketserver_wakeup_and_slow_interleave_independent_validation_and_forwarding(self):
        s = self.scenario
        self.assertEqual(self.values['fast_api', 'socketserver_wakeup'], 'off')
        self.assertEqual(self.values['fast_api', 'xdist_slow_interleave'], 'off')
        for profile in ('custom', 'all', 'windows_only', 'stock'):
            for ss in ('off', 'on'):
                with self.subTest(profile=profile, ss=ss):
                    self.values.update({
                        ('fast_api', 'opt_profile'): profile,
                        ('fast_api', 'socketserver_wakeup'): ss,
                        ('fast_api', 'xdist_slow_interleave'): 'off',
                    })
                    s._call.reset_mock()
                    with self.assertLogs(level='INFO') as captured:
                        s.setUp()
                    self.assertEqual(s.socketserver_wakeup, ss)
                    self.assertTrue(any(f'socketserver_wakeup={ss}' in row for row in captured.output))
                    s.runTest()
                    self.assertTrue(all(f'-SocketserverWakeup {ss}' in cmd and '-XdistSlowInterleave off' in cmd
                                        for cmd in self.commands('fast_api_run.ps1')))
        # xdist_slow_interleave=on succeeds with xdist_file_dispatch=on and rejects xdist_file_dispatch=off (or stock profile).
        self.values.update({('fast_api', 'opt_profile'): 'all', ('fast_api', 'xdist_slow_interleave'): 'on'})
        s._call.reset_mock()
        s.setUp()
        s.runTest()
        self.assertTrue(all('-XdistSlowInterleave on' in cmd for cmd in self.commands('fast_api_run.ps1')))
        for profile, fd in (('stock', 'on'), ('custom', 'off')):
            self.values.update({('fast_api', 'opt_profile'): profile, ('fast_api', 'xdist_file_dispatch'): fd,
                                ('fast_api', 'xdist_slow_interleave'): 'on'})
            s._call.reset_mock()
            with self.assertRaisesRegex(ValueError, 'xdist_slow_interleave'):
                s.setUp()
            s._call.assert_not_called()

    def test_exec_priority_validation_forwarding_and_rpc_priority(self):
        s = self.scenario
        self.assertEqual(self.values['fast_api', 'exec_priority'], 'off')
        for selection, expected_priority in (
            ('off', None),
            ('high', 'High'),
            ('foreground', None),
            ('foreground_high', 'High'),
        ):
            with self.subTest(selection=selection):
                self.values['fast_api', 'exec_priority'] = selection
                s._call.reset_mock()
                with self.assertLogs(level='INFO') as captured:
                    s.setUp()
                self.assertEqual(s.exec_priority, selection)
                self.assertTrue(any(f'exec_priority={selection}' in row for row in captured.output))
                s.runTest()
                run_calls = [call for call in s._call.call_args_list
                             if len(call.args[0]) > 1 and 'fast_api_run.ps1' in call.args[0][1]]
                self.assertTrue(run_calls)
                for call in run_calls:
                    self.assertIn(f'-ExecPriority {selection}', call.args[0][1])
                    self.assertEqual(call.kwargs.get('priority'), expected_priority)
        for invalid in ('', 'HIGH', 'realtime', 'off -Other'):
            self.values['fast_api', 'exec_priority'] = invalid
            s._call.reset_mock()
            with self.assertRaisesRegex(ValueError, 'exec_priority'):
                s.setUp()
            s._call.assert_not_called()

    def test_clang_dll_toggle_is_independent_of_every_profile(self):
        s = self.scenario
        volume = '11111111-2222-3333-4444-555555555555'
        s._check_remote_file_exists = Mock(return_value=True)
        s._call.side_effect = lambda command, **kw: (
            '\\\\?\\Volume{%s}\\' % volume if command[0] == 'mountvol.exe' else
            'F: \\\\?\\Volume{%s}\\' % volume if 'fast_api_dev_drive.ps1' in command[1] else self.rpc(command, **kw))
        self.assertEqual(self.values['fast_api', 'python_dll_clang'], 'off')
        for profile in ('custom', 'all', 'windows_only', 'stock'):
            for selection in ('off', 'on'):
                for drive in ('F:', 'devdrive'):
                    with self.subTest(profile=profile, selection=selection, drive=drive):
                        self.values.update({('fast_api', 'opt_profile'): profile, ('fast_api', 'python_dll_clang'): selection,
                                            ('fast_api', 'workload_drive'): drive})
                        s._call.reset_mock()
                        with self.assertLogs(level='INFO') as captured:
                            s.setUp()
                        self.assertEqual(s.python_dll_clang, selection)
                        self.assertTrue(any(f'python_dll_clang={selection}' in row and f'opt_profile={profile};' in row
                                            for row in captured.output))
                        s.runTest()
                        self.assertTrue(all(f'-PythonDllClang {selection}' in command for command in self.commands('fast_api_run.ps1')))
        s.createPrepStatusControlFile.assert_not_called()

    def test_clang_dll_rejects_invalid_selection_or_unsafe_runtime_before_rpc(self):
        for selection, version, drive in (
            ('', '3.13.17', 'F:'), ('ON', '3.13.17', 'devdrive'), ('invalid', '3.13.17', 'F:'),
            ('off -Other', '3.13.17', 'F:'), ('on', '3.12.10', 'F:'),
            ('on', '3.13.17', ''), ('on', '3.13.17', '   '),
        ):
            with self.subTest(selection=selection, version=version, drive=drive):
                self.values.update({('fast_api', 'python_dll_clang'): selection, ('fast_api', 'python_version'): version,
                                    ('fast_api', 'workload_drive'): drive})
                with self.assertRaisesRegex(ValueError, 'python_dll_clang'):
                    self.scenario.setUp()
        self.scenario._call.assert_not_called()
        self.scenario._upload.assert_not_called()
        self.scenario.checkPrepStatus.assert_not_called()

    def test_python314_clang_preserves_selected_runtime_and_cpu_flags(self):
        self.values.update({('fast_api', 'python_version'): '3.14.10',
                            ('fast_api', 'python_dll_clang'): 'on', ('fast_api', 'cpu_only'): 'on',
                            ('fast_api', 'workload_drive'): 'F:', ('fast_api', 'opt_profile'): 'stock'})
        s = self.scenario
        volume = '11111111-2222-3333-4444-555555555555'
        s._check_remote_file_exists = Mock(return_value=True)
        s._call.side_effect = lambda command, **kw: ('\\\\?\\Volume{%s}\\' % volume
                                                   if command[0] == 'mountvol.exe' else self.rpc(command, **kw))
        s.setUp()
        s.checkPrepStatus.assert_called_once_with(['fast_api13_py3_14_10_drive_v2_F_' + volume])
        s._check_remote_file_exists.assert_called_once_with(
            fr'F:\hobl_workloads\fast_api\.venv-3.14.10\fast_api13_py3_14_10_drive_v2_F_{volume}.ready',
            in_exec_path=False)
        s.runTest()
        for command in self.commands('fast_api_run.ps1'):
            self.assertIn('-PythonVersion 3.14.10', command)
            self.assertIn('-PythonDllClang on', command)
            self.assertIn('-CpuOnly on', command)
            self.assertIn('-CovVariant stock', command)
        s.createPrepStatusControlFile.assert_not_called()

    def test_cpu_only_independent_selection_and_rpc_forwarding(self):
        self.assertEqual(self.values['fast_api', 'cpu_only'], 'off')
        for profile in ('custom', 'all', 'windows_only', 'stock'):
            for selection in ('off', 'on'):
                self.values.update({('fast_api', 'cpu_only'): selection, ('fast_api', 'opt_profile'): profile})
                self.scenario._call.reset_mock()
                with self.assertLogs(level='INFO') as captured:
                    self.scenario.setUp()
                self.assertEqual(self.scenario.cpu_only, selection)
                self.assertTrue(any(f'cpu_only={selection}' in row and 'opt_profile=' in row for row in captured.output))
                self.scenario._upload.assert_any_call(
                    os.path.join('scenarios', 'shared', 'fast_api_cov', 'hobl_cpu_probe.py'),
                    self.scenario.target, check_modified=False)
                self.scenario.runTest()
                self.assertTrue(all(f'-CpuOnly {selection}' in command for command in self.commands('fast_api_run.ps1')))
        for selection in ('', 'ON', 'invalid', 'off -Other'):
            self.values['fast_api', 'cpu_only'] = selection
            self.scenario._call.reset_mock()
            self.scenario._upload.reset_mock()
            with self.assertRaisesRegex(ValueError, 'cpu_only'):
                self.scenario.setUp()
            self.scenario._call.assert_not_called()
            self.scenario._upload.assert_not_called()

    def test_invalid_optimization_profile_precedes_dut_probe(self):
        self.values['fast_api', 'workload_drive'] = 'devdrive'
        for profile in ('', 'Custom', 'ALL', 'windows-only', 'stock -Other'):
            with self.subTest(profile=profile):
                self.values['fast_api', 'opt_profile'] = profile
                with self.assertRaisesRegex(ValueError, 'opt_profile'):
                    self.scenario.setUp()
        self.scenario._call.assert_not_called()
        self.scenario._upload.assert_not_called()
        self.scenario._remote_make_dir.assert_not_called()
        self.scenario.checkPrepStatus.assert_not_called()

    def test_default_whole_scenario_trace_and_five_loops_are_unchanged(self):
        s = self.scenario
        s.setUp()
        self.assertEqual(s.prep_version, '13')
        s.checkPrepStatus.assert_called_once_with(['fast_api13_py3_13_17'])
        self.assertTrue(s.trace_started)
        start = self.commands('-start')
        self.assertEqual(len(start), 1)
        self.assertIn('-start "CPU"', start[0])
        self.assertIn('-start "E:\\hobl bin\\hobl_phases.wprp"', start[0])
        self.assertIn('-filemode', start[0])
        self.assertEqual(len(self.commands('-cancel')), 1)
        s.runTest()
        runners = self.commands('fast_api_run.ps1')
        self.assertEqual(len(runners), 5)
        self.assertTrue(all('-Workers auto' in command and '-TraceConfig' not in command for command in runners))
        self.assertTrue(all('-CovVariant combined' in command for command in runners))
        self.assertTrue(all('-CovWinabs on -RealpathVariant exact' in command for command in runners))
        self.assertTrue(all('-ProactorWakeup iocp' in command for command in runners))
        self.assertTrue(all('-CovNumbits on' in command for command in runners))
        self.assertTrue(all('-CovSqliteKeepopen on' in command for command in runners))
        self.assertTrue(all('-XdistParallelStart on' in command for command in runners))
        self.assertTrue(all('-XdistEarlyExit on' in command for command in runners))
        self.assertTrue(all('-CovBufferedLines on' in command for command in runners))
        self.assertTrue(all('-XdistNoDupCov on' in command for command in runners))
        self.assertTrue(all('-WinNtFinalpath on' in command for command in runners))
        self.assertTrue(all('-ProtobufUpb on' in command for command in runners))
        self.assertTrue(all('-PythonDllClang off' in command for command in runners))
        self.assertTrue(all('-CpuOnly off' in command for command in runners))
        self.assertTrue(all('-CovSysmon on -XdistFastWorkerExit on' in command for command in runners))
        self.assertTrue(all('-PythonVersion 3.13.17' in command for command in runners))
        s.tearDown()
        self.assertEqual(len(self.commands('-stop')), 1)
        self.assertFalse(s.trace_started)
        self.assertFalse(any('fast_api_trace.ps1' in call.args[0] for call in s._upload.call_args_list))

    def test_selected_loop_defers_all_profiles_and_preserves_cached_prep(self):
        self.values['fast_api', 'trace_loop'] = '2'
        self.values['fast_api', 'workers'] = '8'
        s = self.scenario
        s.setUp()
        config = json.loads(base64.b64decode(s.trace_config))
        self.assertEqual(config['Profiles'], ['CPU', 'DiskIO', 'FileIO',
                                             r'E:\hobl bin\hobl_phases.wprp', r'E:\hobl bin\power_light.wprp'])
        self.assertTrue(config['Directory'].startswith(r'E:\hobl data\fast_api_loop_2_'))
        self.assertEqual(config['Output'], r'E:\hobl data\fast_api_001.etl')
        self.assertFalse(s.trace_started)
        self.assertFalse(self.commands('-start') or self.commands('-cancel'))
        s._remote_make_dir.assert_not_called()
        s.createPrepStatusControlFile.assert_not_called()
        sources = [Path(call.args[0]).name for call in s._upload.call_args_list]
        self.assertIn('fast_api_trace.ps1', sources)
        self.assertNotIn('fast_api_prep.ps1', sources)
        self.assertTrue(all(Path(call.args[0]).suffix for call in s._upload.call_args_list))
        s.runTest()
        runners = self.commands('fast_api_run.ps1')
        self.assertEqual(len(runners), 5)
        self.assertEqual([i + 1 for i, command in enumerate(runners) if '-TraceConfig' in command], [2])
        self.assertTrue(all('-Workers 8' in command for command in runners))
        self.assertTrue(all(call.kwargs['timeout'] == 3600 for call in s._call.call_args_list
                            if 'fast_api_run.ps1' in call.args[0][1]))
        s.tearDown()
        self.assertFalse(self.commands('-stop') or self.commands('-cancel') or self.commands('-Action Abort'))
        s._copy_data_from_remote.assert_called_once_with(s.result_dir)

    def test_invalid_selection_or_disabled_collection_fails_before_dut_access(self):
        self.values['fast_api', 'workload_drive'] = 'devdrive'
        for selection, loops, enabled, training in [
            ('-1', '5', '1', '0'), ('two', '5', '1', '0'), ('6', '5', '1', '0'),
            ('1', '0', '1', '0'), ('2', 'five', '1', '0'),
            ('2', '5', '0', '0'), ('2', '5', '1', '1'),
        ]:
            with self.subTest(selection=selection, enabled=enabled, training=training):
                self.values.update({('fast_api', 'trace_loop'): selection, ('fast_api', 'loops'): loops,
                                    ('global', 'collection_enabled'): enabled, ('global', 'training_mode'): training})
                with self.assertRaisesRegex(ValueError, 'trace_loop'):
                    self.scenario.setUp()
                self.scenario.kill_wrapper()
        self.scenario._call.assert_not_called()
        self.scenario._upload.assert_not_called()
        self.scenario._kill.assert_not_called()

    def test_missing_or_unsafe_profiles_do_not_start_any_recorder(self):
        self.values['fast_api', 'trace_loop'] = '2'
        for providers in ('', '..\\outside.wprp', 'CPU -cancel', 'hobl_phases.wprp!Other'):
            with self.subTest(providers=providers):
                self.providers = providers
                with self.assertRaises(ValueError):
                    self.scenario.setUp()
        self.assertFalse(self.commands('-start') or self.commands('-cancel'))

    def test_selected_failure_or_timeout_recovers_only_its_named_controller(self):
        self.values['fast_api', 'trace_loop'] = '2'
        s = self.scenario
        for error in (RuntimeError('build/test failure'), TimeoutError('RPC timed out')):
            with self.subTest(error=error):
                s._call.reset_mock()
                s._call.side_effect = self.rpc
                s.setUp()
                config = s.trace_config

                def rpc(command, **kwargs):
                    if 'fast_api_run.ps1' in command[1] and '-TraceConfig' in command[1]:
                        raise error
                    return self.rpc(command, **kwargs)

                s._call.side_effect = rpc
                with self.assertRaises(type(error)):
                    s.runTest()
                self.assertEqual(len(self.commands('fast_api_run.ps1')), 2)
                self.assertEqual(len(self.commands('-Action Abort')), 1)
                self.assertIn(config, self.commands('-Action Abort')[0])
                self.assertFalse(s.trace_pending)
                s.kill_wrapper()
                s._kill.assert_not_called()
                self.assertFalse(self.commands('-cancel'))

    def test_recovery_failure_is_logged_and_retried_before_result_collection(self):
        self.values['fast_api', 'trace_loop'] = '1'
        s = self.scenario
        s.setUp()
        aborts = []

        def rpc(command, **kwargs):
            if 'fast_api_run.ps1' in command[1]:
                raise TimeoutError('original failure')
            if '-Action Abort' in command[1]:
                aborts.append(command)
                if len(aborts) == 1:
                    raise OSError('DUT temporarily unreachable')
            return self.rpc(command, **kwargs)

        s._call.side_effect = rpc
        with self.assertLogs(level='ERROR'), self.assertRaisesRegex(TimeoutError, 'original failure'):
            s.runTest()
        self.assertTrue(s.trace_pending)
        s.tearDown()
        self.assertFalse(s.trace_pending)
        self.assertEqual(len(aborts), 2)
        s._copy_data_from_remote.assert_called_once()

    def test_selected_drive_runtime_and_trace_helpers_refresh_without_reprep(self):
        self.values.update({('fast_api', 'trace_loop'): '2', ('fast_api', 'workload_drive'): 'F:',
                            ('fast_api', 'python_version'): '3.12.10'})
        s = self.scenario
        volume = '11111111-2222-3333-4444-555555555555'
        s._check_remote_file_exists = Mock(return_value=True)
        s._call.side_effect = lambda command, **kw: ('\\\\?\\Volume{%s}\\' % volume
                                                     if command[0] == 'mountvol.exe' else self.rpc(command, **kw))
        s.setUp()
        s.checkPrepStatus.assert_called_once_with(['fast_api13_drive_v2_F_' + volume])
        sources = [Path(call.args[0]).name for call in s._upload.call_args_list]
        self.assertIn('fast_api_trace.ps1', sources)
        self.assertIn('fast_api_runtime.py', sources)
        self.assertNotIn('fast_api_prep.ps1', sources)
        s._remote_make_dir.assert_not_called()
        s.runTest()
        for runner in self.commands('fast_api_run.ps1'):
            self.assertIn('-WorkloadDrive F:', runner)
            self.assertIn('-ExpectedVolumeId ' + volume, runner)

    def test_selected_loop_and_discovered_devdrive_preserve_cached_environment(self):
        self.values.update({('fast_api', 'trace_loop'): '2', ('fast_api', 'workload_drive'): 'devdrive',
                            ('fast_api', 'python_version'): '3.12.10'})
        s = self.scenario
        volume = '11111111-2222-3333-4444-555555555555'
        s._check_remote_file_exists = Mock(return_value=True)
        s._call.side_effect = lambda command, **kw: ('G: \\\\?\\Volume{%s}\\' % volume
            if 'fast_api_dev_drive.ps1' in command[1] else self.rpc(command, **kw))
        s._remote_make_dir.side_effect = lambda path, delete=False: self.assertFalse(delete)
        s.setUp()
        s.checkPrepStatus.assert_called_once_with(['fast_api13_drive_v2_G_' + volume])
        s._check_remote_file_exists.assert_called_once_with(
            fr'G:\hobl_workloads\fast_api\.venv\fast_api13_drive_v2_G_{volume}.ready', in_exec_path=False)
        sources = [Path(call.args[0]).name for call in s._upload.call_args_list]
        for name in ('fast_api_dev_drive.ps1', 'fast_api_trace.ps1', 'fast_api_runtime.py', 'fast_api_run.ps1'):
            self.assertIn(name, sources)
        self.assertNotIn('fast_api_prep.ps1', sources)
        self.assertTrue(all(Path(call.args[0]).suffix for call in s._upload.call_args_list))
        s.createPrepStatusControlFile.assert_not_called()
        s._remote_make_dir.assert_called_once_with(s.target)
        s.runTest()
        runners = self.commands('fast_api_run.ps1')
        self.assertEqual(len(runners), 5)
        self.assertEqual([i + 1 for i, runner in enumerate(runners) if '-TraceConfig' in runner], [2])
        for runner in runners:
            self.assertIn('-WorkloadDrive G:', runner)
            self.assertIn('-ExpectedVolumeId ' + volume, runner)
            self.assertIn('-RequireDevDrive', runner)
            self.assertIn('-Workers auto', runner)
        self.assertIn(s.trace_config, runners[1])
        self.assertFalse(self.commands('wpr.exe -start') or self.commands('wpr.exe -cancel'))
        s.tearDown()
        self.assertFalse(self.commands('-stop') or self.commands('-Action Abort'))

    def test_invalid_workers_prevent_devdrive_probe(self):
        self.values.update({('fast_api', 'trace_loop'): '2', ('fast_api', 'workload_drive'): 'devdrive',
                            ('fast_api', 'workers'): '-1'})
        with self.assertRaisesRegex(ValueError, 'workers'):
            self.scenario.setUp()
        self.scenario._call.assert_not_called()
        self.scenario._upload.assert_not_called()
        self.scenario._remote_make_dir.assert_not_called()

    def test_failed_selected_kill_never_falls_back_to_global_process_or_trace_cleanup(self):
        self.values['fast_api', 'trace_loop'] = '2'
        s = self.scenario
        s.setUp()
        s.trace_pending = True
        s._call.reset_mock()
        s._call.side_effect = TimeoutError('DUT unreachable during cleanup')
        with self.assertLogs(level='ERROR'):
            s.kill_wrapper()
        self.assertTrue(s.trace_pending)
        s._call.assert_called_once()
        self.assertIn('-Action Abort', s._call.call_args.args[0][1])
        s._kill.assert_not_called()

    def test_default_disabled_collection_and_wpr_retry_remain_compatible(self):
        s = self.scenario
        s.collection_enabled = '0'
        s.setUp()
        self.assertFalse(self.commands('-start') or self.commands('-profiles'))
        s.collection_enabled = '1'
        starts = []

        def rpc(command, **kwargs):
            if '-start' in command[1]:
                starts.append(command)
                if len(starts) == 1:
                    raise RuntimeError('0xc5583001 profiles already running')
            return self.rpc(command, **kwargs)

        s._call.side_effect = rpc
        s.setUp()
        self.assertEqual(len(starts), 2)
        self.assertEqual(starts[0], starts[1])
        self.assertTrue(s.trace_started)

    def test_cov_variants_use_canonical_individual_uploads_for_fresh_and_cached_prep(self):
        s = self.scenario
        for variant in ('stock', 'reuse', 'combined'):
            for fresh in (False, True):
                with self.subTest(variant=variant, fresh=fresh):
                    self.values['fast_api', 'cov_variant'] = variant
                    s.checkPrepStatus.return_value = fresh
                    s._upload.reset_mock()
                    s._call.reset_mock()
                    s.setUp()
                    for name in ('hobl_cov_lab.py', 'hobl_cpu_probe.py', 'report-reuse.patch', 'coverage-bitmap.patch',
                                 'coverage-winabs.patch', 'ntpath-312-realpath.patch', 'ntpath-313-realpath.patch', 'ntpath-315-realpath.patch', 'hobl_realpath_lab.py',
                                 'proactor-312-iocp-wakeup.patch', 'proactor-313-iocp-wakeup.patch', 'proactor-314-iocp-wakeup.patch', 'proactor-315-iocp-wakeup.patch', 'hobl_proactor_lab.py', 'coverage-numbits.patch',
                                 'coverage-sqlite-keepopen.patch', 'xdist-parallel-start.patch', 'xdist-early-exit.patch',
                                 'coverage-buffered-lines.patch', 'xdist-no-dup-cov.patch', 'hobl_finalpath_lab.py', 'hobl_protobuf_upb.py',
                                 'coverage-sysmon-ctx.patch', 'xdist-fast-worker-exit.patch',
                                 'pytest-cov-no-dup-worker.patch', 'pytest-cov-early-exit.patch'):
                        s._upload.assert_any_call(os.path.join('scenarios', 'shared', 'fast_api_cov', name),
                                                  s.target, check_modified=False)
                    for call in s._upload.call_args_list:
                        self.assertTrue(Path(call.args[0]).is_file())
                        if Path(call.args[0]).suffix != '.wprp':
                            self.assertFalse(call.kwargs['check_modified'])
                    s.runTest()
                    runners = self.commands('fast_api_run.ps1')
                    self.assertEqual(len(runners), 5)
                    for loop, command in enumerate(runners, 1):
                        self.assertIn(f'-CovVariant {variant}', command)
                        self.assertIn(f'-LoopNum {loop}', command)
                    self.assertEqual(s.prep_version, '13')

    def test_windows_path_switches_override_and_reject_invalid_values(self):
        s = self.scenario
        for winabs, realpath in (('off', 'off'), ('on', 'off'), ('off', 'exact'), ('on', 'exact'), ('off', 'stock')):
            with self.subTest(winabs=winabs, realpath=realpath):
                self.values.update({('fast_api', 'cov_winabs'): winabs, ('fast_api', 'realpath_variant'): realpath})
                s._call.reset_mock()
                s.setUp()
                s.runTest()
                for command in self.commands('fast_api_run.ps1'):
                    self.assertIn(f'-CovWinabs {winabs} -RealpathVariant {realpath}', command)
        for key in ('cov_winabs', 'realpath_variant'):
            for value in ('', 'ON', 'invalid', 'off -OtherOption'):
                with self.subTest(key=key, value=value):
                    self.values.update({('fast_api', 'cov_winabs'): 'on', ('fast_api', 'realpath_variant'): 'exact',
                                        ('fast_api', key): value, ('fast_api', 'workload_drive'): 'devdrive'})
                    s._call.reset_mock()
                    s._upload.reset_mock()
                    with self.assertRaisesRegex(ValueError, key):
                        s.setUp()
                    s._call.assert_not_called()
                    s._upload.assert_not_called()

    def test_proactor_switch_validation_and_forwarding(self):
        s = self.scenario
        for value in ('off', 'iocp'):
            self.values['fast_api', 'proactor_wakeup'] = value
            s._call.reset_mock()
            s.setUp()
            s.runTest()
            self.assertTrue(all(f'-ProactorWakeup {value}' in command for command in self.commands('fast_api_run.ps1')))
        for value in ('', 'IOCP', 'invalid', 'off -OtherOption'):
            self.values['fast_api', 'proactor_wakeup'] = value
            self.values['fast_api', 'workload_drive'] = 'devdrive'
            s._call.reset_mock()
            s._upload.reset_mock()
            with self.assertRaisesRegex(ValueError, 'proactor_wakeup'):
                s.setUp()
            s._call.assert_not_called()
            s._upload.assert_not_called()

    def test_invalid_cov_variant_fails_before_devdrive_or_upload(self):
        self.values['fast_api', 'workload_drive'] = 'devdrive'
        for variant in ('', 'Combined', 'bitmap', 'stock -OtherOption'):
            with self.subTest(variant=variant), self.assertRaisesRegex(ValueError, 'cov_variant'):
                self.values['fast_api', 'cov_variant'] = variant
                self.scenario.setUp()
        self.scenario._call.assert_not_called()
        self.scenario._upload.assert_not_called()

    def test_numbits_switch_validation_and_forwarding(self):
        for value in ('off', 'on'):
            self.values['fast_api', 'cov_numbits'] = value
            self.scenario._call.reset_mock()
            self.scenario.setUp()
            self.scenario.runTest()
            self.assertTrue(all(f'-CovNumbits {value}' in command for command in self.commands('fast_api_run.ps1')))
        for value in ('', 'ON', 'invalid', 'off -OtherOption'):
            self.values['fast_api', 'cov_numbits'] = value
            self.scenario._call.reset_mock()
            self.scenario._upload.reset_mock()
            with self.assertRaisesRegex(ValueError, 'cov_numbits'):
                self.scenario.setUp()
            self.scenario._call.assert_not_called()
            self.scenario._upload.assert_not_called()

    def test_sqlite_switch_validation_and_forwarding(self):
        for value in ('off', 'on'):
            self.values['fast_api', 'cov_sqlite_keepopen'] = value
            self.scenario._call.reset_mock()
            self.scenario.setUp()
            self.scenario.runTest()
            self.assertTrue(all(f'-CovSqliteKeepopen {value}' in command for command in self.commands('fast_api_run.ps1')))
        for value in ('', 'ON', 'invalid', 'off -OtherOption'):
            self.values['fast_api', 'cov_sqlite_keepopen'] = value
            self.scenario._call.reset_mock()
            self.scenario._upload.reset_mock()
            with self.assertRaisesRegex(ValueError, 'cov_sqlite_keepopen'):
                self.scenario.setUp()
            self.scenario._call.assert_not_called()
            self.scenario._upload.assert_not_called()

    def test_parallel_start_switch_validation_and_forwarding(self):
        for value in ('off', 'on'):
            self.values['fast_api', 'xdist_parallel_start'] = value
            self.scenario._call.reset_mock()
            self.scenario.setUp()
            self.scenario.runTest()
            self.assertTrue(all(f'-XdistParallelStart {value}' in command for command in self.commands('fast_api_run.ps1')))
        for value in ('', 'ON', 'invalid', 'off -OtherOption'):
            self.values['fast_api', 'xdist_parallel_start'] = value
            self.scenario._call.reset_mock()
            self.scenario._upload.reset_mock()
            with self.assertRaisesRegex(ValueError, 'xdist_parallel_start'):
                self.scenario.setUp()
            self.scenario._call.assert_not_called()
            self.scenario._upload.assert_not_called()

    def test_early_exit_switch_validation_and_forwarding(self):
        for value in ('off', 'on'):
            self.values['fast_api', 'xdist_early_exit'] = value
            self.scenario._call.reset_mock()
            self.scenario.setUp()
            self.scenario.runTest()
            self.assertTrue(all(f'-XdistEarlyExit {value}' in command for command in self.commands('fast_api_run.ps1')))
        for value in ('', 'ON', 'invalid', 'off -OtherOption'):
            self.values['fast_api', 'xdist_early_exit'] = value
            self.scenario._call.reset_mock()
            self.scenario._upload.reset_mock()
            with self.assertRaisesRegex(ValueError, 'xdist_early_exit'):
                self.scenario.setUp()
            self.scenario._call.assert_not_called()
            self.scenario._upload.assert_not_called()

    def test_buffered_lines_switch_validation_and_forwarding(self):
        for value in ('off', 'on'):
            self.values['fast_api', 'cov_buffered_lines'] = value
            self.scenario._call.reset_mock()
            self.scenario.setUp()
            self.scenario.runTest()
            self.assertTrue(all(f'-CovBufferedLines {value}' in command for command in self.commands('fast_api_run.ps1')))
            self.assertEqual(self.scenario.prep_version, '13')
        for value in ('', 'ON', 'invalid', 'off -OtherOption'):
            self.values['fast_api', 'cov_buffered_lines'] = value
            self.values['fast_api', 'workload_drive'] = 'devdrive'
            self.scenario._call.reset_mock()
            self.scenario._upload.reset_mock()
            with self.assertRaisesRegex(ValueError, 'cov_buffered_lines'):
                self.scenario.setUp()
            self.scenario._call.assert_not_called()
            self.scenario._upload.assert_not_called()

    def test_no_duplicate_coverage_switch_validation_and_forwarding(self):
        for value in ('off', 'on'):
            self.values['fast_api', 'xdist_no_dup_cov'] = value
            self.scenario._call.reset_mock()
            self.scenario.setUp()
            self.scenario.runTest()
            self.assertTrue(all(f'-XdistNoDupCov {value}' in command for command in self.commands('fast_api_run.ps1')))
        for value in ('', 'ON', 'invalid', 'off -OtherOption'):
            self.values['fast_api', 'xdist_no_dup_cov'] = value
            self.scenario._call.reset_mock()
            self.scenario._upload.reset_mock()
            with self.assertRaisesRegex(ValueError, 'xdist_no_dup_cov'):
                self.scenario.setUp()
            self.scenario._call.assert_not_called()
            self.scenario._upload.assert_not_called()

    def test_nt_finalpath_switch_validation_and_forwarding(self):
        for value in ('off', 'on'):
            self.values['fast_api', 'win_nt_finalpath'] = value
            self.scenario._call.reset_mock()
            self.scenario.setUp()
            self.scenario.runTest()
            self.assertTrue(all(f'-WinNtFinalpath {value}' in command for command in self.commands('fast_api_run.ps1')))
        for value in ('', 'ON', 'invalid', 'off -OtherOption'):
            self.values['fast_api', 'win_nt_finalpath'] = value
            self.values['fast_api', 'workload_drive'] = 'devdrive'
            self.scenario._call.reset_mock()
            self.scenario._upload.reset_mock()
            with self.assertRaisesRegex(ValueError, 'win_nt_finalpath'):
                self.scenario.setUp()
            self.scenario._call.assert_not_called()
            self.scenario._upload.assert_not_called()

    def test_protobuf_upb_switch_validation_and_forwarding(self):
        for value in ('off', 'on'):
            self.values['fast_api', 'protobuf_upb'] = value
            self.scenario._call.reset_mock()
            self.scenario.setUp()
            self.scenario.runTest()
            self.assertTrue(all(f'-ProtobufUpb {value}' in command for command in self.commands('fast_api_run.ps1')))
        for value in ('', 'ON', 'invalid', 'off -OtherOption'):
            self.values['fast_api', 'protobuf_upb'] = value
            self.values['fast_api', 'workload_drive'] = 'devdrive'
            self.scenario._call.reset_mock()
            self.scenario._upload.reset_mock()
            with self.assertRaisesRegex(ValueError, 'protobuf_upb'):
                self.scenario.setUp()
            self.scenario._call.assert_not_called()
            self.scenario._upload.assert_not_called()

    def test_sysmon_and_fast_worker_exit_switches_validate_and_forward_independently(self):
        for name, flag in (('cov_sysmon', 'CovSysmon'), ('xdist_fast_worker_exit', 'XdistFastWorkerExit')):
            for value in ('off', 'on'):
                self.values['fast_api', name] = value
                self.scenario._call.reset_mock()
                self.scenario.setUp()
                self.scenario.runTest()
                self.assertTrue(all(f'-{flag} {value}' in command for command in self.commands('fast_api_run.ps1')))
            for value in ('', 'ON', 'invalid', 'off -OtherOption'):
                self.values['fast_api', name] = value
                self.scenario._call.reset_mock()
                self.scenario._upload.reset_mock()
                with self.assertRaisesRegex(ValueError, name):
                    self.scenario.setUp()
                self.scenario._call.assert_not_called()
                self.scenario._upload.assert_not_called()
            self.values['fast_api', name] = 'on'

    def test_python_pins_and_venv_guard_reject_old_interpreter(self):
        resources = Path(__file__).parents[1] / 'fast_api_resources'
        for name in ('fast_api_prep.ps1', 'fast_api_run.ps1'):
            text = (resources / name).read_text(encoding='utf-8-sig')
            self.assertIn('[ValidateSet(\'3.12.10\', \'3.13.17\', \'3.14.10\', \'3.15.2\')][string]$PythonVersion = "3.13.17"', text)
            self.assertIn('$pyenvVersion = $PythonVersion', text)
            self.assertIn('$pyenvVersion = "$PythonVersion-arm"', text)
            self.assertNotRegex(text, r'(?m)^\s*pyenv install[^\n]*(?:\s-f(?:\s|$)|--force)')
        runner = (resources / 'fast_api_run.ps1').read_text(encoding='utf-8-sig')
        code = re.search(r'\$validationCode = @"\n(.*?)\n"@', runner, re.S)[1]
        for expected in ('3.12.10', '3.13.17', '3.14.10', '3.15.2'):
            for version in ('3.12.10', '3.13.17', '3.14.10', '3.15.2'):
                with self.subTest(version=version, expected=expected):
                    fixture = (
                        "import sys, types; "
                        f"sys.version = {version!r}; "
                        "sys.modules['coverage'] = types.SimpleNamespace(__version__='fixture'); "
                        "sys.modules['pytest'] = types.SimpleNamespace(__version__='fixture'); "
                    )
                    result = subprocess.run([sys.executable, '-I', '-B', '-c',
                                             fixture + code.replace('$expectedPythonVersion', expected)],
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode == 0, version == expected, result.stderr)
                    self.assertIn('Python ' + version, result.stdout)
                    if version != expected:
                        self.assertIn(' ERROR - Wrong venv Python version:', result.stderr)

    def test_python_version_markers_receipts_and_prep_forwarding(self):
        s = self.scenario
        volume = '11111111-2222-3333-4444-555555555555'
        self.assertEqual(self.values['fast_api', 'python_version'], '3.13.17')
        for drive in ('', 'F:', 'devdrive'):
            s._call.side_effect = lambda command, **kw: (
                '\\\\?\\Volume{%s}\\' % volume if command[0] == 'mountvol.exe' else
                'F: \\\\?\\Volume{%s}\\' % volume if 'fast_api_dev_drive.ps1' in command[1] else self.rpc(command, **kw))
            for version in ('3.12.10', '3.13.17', '3.14.10', '3.15.2'):
                for fresh in (False, True):
                    with self.subTest(drive=drive, version=version, fresh=fresh):
                        self.values.update({('fast_api', 'workload_drive'): drive, ('fast_api', 'python_version'): version})
                        suffix = '13' + ('_py' + version.replace('.', '_') if version != '3.12.10' else '')
                        if drive:
                            suffix += '_drive_v2_F_' + volume
                        venv = '.venv' if version == '3.12.10' else '.venv-' + version
                        s.checkPrepStatus.reset_mock()
                        s.checkPrepStatus.return_value = fresh
                        s.createPrepStatusControlFile.reset_mock()
                        s._check_remote_file_exists = Mock(return_value=True)
                        s._call.reset_mock()
                        s.setUp()
                        s.checkPrepStatus.assert_called_once_with(['fast_api' + suffix])
                        if drive and not fresh:
                            s._check_remote_file_exists.assert_called_once_with(
                                fr'F:\hobl_workloads\fast_api\{venv}\fast_api{suffix}.ready', in_exec_path=False)
                        if fresh:
                            s.createPrepStatusControlFile.assert_called_once_with(suffix)
                            prep, = self.commands('fast_api_prep.ps1')
                            self.assertIn('-PythonVersion ' + version, prep)
                            if drive:
                                self.assertIn('-PrepReceipt fast_api' + suffix + '.ready', prep)
                        else:
                            s.createPrepStatusControlFile.assert_not_called()
                            self.assertFalse(self.commands('fast_api_prep.ps1'))
                        s.runTest()
                        self.assertTrue(all('-PythonVersion ' + version in cmd for cmd in self.commands('fast_api_run.ps1')))

    def test_invalid_python_version_precedes_devdrive_and_prep(self):
        for version in ('', '3.13', '3.13.17-arm', '3.12.11', '3.13.17 -Other', '3.14.9', '3.14.10-arm'):
            with self.subTest(version=version):
                self.values.update({('fast_api', 'python_version'): version, ('fast_api', 'workload_drive'): 'devdrive'})
                with self.assertRaisesRegex(ValueError, 'python_version'):
                    self.scenario.setUp()
        self.scenario._call.assert_not_called()
        self.scenario._upload.assert_not_called()
        self.scenario.checkPrepStatus.assert_not_called()

    def test_jit_validation_forwarding_and_preset_independence(self):
        self.assertEqual(self.values['fast_api', 'python_jit'], 'off')
        for version in ('3.14.10', '3.15.2'):
            for profile in ('custom', 'all', 'stock', 'windows_only'):
                self.values.update({('fast_api', 'python_jit'): 'on', ('fast_api', 'python_version'): version,
                                    ('fast_api', 'opt_profile'): profile, ('fast_api', 'cpu_only'): 'on'})
                self.scenario._call.reset_mock()
                self.scenario.setUp()
                self.scenario.runTest()
                self.assertTrue(all('-PythonJit on' in command for command in self.commands('fast_api_run.ps1')))
        for mode, version, clang in (('', '3.15.2', 'off'), ('ON', '3.15.2', 'off'),
                                     ('on', '3.12.10', 'off'), ('on', '3.13.17', 'off'),
                                     ('on', '3.14.10', 'on'), ('off', '3.15.2', 'on')):
            self.values.update({('fast_api', 'python_jit'): mode, ('fast_api', 'python_version'): version,
                                ('fast_api', 'python_dll_clang'): clang, ('fast_api', 'workload_drive'): 'devdrive'})
            self.scenario._call.reset_mock()
            self.scenario._upload.reset_mock()
            with self.assertRaises(ValueError):
                self.scenario.setUp()
            self.scenario._call.assert_not_called()
            self.scenario._upload.assert_not_called()

    def test_jit_runtime_guard_checks_actual_availability_and_enabled_state(self):
        runner = (Path(__file__).parents[1] / 'fast_api_resources' / 'fast_api_run.ps1').read_text(encoding='utf-8-sig')
        guard = re.search(r'\$validationCode \+= @"\n(.*?)\n"@', runner, re.S)[1]
        for selection in ('off', 'on'):
            for available, enabled in ((False, False), (True, False), (True, True)):
                fixture = f"import sys, types; sys._jit=types.SimpleNamespace(is_available=lambda:{available},is_enabled=lambda:{enabled}); "
                result = subprocess.run([sys.executable, '-I', '-B', '-c', fixture + guard.replace('$PythonJit', selection)],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, (available and enabled) if selection == 'on' else not enabled)


@unittest.skipUnless(sys.platform == 'win32', 'Windows runtime verification')
class RuntimeVerifyTests(unittest.TestCase):
    def test_verify_venv_normal_launcher_and_symlinks(self):
        import sysconfig
        helper = Path(__file__).parents[1] / 'fast_api_resources' / 'fast_api_runtime.py'
        version = sys.version.split()[0] + ('-arm' if sysconfig.get_platform() == 'win-arm64' else '')
        with tempfile.TemporaryDirectory(prefix='hobl-runtime-verify-') as tmp:
            root = Path(tmp)
            runtime = root / ('python-' + version)
            venv = root / '.venv'
            subprocess.run([sys._base_executable, '-I', '-B', str(helper), 'stage', str(runtime), version],
                           check=True, capture_output=True, text=True, timeout=120)
            subprocess.run([str(runtime / 'python.exe'), '-I', '-m', 'venv', '--without-pip', str(venv)],
                           check=True, capture_output=True, text=True, timeout=60)
            launcher = venv / 'Scripts' / 'python.exe'
            env = {**os.environ, 'PATH': str(runtime) + os.pathsep + os.environ.get('PATH', '')}

            # Normal non-symlink venv launcher passes.
            normal = subprocess.run([str(launcher), '-I', '-B', str(helper), 'verify',
                                     str(runtime), version, '--venv', str(venv)],
                                    env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(normal.returncode, 0, normal.stdout + normal.stderr)
            self.assertIn('FastAPI executable:', normal.stdout)

            # Real symlink to the private base runtime passes.
            launcher.unlink()
            launcher.symlink_to(runtime / 'python.exe')
            linked = subprocess.run([str(launcher), '-I', '-B', str(helper), 'verify',
                                     str(runtime), version, '--venv', str(venv)],
                                    env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(linked.returncode, 0, linked.stdout + linked.stderr)
            self.assertIn('->', linked.stdout)

            # Rogue symlink pointing outside the private runtime is rejected.
            launcher.unlink()
            launcher.symlink_to(Path(sys._base_executable).resolve(strict=True))
            rogue = subprocess.run([str(launcher), '-I', '-B', str(helper), 'verify',
                                    str(runtime), version, '--venv', str(venv)],
                                   env=env, capture_output=True, text=True, timeout=30)
            self.assertNotEqual(rogue.returncode, 0, rogue.stdout + rogue.stderr)
            self.assertIn('ERROR - FastAPI Python runtime:', rogue.stderr)

            # Direct verify() checks for symlink target, location, and name enforcement.
            spec = importlib.util.spec_from_file_location('fast_api_runtime', helper)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            outside = root / 'outside'
            outside.mkdir()
            outside_exe = outside / 'python.exe'
            outside_exe.write_bytes(b'outside')
            wrong_name_link = venv / 'Scripts' / 'other.exe'
            wrong_name_link.symlink_to(runtime / 'python.exe')
            escape_dir = root / 'escape'
            escape_dir.mkdir()
            escape_link = escape_dir / 'python.exe'
            escape_link.symlink_to(runtime / 'python.exe')
            fake_dll = str(runtime / 'python3.dll')
            (runtime / 'python3.dll').touch()
            fake_stdlib = str(runtime / 'Lib')
            fake_encodings = str(runtime / 'Lib' / 'encodings' / '__init__.py')
            with patch.object(sys, 'prefix', str(venv)), \
                    patch.object(sys, 'base_prefix', str(runtime)), \
                    patch.object(sys, '_base_executable', str(runtime / 'python.exe')), \
                    patch.object(module._winapi, 'GetModuleFileName', return_value=fake_dll), \
                    patch.object(module.sysconfig, 'get_path', return_value=fake_stdlib), \
                    patch.object(module.encodings, '__file__', fake_encodings):
                launcher.unlink()
                launcher.symlink_to(outside_exe)
                with patch.object(sys, 'executable', str(launcher)), \
                        self.assertRaisesRegex(ValueError, 'symlink target'):
                    module.verify(runtime, venv)
                with patch.object(sys, 'executable', str(escape_link)), \
                        self.assertRaisesRegex(ValueError, 'symlink at'):
                    module.verify(runtime, venv)
                with patch.object(sys, 'executable', str(wrong_name_link)), \
                        self.assertRaisesRegex(ValueError, 'symlink at'):
                    module.verify(runtime, venv)
                # Non-venv verification keeps the existing strict non-symlink check.
                with patch.object(sys, 'prefix', str(runtime)), \
                        patch.object(sys, 'executable', str(launcher)), \
                        self.assertRaisesRegex(ValueError, 'executable at'):
                    module.verify(runtime)


if __name__ == '__main__':
    unittest.main()
