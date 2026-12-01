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
from datetime import datetime

class FastApi(core.app_scenario.Scenario):

    module = __module__.split('.')[-1]
    prep_version = "11"
    resources = module + "_resources"


    # Set default parameters
    Params.setDefault(module, 'loops', '5')
    Params.setDefault(module, 'workers', 'auto')
    Params.setDefault(module, 'workload_drive', '', desc="Optional DUT drive for the FastAPI checkout, base Python, venv, uv cache and temporary files (e.g. E:).")
    Params.setDefault(module, 'trace_loop', '0', desc="Capture combined ETL profiles only during this 1-based loop's Build/Test; 0 keeps whole-scenario tracing.")


    def setUp(self):
        # Get parameters
        self.platform = Params.get('global', 'platform')
        self.loops = Params.get(self.module, 'loops')
        self.workers = Params.get(self.module, 'workers')
        selection = Params.get(self.module, 'trace_loop')
        self.scenario_managed_trace = selection != '0'
        self.trace_config = ""
        self.trace_pending = False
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

        drive = Params.get(self.module, 'workload_drive').strip()
        prep_suffix = self.prep_version
        volume_receipt = None
        self.drive_arg = ""
        prep_arg = ""
        if drive:
            if not re.fullmatch(r'[A-Za-z]:', drive):
                raise ValueError(f"{self.module}:workload_drive must be a DUT drive letter such as 'E:'.")
            drive = drive.upper()
            mount = self._call(["mountvol.exe", f"{drive}\\ /L"]).strip()
            match = re.fullmatch(r'\\\\\?\\Volume\{([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\}\\', mount, re.I)
            if not match:
                raise RuntimeError(f"Cannot identify the FastAPI workload volume mounted at {drive}: {mount!r}")
            volume_id = match[1].lower()
            prep_suffix += f"_drive_v2_{drive[0]}_{volume_id}"
            self.drive_arg = f" -WorkloadDrive {drive} -ExpectedVolumeId {volume_id}"
            receipt_name = f"{self.module}{prep_suffix}.ready"
            volume_receipt = fr"{drive}\hobl_workloads\fast_api\.venv\{receipt_name}"
            prep_arg = f" -PrepReceipt {receipt_name}"

        self.target = f"{self.dut_exec_path}\\{self.resources}"
        source = os.path.join("scenarios", "windows", self.module, self.resources)
        logging.info("FastAPI prep marker: %s%s", self.module, prep_suffix)
        needs_prep = self.checkPrepStatus([self.module + prep_suffix])
        if volume_receipt and not needs_prep and self.prep_status_enable:
            needs_prep = not self._check_remote_file_exists(volume_receipt, in_exec_path=False)

        # A directory upload would delete the default .venv when preparing another drive.
        files = ["fast_api_workload.ps1", f"{self.module}_run.ps1"]
        if self.trace_loop:
            files.append("fast_api_trace.ps1")
        if drive:
            files.append("fast_api_runtime.py")
        if needs_prep:
            self._remote_make_dir(self.target)
            files.extend([f"{self.module}_prep.ps1", ".vsconfig_arm64", ".vsconfig_x64"])
        for name in files:
            self._upload(os.path.join(source, name), self.target, check_modified=False)

        if needs_prep:
            logging.info("Executing FastAPI prep; this may take 10-15 minutes...")
            try:
                self._call(["pwsh", f"{self.target}\\{self.module}_prep.ps1{self.drive_arg}{prep_arg}"])
            finally:
                self._copy_data_from_remote(self.result_dir)
            if volume_receipt and not self._check_remote_file_exists(volume_receipt, in_exec_path=False):
                raise RuntimeError(f"FastAPI prep did not leave its success marker at {volume_receipt}.")
            self.createPrepStatusControlFile(prep_suffix)

        # Call base class setUp() to dump config, call tool callbacks, and start measurment
        core.app_scenario.Scenario.setUp(self)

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
                self._call(["pwsh", f'-File "{self.target}\\{self.module}_run.ps1" -startTime {start_time}'
                            f' -Workers {self.workers}{self.drive_arg}{trace_arg}'], timeout=3600)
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
            self._cleanup_selected_trace()
        finally:
            core.app_scenario.Scenario.tearDown(self)


    def kill(self):
        if self.scenario_managed_trace:
            self._cleanup_selected_trace()
            return 0
        try:
            logging.debug("Killing powershell shell")
            self._kill("pwsh.exe")
        except:
            pass

