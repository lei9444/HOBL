# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Install and attest a two-module Windows CPython IOCP overlay at startup."""
import atexit
import hashlib
from importlib.machinery import SourceFileLoader
from importlib.util import spec_from_file_location
import json
import os
from pathlib import Path
import sys
from time import perf_counter_ns


STOCK_SHA256 = {
    (3, 15, 2): {
        "windows_events.py": "6a8b221f3e71a0959f3245b83a8c2f7d2a1551c600f925f116be85086c9360e2",
        "proactor_events.py": "776d3c48822d0e7f5dac7b052b54c4852242931cb0039e40ed3e7c49afc8a91b",
    },
    (3, 12, 10): {
        "windows_events.py": "163927e5834c10c6c106d81cf3cfd568fd1ced7fa34d857836447d3c4cc7a9d3",
        "proactor_events.py": "62d15e99315cae52e8548f487391ae6c46827bf8e5b4bcf3382c777a494a759b",
    },
    (3, 13, 17): {
        "windows_events.py": "8209631826ac4a8ff6f43e27eecb584a391b54e671a05b6938bf4ad58e6273e9",
        "proactor_events.py": "a99400596b3148ed08a3d20754c43dbc4efbee95492889410f928ef58c427895",
    },
    (3, 14, 10): {
        "windows_events.py": "c88b8c0f6bf0619649587ffba1e4623d3fa621036470ce987a0ac7269a211cb2",
        "proactor_events.py": "a99400596b3148ed08a3d20754c43dbc4efbee95492889410f928ef58c427895",
    },
}
IOCP_SHA256 = {
    (3, 15, 2): {
        "windows_events.py": "7f80aea90dc806bf31a667a4a472f43cbafd63d8f47fd41f5cb1fba39d41cbb6",
        "proactor_events.py": "96eef70f90f78fc8cbb26b96ab695b6c0f0ed58fff46dd92fbf18fc03a79ec4c",
    },
    (3, 12, 10): {
        "windows_events.py": "21071186957861d693f34ac7d8d1fcbdc5396f9784c3581f73283cc34447502f",
        "proactor_events.py": "5acd3e3e4eab2d9cfb1dac8750dcca1e8617e701ece2e13f9962fb0dc198a618",
    },
    (3, 13, 17): {
        "windows_events.py": "a15902d171f8ee81cb1aaa7d439d9ed7d625ee5dc586c4f018446901c74cd576",
        "proactor_events.py": "45ecbd818256b96bd29682a57d8dd2e9ad0e70d3c8964a84875c43193a8f3c46",
    },
    (3, 14, 10): {
        "windows_events.py": "5d7ec01d048e206368d81de6862a579fd5928fcd99596e7d9473a3e866cce0de",
        "proactor_events.py": "45ecbd818256b96bd29682a57d8dd2e9ad0e70d3c8964a84875c43193a8f3c46",
    },
}
PATCHES = {
    (3, 15, 2): "proactor-315-iocp-wakeup.patch",
    (3, 12, 10): "proactor-312-iocp-wakeup.patch",
    (3, 13, 17): "proactor-313-iocp-wakeup.patch",
    (3, 14, 10): "proactor-314-iocp-wakeup.patch",
}
MODULES = {f"asyncio.{name}": name + ".py" for name in ("windows_events", "proactor_events")}
_activation = None
_root = None


def check_runtime():
    version = sys.version_info[:3]
    if sys.platform != "win32" or sys.implementation.name != "cpython" or version not in PATCHES:
        raise ValueError("The IOCP overlay requires Windows CPython 3.12.10, 3.13.17, 3.14.10 or 3.15.2")
    return version


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def checked_source(path, expected):
    source = path.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(source).hexdigest() != expected:
        raise ValueError(f"Unexpected IOCP source SHA-256 at {path}")
    return source


class VerifiedLoader(SourceFileLoader):
    def get_code(self, fullname):
        path = Path(self.path)
        # Always compile the verified source, never trust an unrelated/stale pyc.
        return compile(checked_source(path, IOCP_SHA256[check_runtime()][path.name]), str(path), "exec", dont_inherit=True)


class ProactorFinder:
    def find_spec(self, fullname, path=None, target=None):
        name = MODULES.get(fullname)
        if name is None:
            return None
        location = _root / name
        return spec_from_file_location(fullname, location, loader=VerifiedLoader(fullname, str(location)))


def loaded_identity(required=False):
    loaded = [name for name in MODULES if name in sys.modules]
    if not loaded and not required:
        return {"asyncio_loaded": False}
    if len(loaded) != len(MODULES):
        raise RuntimeError("Both IOCP overlay modules must be loaded")
    for module_name, name in MODULES.items():
        module = sys.modules[module_name]
        if (Path(module.__file__).resolve() != _root / name
                or not isinstance(module.__loader__, VerifiedLoader)):
            raise RuntimeError(f"{module_name} was not loaded by the verified IOCP overlay")
        checked_source(_root / name, IOCP_SHA256[check_runtime()][name])
    windows = sys.modules["asyncio.windows_events"]
    proactor = sys.modules["asyncio.proactor_events"]
    if (not callable(getattr(windows.IocpProactor, "wakeup", None))
            or windows.IocpProactor.wakeup.__code__.co_filename != str(_root / "windows_events.py")
            or proactor.BaseProactorEventLoop._write_to_self.__code__.co_filename != str(_root / "proactor_events.py")):
        raise RuntimeError("Loaded IOCP wakeup implementation does not match the overlay")
    return {"asyncio_loaded": True}


def record(role, **details):
    if _activation is None:
        raise RuntimeError("IOCP startup activation is missing")
    row = dict(_activation, role=role, **loaded_identity(required=role in ("controller", "worker")), **details)
    with (_root / "receipts" / f"{os.getpid()}-{perf_counter_ns()}.json").open("x", encoding="utf-8") as output:
        json.dump(row, output)


def activate():
    global _activation, _root
    version = check_runtime()
    hashes = IOCP_SHA256[version]
    _root = Path(__file__).resolve().parent / "proactor"
    settings = read(_root / "settings.json")
    if (settings["variant"] != "iocp" or settings["hashes"] != hashes or settings["python_version"] != list(version)
            or not os.path.samefile(settings["python"], sys.executable)):
        raise RuntimeError("IOCP settings do not match the scenario interpreter")
    if any(name in sys.modules for name in MODULES):
        raise RuntimeError("IOCP overlay must activate before importing asyncio")
    for name, digest in hashes.items():
        checked_source(_root / name, digest)
    if _activation is not None:
        raise RuntimeError("IOCP overlay already activated")
    sys.meta_path.insert(0, ProactorFinder())
    _activation = dict(pid=os.getpid(), activation=f"{os.getpid()}-{perf_counter_ns()}",
                       python_executable=sys.executable, proactor_wakeup="iocp",
                       proactor_windows_events_sha256=hashes["windows_events.py"],
                       proactor_events_sha256=hashes["proactor_events.py"])
    record("activation")
    atexit.register(record, "complete")


def record_pytest(config):
    # anyio usually imports asyncio first; explicitly require it even in minimal fixtures.
    __import__("asyncio")
    if hasattr(config, "workerinput"):
        record("worker", worker=config.workerinput["workerid"])
    else:
        record("controller", workers=len(config.getoption("tx")))


def verify(overlay, requested_workers):
    version = check_runtime()
    hashes = IOCP_SHA256[version]
    root = overlay / "proactor"
    settings = read(root / "settings.json")
    if (settings["variant"] != "iocp" or settings["hashes"] != hashes or settings["python_version"] != list(version)
            or not os.path.samefile(settings["python"], sys.executable)):
        raise ValueError("Unexpected IOCP settings or scenario interpreter")
    for name, digest in hashes.items():
        checked_source(root / name, digest)
    rows = [read(path) for path in (root / "receipts").glob("*.json")]
    activations = {}
    for row in rows:
        if (row.get("role") not in ("activation", "controller", "worker", "complete")
                or row.get("proactor_wakeup") != "iocp"
                or row.get("proactor_windows_events_sha256") != hashes["windows_events.py"]
                or row.get("proactor_events_sha256") != hashes["proactor_events.py"]
                or not os.path.samefile(row["python_executable"], settings["python"])):
            raise ValueError("A process has mismatched IOCP identity")
        if row["role"] == "activation":
            if row["activation"] in activations or row["asyncio_loaded"]:
                raise ValueError("Duplicate or late IOCP startup activation")
            activations[row["activation"]] = row
        elif row["role"] in ("controller", "worker") and not row["asyncio_loaded"]:
            raise ValueError("A pytest process did not load IOCP modules")
    for row in rows:
        initial = activations.get(row["activation"])
        if not initial or any(row[key] != initial[key] for key in ("pid", "python_executable")):
            raise ValueError("A process missed IOCP startup activation")
    controllers = [row for row in rows if row["role"] == "controller"]
    if len(controllers) != 1:
        raise ValueError(f"Expected one IOCP controller receipt, found {len(controllers)}")
    expected = controllers[0]["workers"]
    if type(expected) is not int or expected < 0:
        raise ValueError("Invalid IOCP configured worker count")
    workers = [row for row in rows if row["role"] == "worker"]
    ids = [row["worker"] for row in workers]
    if (requested_workers != "auto" and int(requested_workers) != expected
            or len(ids) != expected or set(ids) != {f"gw{i}" for i in range(expected)}):
        raise ValueError(f"IOCP worker receipts do not match requested/configured workers: {ids}")
    if len({row["activation"] for row in controllers + workers}) != 1 + expected:
        raise ValueError("IOCP controller/worker receipts are not distinct processes")
    completed = [row for row in rows if row["role"] == "complete"]
    if len(completed) != len(activations) or {row["activation"] for row in completed} != set(activations):
        raise ValueError("A process missed its IOCP completion receipt")
    return dict(proactor_wakeup="iocp", proactor_windows_events_sha256=hashes["windows_events.py"],
                proactor_events_sha256=hashes["proactor_events.py"],
                proactor_workers=len(workers), proactor_processes=len(activations))
