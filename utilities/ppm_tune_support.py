# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Shared PPM validation and DUT command lifecycle for tools and scenarios."""
import base64
import logging
import ntpath


def parse_ppm_settings(module, cp_min_cores, epp, sched_policy, verify="1", prefix="",
                       cp_min_cores1="", epp1="", boost_policy="", hetero_containment="",
                       min_state="", min_state1="", idle_disable=""):
    values = {}
    for name, argument, raw, maximum in (
        ("cp_min_cores", "CpMinCores", cp_min_cores, 100),
        ("epp", "Epp", epp, 100),
        ("sched_policy", "SchedPolicy", sched_policy, 5),
    ):
        text = str(raw).strip()
        if not text.isascii() or not text.isdecimal() or not 0 <= int(text) <= maximum:
            raise ValueError(f"{module}:{prefix}{name} must be an integer in [0, {maximum}], got {raw!r}")
        values[argument] = int(text)
    if verify not in ("0", "1"):
        raise ValueError(f"{module}:{prefix}verify must be '0' or '1'")
    values["Verify"] = verify
    for name, argument, raw, maximum in (
        ("cp_min_cores1", "CpMinCores1", cp_min_cores1, 100),
        ("epp1", "Epp1", epp1, 100),
        ("boost_policy", "BoostPolicy", boost_policy, 100),
        ("hetero_containment", "HeteroContainment", hetero_containment, 1),
        ("min_state", "MinState", min_state, 100),
        ("min_state1", "MinState1", min_state1, 100),
        ("idle_disable", "IdleDisable", idle_disable, 1),
    ):
        text = "" if raw is None else str(raw).strip()
        if text == "":
            continue
        if not text.isascii() or not text.isdecimal() or not 0 <= int(text) <= maximum:
            raise ValueError(f"{module}:{prefix}{name} must be empty or an integer in [0, {maximum}], got {raw!r}")
        values[argument] = int(text)
    return values


class PpmTuning:
    def __init__(self, owner, settings):
        self.owner = owner
        self.settings = settings
        self.script = ntpath.join(owner.dut_exec_path, "ppm_tune.ps1")
        self.data_dir = ntpath.join(owner.dut_data_path, "ppm_tune")
        self.pending = False
        self.applied = False
        self.restored = False

    def upload(self):
        self.owner._upload(r"utilities\open_source\ppm_tune.ps1", self.owner.dut_exec_path, check_modified=False)

    def _command(self, action):
        return (f'-NoProfile -ExecutionPolicy Bypass -File "{self.script}" '
                f'-Action {action} -DataDir "{self.data_dir}"')

    def apply(self):
        if self.applied:
            return
        logging.info("ppm_tune: applying AC settings %s", self.settings)
        # A failed/timed-out RPC can already have changed the DUT.
        self.pending = True
        self.restored = False
        options = " ".join(f"-{name} {value}" for name, value in self.settings.items())
        self.owner._call(["powershell.exe", self._command("Apply") + " " + options])
        self.applied = True

    def restore(self):
        if not self.pending:
            return
        logging.info("ppm_tune: restoring original scheme and overlay AC settings")
        self.owner._call(["powershell.exe", self._command("Restore") + f" -Verify {self.settings['Verify']}"])
        self.pending = self.applied = False
        self.restored = True


def recover_ppm(owner):
    root = getattr(owner, "dut_exec_path", "")
    if not root:
        return
    script = ntpath.join(root, "ppm_tune.ps1").replace("'", "''")
    data = getattr(owner, "dut_data_path", "")
    output = " -DataDir '" + ntpath.join(data, "ppm_tune").replace("'", "''") + "'" if data else ""
    command = (f"$ErrorActionPreference='Stop'; if (Test-Path -LiteralPath '{script}') "
               f"{{ & '{script}' -Action Restore{output} }}")
    encoded = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
    logging.info("ppm_tune: checking for interrupted-run state on the DUT")
    owner._call(["powershell.exe", f"-NoProfile -ExecutionPolicy Bypass -EncodedCommand {encoded}"])
