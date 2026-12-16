# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Portable fixtures for macOS diagnostics; no native collectors or DUT preparation."""
import csv
from datetime import datetime, timezone
import importlib.util
import io
import itertools
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


SCENARIO = Path(__file__).resolve().parents[1]
RESOURCES = SCENARIO / 'mac_fast_api_resources'
CROSS_PLATFORM_SWITCHES = ('cov_numbits', 'cov_sqlite_keepopen', 'xdist_parallel_start',
                           'xdist_early_exit', 'cov_buffered_lines', 'xdist_no_dup_cov', 'cov_sysmon', 'xdist_fast_worker_exit',
                           'cov_bulk_combine', 'pytest_no_double_gc', 'pytest_fast_ctrl_exit', 'python_mimalloc',
                           'anyio_thread_cache', 'collect_stat_cache', 'xdist_fast_loadgroup', 'xdist_file_dispatch',
                           'socketserver_wakeup', 'xdist_slow_interleave')
SHARED_FILES = ['hobl_cov_lab.py', 'hobl_cpu_probe.py', 'report-reuse.patch', 'coverage-bitmap.patch',
                'coverage-numbits.patch', 'coverage-sqlite-keepopen.patch', 'coverage-buffered-lines.patch',
                'xdist-parallel-start.patch', 'xdist-early-exit.patch', 'xdist-no-dup-cov.patch',
                'coverage-sysmon-ctx.patch', 'xdist-fast-worker-exit.patch',
                'pytest-cov-no-dup-worker.patch', 'pytest-cov-early-exit.patch',
                'coverage-bulk-combine.patch', 'pytest-cov-inc-combine.patch', 'pytest-no-double-gc.patch', 'pytest-fast-ctrl-exit.patch',
                'anyio-thread-cache.patch', 'hobl_thread_cache.py', 'coverage-inorout-fast.patch',
                'pytest-collect-stat-cache.patch', 'hobl_collect_cache.py', 'xdist-fast-loadgroup.patch',
                'hobl_xdist_file_dispatch.py', 'xdist-file-dispatch.patch', 'pytest-direct-file-collect.patch']


DEFAULT_OFF_SWITCHES = ('python_mimalloc', 'socketserver_wakeup', 'xdist_slow_interleave')


def switch_args(values=None):
    values = values or {}
    return [token for name in CROSS_PLATFORM_SWITCHES
            for token in ('--' + name.replace('_', '-'), values.get(name, 'off' if name in DEFAULT_OFF_SWITCHES else 'on'))]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


trace = load('mac_trace_fixture', RESOURCES / 'mac_fast_api_trace.py')


class HostTests(unittest.TestCase):
    def setUp(self):
        self.values = {('global', 'platform'): 'macos', ('global', 'collection_enabled'): '1',
                       ('global', 'training_mode'): '0'}
        params = SimpleNamespace(
            setDefault=lambda section, key, value, **kw: self.values.setdefault((section, key), value),
            get=lambda section, key: self.values[section, key])
        app = SimpleNamespace(Scenario=unittest.TestCase)
        modules = {'core': SimpleNamespace(app_scenario=app), 'core.app_scenario': app,
                   'core.parameters': SimpleNamespace(Params=params)}
        with patch.dict(sys.modules, modules):
            module = load('mac_fast_api', SCENARIO / 'mac_fast_api.py')
        self.scenario = s = module.MacFastApi()
        s.dut_exec_path = '/Users/Shared/hobl bin'
        s.dut_data_path = '/Users/Shared/hobl data'
        s.result_dir = 'results'
        s.password = "sensitive ' $value\nanother line"
        for name in ('_call', '_upload', '_remote_make_dir', 'createPrepStatusControlFile', '_copy_data_from_remote'):
            setattr(s, name, Mock())
        s.checkPrepStatus = Mock(return_value=False)
        s._check_remote_file_exists = Mock(return_value=True)

    def test_optimization_profiles_resolve_exact_values_and_log_forwarded_switches(self):
        presets = tuple(name for name in CROSS_PLATFORM_SWITCHES if name not in ('python_mimalloc', 'socketserver_wakeup', 'xdist_slow_interleave'))
        all_on = dict(cov_variant='combined', **dict.fromkeys(presets, 'on'))
        stock = dict(cov_variant='stock', **dict.fromkeys(presets, 'off'))
        self.assertEqual(self.values['mac_fast_api', 'opt_profile'], 'custom')
        self.assertEqual({name: self.values['mac_fast_api', name] for name in all_on}, all_on)
        overrides = dict(stock, cov_variant='reuse')
        s = self.scenario
        s.dut_exec_path = '/Users/Shared/hobl_bin'
        s.dut_data_path = '/Users/Shared/hobl_data'
        for profile in ('custom', 'all', 'windows_only', 'stock', 'custom'):
            for individual in (all_on, overrides):
                with self.subTest(profile=profile, individual=individual):
                    self.values['mac_fast_api', 'opt_profile'] = profile
                    self.values.update({('mac_fast_api', name): value for name, value in individual.items()})
                    expected = {'custom': individual, 'all': all_on, 'windows_only': stock, 'stock': stock}[profile]
                    s._call.reset_mock()
                    s.checkPrepStatus.reset_mock()
                    with self.assertLogs(level='INFO') as captured:
                        s.setUp()
                    self.assertEqual({name: getattr(s, name) for name in all_on}, expected)
                    profile_log, = (row for row in captured.output if f'opt_profile={profile};' in row)
                    logged = dict(item.split('=') for item in profile_log.split('effective switches: ')[1].split(', '))
                    self.assertEqual(logged, {**expected, 'socketserver_wakeup': 'off', 'xdist_slow_interleave': 'off', 'cpu_only': 'off', 'python_jit': 'off', 'python_mimalloc': 'off'})
                    self.assertEqual({name: self.values['mac_fast_api', name] for name in all_on}, individual)
                    s.checkPrepStatus.assert_called_once_with(['mac_fast_api11_py3_13_17'])
                    s.runTest()
                    self.assertEqual(len(s._call.call_args_list), 5)
                    for loop, call in enumerate(s._call.call_args_list, 1):
                        command = call.args[0][1]
                        self.assertNotIn("'", command)
                        self.assertEqual(command.split(), [s.target + '/mac_fast_api_run.sh', 'auto', str(loop),
                                         expected['cov_variant'], '--python-version', '3.13.17', '--python-jit', 'off', '--cpu-only', 'off'] + switch_args(expected))

    def test_cpu_only_independent_selection_and_rpc_forwarding(self):
        self.assertEqual(self.values['mac_fast_api', 'cpu_only'], 'off')
        for profile in ('custom', 'all', 'windows_only', 'stock'):
            for selection in ('off', 'on'):
                self.values.update({('mac_fast_api', 'cpu_only'): selection, ('mac_fast_api', 'opt_profile'): profile})
                self.scenario._call.reset_mock()
                with self.assertLogs(level='INFO') as captured:
                    self.scenario.setUp()
                self.assertEqual(self.scenario.cpu_only, selection)
                self.assertTrue(any(f'cpu_only={selection}' in row and 'opt_profile=' in row for row in captured.output))
                self.scenario._upload.assert_any_call(os.path.join('scenarios', 'shared', 'fast_api_cov', 'hobl_cpu_probe.py'),
                                                     self.scenario.target, check_modified=False)
                self.scenario.runTest()
                self.assertTrue(all(f'--cpu-only {selection}' in call.args[0][1] for call in self.scenario._call.call_args_list))
        for selection in ('', 'ON', 'invalid', 'off --other'):
            self.values['mac_fast_api', 'cpu_only'] = selection
            self.scenario._call.reset_mock()
            self.scenario._upload.reset_mock()
            with self.assertRaisesRegex(ValueError, 'cpu_only'):
                self.scenario.setUp()
            self.scenario._call.assert_not_called()
            self.scenario._upload.assert_not_called()

    def test_mimalloc_is_explicit_optin_independent_of_every_preset(self):
        s = self.scenario
        self.assertEqual(self.values['mac_fast_api', 'python_mimalloc'], 'off')
        for profile in ('custom', 'all', 'windows_only', 'stock'):
            for selection in ('off', 'on'):
                with self.subTest(profile=profile, selection=selection):
                    self.values.update({('mac_fast_api', 'opt_profile'): profile,
                                        ('mac_fast_api', 'python_mimalloc'): selection})
                    s._call.reset_mock()
                    with self.assertLogs(level='INFO') as logs:
                        s.setUp()
                    self.assertEqual(s.python_mimalloc, selection)
                    self.assertEqual(self.values['mac_fast_api', 'python_mimalloc'], selection)
                    self.assertTrue(any('effective switches:' in row and f'python_mimalloc={selection}' in row
                                        for row in logs.output))
                    s.runTest()
                    self.assertEqual(s._call.call_count, 5)
                    self.assertTrue(all(f'--python-mimalloc {selection}' in call.args[0][1]
                                        for call in s._call.call_args_list))

    def test_invalid_optimization_profile_precedes_rpc_or_prep(self):
        for profile in ('', 'Custom', 'ALL', 'windows-only', 'stock --other'):
            self.values['mac_fast_api', 'opt_profile'] = profile
            with self.assertRaisesRegex(ValueError, 'opt_profile'):
                self.scenario.setUp()
        self.scenario._call.assert_not_called()
        self.scenario._upload.assert_not_called()
        self.scenario.checkPrepStatus.assert_not_called()

    def test_default_uploads_only_runner_and_executes_five_auto_loops(self):
        s = self.scenario
        s.setUp()
        self.assertEqual([Path(call.args[0]).name for call in s._upload.call_args_list],
                         ['mac_fast_api_run.sh'] + SHARED_FILES)
        self.assertTrue(all(not call.kwargs['check_modified'] for call in s._upload.call_args_list))
        s._check_remote_file_exists.assert_not_called()
        s.runTest()
        self.assertEqual(len(s._call.call_args_list), 5)
        for index, call in enumerate(s._call.call_args_list, 1):
            self.assertEqual(call.args[0][0], 'zsh')
            self.assertEqual(shlex.split(call.args[0][1]),
                             [s.target + '/mac_fast_api_run.sh', 'auto', str(index), 'combined',
                              '--python-version', '3.13.17', '--python-jit', 'off', '--cpu-only', 'off'] + switch_args())
        self.assertEqual(s.prep_version, '11')
        s.checkPrepStatus.assert_called_once_with(['mac_fast_api11_py3_13_17'])

    def test_selected_loop_refreshes_individual_files_and_keeps_workers_and_loops(self):
        self.values.update({('mac_fast_api', 'trace_loop'): '2', ('mac_fast_api', 'workers'): '8'})
        s = self.scenario
        s.setUp()
        self.assertEqual([Path(call.args[0]).name for call in s._upload.call_args_list],
                         ['mac_fast_api_run.sh', 'mac_fast_api_trace.py'] + SHARED_FILES)
        self.assertTrue(all(call.args[1] == s.target and not call.kwargs['check_modified']
                            for call in s._upload.call_args_list))
        s.createPrepStatusControlFile.assert_not_called()
        s.runTest()
        commands = [shlex.split(call.args[0][1]) for call in s._call.call_args_list]
        self.assertEqual(len(commands), 5)
        self.assertTrue(all(command[1] == '8' for command in commands))
        self.assertEqual([i + 1 for i, command in enumerate(commands) if len(command) == 12 + len(switch_args())], [2])
        self.assertTrue(all(command[3] == 'combined' for command in commands))
        self.assertTrue(all(command[4:10] == ['--python-version', '3.13.17', '--python-jit', 'off', '--cpu-only', 'off'] and command[10:10 + len(switch_args())] == switch_args() for command in commands))
        self.assertEqual(commands[1][-2], s.trace_dir)
        self.assertTrue(s.trace_dir.startswith(s.dut_data_path + '/mac_fast_api_loop_2_'))

    def test_invalid_or_disabled_capture_fails_before_rpc(self):
        for selection, loops, enabled, training in [
                ('-1', '5', '1', '0'), ('02', '5', '1', '0'), ('six', '5', '1', '0'),
                ('6', '5', '1', '0'), ('1', 'zero', '1', '0'),
                ('2', '5', '0', '0'), ('2', '5', '1', '1')]:
            with self.subTest(selection=selection, enabled=enabled, training=training):
                self.values.update({('mac_fast_api', 'trace_loop'): selection, ('mac_fast_api', 'loops'): loops,
                                    ('global', 'collection_enabled'): enabled, ('global', 'training_mode'): training})
                with self.assertRaisesRegex(ValueError, 'trace_loop'):
                    self.scenario.setUp()
        self.scenario._call.assert_not_called()
        self.scenario._upload.assert_not_called()

    def test_askpass_uses_private_file_transfer_never_password_arguments(self):
        self.values['mac_fast_api', 'trace_loop'] = '2'
        s = self.scenario
        s._check_remote_file_exists.return_value = False
        uploaded = []

        def upload(source, dest, **kwargs):
            if Path(source).name == 'get_password.sh':
                uploaded.append((Path(source), Path(source).read_text(encoding='utf-8'), dest))

        s._upload.side_effect = upload
        s.setUp()
        self.assertEqual(len(uploaded), 1)
        path, text, dest = uploaded[0]
        self.assertIn(shlex.quote(s.password), text)
        self.assertFalse(path.exists(), 'Temporary password file retained')
        self.assertIn('/.fastapi-askpass-', dest)
        calls = str(s._call.call_args_list)
        self.assertNotIn(s.password, calls)
        self.assertNotIn('sensitive', calls)
        self.assertIn('mkdir', calls)
        self.assertIn('-m 700', calls)
        self.assertIn('chmod', calls)
        self.assertNotIn('hobl data', calls)
        s._call.reset_mock()
        s.password = ''
        s._ensure_askpass()
        s._call.assert_not_called()

    def test_failed_or_timed_out_selected_loop_aborts_only_its_directory(self):
        self.values['mac_fast_api', 'trace_loop'] = '2'
        s = self.scenario
        s.setUp()

        def rpc(command, **kw):
            if 'mac_fast_api_run.sh' in command[1] and s.trace_token in command[1]:
                raise TimeoutError('workload RPC timeout')
            return ''

        s._call.side_effect = rpc
        with self.assertRaisesRegex(TimeoutError, 'workload RPC timeout'):
            s.runTest()
        calls = s._call.call_args_list
        self.assertEqual(len(calls), 3)
        abort = shlex.split(calls[-1].args[0][1])
        self.assertEqual(abort, [s.target + '/mac_fast_api_trace.py', '--abort', '--dir', s.trace_dir])
        self.assertFalse(s.trace_pending)
        s.kill()
        self.assertEqual(len(s._call.call_args_list), 3)

    def test_failed_abort_retains_retry_state(self):
        self.values['mac_fast_api', 'trace_loop'] = '1'
        s = self.scenario
        s.setUp()
        s.trace_pending = True
        s._call.side_effect = OSError('offline')
        with self.assertLogs(level='ERROR'), self.assertRaises(OSError):
            s._abort_trace()
        self.assertTrue(s.trace_pending)
        s._call.side_effect = None
        s.kill()
        self.assertFalse(s.trace_pending)

    def test_coverage_variant_validation_precedes_all_remote_operations(self):
        for value in ('', 'Combined', 'bitmap', 'reuse;other'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'cov_variant'):
                self.values['mac_fast_api', 'cov_variant'] = value
                self.scenario.setUp()
        self.scenario._call.assert_not_called()
        self.scenario._upload.assert_not_called()

    def test_coverage_variants_upload_shared_files_without_directory_replacement(self):
        s = self.scenario
        for variant in ('stock', 'reuse', 'combined'):
            for fresh in (False, True):
                with self.subTest(variant=variant, fresh=fresh):
                    self.values['mac_fast_api', 'cov_variant'] = variant
                    s.checkPrepStatus.return_value = fresh
                    s._upload.reset_mock()
                    s._call.reset_mock()
                    s.setUp()
                    for name in SHARED_FILES:
                        s._upload.assert_any_call(os.path.join('scenarios', 'shared', 'fast_api_cov', name),
                                                  s.target, check_modified=False)
                    for call in s._upload.call_args_list:
                        self.assertTrue(Path(call.args[0]).is_file())
                        self.assertFalse(call.kwargs['check_modified'])
                    uploaded_shared = [Path(call.args[0]).name for call in s._upload.call_args_list
                                       if Path(call.args[0]).parent.name == 'fast_api_cov']
                    self.assertEqual(uploaded_shared, SHARED_FILES, 'Unexpected Windows-only helper/patch upload')
                    s.runTest()
                    runners = [shlex.split(call.args[0][1]) for call in s._call.call_args_list
                               if 'mac_fast_api_run.sh' in call.args[0][1]]
                    self.assertEqual(len(runners), 5)
                    self.assertTrue(all(command[3] == variant for command in runners))
                    self.assertEqual(s.prep_version, '11')

    def test_lab_rpc_arguments_need_no_empty_arguments_or_quote_evaluation(self):
        s = self.scenario
        s.dut_exec_path = '/Users/Shared/hobl_bin'
        s.dut_data_path = '/Users/Shared/hobl_data'
        for selection in ('0', '2'):
            with self.subTest(trace_loop=selection):
                self.values['mac_fast_api', 'trace_loop'] = selection
                s._call.reset_mock()
                s.setUp()
                s.runTest()
                self.assertEqual(len(s._call.call_args_list), 5)
                for loop, call in enumerate(s._call.call_args_list, 1):
                    command = call.args[0][1]
                    self.assertNotIn("'", command)
                    self.assertNotIn('"', command)
                    expected = [s.target + '/mac_fast_api_run.sh', 'auto', str(loop), 'combined',
                                '--python-version', '3.13.17', '--python-jit', 'off', '--cpu-only', 'off'] + switch_args()
                    if selection == '2' and loop == 2:
                        expected.extend([s.trace_dir, s.trace_token])
                    # The RPC splitter does not interpret POSIX quotes.
                    self.assertEqual(command.split(), expected)

    def test_cross_platform_switches_validate_before_remote_operations(self):
        for name in CROSS_PLATFORM_SWITCHES:
            self.assertEqual(self.values['mac_fast_api', name], 'off' if name in DEFAULT_OFF_SWITCHES else 'on')
            for value in ('', 'ON', 'invalid', 'off --other'):
                with self.subTest(name=name, value=value):
                    self.values['mac_fast_api', name] = value
                    with self.assertRaisesRegex(ValueError, name):
                        self.scenario.setUp()
            self.values['mac_fast_api', name] = 'off' if name in DEFAULT_OFF_SWITCHES else 'on'
        for name in ('cov_winabs', 'realpath_variant', 'proactor_wakeup', 'win_nt_finalpath'):
            self.assertNotIn(('mac_fast_api', name), self.values)
        self.scenario._call.assert_not_called()
        self.scenario._upload.assert_not_called()
        self.scenario.checkPrepStatus.assert_not_called()

    def test_each_cross_platform_switch_forwards_independently_with_and_without_trace(self):
        s = self.scenario
        s.dut_exec_path = '/Users/Shared/hobl_bin'
        s.dut_data_path = '/Users/Shared/hobl_data'
        self.values['mac_fast_api', 'workers'] = '2'
        for selection, name in itertools.product(('0', '2'), CROSS_PLATFORM_SWITCHES):
            with self.subTest(trace_loop=selection, switch=name):
                values = {key: ('off' if key in DEFAULT_OFF_SWITCHES else 'on') for key in CROSS_PLATFORM_SWITCHES}
                values[name] = 'on' if name in DEFAULT_OFF_SWITCHES else 'off'
                self.values.update({('mac_fast_api', key): value for key, value in values.items()})
                self.values['mac_fast_api', 'trace_loop'] = selection
                s._call.reset_mock()
                s.setUp()
                s.runTest()
                for loop, call in enumerate(s._call.call_args_list, 1):
                    command = call.args[0][1]
                    self.assertNotIn("'", command)
                    self.assertNotIn('"', command)
                    expected = [s.target + '/mac_fast_api_run.sh', '2', str(loop), 'combined',
                                '--python-version', '3.13.17', '--python-jit', 'off', '--cpu-only', 'off'] + switch_args(values)
                    if selection == '2' and loop == 2:
                        expected.extend([s.trace_dir, s.trace_token])
                    self.assertEqual(command.split(), expected)


    def test_python_versions_isolate_prep_and_abort_without_reprepping_legacy(self):
        s = self.scenario
        s.dut_exec_path = '/Users/Shared/hobl_bin'
        s.dut_data_path = '/Users/Shared/hobl_data'
        self.assertEqual(self.values['mac_fast_api', 'python_version'], '3.13.17')
        prepared = {'mac_fast_api11'}
        s.checkPrepStatus.side_effect = lambda markers: markers[0] not in prepared
        s.createPrepStatusControlFile.side_effect = lambda suffix: prepared.add('mac_fast_api' + suffix)
        for version, fresh in (('3.12.10', False), ('3.13.17', True), ('3.14.10', True), ('3.15.2', True),
                               ('3.12.10', False), ('3.13.17', False), ('3.14.10', False), ('3.15.2', False)):
            with self.subTest(version=version, fresh=fresh):
                self.values.update({('mac_fast_api', 'python_version'): version, ('mac_fast_api', 'trace_loop'): '2'})
                suffix = '11' + ('_py' + version.replace('.', '_') if version != '3.12.10' else '')
                s._call.reset_mock()
                s.createPrepStatusControlFile.reset_mock()
                s.checkPrepStatus.reset_mock()
                s.setUp()
                s.checkPrepStatus.assert_called_once_with(['mac_fast_api' + suffix])
                prep = [call.args[0][1] for call in s._call.call_args_list if 'mac_fast_api_prep.sh' in call.args[0][1]]
                if fresh:
                    s.createPrepStatusControlFile.assert_called_once_with(suffix)
                    self.assertEqual(prep, [s.target + '/mac_fast_api_prep.sh --python-version ' + version])
                else:
                    s.createPrepStatusControlFile.assert_not_called()
                    self.assertFalse(prep)
                s._call.reset_mock()
                s.runTest()
                self.assertTrue(all('--python-version ' + version in call.args[0][1] for call in s._call.call_args_list))
                self.assertTrue(all("'" not in call.args[0][1] for call in s._call.call_args_list))
                s.trace_pending = True
                s._abort_trace()
                venv = '.venv' if version == '3.12.10' else '.venv-' + version
                self.assertEqual(s._call.call_args.args[0][0], s.target + '/' + venv + '/bin/python')
        self.assertEqual(prepared, {'mac_fast_api11', 'mac_fast_api11_py3_13_17', 'mac_fast_api11_py3_14_10', 'mac_fast_api11_py3_15_2'})

    def test_invalid_python_versions_fail_before_rpc_or_prep(self):
        for version in ('', '3.13', '3.12.11', '3.13.17-arm', '3.13.17 --other', '3.14.9', '3.14.10-arm'):
            self.values['mac_fast_api', 'python_version'] = version
            with self.assertRaisesRegex(ValueError, 'python_version'):
                self.scenario.setUp()
        self.scenario._call.assert_not_called()
        self.scenario._upload.assert_not_called()
        self.scenario.checkPrepStatus.assert_not_called()

    def test_jit_on_validation_and_forwarding_is_independent_of_presets(self):
        self.assertEqual(self.values['mac_fast_api', 'python_jit'], 'off')
        for version in ('3.14.10', '3.15.2'):
            for profile in ('custom', 'all', 'stock', 'windows_only'):
                self.values.update({('mac_fast_api', 'python_version'): version, ('mac_fast_api', 'python_jit'): 'on',
                                    ('mac_fast_api', 'opt_profile'): profile, ('mac_fast_api', 'cpu_only'): 'on'})
                self.scenario._call.reset_mock()
                self.scenario.setUp()
                self.scenario.runTest()
                self.assertTrue(all('--python-jit on' in call.args[0][1] for call in self.scenario._call.call_args_list))
        for mode, version in (('', '3.15.2'), ('ON', '3.15.2'), ('on', '3.12.10'), ('on', '3.13.17')):
            self.values.update({('mac_fast_api', 'python_jit'): mode, ('mac_fast_api', 'python_version'): version})
            self.scenario._call.reset_mock()
            self.scenario._upload.reset_mock()
            with self.assertRaisesRegex(ValueError, 'python_jit'):
                self.scenario.setUp()
            self.scenario._call.assert_not_called()
            self.scenario._upload.assert_not_called()


class ParserTests(unittest.TestCase):
    def test_bsd_cpu_times_and_ps_commands(self):
        for value, seconds in [('00:01.25', 1.25), ('12:34.56', 754.56),
                               ('1:02:03', 3723), ('2-01:02:03.5', 176523.5)]:
            self.assertAlmostEqual(trace.cpu_seconds(value), seconds)
        with self.assertRaises(ValueError):
            trace.cpu_seconds('broken')
        rows = trace.parse_ps(' 123 12 5.2 00:01.25 1234 S /bin/python -m pytest -n auto\n')
        self.assertEqual(rows[123]['command'], '/bin/python -m pytest -n auto')
        self.assertEqual(rows[123]['cpu'], 1.25)
        with self.assertRaises(ValueError):
            trace.parse_ps('123 no supported columns')

    def test_descendants_and_classification_exclude_unrelated_python(self):
        rows = trace.parse_ps(
            '10 1 0.0 0:00.1 1 S zsh runner\n'
            '11 10 5 0:01 1 S uv build --python python\n'
            '12 11 20 0:05 1 S /cache/builds-v0/python backend\n'
            '13 1 40 0:10 1 S python -m pytest\n')
        self.assertEqual(trace.descendants(rows, {10}), {10, 11, 12})
        self.assertEqual(trace.category(rows[11]['command'], True, 'build'), 'uv_build')
        self.assertEqual(trace.category(rows[12]['command'], True, 'build'), 'build_python')
        self.assertEqual(trace.category(rows[13]['command']), 'other')
        self.assertEqual(trace.category('python -m pytest', True, 'test'), 'pytest_ctrl')
        self.assertEqual(trace.category('python -c "exec(eval(sys.stdin.readline()))"', True, 'test'), 'xdist_workers')
        self.assertEqual(trace.category('python -m test_telemetry._subprocess', True, 'test'), 'test_subprocs')
        self.assertEqual(trace.category('/usr/libexec/XProtect'), 'security')

    def test_fs_usage_wide_rows_thread_suffix_and_path_buckets(self):
        line = '12:01:02.123456  write F=7 B=0x100 /Users/Shared/fastapi/coverage/.coverage.worker 0.000123 W Python.88123\n'
        event = trace.parse_fs_usage(line)
        self.assertEqual(event['process'], 'Python')
        self.assertNotIn('pid', event)
        self.assertEqual(event['bucket'], '.coverage.<shard>')
        self.assertEqual(event['syscall'], 'write')
        self.assertEqual(trace.parse_fs_usage('12:01:03.000 open F=3 /some folder/.coverage 0.000001 Python.11')['path'],
                         '/some folder/.coverage')
        self.assertIsNone(trace.parse_fs_usage('fs_usage: tracing requires root privileges'))
        for path, bucket in [
                ('/foo/.coverage', '.coverage'), ('/x/mac_fast_api_test.log', 'mac_fast_api_test.log'),
                ('/Library/Caches/uv/builds-v0/env', 'uv/cache'), ('/venv/site-packages/pytest/a', 'site-packages'),
                ('/fastapi/tests/test_x.py', 'fastapi/tests'), ('/fastapi/docs_src/a.py', 'fastapi/docs_src'),
                ('/fastapi/fastapi/app.py', 'fastapi/fastapi'), ('/private/tmp/pytest-of-user/a', 'tmp/pytest')]:
            self.assertEqual(trace.path_bucket(path), bucket)
        received = datetime(2026, 12, 2, 0, 0, 1, tzinfo=timezone.utc)
        self.assertEqual(trace.fs_event_time('23:59:59.123456', received),
                         datetime(2026, 12, 1, 23, 59, 59, 123456, tzinfo=timezone.utc))

    def test_coverage_stats_fileio_aggregation_and_limits(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            coverage = root / 'coverage'
            coverage.mkdir()
            (coverage / '.coverage').write_bytes(b'123')
            (coverage / '.coverage.a').touch()
            (coverage / '.coverage.b').touch()
            (root / 'mac_fast_api_test.log').write_bytes(b'log!')
            stats = trace.coverage_stats(root, root)
            self.assertEqual(stats['coverage_shards'], 2)
            self.assertEqual(stats['coverage_size'], 3)
            self.assertEqual(stats['test_log_size'], 4)
            self.assertGreater(stats['coverage_mtime_ns'], 0)
            aggregator = trace.FileIO(root, lambda name: 'other')
            aggregator.consume('12:00:00.1 write F=1 /coverage/.coverage.a 0.000001 Python.12')
            aggregator.consume('12:00:00.2 read F=1 /coverage/.coverage 0.000001 Python.12')
            aggregator.consume('12:00:00.3 unlink /coverage/.coverage.a 0.000001 Python.12')
            aggregator.consume('12:00:00.4 write F=1 /out/mac_fast_api_test.log 0.000001 Python.12')
            aggregator.consume('unrecognized format')
            with patch.object(trace, 'MAX_FILE_BYTES', 0):
                aggregator.close()
            summary = trace.load_json(root / 'fs_usage_summary.json')
            self.assertEqual(summary['unparsed_lines'], 1)
            self.assertTrue(summary['csv_capped'])
            self.assertIn('.coverage:read', summary['file_boundaries'])
            self.assertIn('.coverage.<shard>:unlink', summary['file_boundaries'])
            self.assertIn('mac_fast_api_test.log:write', summary['file_boundaries'])


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='mac-trace-fixture-')
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.config = dict(token='a' * 32, runner_pid=10, checkout=str(self.directory),
                           uv='/venv/bin/uv', askpass='/private/get_password.sh')

    def test_start_mark_stop_and_repeated_stop(self):
        root = self.directory
        process = Mock(pid=123)
        process.poll.side_effect = lambda: trace.state(root, 'Recording') and None
        with patch.object(trace, 'metadata', return_value={'python': '3.12.10'}), \
                patch.object(trace.subprocess, 'Popen', return_value=process), \
                patch.object(trace, 'identity', return_value='owned monitor'):
            trace.start(root, self.config)
        self.assertEqual((root / 'monitor.pid').read_text(), '123')
        for phase in ('build', 'test'):
            trace.mark(root, f'phase.run_{phase}.start')
            trace.mark(root, f'phase.run_{phase}.end')
        markers = trace.load_json(root / 'phase_markers.json')
        self.assertEqual(len(markers['markers']), 4)
        self.assertIn('monotonic', markers['markers'][0])
        self.assertIn('utc', markers['markers'][0])
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            trace.mark(root, 'phase.run_test.end')
        fingerprints = iter(['owned monitor', ''])
        with patch.object(trace, 'signal_owned', return_value=True) as owned, \
                patch.object(trace, 'identity', side_effect=lambda pid: next(fingerprints)), \
                patch.object(trace.time, 'sleep', side_effect=lambda seconds: trace.state(root, 'Stopped')):
            trace.stop(root)
            trace.stop(root)
        owned.assert_called_once()
        self.assertEqual(trace.state(root), 'Stopped')

    def test_abort_before_start_fences_late_runner(self):
        trace.stop(self.directory, abort=True)
        self.assertEqual(trace.state(self.directory), 'Aborted')
        with self.assertRaisesRegex(RuntimeError, 'reuse'):
            trace.start(self.directory, self.config)

    def test_pid_reuse_and_permission_denied_recovery(self):
        entry = dict(pid=123, identity='original start command')
        with patch.object(trace, 'identity', return_value='different start'), patch.object(trace.os, 'kill') as kill:
            self.assertFalse(trace.signal_owned(entry, signal.SIGTERM))
            kill.assert_not_called()
        with patch.object(trace, 'identity', return_value=entry['identity']), \
                patch.object(trace.os, 'kill', side_effect=PermissionError), \
                patch.object(trace, 'run', return_value=SimpleNamespace(returncode=0)) as run:
            self.assertTrue(trace.signal_owned(entry, signal.SIGTERM, (['sudo', '-n'], {})))
        self.assertEqual(run.call_args.args[0], ['sudo', '-n', '/bin/kill', '-TERM', '123'])

    def test_abort_only_signals_verified_recorded_children(self):
        root = self.directory
        trace.state(root, 'Failed')
        trace.save_json(root / 'config.json', self.config)
        trace.save_json(root / 'children.json', [
            dict(pid=123, identity='owned sample', purpose='worker_1'),
            dict(pid=456, identity='old pid', purpose='fs_usage')])
        dead = set()

        def deliver(entry, sig, sudo=None):
            if sig == 9:
                dead.add(entry['pid'])
            return True

        with patch.object(trace, 'identity', side_effect=lambda pid: 'owned sample' if pid == 123 and pid not in dead else 'reused'), \
                patch.object(trace, 'signal_owned', side_effect=deliver) as owned, \
                patch.object(trace, 'sudo_command', return_value=((['sudo', '-n'], {}), '')), \
                patch.object(trace.signal, 'SIGKILL', 9, create=True), \
                patch.object(trace.time, 'monotonic', side_effect=itertools.count(0, 100)):
            trace.stop(root, abort=True)
        self.assertTrue(owned.called)
        self.assertTrue(all(call.args[0]['pid'] == 123 for call in owned.call_args_list))
        self.assertEqual(trace.state(root), 'Failed')

    def test_sudo_failure_is_explicit_and_askpass_is_environment_only(self):
        root = self.directory
        askpass = root / 'get_password.sh'
        askpass.touch()
        results = [SimpleNamespace(returncode=1, stderr='password required'),
                   SimpleNamespace(returncode=0, stderr='')]
        with patch.object(trace.os, 'access', return_value=True), patch.object(trace, 'run', side_effect=results) as run:
            sudo, error = trace.sudo_command(str(askpass))
        self.assertEqual(sudo[0], ['/usr/bin/sudo', '-A'])
        self.assertEqual(sudo[1]['SUDO_ASKPASS'], str(askpass))
        self.assertNotIn(str(askpass), run.call_args.args[0])
        self.assertEqual(error, '')
        monitor = trace.Monitor(root, self.config)
        with patch.object(trace, 'sudo_command', return_value=(None, 'sudo -n exit 1 password required')):
            monitor.start_fileio()
        self.assertEqual(monitor.summary['fs_usage']['status'], 'unavailable')
        self.assertIn('exit 1', monitor.summary['fs_usage']['error'])
        monitor.fileio.close()

    def test_cpu_delta_worker_counts_and_sample_targets(self):
        monitor = trace.Monitor(self.directory, self.config)
        self.addCleanup(monitor.fileio.close)
        trace.save_json(self.directory / 'phase_markers.json', {'current_phase': 'test'})
        rows = trace.parse_ps(
            '10 1 0 0:00 1 S zsh runner\n'
            '11 10 0 0:01 10 S python -m pytest\n'
            '12 11 0 0:01 10 S python -c exec(eval(sys.stdin.readline()))\n'
            '13 11 6 0:02 10 S python -c exec(eval(sys.stdin.readline()))\n'
            '14 12 0 0:00 10 S python -m test_telemetry._subprocess\n')
        writer = Mock()
        with patch.object(trace.os, 'getpid', return_value=99), patch.object(monitor, 'sample') as sample:
            monitor.tick(rows, writer)
            rows = {pid: dict(row) for pid, row in rows.items()}
            rows[12]['cpu'] += .03
            monitor.tick(rows, writer)
        output = writer.writerow.call_args.args[0]
        self.assertEqual(output['active_workers'], 2)
        self.assertEqual(output['alive_subprocesses'], 1)
        self.assertAlmostEqual(output['xdist_workers_cpu'], .03)
        self.assertTrue(any(call.args[1] == 'pytest_ctrl' for call in sample.call_args_list))
        self.assertEqual(monitor.fs_category('python'), 'other', 'Ambiguous Python thread IDs must not become PIDs')
        monitor.fileio.close()

    def test_reused_workload_pid_gets_a_distinct_process_history(self):
        monitor = trace.Monitor(self.directory, self.config)
        self.addCleanup(monitor.fileio.close)
        trace.save_json(self.directory / 'phase_markers.json', {'current_phase': 'test'})
        # Model distinct 2 Hz snapshots, independent of the host Python clock resolution.
        with patch.object(trace.os, 'getpid', return_value=99), patch.object(monitor, 'sample'), \
                patch.object(trace.time, 'monotonic', side_effect=itertools.count(0, 0.5)):
            monitor.tick(trace.parse_ps('10 1 0 0:00 1 S zsh runner\n11 10 5 0:10 1 S python -m pytest'), Mock())
            monitor.tick(trace.parse_ps('10 1 0 0:00 1 S zsh runner\n'), Mock())
            monitor.tick(trace.parse_ps('10 1 0 0:00 1 S zsh runner\n11 10 5 0:01 1 S python -m pytest'), Mock())
        entries = [row for row in monitor.seen.values() if row['pid'] == 11]
        self.assertEqual(len(entries), 2)
        self.assertTrue(all(row['cpu_observed'] == 0 for row in entries))

    def test_exited_collector_pid_cannot_claim_unrelated_descendants(self):
        monitor = trace.Monitor(self.directory, self.config)
        self.addCleanup(monitor.fileio.close)
        monitor.tools = [dict(name='fs_usage', process=Mock(pid=77, poll=Mock(return_value=0)))]
        rows = trace.parse_ps('10 1 0 0:00 1 S zsh runner\n77 1 0 0:00 1 S unrelated\n78 77 0 0:00 1 S unrelated_child')
        with patch.object(trace.os, 'getpid', return_value=99), patch.object(monitor, 'register') as register, \
                patch.object(monitor, 'sample'):
            monitor.tick(rows, Mock())
        register.assert_not_called()

    def test_monitor_lifecycle_writes_partial_summary_on_collector_unavailable(self):
        root = self.directory
        trace.state(root, 'Starting')
        monitor = trace.Monitor(root, self.config)

        def tick(records, writer):
            monitor.stop.set()

        with patch.object(monitor, 'start_fileio'), patch.object(monitor, 'tick', side_effect=tick), \
                patch.object(trace, 'run', return_value=SimpleNamespace(returncode=0,
                    stdout='10 1 0 0:00 1 S zsh runner\n', stderr='')):
            monitor.execute()
        self.assertEqual(trace.state(root), 'Stopped')
        self.assertTrue(trace.load_json(root / 'trace_summary.json')['collectors_partial'])
        self.assertTrue((root / 'process_timeline.csv').exists())
        self.assertTrue((root / 'processes_seen.json').exists())

    def test_native_samples_are_limited_to_uv_controller_and_two_workers(self):
        monitor = trace.Monitor(self.directory, self.config)
        self.addCleanup(monitor.fileio.close)
        with patch.object(trace, 'identity', return_value='owned target'), patch.object(monitor, 'launch') as launch:
            for pid, kind in [(11, 'uv_build'), (12, 'pytest_ctrl'), (13, 'xdist_workers'),
                              (13, 'xdist_workers'), (14, 'xdist_workers'), (15, 'xdist_workers')]:
                monitor.sample({'pid': pid}, kind)
        self.assertEqual(len(launch.call_args_list), 4)
        self.assertEqual(set(monitor.summary['samples']), {'uv_build', 'pytest_ctrl', 'worker_1', 'worker_2'})
        for call in launch.call_args_list:
            self.assertEqual(call.args[1][2:6], ['600', '10', '-mayDie', '-file'])

    def test_stream_readers_native_report_status_and_pid_registry(self):
        monitor = trace.Monitor(self.directory, self.config)
        self.addCleanup(monitor.fileio.close)
        report = self.directory / 'uv_build.sample.txt'
        report.write_text('Call graph fixture', encoding='utf-8')
        monitor.summary['samples']['uv_build'] = {'status': 'running'}
        proc = Mock(pid=321, returncode=0)
        proc.stdout = io.BytesIO(b'sample output\n')
        proc.stderr = io.BytesIO(b'')
        with patch.object(trace.subprocess, 'Popen', return_value=proc), \
                patch.object(trace, 'identity', return_value='verified sample command'), \
                patch.object(trace, 'signal_owned', return_value=True) as owned, \
                patch.object(trace.os, 'getuid', return_value=report.stat().st_uid, create=True):
            tool = monitor.launch('uv_build', ['/usr/bin/sample', '11', '600', '10', '-mayDie', '-file', str(report)], report)
            monitor.finish_tools()
        self.assertTrue(all(not thread.is_alive() for thread in tool['threads']))
        self.assertEqual(monitor.summary['samples']['uv_build']['status'], 'report_saved')
        self.assertIn('sample output', monitor.summary['samples']['uv_build']['attempts'][0]['output'])
        self.assertEqual(trace.load_json(self.directory / 'children.json')[0]['pid'], 321)
        self.assertEqual(owned.call_args.args[0]['pid'], 321)
        self.assertEqual(owned.call_args.args[1], signal.SIGINT)

    def test_sample_direct_failure_retries_sudo_only_for_same_target_identity(self):
        monitor = trace.Monitor(self.directory, self.config)
        self.addCleanup(monitor.fileio.close)
        report = self.directory / 'worker_1.sample.txt'
        report.touch()
        monitor.summary['samples']['worker_1'] = {'target_pid': 11, 'target_identity': 'original'}
        monitor.sudo = (['sudo', '-n'], {})
        monitor.tools = [dict(name='worker_1', privileged=False, process=Mock(poll=Mock(return_value=1)), report=report)]
        with patch.object(trace, 'identity', return_value='original'), patch.object(monitor, 'launch') as launch:
            monitor.sample_retries()
        self.assertEqual(launch.call_args.args[-1], True)
        self.assertEqual(launch.call_args.args[1][1], '11')
        monitor.tools[0].pop('retried')
        with patch.object(trace, 'identity', return_value='PID reused'), patch.object(monitor, 'launch') as launch:
            monitor.sample_retries()
        launch.assert_not_called()


@unittest.skipUnless(shutil.which('bash'), 'bash is required for portable shell fixtures')
class ShellTests(unittest.TestCase):
    def test_mimalloc_subshell_preserves_ambient_value_and_pytest_failure(self):
        source = (RESOURCES / 'mac_fast_api_run.sh').read_text(encoding='utf-8')
        start = source.index('( export PYTHONMALLOC=')
        block = source[start:source.index('trace_mark phase.run_test.end', start)].replace('/usr/bin/time', 'fixture_time')
        setup = '''
export PYTHONMALLOC=malloc
PYTEST_ALLOCATOR="$CHOICE"
LOG_DIR="$PWD"
TEST_LOG="$PWD/test.log"
fixture_time() { printf '%s' "$PYTHONMALLOC"; return 7; }
'''
        for choice in ('mimalloc', 'default'):
            with tempfile.TemporaryDirectory() as temp:
                result = subprocess.run([shutil.which('bash'), '-c', setup + block +
                                         '\nprintf "%s|%s" "$test_status" "$PYTHONMALLOC"'],
                                        cwd=temp, env={**os.environ, 'CHOICE': choice},
                                        capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, '7|malloc')
                self.assertEqual((Path(temp) / 'test.log').read_text(), choice)

    def run_jit_prep(self, version='3.15.2', installed=False, interpreters=(('3.14.10', (3, 14)),),
                     fallback=None, bootstrap='ok', sdk='discovered', clang=True, root_name='custom pyenv'):
        text = (RESOURCES / 'mac_fast_api_prep.sh').read_text(encoding='utf-8')
        block = text[text.index('if ! pyenv versions --bare'):text.index('log "-- Setting Python version"')]
        fixture = r'''
TARGET_PYTHON_VERSION="$VERSION"
export PYTHON_CONFIGURE_OPTS="--existing-option"
log() { printf '%s\n' "$1"; }
check_status() { code=$?; if [ "$code" -ne 0 ]; then log " ERROR - $1 failed"; exit "$code"; fi; }
brew() {
    printf 'brew %s\n' "$*" >> calls
    if [ "$1" = --prefix ]; then printf '%s\n' "$PWD/LLVM 21"; fi
}
xcrun() {
    printf 'xcrun %s\n' "$*" >> calls
    if [ "$SDK_CASE" = absent ]; then return 1; fi
    printf '%s\n' "$PWD/Xcode.app/MacOSX.sdk"
}
pyenv() {
    printf 'pyenv %s\n' "$*" >> calls
    case "$*" in
        'versions --bare') if [ "$INSTALLED" = yes ]; then echo "$VERSION"; fi ;;
        'install --list') echo "  $VERSION" ;;
        root) printf '%s\n' "$PWD/$ROOT_NAME" ;;
        'install -s 3.13.17')
            if [ "$VERSION" = 3.15.2 ]; then
                if [ "$BOOTSTRAP" = failure ]; then return 7; fi
                if [ "$BOOTSTRAP" = ok ]; then
                    mkdir -p "$PWD/$ROOT_NAME/versions/3.13.17/bin"
                    cp bootstrap-python "$PWD/$ROOT_NAME/versions/3.13.17/bin/python3"
                fi
            fi ;;
    esac
    if [ "$*" = "install -s $VERSION" ]; then
        sh -c 'printf "%s\n" "$PYTHON_FOR_REGEN" "$LLVM_TOOLS_INSTALL_DIR" "$SDKROOT" "$PYTHON_CONFIGURE_OPTS"' > build-env
    fi
}
'''
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / root_name / 'versions').mkdir(parents=True)
            (root / 'LLVM 21' / 'bin').mkdir(parents=True)
            if clang:
                (root / 'LLVM 21' / 'bin' / 'clang').write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
                (root / 'LLVM 21' / 'bin' / 'clang').chmod(0o755)
            (root / 'Xcode.app' / 'MacOSX.sdk').mkdir(parents=True)
            (root / 'Chosen SDK').mkdir()
            (root / 'shims').mkdir(exist_ok=True)
            (root / 'shims' / 'python3.14').write_text('#!/bin/sh\necho shim-invoked >> probes\nexit 127\n', encoding='utf-8')
            (root / 'shims' / 'python3.14').chmod(0o755)

            def python_candidate(path, runtime):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("#!/bin/sh\nprintf '%s\\n' \"$0\" >> probes\n"
                                f"exec \"$FIXTURE_PYTHON\" -c 'import sys; sys.version_info={runtime!r}; exec(sys.argv[1])' \"$2\"\n",
                                encoding='utf-8', newline='\n')
                path.chmod(0o755)

            for name, runtime in interpreters:
                python_candidate(root / root_name / 'versions' / name / 'bin' / 'python3', runtime)
            python_candidate(root / 'bootstrap-python', (3, 13))
            if fallback is not None:
                python_candidate(root / 'homebrew-python3', fallback)
            block = block.replace('/opt/homebrew/bin/python3', '"$PWD/homebrew-python3"')
            block = block.replace('/usr/bin/python3', '"$PWD/system-python3"')
            env = {key: value for key, value in os.environ.items()
                   if key not in ('SDKROOT', 'LLVM_TOOLS_INSTALL_DIR', 'PYTHON_FOR_REGEN')}
            env.update(VERSION=version, INSTALLED='yes' if installed else 'no', ROOT_NAME=root_name,
                       BOOTSTRAP=bootstrap, SDK_CASE=sdk, FIXTURE_PYTHON=sys.executable)
            setup = 'PATH="$PWD/shims:$PATH"\n'
            if sdk == 'explicit':
                setup += 'export SDKROOT="$PWD/Chosen SDK"\n'
            if sdk == 'invalid':
                setup += 'export SDKROOT="$PWD/missing-sdk"\n'
            result = subprocess.run([shutil.which('bash'), '-c', setup + fixture + block +
                                     '\nprintf "AFTER|%s|%s|%s|%s\\n" "$PYTHON_CONFIGURE_OPTS" "$PYTHON_FOR_REGEN" "$LLVM_TOOLS_INSTALL_DIR" "$SDKROOT"'],
                                    cwd=root, env=env, capture_output=True, text=True, timeout=30)
            calls = (root / 'calls').read_text() if (root / 'calls').exists() else ''
            probes = (root / 'probes').read_text() if (root / 'probes').exists() else ''
            build_env = (root / 'build-env').read_text().splitlines() if (root / 'build-env').exists() else []
            return result, calls, probes, build_env

    def test_python315_builds_optional_jit_only_for_missing_install(self):
        for version in ('3.12.10', '3.13.17', '3.14.10', '3.15.2'):
            for installed in (True, False):
                with self.subTest(version=version, installed=installed):
                    result, calls, probes, build_env = self.run_jit_prep(version, installed)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.splitlines()[-1], 'AFTER|--existing-option|||')
                    if installed:
                        self.assertEqual(calls, 'pyenv versions --bare\n')
                        self.assertFalse(probes)
                    else:
                        self.assertIn('pyenv install -s ' + version, calls)
                        self.assertEqual('brew install llvm@21' in calls, version == '3.15.2')
                        if version == '3.15.2':
                            self.assertTrue(build_env[0].endswith('/versions/3.14.10/bin/python3'), build_env)
                            self.assertTrue(build_env[1].endswith('/LLVM 21'), build_env)
                            self.assertTrue(build_env[2].endswith('/Xcode.app/MacOSX.sdk'), build_env)
                            self.assertEqual(build_env[3], '--existing-option --enable-experimental-jit=yes-off')
                            self.assertNotIn('shim-invoked', probes)
                            self.assertIn('-- JIT regeneration Python: ' + build_env[0], result.stdout)
                        else:
                            self.assertEqual(build_env, ['', '', '', '--existing-option'])
                            self.assertFalse(probes)
                            self.assertNotIn('pyenv root', calls)
        text = (RESOURCES / 'mac_fast_api_prep.sh').read_text(encoding='utf-8')
        self.assertIn('export PIP_INDEX_URL="$PYPI_INDEX_URL"', text)
        self.assertIn('unset PIP_EXTRA_INDEX_URL PIP_FIND_LINKS', text)

    def test_jit_regeneration_selects_usable_interpreter_or_bootstraps_without_global_change(self):
        cases = [
            (dict(interpreters=(('3.14.10', (3, 10)), ('3.13.17', (3, 13)))), '/3.13.17/bin/python3'),
            (dict(interpreters=(('3.12.10', (3, 12)),)), '/3.12.10/bin/python3'),
            (dict(interpreters=(('3.11.99', (3, 11)),)), '/3.11.99/bin/python3'),
            (dict(interpreters=(), fallback=(3, 11)), '/homebrew-python3'),
            (dict(interpreters=(), fallback=(3, 10)), '/3.13.17/bin/python3'),
            (dict(root_name='shims/untrusted', fallback=(3, 12)), '/homebrew-python3'),
        ]
        for options, suffix in cases:
            with self.subTest(options=options):
                result, calls, probes, build_env = self.run_jit_prep(**options)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertTrue(build_env[0].endswith(suffix), build_env)
                self.assertNotIn('/shims/', build_env[0])
                self.assertNotIn('pyenv global', calls)
                self.assertNotIn('shim-invoked', probes)
                if options.get('fallback') == (3, 10):
                    self.assertLess(calls.index('pyenv install -s 3.13.17'), calls.index('pyenv install -s 3.15.2'))

    def test_jit_sdk_override_and_missing_discovery_do_not_leak_build_environment(self):
        for sdk in ('explicit', 'absent'):
            with self.subTest(sdk=sdk):
                result, calls, _, build_env = self.run_jit_prep(sdk=sdk)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                if sdk == 'explicit':
                    self.assertTrue(build_env[2].endswith('/Chosen SDK'), build_env)
                    self.assertNotIn('xcrun ', calls)
                    self.assertTrue(result.stdout.splitlines()[-1].endswith('|--existing-option|||' + build_env[2]))
                else:
                    self.assertEqual(build_env[2], '')
                    self.assertIn('xcrun --show-sdk-path', calls)

    def test_jit_missing_prerequisites_fail_before_target_build(self):
        for options, error in (
            (dict(interpreters=(), bootstrap='missing'), 'non-shim Python >= 3.11'),
            (dict(interpreters=(), bootstrap='failure'), 'Installing the JIT regeneration interpreter failed'),
            (dict(clang=False), 'LLVM clang is missing'),
            (dict(sdk='invalid'), 'macOS SDK directory does not exist'),
        ):
            with self.subTest(options=options):
                result, calls, _, build_env = self.run_jit_prep(**options)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(' ERROR - ', result.stdout)
                self.assertIn(error, result.stdout)
                self.assertNotIn('pyenv install -s 3.15.2', calls)
                self.assertFalse(build_env)

    def test_runner_jit_flags_reject_incompatible_versions_and_ambient_is_overridden(self):
        text = (RESOURCES / 'mac_fast_api_run.sh').read_text(encoding='utf-8')
        parser = text[:text.index('ROOT_LOG_DIR=')]
        assignment = 'if [ "$PYTHON_JIT_SELECTION" = on ]; then export PYTHON_JIT=1; else export PYTHON_JIT=0; fi'
        self.assertIn(assignment, text)
        for version in ('3.12.10', '3.13.17', '3.14.10', '3.15.2'):
            for selection in ('off', 'on'):
                script = f'set -- 2 1 --python-version {version} --python-jit {selection}\n'
                result = subprocess.run([shutil.which('bash'), '-c', script + parser + assignment + '\necho "$PYTHON_JIT"'],
                                        env={**os.environ, 'PYTHON_JIT': '1' if selection == 'off' else '0'},
                                        capture_output=True, text=True, timeout=15)
                accepted = selection == 'off' or version in ('3.14.10', '3.15.2')
                self.assertEqual(result.returncode == 0, accepted, result.stdout + result.stderr)
                if accepted:
                    self.assertEqual(result.stdout.strip(), '1' if selection == 'on' else '0')

    def test_cpu_only_needs_runtime_but_not_uv_checkout_or_test_packages(self):
        source = (RESOURCES / 'mac_fast_api_run.sh').read_text(encoding='utf-8')
        block = source[source.index('VENV_PYTHON="$SCRIPT_DIR/'):source.index('# uv does not read PIP_INDEX_URL')]
        fixture = r'''
SCRIPT_DIR="$PWD"
VENV_NAME=".venv-3.13.17"
TARGET_PYTHON_VERSION="3.13.17"
BIN_DIR="$PWD/absent-checkout"
CPU_ONLY=on
log() { printf '%s\n' "$1"; }
'''
        with tempfile.TemporaryDirectory(prefix='mac-cpu-runtime-') as temp:
            root = Path(temp)
            python = root / '.venv-3.13.17' / 'bin' / 'python'
            python.parent.mkdir(parents=True)
            python.write_text('#!/bin/sh\ncase "$*" in\n*"import sys"*) echo 3.13.17;;\n*) echo "Unexpected dependency import" >&2; exit 9;;\nesac\n',
                              encoding='utf-8', newline='\n')
            python.chmod(0o755)
            result = subprocess.run([shutil.which('bash'), '-c', fixture + block], cwd=root,
                                    capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn('Unexpected dependency import', result.stderr)

    def test_prep_python_parser_and_per_version_venv_preservation(self):
        prep = (RESOURCES / 'mac_fast_api_prep.sh').read_text(encoding='utf-8')
        parser = prep[:prep.index('# Set BIN_DIR')]
        layout = prep[prep.index('VENV_DIR='):prep.index('log "-- Installing dependencies')]
        run = (RESOURCES / 'mac_fast_api_run.sh').read_text(encoding='utf-8')
        run_layout = run[run.index('VENV_PYTHON="$SCRIPT_DIR/'):run.index('if [ "$CPU_ONLY" = off ]; then\nlog "-- Changing directory')]
        fixture = r'''
SCRIPT_DIR="$PWD"
CPU_ONLY=off
PYENV_PYTHON=fixture_python
check_status() { code=$?; if [ "$code" -ne 0 ]; then exit "$code"; fi; }
log() { printf '%s\n' "$1"; }
fixture_python() {
    [ "$1" = -m ] && [ "$2" = venv ] && [ "$3" = --clear ] || exit 2
    printf '%s\n' "$4" > selected.txt
}
'''
        shells = [shutil.which('bash'), shutil.which('sh')]
        with tempfile.TemporaryDirectory(prefix='mac-version-layout-') as temp:
            root = Path(temp)
            for name in ('.venv', '.venv-3.13.17', '.venv-3.14.10', '.venv-3.15.2'):
                bin_dir = root / name / 'bin'
                bin_dir.mkdir(parents=True)
                for executable in ('python', 'uv'):
                    (bin_dir / executable).write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
                    (bin_dir / executable).chmod(0o755)
                (root / name / 'sentinel').write_text('preserve')
            for shell in filter(None, shells):
                for version in (None, '3.12.10', '3.13.17', '3.14.10', '3.15.2'):
                    expected = version or '3.13.17'
                    args = '' if version is None else f'set -- --python-version {version}\n'
                    venv = '.venv' if expected == '3.12.10' else '.venv-' + expected
                    result = subprocess.run([shell, '-c', args + parser + fixture + layout + run_layout +
                                             """printf '%s\\n' "$VENV_PYTHON" "$UV" "$VIRTUAL_ENV"\n"""],
                                            cwd=root, capture_output=True, text=True, timeout=15)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    chosen = (root / 'selected.txt').read_text().strip()
                    self.assertTrue(chosen.endswith('/' + venv), chosen)
                    self.assertEqual(result.stdout.splitlines()[-3:],
                                     [chosen + '/bin/python', chosen + '/bin/uv', chosen])
                    for other in ('.venv', '.venv-3.13.17', '.venv-3.14.10', '.venv-3.15.2'):
                        self.assertEqual((root / other / 'sentinel').read_text(), 'preserve')
                for invalid in ('--python-version', '--python-version 3.12.11', '--python-version 3.13.17-arm',
                                '--python-version ""', '--unknown on', '3.13.17'):
                    result = subprocess.run([shell, '-c', 'set -- ' + invalid + '\n' + parser],
                                            cwd=root, capture_output=True, text=True, timeout=15)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn(' ERROR - ', result.stdout)

    def test_cleanup_handles_read_only_files_and_missing_overlay_without_masking_exit(self):
        source = (RESOURCES / 'mac_fast_api_run.sh').read_text(encoding='utf-8')
        cleanup = source[source.index('cleanup_trace() {'):source.index('\ntrap cleanup_trace EXIT')]
        fixture = r'''
TRACE_RUNNING=0
LAB_ROOT=$(mktemp -d "$PWD/cov-lab-XXXXXXXX") || exit 1
log() { printf '%s\n' "$1"; }
if [ "$CLEANUP_CASE" = missing ]; then
    rmdir "$LAB_ROOT" || exit 1
else
    printf 'fixture\n' > "$LAB_ROOT/read-only.txt"
    chmod 444 "$LAB_ROOT/read-only.txt" || exit 1
fi
trap cleanup_trace EXIT
exit 7
'''
        with tempfile.TemporaryDirectory(prefix='mac-cleanup-fixture-') as temp:
            for case in ('read-only', 'missing'):
                with self.subTest(case=case):
                    result = subprocess.run([shutil.which('bash'), '-c', cleanup + fixture], cwd=temp,
                                            capture_output=True, text=True, env={**os.environ, 'CLEANUP_CASE': case},
                                            timeout=15)
                    self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
                    self.assertFalse(list(Path(temp).glob('cov-lab-*')))

    def test_runner_accepts_new_and_legacy_arguments_without_literal_empty_quotes(self):
        source = (RESOURCES / 'mac_fast_api_run.sh').read_text(encoding='utf-8')
        parser = source[:source.index('ROOT_LOG_DIR=')]
        parser += """printf '%s\\n' "$WORKERS" "$LOOP_NUM" "$COV_VARIANT" "$TRACE_DIR" "$TRACE_TOKEN"\n"""
        parser += "printf '%s\\n' " + " ".join(f'"${name.upper()}"' for name in CROSS_PLATFORM_SWITCHES) + "\n"
        parser += """printf '%s\\n' "$TARGET_PYTHON_VERSION" "$VENV_NAME" "$CPU_ONLY"\n"""
        accepted = [
            ([], ['auto', '1', 'combined', '', '']),
            (['auto', '1'], ['auto', '1', 'combined', '', '']),
            (['auto', '1', ''], ['auto', '1', 'combined', '', '']),
            (['auto', '1', 'combined'], ['auto', '1', 'combined', '', '']),
            (['8', '2', 'reuse', '/trace/dir', 'token'], ['8', '2', 'reuse', '/trace/dir', 'token']),
            (['auto', '2', 'combined', '/trace/dir', 'token'], ['auto', '2', 'combined', '/trace/dir', 'token']),
            (['auto', '2', '/trace/dir', 'token'], ['auto', '2', 'combined', '/trace/dir', 'token']),
            (['0', '2', '/trace/dir', 'token', 'stock'], ['0', '2', 'stock', '/trace/dir', 'token']),
        ]
        rejected = [
            ['auto', '1', "''", "''", 'combined'],
            ['auto', '1', 'combined', "''", "''"],
            ['auto', '2', 'combined', '/trace/dir', "''"],
            ['auto', '2', '/trace/dir', "''"],
            ['auto', '2', 'combined', '/trace/dir'],
            ['auto', '2', '/trace/dir'],
            ['auto', '2', 'combined', '', 'token'],
            ['auto', '2', '/trace/dir', 'token', 'invalid'],
            ['auto', '1', 'invalid'],
            ['auto', '2', 'relative/trace', 'token'],
            ['auto', '2', 'combined', '/trace/dir', 'token', 'unexpected'],
            ['auto', '2', '/trace/dir', 'token', 'stock', 'unexpected'],
            ['auto', '2', '--unknown', 'on'],
        ]
        defaults = ['off' if name in DEFAULT_OFF_SWITCHES else 'on' for name in CROSS_PLATFORM_SWITCHES]
        accepted = [(args, expected + defaults) for args, expected in accepted]
        for name in CROSS_PLATFORM_SWITCHES:
            value = 'on' if name in DEFAULT_OFF_SWITCHES else 'off'
            options = switch_args({name: value})
            expected = ['2', '3', 'combined', '/trace/dir', 'token']
            expected += [value if key == name else default for key, default in zip(CROSS_PLATFORM_SWITCHES, defaults)]
            accepted.extend([
                (['2', '3', 'combined'] + options + ['/trace/dir', 'token'], expected),
                (['2', '3', '/trace/dir', 'token'] + options + ['combined'], expected),
            ])
            flag = '--' + name.replace('_', '-')
            rejected.extend([['auto', '1', flag], ['auto', '1', 'combined', flag, '--other']])
            rejected.extend(['auto', '1', 'combined', flag, value] for value in ('', 'ON', 'invalid', 'on;exit 0'))
        rejected.append(['auto', '1', '--xdist-file-dispatch', 'off', '--xdist-slow-interleave', 'on'])
        off_args = switch_args(dict.fromkeys(CROSS_PLATFORM_SWITCHES, 'off'))
        accepted.extend([
            (['auto', '1'] + off_args, ['auto', '1', 'combined', '', ''] + ['off'] * len(CROSS_PLATFORM_SWITCHES)),
            (['auto', '2'] + off_args + ['stock', '/trace/dir', 'token'],
             ['auto', '2', 'stock', '/trace/dir', 'token'] + ['off'] * len(CROSS_PLATFORM_SWITCHES)),
            (['auto', '2', 'stock', '/trace/dir', 'token'] + off_args,
             ['auto', '2', 'stock', '/trace/dir', 'token'] + ['off'] * len(CROSS_PLATFORM_SWITCHES)),
        ])
        versioned = []
        for args, expected in accepted:
            for version in ('3.12.10', '3.13.17', '3.14.10', '3.15.2'):
                # Preserve omitted WORKERS/LOOP_NUM defaults when adding named options.
                explicit = (args + ['auto', '1'][len(args):]) if len(args) < 2 else args
                venv = '.venv' if version == '3.12.10' else '.venv-' + version
                versioned.append((explicit[:2] + ['--python-version', version] + explicit[2:],
                                  expected + [version, venv]))
                versioned.append((explicit + ['--python-version', version], expected + [version, venv]))
        accepted = [(args, expected + ['3.13.17', '.venv-3.13.17']) for args, expected in accepted] + versioned
        accepted = [(args, expected + ['off']) for args, expected in accepted]
        accepted.extend([
            (['2', '1', 'stock', '--cpu-only', 'on'], ['2', '1', 'stock', '', ''] +
             defaults + ['3.13.17', '.venv-3.13.17', 'on']),
            (['2', '1', '/trace/dir', 'token', '--cpu-only', 'on'], ['2', '1', 'combined', '/trace/dir', 'token'] +
             defaults + ['3.13.17', '.venv-3.13.17', 'on']),
        ])
        rejected.extend([['2', '1', '--cpu-only'], ['2', '1', '--cpu-only', 'ON'], ['2', '1', '--cpu-only', 'invalid']])
        rejected.append(['auto', '1', '--python-version'])
        rejected.extend(['auto', '1', '--python-version', value] for value in ('', '3.13', '3.13.17-arm', '3.12.11', '3.13.17 --other'))
        shells = [shutil.which('bash')]
        if shutil.which('sh'):
            shells.append(shutil.which('sh'))
        for shell in shells:
            def invoke(args):
                # Preserve literal quotes through the Windows/MSYS process launcher.
                names = [f"HOBL_FIXTURE_ARG_{index}" for index in range(len(args))]
                set_args = "set -- " + " ".join(f'"${name}"' for name in names) + "\n"
                return subprocess.run([shell, '-c', set_args + parser], capture_output=True, text=True,
                                      env={**os.environ, **dict(zip(names, args))}, timeout=15)

            for args, expected in accepted:
                with self.subTest(shell=shell, args=args):
                    result = invoke(args)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.splitlines(), expected)
            for args in rejected:
                with self.subTest(shell=shell, args=args):
                    result = invoke(args)
                    self.assertEqual(result.returncode, 1)
                    self.assertIn(' ERROR - ', result.stdout)

    def test_syntax_and_exact_workload_arguments(self):
        script = RESOURCES / 'mac_fast_api_run.sh'
        for name in ('mac_fast_api_prep.sh', 'mac_fast_api_run.sh'):
            path = RESOURCES / name
            subprocess.run([shutil.which('bash'), '-n', str(path)], check=True)
            if shutil.which('sh'):
                subprocess.run([shutil.which('sh'), '-n', str(path)], check=True)
            text = path.read_text(encoding='utf-8')
            self.assertNotIn(b'\r', path.read_bytes())
            self.assertIn('TARGET_PYTHON_VERSION="3.13.17"', text)
            self.assertIn('3.12.10|3.13.17|3.14.10|3.15.2)', text)
            self.assertNotRegex(text, r'pyenv install[^\n]*(?:\s-f(?:\s|$)|--force)')
            self.assertNotIn('brew reinstall', text)
        text = script.read_text(encoding='utf-8')
        self.assertTrue(text.startswith('#!/bin/sh\n'))
        self.assertIn('"$UV" build --python "$VENV_PYTHON" --no-python-downloads --no-config --default-index "$PIP_INDEX_URL" --system-certs', text)
        self.assertIn('"$VENV_PYTHON" -m pytest -n "$WORKERS" --dist "$DISTRIBUTION" --cov --cov-context=test --cov-report=term tests scripts/tests', text)
        self.assertNotIn('[[', text)
        self.assertNotIn('${BASH_', text)
        self.assertNotIn('PIPESTATUS', text)
        self.assertNotIn('--win-nt-finalpath', text)
        self.assertNotIn('--proactor-wakeup', text)
        self.assertNotIn('--realpath-variant', text)
        self.assertNotIn('--cov-winabs', text)

    def test_conditional_python_install_refreshes_only_missing_definitions(self):
        text = (RESOURCES / 'mac_fast_api_prep.sh').read_text(encoding='utf-8')
        start = text.index('if ! pyenv versions --bare')
        block = text[start:text.index('log "-- Setting Python version"', start)]
        fixture = r'''
TARGET_PYTHON_VERSION="3.12.10"
log() { printf '%s\n' "$1"; }
check_status() { code=$?; if [ "$code" -ne 0 ]; then log " ERROR - $1 failed"; exit "$code"; fi; }
pyenv() {
    printf 'pyenv %s\n' "$*" >> calls.log
    case "$*" in
        'versions --bare')
            echo 3.13.17
            if [ "$CASE" = installed ]; then echo "$TARGET_PYTHON_VERSION"; fi ;;
        'install --list')
            echo '  3.13.17'
            if [ "$CASE" = listed ] || { [ -f upgraded ] && [ "$CASE" != still_missing ]; }; then
                echo "  $TARGET_PYTHON_VERSION"
            fi ;;
        'install -s 3.12.10') ;;
        *) echo "Unexpected pyenv command: $*" >&2; return 2 ;;
    esac
}
brew() {
    printf 'brew %s\n' "$*" >> calls.log
    if [ "$1" = update ] && [ "$CASE" = update_failure ]; then return 7; fi
    if [ "$*" = 'upgrade pyenv' ]; then
        if [ "$CASE" = upgrade_failure ]; then return 8; fi
        touch upgraded
    fi
}
'''
        with tempfile.TemporaryDirectory(prefix='mac-pyenv-fixture-') as temp:
            root = Path(temp)
            script = root / 'install.sh'
            script.write_text(fixture + block, encoding='utf-8', newline='\n')
            for case in ('installed', 'listed', 'stale', 'still_missing', 'update_failure', 'upgrade_failure'):
                with self.subTest(case=case):
                    folder = root / case
                    folder.mkdir()
                    result = subprocess.run([shutil.which('bash'), str(script)], cwd=folder,
                                            env={**os.environ, 'CASE': case}, capture_output=True, text=True)
                    calls = (folder / 'calls.log').read_text().splitlines()
                    self.assertEqual(result.returncode == 0, case in ('installed', 'listed', 'stale'), result.stdout)
                    if case == 'installed':
                        self.assertEqual(calls, ['pyenv versions --bare'])
                    elif case == 'listed':
                        self.assertEqual(calls, ['pyenv versions --bare', 'pyenv install --list', 'pyenv install -s 3.12.10'])
                    elif case == 'stale':
                        self.assertEqual(calls, ['pyenv versions --bare', 'pyenv install --list',
                                                'brew update', 'brew upgrade pyenv',
                                                'pyenv install --list', 'pyenv install -s 3.12.10'])
                    else:
                        self.assertNotIn('pyenv install -s 3.12.10', calls)
                        self.assertIn(' ERROR - ', result.stdout)

    def test_stale_venv_fails_before_test_module_validation(self):
        text = (RESOURCES / 'mac_fast_api_run.sh').read_text(encoding='utf-8')
        start = text.index('VENV_PYTHON_VERSION=$(')
        block = text[start:text.index('if [ "$CPU_ONLY" = off ]; then\n"$VENV_PYTHON" -c "import coverage', start)]
        fixture = '''
TARGET_PYTHON_VERSION="3.12.10"
VENV_PYTHON=fixture_python
fixture_python() { printf '%s\\n' "$FIXTURE_VERSION"; return "${FIXTURE_EXIT:-0}"; }
log() { printf '%s\\n' "$1"; }
check_status() { code=$?; if [ "$code" -ne 0 ]; then exit "$code"; fi; }
'''
        for version, code, accepted in [('3.12.10', '0', True), ('3.13.17', '0', False), ('', '1', False)]:
            with self.subTest(version=version, code=code):
                result = subprocess.run([shutil.which('bash'), '-c', fixture + block], text=True,
                                        capture_output=True, env={**os.environ, 'FIXTURE_VERSION': version, 'FIXTURE_EXIT': code})
                self.assertEqual(result.returncode == 0, accepted, result.stderr)
                if not accepted:
                    self.assertIn(' ERROR - Venv Python version', result.stdout)

    def test_real_runner_suffix_boundaries_retention_and_exit_codes(self):
        original = (RESOURCES / 'mac_fast_api_run.sh').read_text(encoding='utf-8')
        setup = original[:original.index('# Create log directory')]
        setup = setup.replace('ROOT_LOG_DIR="/Users/Shared/hobl_data"', 'ROOT_LOG_DIR="$PWD/data"')
        body = original[original.index('TRACE_RUNNING=0'):]
        body = body.replace('/usr/bin/time', 'fixture_time')
        fixture = r'''
mkdir -p "$LOG_DIR" "$ROOT_LOG_DIR"
SCRIPT_DIR="$PWD"
VENV_PYTHON=fixture_python
UV=fixture_uv
BIN_DIR="$PWD"
PIP_INDEX_URL="fixture-index"
export PYTHONMALLOC=malloc
log() { printf '%s\n' "$1" >> "$LOG_FILE"; }
check_status() { code=$?; if [ "$code" -ne 0 ]; then exit "$code"; fi; }
parse_time_output() {
    if [ "$2" = build ]; then build_real=2; build_user=1; build_sys=1; build_cputime=2;
    else test_real=3; test_user=2; test_sys=1; test_cputime=3; fi
}
bc() { cat >/dev/null; echo 5; }
fixture_uv() { [ "$PYTHONMALLOC" = malloc ] || return 91; echo "build $LOOP_NUM"; return "${BUILD_RC:-0}"; }
fixture_python() {
    if [ "$1" = -m ]; then
        [ "$PYTHONMALLOC" = "$PYTEST_ALLOCATOR" ] || return 92
        echo "tests $LOOP_NUM"; return "${TEST_RC:-0}";
    fi
    if [ "$1" = -I ]; then
        [ "$PYTHONMALLOC" = malloc ] || return 93
        case "$3" in
            -c) printf '%s\n' "${MIMALLOC_EFFECTIVE:-on}"; return 0 ;;
            */hobl_cpu_probe.py)
                echo cpu.probe >> events.log
                shift 3
                while [ "$#" -gt 0 ]; do
                    case "$1" in
                        --python-jit) [ "$2" = "$PYTHON_JIT_SELECTION" ] || return 9 ;;
                        --metrics) metrics="$2" ;;
                        --json) json="$2" ;;
                        --workers) [ "$2" = "$WORKERS" ] || return 9 ;;
                        *) return 9 ;;
                    esac
                    shift 2
                done
                if [ "${CPU_RC:-0}" -ne 0 ]; then return "$CPU_RC"; fi
                printf 'scenario_runtime,5\ncpu_1core_time_s,2\ncpu_allcore_time_s,3\n' > "$metrics"
                printf '{"cpu":"fixture"}\n' > "$json"
                echo 'CPU probe summary'
                return 0 ;;
        esac
        shift 3
        action="$1"; shift
        echo "cov.$action" >> events.log
        overlay="$1"
        shift
        : > "$action-options.log"
        while [ "$#" -gt 0 ]; do
            case "$1" in
                --metrics) metrics="$2" ;;
                --trials) trials="$2" ;;
                --receipt) receipt="$2" ;;
                --cov-numbits|--cov-sqlite-keepopen|--xdist-parallel-start|--xdist-early-exit|--cov-buffered-lines|--xdist-no-dup-cov|--cov-sysmon|--xdist-fast-worker-exit|--cov-bulk-combine|--pytest-no-double-gc|--pytest-fast-ctrl-exit|--python-mimalloc|--anyio-thread-cache|--collect-stat-cache|--xdist-fast-loadgroup|--xdist-file-dispatch|--socketserver-wakeup|--xdist-slow-interleave)
                    printf '%s %s\n' "$1" "$2" >> "$action-options.log" ;;
            esac
            shift 2
        done
        if [ "$action" = prepare ]; then
            mkdir "$overlay" || return 1
            return "${PREPARE_RC:-0}"
        fi
        if [ "${RECEIPT_RC:-0}" -ne 0 ]; then return "$RECEIPT_RC"; fi
        printf 'coverage_report_time_s,0.2\ncoverage_bitmap_read_time_s,0.1\n' >> "$metrics"
        printf '{"variant":"combined"}\n' >> "$trials"
        printf '{"variant":"combined"}\n' > "$receipt"
        return 0
    fi
    echo "$2 ${3:-}" >> events.log
    if [ "$2" = --stop ]; then return "${STOP_RC:-0}"; fi
    return 0
}
fixture_time() {
    echo time.begin >> events.log
    timing="$3"; shift 3
    "$@"; command_result=$?
    printf 'real 1\nuser 1\nsys 0\n' > "$timing"
    echo time.end >> events.log
    return "$command_result"
}
'''
        with tempfile.TemporaryDirectory(prefix='mac-shell-fixture-') as temp:
            root = Path(temp)
            path = root / 'runner.sh'
            path.write_text(setup + fixture + body, encoding='utf-8', newline='\n')
            bash = shutil.which('bash')
            command = [bash, str(path), 'auto', '2', 'combined', 'data/mac_fast_api_loop_2_fixture', 'token']
            result = subprocess.run(command, cwd=root, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            for action in ('prepare', 'finalize'):
                self.assertEqual((root / f'{action}-options.log').read_text().split(), switch_args())
            events = (root / 'events.log').read_text().splitlines()
            self.assertEqual([line.split()[0] for line in events],
                             ['cov.prepare', '--start', '--mark', 'time.begin', 'time.end', '--mark',
                              '--mark', 'time.begin', 'time.end', '--mark', '--stop', 'cov.finalize'])
            self.assertIn('phase.run_test.end', events[-3])
            selected = root / 'data' / 'mac_fast_api_loop_2_fixture'
            self.assertTrue((selected / 'mac_fast_api_results.csv').exists())
            self.assertTrue((selected / 'mac_fast_api_cov_receipt.json').exists())
            self.assertIn('coverage_report_time_s,0.2', (selected / 'mac_fast_api_results.csv').read_text())
            self.assertFalse(list(root.glob('cov-lab-*')), 'Overlay not cleaned after capture stopped')
            original_build = (selected / 'mac_fast_api_build.log').read_text()
            for loop in (3, 4, 5):
                values = {name: 'off' if (index + loop) % 2 else 'on'
                          for index, name in enumerate(CROSS_PLATFORM_SWITCHES)}
                result = subprocess.run([bash, str(path), 'auto', str(loop)] + switch_args(values),
                                        cwd=root, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                for action in ('prepare', 'finalize'):
                    self.assertEqual((root / f'{action}-options.log').read_text().split(), switch_args(values))
            self.assertEqual((selected / 'mac_fast_api_build.log').read_text(), original_build)
            self.assertIn('build 5', (root / 'data' / 'mac_fast_api_build.log').read_text())
            with (root / 'data' / 'mac_result_time.trace').open(newline='') as stream:
                rows = list(csv.reader(stream))
            self.assertEqual(rows[0], ['Loop', 'build_time', 'test_time', 'total_time'])
            self.assertEqual([row[0] for row in rows[1:]], ['2', '3', '4', '5'])
            self.assertEqual(len((root / 'data' / 'mac_fast_api_cov_trials.jsonl').read_text().splitlines()), 4)
            for variable, expected in [('BUILD_RC', 6), ('TEST_RC', 7), ('STOP_RC', 23),
                                       ('PREPARE_RC', 1), ('RECEIPT_RC', 19)]:
                (root / 'events.log').unlink()
                env = {**os.environ, variable: str(expected)}
                result = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, expected, result.stderr)
                if variable == 'PREPARE_RC':
                    self.assertNotIn('--start', (root / 'events.log').read_text())
                else:
                    self.assertIn('--stop', (root / 'events.log').read_text())
                self.assertFalse(list(root.glob('cov-lab-*')), 'Failed run retained its overlay')
            result = subprocess.run(command, cwd=root, env={**os.environ, 'TEST_RC': '7', 'STOP_RC': '23'},
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 7, 'Cleanup masked real test failure')
            timeline = (root / 'data' / 'mac_result_time.trace').read_bytes()
            trials = (root / 'data' / 'mac_fast_api_cov_trials.jsonl').read_bytes()
            for selected_cpu in (False, True):
                (root / 'events.log').unlink(missing_ok=True)
                args = [bash, str(path), '2', '6', 'stock', '--cpu-only', 'on']
                if selected_cpu:
                    args += ['data/cpu_loop', 'cpu-token']
                result = subprocess.run(args, cwd=root, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                events = (root / 'events.log').read_text().splitlines()
                self.assertEqual([line.split()[0] for line in events],
                                 ['--start', '--mark', 'cpu.probe', '--mark', '--stop'] if selected_cpu else ['cpu.probe'])
                self.assertEqual((root / 'data' / 'mac_result_time.trace').read_bytes(), timeline)
                self.assertEqual((root / 'data' / 'mac_fast_api_cov_trials.jsonl').read_bytes(), trials)
                self.assertIn('6,2,3,5', (root / 'data' / 'mac_fast_api_cpu_time.trace').read_text())
                self.assertTrue((root / 'data' / 'mac_fast_api_cpu_probe.json').exists())
                self.assertFalse(list(root.glob('cov-lab-*')))
                result = subprocess.run(args, cwd=root, env={**os.environ, 'CPU_RC': '7', 'STOP_RC': '23'},
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 7, 'Trace cleanup masked CPU failure')


if __name__ == '__main__':
    unittest.main()
