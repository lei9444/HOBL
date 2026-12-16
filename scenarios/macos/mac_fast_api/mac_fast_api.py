# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

##
# Fast API building Workload
##

import logging
import os
from pathlib import Path
import posixpath
import re
import shlex
import tempfile
import uuid
import core.app_scenario
from core.parameters import Params

class MacFastApi(core.app_scenario.Scenario):

    module = __module__.split('.')[-1]
    prep_version = "11"
    resources = module + "_resources"


    # Set default parameters
    Params.setDefault(module, 'loops', '5')
    Params.setDefault(module, 'workers', 'auto')
    Params.setDefault(module, 'python_version', '3.13.17', desc="Python runtime with an isolated per-version environment.", valOptions=['3.12.10', '3.13.17', '3.14.10', '3.15.2'])
    Params.setDefault(module, 'python_jit', 'off', desc="Require an enabled JIT in Python 3.14.10/3.15.2; independent of optimization presets.", valOptions=['off', 'on'])
    Params.setDefault(module, 'opt_profile', 'custom', desc="Optimization preset; windows_only uses stock macOS, custom preserves individual switches.", valOptions=['custom', 'all', 'windows_only', 'stock'])
    Params.setDefault(module, 'trace_loop', '0', desc="Capture detailed macOS diagnostics only during this 1-based loop's Build/Test; 0 disables detailed loop capture.")
    Params.setDefault(module, 'cov_variant', 'combined', desc="Coverage report optimization variant.", valOptions=['stock', 'reuse', 'combined'])
    Params.setDefault(module, 'cov_numbits', 'on', desc="Coverage integer bitmap union.", valOptions=['off', 'on'])
    Params.setDefault(module, 'cov_sqlite_keepopen', 'on', desc="Reuse coverage SQLite connections.", valOptions=['off', 'on'])
    Params.setDefault(module, 'xdist_parallel_start', 'on', desc="Start direct local xdist gateways in parallel.", valOptions=['off', 'on'])
    Params.setDefault(module, 'xdist_early_exit', 'on', desc="Overlap xdist worker exit with session-finish reporting.", valOptions=['off', 'on'])
    Params.setDefault(module, 'cov_buffered_lines', 'on', desc="Buffer coverage line contexts and skip empty collector sets.", valOptions=['off', 'on'])
    Params.setDefault(module, 'xdist_no_dup_cov', 'on', desc="Avoid duplicate startup coverage in pytest-cov xdist workers.", valOptions=['off', 'on'])
    Params.setDefault(module, 'cov_sysmon', 'on', desc="Use context-aware sys.monitoring line coverage.", valOptions=['off', 'on'])
    Params.setDefault(module, 'xdist_fast_worker_exit', 'on', desc="Skip worker interpreter finalization after acknowledged shutdown and exit handlers.", valOptions=['off', 'on'])
    Params.setDefault(module, 'cov_bulk_combine', 'on', desc="Incrementally merge coverage shards with one bulk SQLite transaction.", valOptions=['off', 'on'])
    Params.setDefault(module, 'pytest_no_double_gc', 'on', desc="Avoid pytest's second full GC after unconfigure.", valOptions=['off', 'on'])
    Params.setDefault(module, 'pytest_fast_ctrl_exit', 'on', desc="Exit the pytest controller after exit handlers and stream flushes.", valOptions=['off', 'on'])
    Params.setDefault(module, 'python_mimalloc', 'off', desc="Opt into mimalloc only during pytest when supported; independent of optimization presets, otherwise log effective off.", valOptions=['off', 'on'])
    Params.setDefault(module, 'anyio_thread_cache', 'on', desc="Reuse idle daemon threads for isolated AnyIO portal/worker jobs.", valOptions=['off', 'on'])
    Params.setDefault(module, 'collect_stat_cache', 'on', desc="Reduce collection filesystem work with scoped caches and coverage matcher reuse.", valOptions=['off', 'on'])
    Params.setDefault(module, 'xdist_fast_loadgroup', 'on', desc="Optimize xdist loadscope/loadgroup with O(1) index and pending tracking while preserving stock 1-by-1 scheduling.", valOptions=['off', 'on'])
    Params.setDefault(module, 'xdist_file_dispatch', 'on', desc="Use controller file-unit discovery with on-demand worker collection and time-adaptive sub-file splitting.", valOptions=['off', 'on'])
    Params.setDefault(module, 'socketserver_wakeup', 'off', desc="Wake socketserver.BaseServer.serve_forever immediately on shutdown() instead of waiting for poll_interval (off, on); independent of opt_profile.", valOptions=['off', 'on'])
    Params.setDefault(module, 'xdist_slow_interleave', 'off', desc="Propagate slow hints from referenced local packages (e.g. docs_src) and interleave slow slices with normal file units (off, on); independent of opt_profile.", valOptions=['off', 'on'])
    Params.setDefault(module, 'cpu_only', 'off', desc="Run zero-I/O single-core and all-core pure-CPU Python probe instead of FastAPI Build/Test.", valOptions=['off', 'on'])

    def _ensure_askpass(self):
        helper = posixpath.join(self.dut_exec_path, "get_password.sh")
        if self._check_remote_file_exists(helper, in_exec_path=False):
            return
        password = self.password
        if not password:
            logging.info("No askpass helper/password configured; macOS diagnostics will try passwordless sudo.")
            return
        # Upload the secret as file contents inside a private staging directory, never RPC arguments.
        staging = posixpath.join(self.dut_exec_path, ".fastapi-askpass-" + uuid.uuid4().hex)
        self._call(["mkdir", f"-m 700 {shlex.quote(staging)}"], log_output=False)
        try:
            with tempfile.TemporaryDirectory(prefix="hobl-askpass-") as local:
                source = Path(local) / "get_password.sh"
                source.write_text("#!/bin/sh\nprintf '%s\\n' " + shlex.quote(password) + "\n", encoding="utf-8")
                source.chmod(0o600)
                self._upload(str(source), staging, check_modified=False)
            staged = posixpath.join(staging, "get_password.sh")
            self._call(["chmod", f"700 {shlex.quote(staged)}"], log_output=False)
            self._call(["mv", f"-n {shlex.quote(staged)} {shlex.quote(helper)}"], log_output=False)
        finally:
            self._call(["rm", f"-f {shlex.quote(staging + '/get_password.sh')}"], log_output=False)
            self._call(["rmdir", shlex.quote(staging)], log_output=False)

    def setUp(self):
        # Get parameters
        self.platform = Params.get('global', 'platform')
        self.loops = Params.get(self.module, 'loops')
        self.workers = Params.get(self.module, 'workers')
        self.cpu_only = Params.get(self.module, 'cpu_only')
        if self.cpu_only not in ('off', 'on'):
            raise ValueError(f"{self.module}:cpu_only must be 'off' or 'on'.")
        self.opt_profile = Params.get(self.module, 'opt_profile')
        if self.opt_profile not in ('custom', 'all', 'windows_only', 'stock'):
            raise ValueError(f"{self.module}:opt_profile must be 'custom', 'all', 'windows_only', or 'stock'.")
        self.python_version = Params.get(self.module, 'python_version')
        if self.python_version not in ('3.12.10', '3.13.17', '3.14.10', '3.15.2'):
            raise ValueError(f"{self.module}:python_version must be '3.12.10', '3.13.17', '3.14.10', or '3.15.2'.")
        self.python_jit = Params.get(self.module, 'python_jit')
        if self.python_jit not in ('off', 'on'):
            raise ValueError(f"{self.module}:python_jit must be 'off' or 'on'.")
        if self.python_jit == 'on' and self.python_version not in ('3.14.10', '3.15.2'):
            raise ValueError(f"{self.module}:python_jit=on requires Python 3.14.10 or 3.15.2.")
        prep_suffix = self.prep_version
        venv_name = '.venv'
        if self.python_version != '3.12.10':
            prep_suffix += '_py' + self.python_version.replace('.', '_')
            venv_name += '-' + self.python_version
        self.cov_variant = Params.get(self.module, 'cov_variant')
        if self.cov_variant not in ('stock', 'reuse', 'combined'):
            raise ValueError(f"{self.module}:cov_variant must be 'stock', 'reuse', or 'combined'.")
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
        self.cov_sysmon = Params.get(self.module, 'cov_sysmon')
        if self.cov_sysmon not in ('off', 'on'):
            raise ValueError(f"{self.module}:cov_sysmon must be 'off' or 'on'.")
        self.xdist_fast_worker_exit = Params.get(self.module, 'xdist_fast_worker_exit')
        if self.xdist_fast_worker_exit not in ('off', 'on'):
            raise ValueError(f"{self.module}:xdist_fast_worker_exit must be 'off' or 'on'.")
        for name in ('cov_bulk_combine', 'pytest_no_double_gc', 'pytest_fast_ctrl_exit', 'python_mimalloc',
                     'anyio_thread_cache', 'collect_stat_cache', 'xdist_fast_loadgroup', 'xdist_file_dispatch',
                     'socketserver_wakeup', 'xdist_slow_interleave'):
            value = Params.get(self.module, name)
            if value not in ('off', 'on'):
                raise ValueError(f"{self.module}:{name} must be 'off' or 'on'.")
            setattr(self, name, value)
        optimizations = {
            'cov_variant': 'combined', 'cov_numbits': 'on', 'cov_sqlite_keepopen': 'on',
            'xdist_parallel_start': 'on', 'xdist_early_exit': 'on', 'cov_buffered_lines': 'on',
            'xdist_no_dup_cov': 'on', 'cov_sysmon': 'on', 'xdist_fast_worker_exit': 'on',
            'cov_bulk_combine': 'on', 'pytest_no_double_gc': 'on', 'pytest_fast_ctrl_exit': 'on',
            'anyio_thread_cache': 'on', 'collect_stat_cache': 'on', 'xdist_fast_loadgroup': 'on',
            'xdist_file_dispatch': 'on',
        }
        if self.opt_profile != 'custom':
            for name, enabled_value in optimizations.items():
                setattr(self, name, enabled_value if self.opt_profile == 'all' else ('stock' if name == 'cov_variant' else 'off'))
        if self.xdist_slow_interleave == 'on' and self.xdist_file_dispatch != 'on':
            raise ValueError(f"{self.module}:xdist_slow_interleave=on requires xdist_file_dispatch=on.")
        logging.info("%s: opt_profile=%s; effective switches: %s", self.module, self.opt_profile,
                     ", ".join(f"{name}={getattr(self, name)}" for name in (*optimizations, 'socketserver_wakeup', 'xdist_slow_interleave', 'cpu_only', 'python_jit', 'python_mimalloc')))
        if not re.fullmatch(r'auto|[0-9]+', self.workers):
            raise ValueError(f"{self.module}:workers must be 'auto' or a non-negative integer.")

        selection = Params.get(self.module, 'trace_loop')
        self.trace_pending = False
        self.trace_dir = ""
        if not re.fullmatch(r'0|[1-9][0-9]*', selection):
            raise ValueError(f"{self.module}:trace_loop must be 0 or a positive loop number.")
        self.trace_loop = int(selection)
        if self.trace_loop:
            if not re.fullmatch(r'[1-9][0-9]*', self.loops) or self.trace_loop > int(self.loops):
                raise ValueError(f"{self.module}:trace_loop must not exceed loops.")
            if Params.get('global', 'collection_enabled') == '0' or Params.get('global', 'training_mode') == '1':
                raise ValueError(f"{self.module}:trace_loop requires collection enabled and training mode off.")
            self.trace_token = uuid.uuid4().hex
            self.trace_dir = posixpath.join(self.dut_data_path, f"mac_fast_api_loop_{self.trace_loop}_{self.trace_token}")

        self.target = f"{self.dut_exec_path}/{self.resources}"
        self.venv_python = posixpath.join(self.target, venv_name, 'bin', 'python')

        needs_prep = self.checkPrepStatus([self.module + prep_suffix])
        if needs_prep:
            logging.info("Preparing for first use.")
            self._ensure_askpass()
            self._remote_make_dir(self.target)

        files = [f"{self.module}_run.sh"]
        if needs_prep:
            files.append(f"{self.module}_prep.sh")
        if self.trace_loop:
            files.append("mac_fast_api_trace.py")
        for name in files:
            self._upload(os.path.join("scenarios", "macos", self.module, self.resources, name),
                         self.target, check_modified=False)
        for name in ("hobl_cov_lab.py", "hobl_cpu_probe.py", "report-reuse.patch", "coverage-bitmap.patch",
                     "coverage-numbits.patch", "coverage-sqlite-keepopen.patch", "coverage-buffered-lines.patch",
                     "xdist-parallel-start.patch", "xdist-early-exit.patch", "xdist-no-dup-cov.patch",
                     "coverage-sysmon-ctx.patch", "xdist-fast-worker-exit.patch",
                     "pytest-cov-no-dup-worker.patch", "pytest-cov-early-exit.patch",
                     "coverage-bulk-combine.patch", "pytest-cov-inc-combine.patch",
                     "pytest-no-double-gc.patch", "pytest-fast-ctrl-exit.patch", "anyio-thread-cache.patch",
                     "hobl_thread_cache.py", "coverage-inorout-fast.patch", "pytest-collect-stat-cache.patch", "hobl_collect_cache.py",
                     "xdist-fast-loadgroup.patch", "hobl_xdist_file_dispatch.py", "xdist-file-dispatch.patch", "pytest-direct-file-collect.patch"):
            self._upload(os.path.join("scenarios", "shared", "fast_api_cov", name), self.target, check_modified=False)

        if needs_prep:
            # Excute prep script
            logging.info("Executing prep, this make take 10-15 minutes...")
            try:
                self._call(["zsh", shlex.join([f"{self.target}/{self.module}_prep.sh",
                                               "--python-version", self.python_version])])
            finally:
                self._copy_data_from_remote(self.result_dir)
            self.createPrepStatusControlFile(prep_suffix)
        if self.trace_loop:
            self._ensure_askpass()

        # Call base class setUp() to dump config, call tool callbacks, and start measurment
        core.app_scenario.Scenario.setUp(self)


    def _abort_trace(self):
        if self.trace_pending:
            try:
                self._call([self.venv_python,
                            f"{shlex.quote(self.target + '/mac_fast_api_trace.py')} --abort --dir {shlex.quote(self.trace_dir)}"],
                           timeout=180)
            except Exception:
                logging.exception("macOS selected-loop recovery failed; retaining pending state for teardown.")
                raise
            self.trace_pending = False

    def runTest(self):
        for i in range(int(self.loops)):
            logging.info(f"Running loop {i + 1}")
            args = [f"{self.target}/{self.module}_run.sh", self.workers, str(i + 1), self.cov_variant]
            args.extend(["--python-version", self.python_version])
            args.extend(["--python-jit", self.python_jit])
            args.extend(["--cpu-only", self.cpu_only])
            args.extend(["--cov-numbits", self.cov_numbits, "--cov-sqlite-keepopen", self.cov_sqlite_keepopen,
                         "--xdist-parallel-start", self.xdist_parallel_start, "--xdist-early-exit", self.xdist_early_exit,
                         "--cov-buffered-lines", self.cov_buffered_lines, "--xdist-no-dup-cov", self.xdist_no_dup_cov,
                         "--cov-sysmon", self.cov_sysmon, "--xdist-fast-worker-exit", self.xdist_fast_worker_exit,
                         "--cov-bulk-combine", self.cov_bulk_combine, "--pytest-no-double-gc", self.pytest_no_double_gc,
                         "--pytest-fast-ctrl-exit", self.pytest_fast_ctrl_exit, "--python-mimalloc", self.python_mimalloc,
                         "--anyio-thread-cache", self.anyio_thread_cache, "--collect-stat-cache", self.collect_stat_cache,
                         "--xdist-fast-loadgroup", self.xdist_fast_loadgroup, "--xdist-file-dispatch", self.xdist_file_dispatch,
                         "--socketserver-wakeup", self.socketserver_wakeup, "--xdist-slow-interleave", self.xdist_slow_interleave])
            if i + 1 == self.trace_loop:
                args.extend([self.trace_dir, self.trace_token])
                self.trace_pending = True
            try:
                self._call(["zsh", shlex.join(args)])
            except Exception:
                try:
                    self._abort_trace()
                except Exception:
                    logging.error("macOS trace recovery remains pending after workload failure.")
                raise
            self.trace_pending = False


    def tearDown(self):
        logging.info("Performing teardown.")
        # Call base class tearDown() to stop measurment, copy back data from DUT, and call tool callbacks
        try:
            self._abort_trace()
        finally:
            core.app_scenario.Scenario.tearDown(self)


    def kill(self):
        self._abort_trace()
        return 0

