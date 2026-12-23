# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Opt-in Windows AC PPM tuning, applied after power-mode initialization."""
import logging

from core.parameters import Params
from core.app_scenario import Scenario
from utilities.ppm_tune_support import PpmTuning, parse_ppm_settings, recover_ppm


class Tool(Scenario):
    module = __module__.split('.')[-1]
    Params.setDefault(module, 'cp_min_cores', '100', desc="Core parking min cores % for Class 0 and Class 1 (0-100).")
    Params.setDefault(module, 'epp', '0', desc="Energy Performance Preference for Class 0 and Class 1 (0-100; 0=max performance).")
    Params.setDefault(module, 'sched_policy', '2', desc="Heterogeneous thread scheduling policy for normal and short threads (0-5; 2=prefer performant).")
    Params.setDefault(module, 'cp_min_cores1', '', desc="Optional Class 1 core parking min cores % override (0-100; empty inherits cp_min_cores).")
    Params.setDefault(module, 'epp1', '', desc="Optional Class 1 Energy Performance Preference override (0-100; empty inherits epp).")
    Params.setDefault(module, 'boost_policy', '', desc="Optional PERFBOOSTPOL AC setting (0-100; empty leaves unchanged).")
    Params.setDefault(module, 'hetero_containment', '', desc="Optional HETEROCONTAINMENTPOLICY AC setting (0=Disabled, 1=Enabled; empty leaves unchanged).")
    Params.setDefault(module, 'min_state', '', desc="Optional PROCTHROTTLEMIN (and PROCTHROTTLEMIN1/2 unless min_state1/2 override) AC setting (0-100; empty leaves unchanged).")
    Params.setDefault(module, 'min_state1', '', desc="Optional Class 1 PROCTHROTTLEMIN1 AC override (0-100; can be set independently of min_state).")
    Params.setDefault(module, 'min_state2', '', desc="Optional Class 2 PROCTHROTTLEMIN2 AC override (0-100; can be set independently of min_state).")

    _is_windows = False
    _ppm = None
    _restore_completed = False

    def initCallback(self, scenario):
        self.scenario = scenario
        self._is_windows = str(self.platform).lower() == 'windows'
        self._ppm = None
        self._restore_completed = False
        if not self._is_windows:
            logging.info("ppm_tune: skipping non-Windows platform (%s)", self.platform)
            return
        # Tool modules can be imported before CLI overrides are installed.
        settings = parse_ppm_settings(
            self.module,
            Params.get(self.module, 'cp_min_cores'),
            Params.get(self.module, 'epp'),
            Params.get(self.module, 'sched_policy'),
            cp_min_cores1=Params.get(self.module, 'cp_min_cores1'),
            epp1=Params.get(self.module, 'epp1'),
            boost_policy=Params.get(self.module, 'boost_policy'),
            hetero_containment=Params.get(self.module, 'hetero_containment'),
            min_state=Params.get(self.module, 'min_state'),
            min_state1=Params.get(self.module, 'min_state1'),
            min_state2=Params.get(self.module, 'min_state2'),
        )
        self._ppm = PpmTuning(self, settings)
        self._ppm.upload()

    def testBeginCallback(self):
        if not self._is_windows or self._ppm is None:
            return
        self._restore_completed = False
        self._ppm.apply()

    def testEndCallback(self):
        if not self._is_windows or self._ppm is None:
            return
        self._ppm.restore()
        self._restore_completed = self._ppm.restored

    def dataReadyCallback(self):
        return

    def cleanup(self):
        if str(getattr(self, 'platform', '')).lower() != 'windows' or self._restore_completed:
            return
        if self._ppm is not None and self._ppm.pending:
            self.testEndCallback()
            return
        # Fresh-instance recovery after a previous process was interrupted.
        recover_ppm(self)
        self._restore_completed = True
