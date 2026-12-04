# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Activate and attest a private Windows CPython 3.13.17 platform registry fast path."""
import atexit
import hashlib
from importlib.machinery import SourceFileLoader
from importlib.util import spec_from_file_location
import json
import os
from pathlib import Path
import sys
from time import perf_counter_ns
from types import CodeType


STOCK_SHA256 = "75fe9b94662e55b91e19602bb75e6ca6132f7a53fb22844fc44a507a639127e1"
NOWMI_SHA256 = "745a0e7e78f00364928d344aec834dc49f252bf772c5d725e6c98799eeec4ab2"
_root = None
_activation = None
_source_codes = None


def check_runtime():
    if sys.platform != "win32" or sys.implementation.name != "cpython" or sys.version_info[:3] != (3, 13, 17):
        raise ValueError("The platform registry overlay requires Windows CPython 3.13.17")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def checked_source(path):
    source = path.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(source).hexdigest() != NOWMI_SHA256:
        raise ValueError(f"Unexpected platform source SHA-256 at {path}")
    return source


class VerifiedLoader(SourceFileLoader):
    def get_code(self, fullname):
        # Compile attested source rather than trusting an unrelated or stale pyc.
        return compile(checked_source(Path(self.path)), self.path, "exec", dont_inherit=True)


class PlatformFinder:
    def find_spec(self, fullname, path=None, target=None):
        if fullname != "platform":
            return None
        location = _root.parent / "platform.py"
        return spec_from_file_location(fullname, location, loader=VerifiedLoader(fullname, str(location)))


def loaded_identity(required=False):
    global _source_codes
    module = sys.modules.get("platform")
    loaded = module is not None
    wmi_loaded = "_wmi" in sys.modules
    if required and (not loaded or wmi_loaded):
        raise RuntimeError("The platform overlay must be loaded without WMI")
    if loaded:
        location = _root.parent / "platform.py"
        if (Path(module.__file__).resolve() != location or not isinstance(module.__loader__, SourceFileLoader)):
            raise RuntimeError("platform was not loaded from the verified registry overlay")
        source = checked_source(location)
        if _source_codes is None:
            compiled = compile(source, str(location), "exec", dont_inherit=True)
            _source_codes = {code.co_name: code for code in compiled.co_consts if isinstance(code, CodeType)}
        expected_processor = next(code for code in _source_codes["_Processor"].co_consts
                                  if isinstance(code, CodeType) and code.co_name == "get_win32")
        # A normal PathFinder loader can run during .pth processing. Its filename
        # and source hash alone cannot detect a stale/tampered timestamp-valid pyc.
        functions = [(getattr(module, name), _source_codes[name])
                     for name in ("_win32_ver", "_get_machine_win32", "_wmi_query")]
        functions.append((module._Processor.get_win32, expected_processor))
        if any(function.__code__.co_filename != str(location) or function.__code__ != expected
               for function, expected in functions):
            raise RuntimeError("Loaded platform bytecode does not match the attested source")
    return {"platform_loaded": loaded, "wmi_loaded": wmi_loaded}


def record(role, **details):
    if _activation is None:
        raise RuntimeError("Platform startup activation is missing")
    row = dict(_activation, role=role, **loaded_identity(required=role in ("controller", "worker")), **details)
    with (_root / "receipts" / f"{os.getpid()}-{perf_counter_ns()}.json").open("x", encoding="utf-8") as output:
        json.dump(row, output)


def activate():
    global _root, _activation
    check_runtime()
    _root = Path(__file__).resolve().parent / "_platform_lab"
    settings = read(_root / "settings.json")
    if (settings["variant"] != "on" or settings["sha256"] != NOWMI_SHA256
            or not os.path.samefile(settings["python"], sys.executable)):
        raise RuntimeError("Platform settings do not match the scenario interpreter")
    if "_wmi" in sys.modules:
        raise RuntimeError("Platform overlay must activate before importing WMI")
    checked_source(_root.parent / "platform.py")
    if _activation is not None:
        raise RuntimeError("Platform overlay already activated")
    if "platform" in sys.modules:
        loaded_identity(required=True)
    else:
        sys.meta_path.insert(0, PlatformFinder())
    argv = sys.orig_argv
    invocation = argv[argv.index("-m") + 1:] if "-m" in argv else []
    _activation = dict(pid=os.getpid(), activation=f"{os.getpid()}-{perf_counter_ns()}",
                       python_executable=sys.executable, platform_nowmi="on", platform_sha256=NOWMI_SHA256,
                       telemetry=invocation[:1] == ["tests.test_telemetry._subprocess"])
    record("activation")
    atexit.register(record, "complete")


def record_pytest(config):
    __import__("platform")
    if hasattr(config, "workerinput"):
        record("worker", worker=config.workerinput["workerid"])
    else:
        record("controller", workers=len(config.getoption("tx")))


def verify(overlay, requested_workers):
    root = overlay / "_platform_lab"
    settings = read(root / "settings.json")
    if (settings["variant"] != "on" or settings["sha256"] != NOWMI_SHA256
            or not os.path.samefile(settings["python"], sys.executable)):
        raise ValueError("Unexpected platform settings or scenario interpreter")
    checked_source(overlay / "platform.py")
    rows = [read(path) for path in (root / "receipts").glob("*.json")]
    activations = {}
    for row in rows:
        if (row.get("role") not in ("activation", "controller", "worker", "complete")
                or row.get("platform_nowmi") != "on" or row.get("platform_sha256") != NOWMI_SHA256
                or type(row.get("wmi_loaded")) is not bool or row["wmi_loaded"]
                or type(row.get("platform_loaded")) is not bool
                or not os.path.samefile(row["python_executable"], settings["python"])):
            raise ValueError("A process has mismatched platform identity or loaded WMI")
        if row["role"] == "activation":
            if row["activation"] in activations:
                raise ValueError("Duplicate platform startup activation")
            activations[row["activation"]] = row
        elif row["role"] in ("controller", "worker") and not row["platform_loaded"]:
            raise ValueError("A pytest process did not load the platform overlay")
    for row in rows:
        initial = activations.get(row["activation"])
        if not initial or any(row[key] != initial[key] for key in ("pid", "python_executable", "telemetry")):
            raise ValueError("A process missed platform startup activation")
    controllers = [row for row in rows if row["role"] == "controller"]
    if len(controllers) != 1:
        raise ValueError(f"Expected one platform controller receipt, found {len(controllers)}")
    expected = controllers[0]["workers"]
    if type(expected) is not int or expected < 0:
        raise ValueError("Invalid platform configured worker count")
    workers = [row for row in rows if row["role"] == "worker"]
    ids = [row["worker"] for row in workers]
    if (requested_workers != "auto" and int(requested_workers) != expected
            or len(ids) != expected or set(ids) != {f"gw{i}" for i in range(expected)}):
        raise ValueError(f"Platform worker receipts do not match requested/configured workers: {ids}")
    if len({row["activation"] for row in controllers + workers}) != 1 + expected:
        raise ValueError("Platform controller/worker receipts are not distinct processes")
    completed = [row for row in rows if row["role"] == "complete"]
    if len(completed) != len(activations) or {row["activation"] for row in completed} != set(activations):
        raise ValueError("A process missed its platform completion receipt")
    return dict(platform_nowmi="on", platform_sha256=NOWMI_SHA256, platform_path=str(overlay / "platform.py"),
                platform_workers=len(workers), platform_processes=len(activations), platform_wmi_loaded=False,
                platform_telemetry_children=sum(row["telemetry"] for row in completed))
