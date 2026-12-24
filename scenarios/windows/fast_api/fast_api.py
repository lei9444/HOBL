# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

##
# Fast API building Workload
##

import base64
import json
import logging
import ntpath
import os
import re
import uuid
import core.app_scenario
from core.parameters import Params
from utilities.open_source import workload_drive
from utilities.ppm_tune_support import PpmTuning, parse_ppm_settings
from datetime import datetime

class FastApi(core.app_scenario.Scenario):

    module = __module__.split('.')[-1]
    prep_version = "13"
    resources = module + "_resources"


    # Set default parameters
    Params.setDefault(module, 'loops', '5')
    Params.setDefault(module, 'workers', 'auto')
    Params.setDefault(module, 'python_version', '3.13.17', desc="Python runtime with an isolated per-version environment.", valOptions=['3.12.10', '3.13.17'])
    Params.setDefault(module, 'wsl', 'off', desc="Run inside a WSL2 distro's native Linux filesystem; independent of optimization presets.", valOptions=['off', 'on'])
    Params.setDefault(module, 'wsl_distro', '', desc="Optional installed WSL2 distro name; empty uses the DUT default.")
    Params.setDefault(module, 'defender_exclude', 'on', desc="Temporarily exclude Defender overhead: 'on' adds only .pyc (ExclusionExtension = '.pyc'); 'full' also excludes FastAPI workload/Python/Git paths and python/uv/git processes; 'off' leaves Defender untouched. Restores helper-owned entries after the run. Disabled in WSL.", valOptions=['off', 'on', 'full'])
    Params.setDefault(module, 'opt_profile', 'custom', desc="Optimization preset; custom preserves individual switches, zero starts preset switches off/stock unless overridden.", valOptions=['custom', 'all', 'windows_only', 'stock', 'zero'])
    Params.setDefault(module, 'workload_drive', '', desc="Optional DUT drive letter (e.g. E:) or 'devdrive' to require the DUT's only fixed, lettered Windows Dev Drive.")
    Params.setDefault(module, 'trace_loop', '0', desc="Capture combined ETL profiles only during this 1-based loop's Build/Test; 0 keeps whole-scenario tracing.")
    Params.setDefault(module, 'cov_variant', 'combined', desc="Coverage report optimization variant.", valOptions=['stock', 'bitmap', 'reuse', 'combined'])
    Params.setDefault(module, 'cov_winabs', 'on', desc="Windows coverage abs_file optimization.", valOptions=['off', 'on'])
    Params.setDefault(module, 'realpath_variant', 'exact', desc="Windows CPython realpath implementation.", valOptions=['off', 'stock', 'exact'])
    Params.setDefault(module, 'proactor_wakeup', 'iocp', desc="Windows CPython Proactor wakeup implementation.", valOptions=['off', 'iocp'])
    Params.setDefault(module, 'cov_numbits', 'on', desc="Coverage integer bitmap union.", valOptions=['off', 'on'])
    Params.setDefault(module, 'cov_sqlite_keepopen', 'on', desc="Reuse coverage SQLite connections.", valOptions=['off', 'on'])
    Params.setDefault(module, 'xdist_parallel_start', 'on', desc="Start direct local xdist gateways in parallel.", valOptions=['off', 'on'])
    Params.setDefault(module, 'xdist_early_exit', 'on', desc="Overlap xdist worker exit with session-finish reporting.", valOptions=['off', 'on'])
    Params.setDefault(module, 'cov_buffered_lines', 'on', desc="Buffer coverage line contexts and skip empty collector sets.", valOptions=['off', 'on'])
    Params.setDefault(module, 'xdist_no_dup_cov', 'on', desc="Avoid duplicate startup coverage in pytest-cov xdist workers.", valOptions=['off', 'on'])
    Params.setDefault(module, 'win_nt_finalpath', 'on', desc="Use live NT-volume final paths with DOS fallback.", valOptions=['off', 'on'])
    Params.setDefault(module, 'protobuf_upb', 'on', desc="Build and stage native Windows ARM64 protobuf upb extension from approved feed.", valOptions=['off', 'on'])
    Params.setDefault(module, 'cov_sysmon', 'on', desc="Use context-aware sys.monitoring line coverage.", valOptions=['off', 'on'])
    Params.setDefault(module, 'xdist_fast_worker_exit', 'on', desc="Skip worker interpreter finalization after acknowledged shutdown and exit handlers.", valOptions=['off', 'on'])
    Params.setDefault(module, 'cov_bulk_combine', 'on', desc="Incrementally merge coverage shards with one bulk SQLite transaction.", valOptions=['off', 'on'])
    Params.setDefault(module, 'pytest_no_double_gc', 'on', desc="Avoid pytest's second full GC after unconfigure.", valOptions=['off', 'on'])
    Params.setDefault(module, 'pytest_fast_ctrl_exit', 'on', desc="Exit the pytest controller after exit handlers and stream flushes.", valOptions=['off', 'on'])
    Params.setDefault(module, 'pytest_parallel_rmrf', 'on', desc="Remove independent pytest temp subdirectories in parallel on native Windows.", valOptions=['off', 'on'])
    Params.setDefault(module, 'win_fast_platform', 'on', desc="Avoid Windows WMI for platform information with verified OS/environment fallbacks.", valOptions=['off', 'on'])
    Params.setDefault(module, 'win_lazy_mimetypes', 'on', desc="Read Windows MIME registry entries on demand; preserve reverse lookups and overrides.", valOptions=['off', 'on'])
    Params.setDefault(module, 'win_timeout_watchdog', 'on', desc="Reuse one daemon pytest-timeout watchdog on native Windows.", valOptions=['off', 'on'])
    Params.setDefault(module, 'win_venv_symlink', 'on', desc="Temporarily use a verified single-process venv Python symlink; restore the launcher after each run.", valOptions=['off', 'on'])
    Params.setDefault(module, 'anyio_thread_cache', 'on', desc="Reuse idle daemon threads for isolated AnyIO portal/worker jobs.", valOptions=['off', 'on'])
    Params.setDefault(module, 'collect_stat_cache', 'on', desc="Reduce collection filesystem work with collection-scoped caches and coverage matcher reuse.", valOptions=['off', 'on'])
    Params.setDefault(module, 'xdist_fast_loadgroup', 'on', desc="Optimize xdist loadscope/loadgroup with O(1) index and pending tracking while preserving stock 1-by-1 scheduling.", valOptions=['off', 'on'])
    Params.setDefault(module, 'xdist_file_dispatch', 'on', desc="Use controller file-unit discovery with on-demand worker collection and time-adaptive sub-file splitting.", valOptions=['off', 'on'])
    Params.setDefault(module, 'win_direct_git', 'on', desc="Bypass Windows Git cmd wrapper during pytest by inserting native Git bin immediately before Git\\cmd on process PATH.", valOptions=['off', 'on'])
    Params.setDefault(module, 'socketserver_wakeup', 'off', desc="Wake socketserver.BaseServer.serve_forever immediately on shutdown() instead of waiting for poll_interval (off, on); independent of opt_profile.", valOptions=['off', 'on'])
    Params.setDefault(module, 'xdist_fast_discover', 'off', desc="Fast os.scandir file discovery overlapped with xdist worker startup (off, on); independent of opt_profile.", valOptions=['off', 'on'])
    Params.setDefault(module, 'cov_fast_parser', 'off', desc="Use Python 3.12+ _tokenize.TokenizerIter single-pass fast PythonParser in coverage.py (off, on); independent of opt_profile.", valOptions=['off', 'on'])
    Params.setDefault(module, 'cov_parallel_parse', 'off', desc="Distribute coverage.py PythonFileReporter parsing across already-warm xdist workers before report (off, on); Windows-only, independent of opt_profile.", valOptions=['off', 'on'])
    Params.setDefault(module, 'win_direct_stdio', 'off', desc="Launch uv build and pytest via Win32 CreateFileW+CreateProcessW direct log handles instead of PowerShell *> redirection (off, on); Windows-only, independent of opt_profile.", valOptions=['off', 'on'])
    Params.setDefault(module, 'win_pcore_serial', 'off', desc="Pin uv build and pytest controller to highest-EfficiencyClass P-cores via SetProcessDefaultCpuSets while resetting xdist workers to all cores (off, on); Windows-only, independent of opt_profile.", valOptions=['off', 'on'])
    Params.setDefault(module, 'sentry_fast_git', 'off', desc="Patch sentry_sdk.utils.get_git_revision() to read .git/HEAD and refs in pure Python with stock git fallback (off, on); Windows-only, independent of opt_profile.", valOptions=['off', 'on'])
    Params.setDefault(module, 'inline_snapshot_lazy', 'off', desc="Defer eager rich/executing/asttokens imports in inline-snapshot 0.35.4 pytest plugin until needed (off, on); Windows-only, independent of opt_profile.", valOptions=['off', 'on'])
    Params.setDefault(module, 'logfire_lazy', 'off', desc="Defer eager rich/opentelemetry/requests imports in logfire 5.3.0 pytest plugins and config plus pure-Python git HEAD lookup (off, on); Windows-only, independent of opt_profile.", valOptions=['off', 'on'])
    Params.setDefault(module, 'anyio_lazy', 'off', desc="Defer eager backend/symbol imports in anyio 4.14.2 package root and pytest plugin until needed (off, on); Windows-only, independent of opt_profile.", valOptions=['off', 'on'])
    Params.setDefault(module, 'cov_lazy_reporters', 'off', desc="Defer eager report module imports (html/xml/json/lcov/annotate/summary) in coverage 7.17.2 control.py until report methods run (off, on); Windows-only, independent of opt_profile.", valOptions=['off', 'on'])
    Params.setDefault(module, 'uv_link_mode', 'default', desc="Optional UV_LINK_MODE passed to uv build (default, hardlink, clone, copy); Windows-only, independent of opt_profile.", valOptions=['default', 'hardlink', 'clone', 'copy'])
    Params.setDefault(module, 'argon2_neon', 'off', desc="Build and stage native Windows ARM64 NEON Argon2 CFFI binding from approved feed (off, on, pool); independent of opt_profile.", valOptions=['off', 'on', 'pool'])
    Params.setDefault(module, 'python_dll_build', 'off', desc="Build/cache Clang-CL 23 PGO+LTO python313.dll (clang_pgo, clang_hybrid_pgo, or clang_hybrid_pgo_ng with zlib-ng + -mcpu=native + -O3 + richer PGO) and temporarily swap into the private workload runtime (Windows ARM64 Python 3.13.17 + workload_drive only); independent of opt_profile.", valOptions=['off', 'clang_pgo', 'clang_hybrid_pgo', 'clang_hybrid_pgo_ng'])
    Params.setDefault(module, 'exec_priority', 'off', desc="Windows process priority/foreground mode for Build/Test (off, background, high, foreground, foreground_high); independent of opt_profile.", valOptions=['off', 'background', 'high', 'foreground', 'foreground_high'])
    Params.setDefault(module, 'cpu_only', 'off', desc="Run zero-I/O single-core and all-core pure-CPU Python probe instead of FastAPI Build/Test.", valOptions=['off', 'on'])
    Params.setDefault(module, 'ppm_tune', 'on', desc="Temporarily tune Windows AC PPM and restore original scheme/overlay values; defer to the global ppm_tune tool when enabled.", valOptions=['off', 'on'])
    Params.setDefault(module, 'ppm_cp_min_cores', '100', desc="AC core parking min cores for both classes (0-100).")
    Params.setDefault(module, 'ppm_epp', '0', desc="AC energy performance preference for both classes (0-100).")
    Params.setDefault(module, 'ppm_sched_policy', '2', desc="Normal and short heterogeneous scheduling policy (0-5).")
    Params.setDefault(module, 'ppm_verify', '1', desc="Read back applied AC values (0=skip, 1=verify); Restore is always verified.", valOptions=['0', '1'])
    Params.setDefault(module, 'ppm_cp_min_cores1', '', desc="Optional AC core parking min cores for Class 1 (0-100; empty inherits ppm_cp_min_cores).")
    Params.setDefault(module, 'ppm_epp1', '', desc="Optional AC energy performance preference for Class 1 (0-100; empty inherits ppm_epp).")
    Params.setDefault(module, 'ppm_boost_policy', '', desc="Optional AC PERFBOOSTPOL setting (0-100; empty leaves unchanged).")
    Params.setDefault(module, 'ppm_hetero_containment', '', desc="Optional AC HETEROCONTAINMENTPOLICY setting (0=Disabled, 1=Enabled; empty leaves unchanged).")
    Params.setDefault(module, 'ppm_min_state', '', desc="Optional AC PROCTHROTTLEMIN (and PROCTHROTTLEMIN1/2 unless ppm_min_state1/2 override) setting (0-100; empty leaves unchanged).")
    Params.setDefault(module, 'ppm_min_state1', '', desc="Optional AC Class 1 PROCTHROTTLEMIN1 override (0-100; can be set independently of ppm_min_state).")
    Params.setDefault(module, 'ppm_min_state2', '', desc="Optional AC Class 2 PROCTHROTTLEMIN2 override (0-100; can be set independently of ppm_min_state).")


    def setUp(self):
        self.wsl_used = False
        self._defender_pending = False
        self._defender_uploaded = False
        try:
            self._set_up()
        except Exception:
            if getattr(self, 'defender_exclude', 'off') != 'off' or self._defender_pending:
                try:
                    self._restore_defender()
                except Exception:
                    logging.exception(" ERROR - FastAPI Defender setup rollback failed; recovery state retained on DUT.")
                if getattr(self, '_ppm', None) is not None and self._ppm.pending:
                    try:
                        self._ppm.restore()
                    except Exception:
                        logging.exception(" ERROR - FastAPI PPM setup rollback failed; recovery state retained on DUT.")
            self._shutdown_wsl()
            raise

    def _set_up(self):
        # Get parameters
        self._ppm = None
        self.wsl = Params.get(self.module, 'wsl')
        self.wsl_distro = Params.get(self.module, 'wsl_distro')
        if self.wsl not in ('off', 'on'):
            raise ValueError(f"{self.module}:wsl must be 'off' or 'on'.")
        if self.wsl == 'on' and self.wsl_distro and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}', self.wsl_distro):
            raise ValueError(f"{self.module}:wsl_distro must be a simple installed distro name (1-64 letters, digits, '.', '_' or '-').")
        self.defender_exclude = Params.get(self.module, 'defender_exclude')
        if self.defender_exclude not in ('off', 'on', 'full'):
            raise ValueError(f"{self.module}:defender_exclude must be 'off', 'on', or 'full'.")
        if self.wsl == 'on' and self.defender_exclude != 'off':
            logging.info("fast_api: defender_exclude is disabled for WSL2 Linux ext4; pending native recovery remains enabled.")
            self.defender_exclude = 'off'
        self.platform = Params.get('global', 'platform')
        self.loops = Params.get(self.module, 'loops')
        self.workers = Params.get(self.module, 'workers')
        self.cpu_only = Params.get(self.module, 'cpu_only')
        if self.cpu_only not in ('off', 'on'):
            raise ValueError(f"{self.module}:cpu_only must be 'off' or 'on'.")
        self.ppm_tune = Params.get(self.module, 'ppm_tune')
        if self.ppm_tune not in ('off', 'on'):
            raise ValueError(f"{self.module}:ppm_tune must be 'off' or 'on'.")
        ppm_settings = parse_ppm_settings(
            self.module,
            Params.get(self.module, 'ppm_cp_min_cores'),
            Params.get(self.module, 'ppm_epp'),
            Params.get(self.module, 'ppm_sched_policy'),
            Params.get(self.module, 'ppm_verify'),
            prefix='ppm_',
            cp_min_cores1=Params.get(self.module, 'ppm_cp_min_cores1'),
            epp1=Params.get(self.module, 'ppm_epp1'),
            boost_policy=Params.get(self.module, 'ppm_boost_policy'),
            hetero_containment=Params.get(self.module, 'ppm_hetero_containment'),
            min_state=Params.get(self.module, 'ppm_min_state'),
            min_state1=Params.get(self.module, 'ppm_min_state1'),
            min_state2=Params.get(self.module, 'ppm_min_state2'),
        )
        global_ppm = 'ppm_tune' in (Params.get('global', 'tools') or '').lower().split()
        if self.ppm_tune == 'on' and global_ppm:
            logging.info("fast_api: ppm_tune is owned by global:tools; skipping scenario Apply/Restore and using ppm_tune:* tool settings.")
        self.opt_profile = Params.get(self.module, 'opt_profile')
        if self.opt_profile not in ('custom', 'all', 'windows_only', 'stock', 'zero'):
            raise ValueError(f"{self.module}:opt_profile must be 'custom', 'all', 'windows_only', 'stock', or 'zero'.")
        self.python_version = Params.get(self.module, 'python_version')
        if self.python_version not in ('3.12.10', '3.13.17'):
            raise ValueError(f"{self.module}:python_version must be '3.12.10' or '3.13.17'.")
        self.argon2_neon = Params.get(self.module, 'argon2_neon')
        if self.argon2_neon not in ('off', 'on', 'pool'):
            raise ValueError(f"{self.module}:argon2_neon must be 'off', 'on' or 'pool'.")
        self.socketserver_wakeup = Params.get(self.module, 'socketserver_wakeup')
        if self.socketserver_wakeup not in ('off', 'on'):
            raise ValueError(f"{self.module}:socketserver_wakeup must be 'off' or 'on'.")
        self.xdist_fast_discover = Params.get(self.module, 'xdist_fast_discover')
        if self.xdist_fast_discover not in ('off', 'on'):
            raise ValueError(f"{self.module}:xdist_fast_discover must be 'off' or 'on'.")
        self.cov_fast_parser = Params.get(self.module, 'cov_fast_parser')
        if self.cov_fast_parser not in ('off', 'on'):
            raise ValueError(f"{self.module}:cov_fast_parser must be 'off' or 'on'.")
        for name in ('cov_parallel_parse', 'win_direct_stdio', 'win_pcore_serial', 'sentry_fast_git', 'inline_snapshot_lazy',
                     'logfire_lazy', 'anyio_lazy', 'cov_lazy_reporters'):
            value = Params.get(self.module, name)
            if value not in ('off', 'on'):
                raise ValueError(f"{self.module}:{name} must be 'off' or 'on'.")
            setattr(self, name, value)
        self.uv_link_mode = Params.get(self.module, 'uv_link_mode')
        if self.uv_link_mode not in ('default', 'hardlink', 'clone', 'copy'):
            raise ValueError(f"{self.module}:uv_link_mode must be 'default', 'hardlink', 'clone', or 'copy'.")
        self.python_dll_build = Params.get(self.module, 'python_dll_build')
        if self.python_dll_build not in ('off', 'clang_pgo', 'clang_hybrid_pgo', 'clang_hybrid_pgo_ng'):
            raise ValueError(f"{self.module}:python_dll_build must be 'off', 'clang_pgo', 'clang_hybrid_pgo' or 'clang_hybrid_pgo_ng'.")
        self.exec_priority = Params.get(self.module, 'exec_priority')
        if self.exec_priority not in ('off', 'background', 'high', 'foreground', 'foreground_high'):
            raise ValueError(f"{self.module}:exec_priority must be 'off', 'background', 'high', 'foreground', or 'foreground_high'.")
        if self.wsl == 'on' and (
            self.python_dll_build != 'off' or self.argon2_neon != 'off' or self.exec_priority != 'off'
            or self.uv_link_mode != 'default'
            or 'on' in (self.cov_parallel_parse, self.win_direct_stdio, self.win_pcore_serial, self.sentry_fast_git,
                        self.inline_snapshot_lazy, self.logfire_lazy, self.anyio_lazy, self.cov_lazy_reporters)
        ):
            raise ValueError(
                f"{self.module}:wsl=on requires python_dll_build=off, argon2_neon=off, exec_priority=off, "
                f"cov_parallel_parse=off, win_direct_stdio=off, win_pcore_serial=off, sentry_fast_git=off, "
                f"inline_snapshot_lazy=off, logfire_lazy=off, anyio_lazy=off, cov_lazy_reporters=off and uv_link_mode=default."
            )
        drive = Params.get(self.module, 'workload_drive').strip()
        if self.wsl == 'on':
            logging.info("FastAPI WSL2 uses native Linux ext4, ignoring workload_drive=%s; no Windows drive probe.", drive)
            drive = ''
        if self.python_dll_build != 'off' and (self.python_version != '3.13.17' or not drive):
            raise ValueError(f"{self.module}:python_dll_build requires python_version=3.13.17 and a workload_drive.")
        venv_name = '.venv' if self.python_version == '3.12.10' else '.venv-' + self.python_version
        selection = Params.get(self.module, 'trace_loop')
        self.scenario_managed_trace = selection != '0'
        self.trace_config = ""
        self.trace_pending = False
        self.cov_variant = Params.get(self.module, 'cov_variant')
        if self.cov_variant not in ('stock', 'bitmap', 'reuse', 'combined'):
            raise ValueError(f"{self.module}:cov_variant must be 'stock', 'bitmap', 'reuse', or 'combined'.")
        self.cov_winabs = Params.get(self.module, 'cov_winabs')
        self.realpath_variant = Params.get(self.module, 'realpath_variant')
        if self.cov_winabs not in ('off', 'on'):
            raise ValueError(f"{self.module}:cov_winabs must be 'off' or 'on'.")
        if self.realpath_variant not in ('off', 'stock', 'exact'):
            raise ValueError(f"{self.module}:realpath_variant must be 'off', 'stock', or 'exact'.")
        self.proactor_wakeup = Params.get(self.module, 'proactor_wakeup')
        if self.proactor_wakeup not in ('off', 'iocp'):
            raise ValueError(f"{self.module}:proactor_wakeup must be 'off' or 'iocp'.")
        self.cov_numbits = Params.get(self.module, 'cov_numbits')
        if self.cov_numbits not in ('off', 'on'):
            raise ValueError(f"{self.module}:cov_numbits must be 'off' or 'on'.")
        self.cov_sqlite_keepopen = Params.get(self.module, 'cov_sqlite_keepopen')
        if self.cov_sqlite_keepopen not in ('off', 'on'):
            raise ValueError(f"{self.module}:cov_sqlite_keepopen must be 'off' or 'on'.")
        self.xdist_parallel_start = Params.get(self.module, 'xdist_parallel_start')
        if self.xdist_parallel_start not in ('off', 'on'):
            raise ValueError(f"{self.module}:xdist_parallel_start must be 'off' or 'on'.")
        self.xdist_early_exit = Params.get(self.module, 'xdist_early_exit')
        if self.xdist_early_exit not in ('off', 'on'):
            raise ValueError(f"{self.module}:xdist_early_exit must be 'off' or 'on'.")
        self.cov_buffered_lines = Params.get(self.module, 'cov_buffered_lines')
        if self.cov_buffered_lines not in ('off', 'on'):
            raise ValueError(f"{self.module}:cov_buffered_lines must be 'off' or 'on'.")
        self.xdist_no_dup_cov = Params.get(self.module, 'xdist_no_dup_cov')
        if self.xdist_no_dup_cov not in ('off', 'on'):
            raise ValueError(f"{self.module}:xdist_no_dup_cov must be 'off' or 'on'.")
        self.win_nt_finalpath = Params.get(self.module, 'win_nt_finalpath')
        if self.win_nt_finalpath not in ('off', 'on'):
            raise ValueError(f"{self.module}:win_nt_finalpath must be 'off' or 'on'.")
        self.protobuf_upb = Params.get(self.module, 'protobuf_upb')
        if self.protobuf_upb not in ('off', 'on'):
            raise ValueError(f"{self.module}:protobuf_upb must be 'off' or 'on'.")
        self.cov_sysmon = Params.get(self.module, 'cov_sysmon')
        if self.cov_sysmon not in ('off', 'on'):
            raise ValueError(f"{self.module}:cov_sysmon must be 'off' or 'on'.")
        self.xdist_fast_worker_exit = Params.get(self.module, 'xdist_fast_worker_exit')
        if self.xdist_fast_worker_exit not in ('off', 'on'):
            raise ValueError(f"{self.module}:xdist_fast_worker_exit must be 'off' or 'on'.")
        for name in ('cov_bulk_combine', 'pytest_no_double_gc', 'pytest_fast_ctrl_exit', 'pytest_parallel_rmrf',
                     'win_fast_platform', 'win_lazy_mimetypes',
                     'win_timeout_watchdog', 'win_venv_symlink', 'anyio_thread_cache', 'collect_stat_cache',
                     'xdist_fast_loadgroup', 'xdist_file_dispatch', 'win_direct_git'):
            value = Params.get(self.module, name)
            if value not in ('off', 'on'):
                raise ValueError(f"{self.module}:{name} must be 'off' or 'on'.")
            setattr(self, name, value)
        cross_platform = {
            'cov_variant': 'combined', 'cov_numbits': 'on', 'cov_sqlite_keepopen': 'on',
            'xdist_parallel_start': 'on', 'xdist_early_exit': 'on', 'cov_buffered_lines': 'on',
            'xdist_no_dup_cov': 'on', 'cov_sysmon': 'on', 'xdist_fast_worker_exit': 'on',
            'cov_bulk_combine': 'on', 'pytest_no_double_gc': 'on', 'pytest_fast_ctrl_exit': 'on',
            'anyio_thread_cache': 'on', 'collect_stat_cache': 'on', 'xdist_fast_loadgroup': 'on',
            'xdist_file_dispatch': 'on',
        }
        windows_only = {
            'cov_winabs': 'on', 'realpath_variant': 'exact', 'proactor_wakeup': 'iocp',
            'win_nt_finalpath': 'on', 'protobuf_upb': 'on',
            'pytest_parallel_rmrf': 'on',
            'win_fast_platform': 'on', 'win_lazy_mimetypes': 'on',
            'win_timeout_watchdog': 'on', 'win_venv_symlink': 'on', 'win_direct_git': 'on',
        }
        optimizations = {**cross_platform, **windows_only}
        if self.opt_profile == 'zero':
            overrides = getattr(Params, 'overrides', {}).get(self.module, {})
            for name in optimizations:
                if name not in overrides:
                    setattr(self, name, 'stock' if name == 'cov_variant' else 'off')
        elif self.opt_profile != 'custom':
            for name, enabled_value in optimizations.items():
                enabled = self.opt_profile == 'all' or (self.opt_profile == 'windows_only' and name in windows_only)
                setattr(self, name, enabled_value if enabled else ('stock' if name == 'cov_variant' else 'off'))
        if self.wsl == 'on':
            for name in windows_only:
                setattr(self, name, 'off')
        logging.info("%s: opt_profile=%s; effective switches: %s", self.module, self.opt_profile,
                     ", ".join(f"{name}={getattr(self, name)}" for name in (*optimizations, 'socketserver_wakeup', 'xdist_fast_discover', 'cov_fast_parser', 'cov_parallel_parse', 'win_direct_stdio', 'win_pcore_serial', 'sentry_fast_git', 'inline_snapshot_lazy', 'logfire_lazy', 'anyio_lazy', 'cov_lazy_reporters', 'uv_link_mode', 'argon2_neon', 'python_dll_build', 'exec_priority', 'cpu_only', 'ppm_tune', 'wsl', 'defender_exclude')))
        if not re.fullmatch(r'auto|[0-9]+', self.workers):
            raise ValueError(f"{self.module}:workers must be 'auto' or a non-negative integer.")

        if not re.fullmatch(r'[0-9]+', selection):
            raise ValueError(f"{self.module}:trace_loop must be 0 or a 1-based loop number.")
        self.trace_loop = int(selection)
        if self.trace_loop and (not re.fullmatch(r'[0-9]+', self.loops) or self.trace_loop > int(self.loops)):
            raise ValueError(f"{self.module}:trace_loop must not exceed {self.module}:loops.")
        self.scenario_managed_trace = bool(self.trace_loop)
        if self.trace_loop and (Params.get('global', 'collection_enabled') == '0'
                                or Params.get('global', 'training_mode') == '1'):
            raise ValueError(f"{self.module}:trace_loop requires collection_enabled=1 and training_mode=0.")

        self.target = f"{self.dut_exec_path}\\{self.resources}"
        source = os.path.join("scenarios", "windows", self.module, self.resources)
        self._recover_defender()
        if self.wsl == 'on':
            self._prepare_wsl(source)
            self._set_up_measurement(ppm_settings, global_ppm)
            return

        # Upload helper first so workload_drive discovery and CheckPrepared can run on the DUT.
        self._remote_make_dir(self.target)
        self._upload(workload_drive.HELPER_PS1, self.target, check_modified=False)
        drive, require_dev_drive = workload_drive.resolve_workload_drive(self)
        self._defender_drive = drive
        self.drive_arg = f" -WorkloadDrive {drive}" if drive else ""
        self.run_drive_arg = f"{self.drive_arg} -RequireDevDrive" if require_dev_drive else self.drive_arg

        prep_suffix = self.prep_version
        if self.python_version != '3.12.10':
            prep_suffix += '_py' + self.python_version.replace('.', '_')
        if drive:
            prep_suffix += f"_drive_{drive[0]}"
        self.prep_marker = self.module + prep_suffix

        logging.info("FastAPI prep marker: %s", self.prep_marker)
        needs_prep = bool(self.checkPrepStatus([self.prep_marker]))
        if drive and not needs_prep and self.prep_status_enable:
            required_paths = [
                "fastapi\\.git",
                "fastapi\\pyproject.toml",
                "fastapi\\tests",
                "fastapi\\scripts\\tests",
                f"{venv_name}\\Scripts\\python.exe",
                f"{venv_name}\\Scripts\\uv.exe",
            ]
            if not workload_drive.check_workload_prepared(self, drive, required_paths=required_paths):
                needs_prep = True

        # A directory upload would delete the default .venv when preparing another drive.
        files = [f"{self.module}_run.ps1", "fast_api_venv_link.ps1"]
        if self.trace_loop:
            files.append("fast_api_trace.ps1")
        if drive:
            files.append("fast_api_runtime.py")
        if needs_prep:
            files.extend([f"{self.module}_prep.ps1", ".vsconfig_arm64", ".vsconfig_x64"])
        for name in files:
            self._upload(os.path.join(source, name), self.target, check_modified=False)
        for name in ("hobl_cov_lab.py", "hobl_cpu_probe.py", "report-reuse.patch", "coverage-bitmap.patch",
                     "coverage-winabs.patch", "ntpath-312-realpath.patch", "ntpath-313-realpath.patch", "hobl_realpath_lab.py",
                     "proactor-312-iocp-wakeup.patch", "proactor-313-iocp-wakeup.patch", "hobl_proactor_lab.py", "coverage-numbits.patch",
                     "coverage-sqlite-keepopen.patch", "xdist-parallel-start.patch", "xdist-early-exit.patch",
                     "coverage-buffered-lines.patch", "xdist-no-dup-cov.patch", "hobl_finalpath_lab.py", "hobl_protobuf_upb.py",
                     "coverage-sysmon-ctx.patch", "xdist-fast-worker-exit.patch",
                     "pytest-cov-no-dup-worker.patch", "pytest-cov-early-exit.patch",
                     "coverage-bulk-combine.patch", "pytest-cov-inc-combine.patch",
                     "pytest-no-double-gc.patch", "pytest-fast-ctrl-exit.patch", "pytest-parallel-rmrf.patch",
                     "hobl_win_stdlib_lab.py", "pytest-timeout-watchdog.patch", "anyio-thread-cache.patch",
                     "hobl_thread_cache.py", "coverage-inorout-fast.patch", "pytest-collect-stat-cache.patch", "hobl_collect_cache.py",
                     "xdist-fast-loadgroup.patch", "hobl_xdist_file_dispatch.py", "xdist-file-dispatch.patch", "pytest-direct-file-collect.patch",
                     "coverage-parser-fast.patch",
                     "hobl_cov_parallel_parse.py", "coverage-parallel-parse.patch", "pytest-cov-parallel-parse.patch",
                     "xdist-workermanage-parallel-parse.patch", "xdist-dsession-defer-teardown.patch",
                     "xdist-remote-parallel-parse.patch", "xdist-remote-parallel-parse-tail.patch",
                     "xdist-win-pcore-worker.patch", "sentry-fast-git.patch", "inline-snapshot-lazy.patch",
                     "logfire-lazy.patch", "anyio-lazy.patch", "coverage-lazy-reporters.patch",
                     "hobl_argon2_neon.py", "argon2-blamka-round-neon.h", "argon2-opt-neon.c",
                     "hobl_py313_dll_lab.py", "cpython-313-win-hybrid-mimalloc-raw.patch"):
            self._upload(os.path.join("scenarios", "shared", "fast_api_cov", name), self.target, check_modified=False)

        if needs_prep:
            logging.info("Executing FastAPI prep; this may take 10-15 minutes...")
            try:
                self._call(["pwsh", f"{self.target}\\{self.module}_prep.ps1 -PythonVersion {self.python_version}{self.drive_arg}"])
            finally:
                self._copy_data_from_remote(self.result_dir)
            self.createPrepStatusControlFile(prep_suffix)

        self._set_up_measurement(ppm_settings, global_ppm)

    def _set_up_measurement(self, ppm_settings, global_ppm):
        core.app_scenario.Scenario.setUp(self)
        if self.ppm_tune == 'on' and not global_ppm:
            self._ppm = PpmTuning(self, ppm_settings)
            try:
                self._ppm.upload()
                self._ppm.apply()
            except Exception:
                try:
                    self._ppm.restore()
                except Exception:
                    logging.exception("fast_api: PPM setup rollback failed; original settings remain saved for recovery.")
                raise

        if self.defender_exclude in ('on', 'full'):
            self._upload_defender()
            # Journal creation or a partial Add can precede an RPC failure.
            self._defender_pending = True
            apply_cmd = self._defender_command('Apply')
            if self.defender_exclude == 'full':
                apply_cmd += f' -Mode full -PythonVersion {self.python_version}'
                if getattr(self, '_defender_drive', ''):
                    apply_cmd += f' -WorkloadDrive {self._defender_drive}'
            output = self._call(['powershell.exe', apply_cmd])
            if self.defender_exclude == 'full':
                logging.info("fast_api: Defender full exclusions verified: %s", output.strip())
            else:
                logging.info("fast_api: Defender .pyc extension exclusion verified: %s", output.strip())

    def _defender_command(self, action):
        script = ntpath.join(self.dut_exec_path, 'fast_api_defender.ps1')
        return f'-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{script}" -Action {action}'

    def _upload_defender(self):
        if not self._defender_uploaded:
            if getattr(self, 'defender_exclude', 'off') == 'full':
                self._upload(os.path.join('scenarios', 'windows', self.module, self.resources, 'fast_api_venv_link.ps1'),
                             self.dut_exec_path, check_modified=False)
            self._upload(os.path.join('scenarios', 'windows', self.module, self.resources, 'fast_api_defender.ps1'),
                         self.dut_exec_path, check_modified=False)
            self._defender_uploaded = True

    def _recover_defender(self):
        state = ntpath.join(self.dut_exec_path, 'defender_exclude_state', 'saved_state.json')
        if any(char in state for char in ('"', '%', '\r', '\n', '\0')):
            raise ValueError("fast_api: Defender recovery state path contains unsafe command characters.")
        # Avoid PowerShell's CLIXML progress stream: the RPC runner merges stderr into stdout.
        probe = f'/D /V:OFF /C if exist "{state}" (echo pending) else (echo absent)'
        result = self._call(['cmd.exe', probe]).strip()
        if result not in ('pending', 'absent'):
            raise RuntimeError(f"Unexpected FastAPI Defender recovery check response: {result!r}")
        if result == 'pending':
            logging.info("fast_api: recovering interrupted Defender exclusions before preparation")
            self._upload_defender()
            self._defender_pending = True
            self._restore_defender()

    def _restore_defender(self):
        if getattr(self, '_defender_pending', False):
            output = self._call(['powershell.exe', self._defender_command('Restore')])
            self._defender_pending = False
            logging.info("fast_api: Defender helper-owned exclusions restored: %s", output.strip())

    def _prepare_wsl(self, source):
        suffix = self.prep_version + '_wsl_pgo'
        if self.wsl_distro:
            suffix += '_' + self.wsl_distro
        if self.python_version != '3.12.10':
            suffix += '_py' + self.python_version.replace('.', '_')
        self.wsl_receipt = self.module + suffix + '.ready'
        self.wsl_arg = f' -Distro {self.wsl_distro}' if self.wsl_distro else ''
        logging.info("FastAPI WSL prep marker: %s%s", self.module, suffix)
        self._remote_make_dir(self.target)
        files = ['fast_api_wsl.ps1', 'fast_api_wsl_prep.ps1', 'fast_api_wsl_prep.sh',
                 'fast_api_wsl_run.ps1', 'fast_api_wsl_run.sh']
        if self.trace_loop:
            files.append('fast_api_trace.ps1')
        for name in files:
            self._upload(os.path.join(source, name), self.target, check_modified=False)
        for name in ('hobl_cov_lab.py', 'hobl_cpu_probe.py', 'report-reuse.patch', 'coverage-bitmap.patch',
                     'coverage-numbits.patch', 'coverage-sqlite-keepopen.patch', 'coverage-buffered-lines.patch',
                     'coverage-sysmon-ctx.patch', 'xdist-parallel-start.patch', 'xdist-early-exit.patch',
                     'xdist-no-dup-cov.patch', 'xdist-fast-worker-exit.patch', 'pytest-cov-no-dup-worker.patch',
                     'pytest-cov-early-exit.patch', 'coverage-bulk-combine.patch', 'pytest-cov-inc-combine.patch',
                     'pytest-no-double-gc.patch', 'pytest-fast-ctrl-exit.patch', 'anyio-thread-cache.patch',
                     'hobl_thread_cache.py', 'coverage-inorout-fast.patch', 'pytest-collect-stat-cache.patch', 'hobl_collect_cache.py',
                     'xdist-fast-loadgroup.patch', 'hobl_xdist_file_dispatch.py', 'xdist-file-dispatch.patch', 'pytest-direct-file-collect.patch',
                     'coverage-parser-fast.patch'):
            self._upload(os.path.join('scenarios', 'shared', 'fast_api_cov', name), self.target, check_modified=False)
        needs_prep = self.checkPrepStatus([self.module + suffix])
        command = (f'-NoProfile -File "{self.target}\\fast_api_wsl_prep.ps1"'
                   f' -PythonVersion {self.python_version} -PrepReceipt {self.wsl_receipt}{self.wsl_arg}')
        self.wsl_used = True
        if not needs_prep:
            ready = self._call(['pwsh', command + ' -CheckReady']).strip()
            if ready not in ('ready', 'missing'):
                raise RuntimeError(f"Unexpected WSL prep receipt response: {ready!r}")
            needs_prep = ready == 'missing'
        if needs_prep:
            try:
                self._call(['pwsh', command], timeout=7200)
            finally:
                self._copy_data_from_remote(self.result_dir)
            self.createPrepStatusControlFile(suffix)

    def _shutdown_wsl(self):
        if getattr(self, 'wsl_used', False):
            try:
                self._call(['wsl.exe', '--shutdown'], timeout=120)
            except Exception:
                logging.exception(" ERROR - Could not shut down WSL2; run wsl --shutdown on the DUT before another scenario.")
            finally:
                self.wsl_used = False

    def _start_trace(self):
        if not self.trace_loop:
            return core.app_scenario.Scenario._start_trace(self)
        self.trace_providers = Params.getCalculated('trace_providers')
        if not self.trace_providers.strip():
            raise ValueError("fast_api:trace_loop needs ETL profiles from the configured tools/providers.")
        for profile in self.trace_providers.split():
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', profile):
                raise ValueError(f"Selected-loop ETL needs a built-in profile or a providers filename: {profile!r}")
        token = uuid.uuid4().hex
        config = {
            'Instance': f'HoblFastApi_{token}',
            'Directory': ntpath.join(self.dut_data_path, f'fast_api_loop_{self.trace_loop}_{token}'),
            'Output': ntpath.join(self.dut_data_path, self.testname + '.etl'),
            'Profiles': self._resolve_trace_profiles(),
            'FileMode': Params.get('global', 'trace_filemode') == '1',
        }
        self.trace_config = base64.b64encode(json.dumps(config).encode('utf-8')).decode('ascii')
        logging.info("FastAPI loop %s owns ALL combined ETL profiles (including power tools); artifacts: %s",
                     self.trace_loop, config['Directory'])

    def _cleanup_selected_trace(self):
        if self.trace_pending:
            try:
                self._call(["pwsh", f'-NoProfile -File "{self.target}\\fast_api_trace.ps1"'
                            f' -Action Abort -TraceConfig {self.trace_config}'], timeout=900)
            except Exception:
                logging.exception("Could not recover the selected-loop WPR instance; recovery remains pending.")
                raise
            self.trace_pending = False

    def runTest(self):
        start_time = datetime.now().astimezone().isoformat()
        for i in range(int(self.loops)):
            logging.info(f"Running loop {i + 1}")
            trace_arg = ""
            if i + 1 == self.trace_loop:
                trace_arg = f" -TraceConfig {self.trace_config}"
                self.trace_pending = True
            try:
                if self.wsl == 'on':
                    self.wsl_used = True
                    self._call(['pwsh', f'-NoProfile -File "{self.target}\\fast_api_wsl_run.ps1"'
                                f' -startTime {start_time} -Workers {self.workers} -LoopNum {i + 1}'
                                f' -PythonVersion {self.python_version} -PrepReceipt {self.wsl_receipt}'
                                f' -CpuOnly {self.cpu_only} -CovVariant {self.cov_variant}'
                                f' -CovNumbits {self.cov_numbits} -CovSqliteKeepopen {self.cov_sqlite_keepopen}'
                                f' -XdistParallelStart {self.xdist_parallel_start} -XdistEarlyExit {self.xdist_early_exit}'
                                f' -CovBufferedLines {self.cov_buffered_lines} -XdistNoDupCov {self.xdist_no_dup_cov}'
                                f' -CovSysmon {self.cov_sysmon} -XdistFastWorkerExit {self.xdist_fast_worker_exit}'
                                f' -CovBulkCombine {self.cov_bulk_combine} -PytestNoDoubleGc {self.pytest_no_double_gc}'
                                f' -PytestFastCtrlExit {self.pytest_fast_ctrl_exit}'
                                f' -AnyioThreadCache {self.anyio_thread_cache} -CollectStatCache {self.collect_stat_cache}'
                                f' -XdistFastLoadgroup {self.xdist_fast_loadgroup} -XdistFileDispatch {self.xdist_file_dispatch}'
                                f' -SocketserverWakeup {self.socketserver_wakeup}'
                                f' -XdistFastDiscover {self.xdist_fast_discover} -CovFastParser {self.cov_fast_parser}'
                                f'{self.wsl_arg}{trace_arg}'], timeout=3600)
                else:
                    self._call(["pwsh", f'-File "{self.target}\\{self.module}_run.ps1" -startTime {start_time}'
                            f' -Workers {self.workers} -LoopNum {i + 1} -CovVariant {self.cov_variant}'
                            f' -CovWinabs {self.cov_winabs} -RealpathVariant {self.realpath_variant}'
                            f' -ProactorWakeup {self.proactor_wakeup} -CovNumbits {self.cov_numbits}'
                            f' -CovSqliteKeepopen {self.cov_sqlite_keepopen} -XdistParallelStart {self.xdist_parallel_start}'
                            f' -XdistEarlyExit {self.xdist_early_exit} -CovBufferedLines {self.cov_buffered_lines}'
                            f' -XdistNoDupCov {self.xdist_no_dup_cov}'
                            f' -WinNtFinalpath {self.win_nt_finalpath}'
                            f' -ProtobufUpb {self.protobuf_upb}'
                            f' -PythonVersion {self.python_version}'
                            f' -CovSysmon {self.cov_sysmon} -XdistFastWorkerExit {self.xdist_fast_worker_exit}'
                            f' -CovBulkCombine {self.cov_bulk_combine} -PytestNoDoubleGc {self.pytest_no_double_gc}'
                            f' -PytestFastCtrlExit {self.pytest_fast_ctrl_exit} -PytestParallelRmrf {self.pytest_parallel_rmrf}'
                            f' -WinFastPlatform {self.win_fast_platform} -WinLazyMimetypes {self.win_lazy_mimetypes}'
                            f' -WinTimeoutWatchdog {self.win_timeout_watchdog} -WinVenvSymlink {self.win_venv_symlink}'
                            f' -AnyioThreadCache {self.anyio_thread_cache} -CollectStatCache {self.collect_stat_cache}'
                            f' -XdistFastLoadgroup {self.xdist_fast_loadgroup} -XdistFileDispatch {self.xdist_file_dispatch} -WinDirectGit {self.win_direct_git}'
                            f' -SocketserverWakeup {self.socketserver_wakeup}'
                            f' -XdistFastDiscover {self.xdist_fast_discover} -CovFastParser {self.cov_fast_parser}'
                            f' -CovParallelParse {self.cov_parallel_parse} -WinDirectStdio {self.win_direct_stdio}'
                            f' -WinPcoreSerial {self.win_pcore_serial} -SentryFastGit {self.sentry_fast_git}'
                            f' -InlineSnapshotLazy {self.inline_snapshot_lazy}'
                            f' -LogfireLazy {self.logfire_lazy} -AnyioLazy {self.anyio_lazy}'
                            f' -CovLazyReporters {self.cov_lazy_reporters} -UvLinkMode {self.uv_link_mode}'
                            f' -Argon2Neon {self.argon2_neon}'
                            f' -PythonDllBuild {self.python_dll_build}'
                            f' -ExecPriority {self.exec_priority}'
                            f' -CpuOnly {self.cpu_only}'
                            f' -PrepMarker {self.prep_marker}'
                            f'{self.run_drive_arg}{trace_arg}'], timeout=3600,
                            **({'priority': 'High'} if self.exec_priority in ('high', 'foreground_high') else {}))
            except Exception:
                try:
                    self._cleanup_selected_trace()
                except Exception:
                    logging.error("Retaining selected-loop recovery state for teardown after the run failure.")
                raise
            self.trace_pending = False


    def tearDown(self):
        logging.info("Performing teardown.")
        # Call base class tearDown() to stop measurment, copy back data from DUT, and call tool callbacks
        try:
            try:
                self._cleanup_selected_trace()
            finally:
                try:
                    self._restore_defender()
                finally:
                    if getattr(self, '_ppm', None) is not None:
                        self._ppm.restore()
        finally:
            try:
                self._shutdown_wsl()
            finally:
                core.app_scenario.Scenario.tearDown(self)


    def kill(self):
        try:
            if self.scenario_managed_trace:
                self._cleanup_selected_trace()
                return 0
            try:
                logging.debug("Killing powershell shell")
                self._kill("pwsh.exe")
            except:
                pass
        finally:
            try:
                self._restore_defender()
            finally:
                if getattr(self, '_ppm', None) is not None:
                    self._ppm.restore()

