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
        # Existing lifecycle fixtures exercise the explicit untuned baseline.
        self.values['fast_api', 'ppm_tune'] = 'off'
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
        return ''

    def commands(self, text):
        return [call.args[0][1] for call in self.scenario._call.call_args_list if text in call.args[0][1]]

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
                    suffix = '13_wsl' + ('_' + distro if distro else '') + ('_py' + version.replace('.', '_') if version != '3.12.10' else '')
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
        s.createPrepStatusControlFile.assert_called_once_with('13_wsl_Ubuntu-26.10_py3_15_2')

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
        s._call.side_effect = lambda command, **kw: (_ for _ in ()).throw(RuntimeError('WSL unavailable'))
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
        result = subprocess.run([shutil.which('bash'), str(prep), 'root', '3.13.17', 'fast_api13_wsl.ready'],
                                capture_output=True, text=True, timeout=15)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Non-root runner required', result.stdout)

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
                           ('ppm_sched_policy', '6'), ('ppm_verify', 'true')):
            original = self.values['fast_api', key]
            self.values['fast_api', key] = value
            with self.assertRaisesRegex(ValueError, key):
                self.scenario.setUp()
            self.values['fast_api', key] = original
        self.scenario._call.assert_not_called()
        self.scenario._upload.assert_not_called()
        self.scenario.checkPrepStatus.assert_not_called()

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
        }
        windows_only = {'cov_winabs': 'on', 'realpath_variant': 'exact', 'proactor_wakeup': 'iocp',
                        'win_nt_finalpath': 'on', 'protobuf_upb': 'on'}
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
                    self.assertEqual(logged, {**expected, 'python_dll_clang': 'off', 'cpu_only': 'off', 'ppm_tune': 'off', 'python_jit': 'off', 'wsl': 'off'})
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


if __name__ == '__main__':
    unittest.main()
