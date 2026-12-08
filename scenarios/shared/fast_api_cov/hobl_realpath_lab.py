# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Activate and attest a private Windows CPython realpath implementation."""
import atexit
import hashlib
import json
import marshal
import ntpath
import os
from pathlib import Path
import sys
from time import perf_counter_ns


SOURCE_SHA256 = {
    (3, 15, 2): {
        "stock": "dd1dd79af505c9324fe455fa766a48c0fa7d91ac6e08d99f4e73a375c2fa6c83",
        "exact": "bf74cb59ead5b8c2c78c97d16c741c27f6553349bcd868bc1b3018e75fa7a75e",
    },
    (3, 12, 10): {
        "stock": "0ddb6ebfe8cb6e2d2af73136a0792bd99c951a909635d79fe9d931980ed2986e",
        "exact": "e86de2efdc74fbe159399039a0daa783b693565f4a8ddbd8d70513d88ad20f91",
    },
    (3, 13, 17): {
        "stock": "724d595af8f305ffd58e957a4001bdd7ea1a407576731b496ab03b345762e515",
        "exact": "f74f9a68d2c20a708f6d5629629687241870b1564723a4a2603fdff4cba93539",
    },
    (3, 14, 10): {
        "stock": "724d595af8f305ffd58e957a4001bdd7ea1a407576731b496ab03b345762e515",
        "exact": "f74f9a68d2c20a708f6d5629629687241870b1564723a4a2603fdff4cba93539",
    },
}
CODE_SHA256 = {
    (3, 15, 2): {
        "stock": "c6cc71d1b263bc8d0c2460a936ce3a87a4c083603daf54f829e84c3362e29f76",
        "exact": "35de8b96f8c578948d1b073b3aa9b66ff4f1fdec54f352ab46a00e47f01b9c88",
    },
    (3, 12, 10): {
        "stock": "85fc0a53f086f345e4a1fe54827641bb05689c6cb42edab45f81ee0a706b1f87",
        "exact": "e1262d03abf1eab340060dd94240c6cc8c8a1b6297d284cf33d4373af580de18",
    },
    (3, 13, 17): {
        "stock": "f7e9111b2350f4a29383e459e3bb212fa34c9302fa384932bc01b93b72fb3a21",
        "exact": "87cbd59f541b478607dc9da0c4279bd6d18370cf4e7919cf78f507e9b907163e",
    },
    (3, 14, 10): {
        "stock": "e57e054e7e07f73dc60bd4f94edc8a427bb1dd372962ed63f838318a8720d6e9",
        "exact": "c309357a2e39113a47e6c585cd12f1777d659d7a6d7f9385aa0554d7d8edcd1b",
    },
}
PATCHES = {
    (3, 15, 2): "ntpath-315-realpath.patch",
    (3, 12, 10): "ntpath-312-realpath.patch",
    (3, 13, 17): "ntpath-313-realpath.patch",
    (3, 14, 10): "ntpath-313-realpath.patch",
}
_activation = None


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def check_runtime():
    version = sys.version_info[:3]
    if sys.platform != "win32" or sys.implementation.name != "cpython" or version not in PATCHES:
        raise ValueError("The realpath overlay requires Windows CPython 3.12.10, 3.13.17, 3.14.10 or 3.15.2")
    return version


def record(role, **details):
    if _activation is None:
        raise RuntimeError("realpath was not activated")
    root = Path(__file__).resolve().parents[1]
    files = Path(sys.modules["coverage.files"].__file__).resolve(strict=True)
    if files != root / "coverage" / "files.py":
        raise RuntimeError("Process loaded coverage.files outside the overlay")
    row = dict(_activation, role=role, realpath_code_sha256=digest(marshal.dumps(ntpath.realpath.__code__, 2)),
               files_sha256=digest(files.read_bytes()), files_path=str(files), **details)
    with (root / "realpath" / "receipts" / f"{os.getpid()}-{perf_counter_ns()}.json").open("x", encoding="utf-8") as stream:
        json.dump(row, stream)


def activate():
    global _activation
    version = check_runtime()
    root = Path(__file__).resolve().parents[1] / "realpath"
    settings = read(root / "settings.json")
    if settings["python_version"] != list(version) or not os.path.samefile(settings["python"], sys.executable):
        raise RuntimeError("Expected the scenario venv interpreter for realpath activation")
    if digest(marshal.dumps(ntpath.realpath.__code__, 2)) != CODE_SHA256[version]["stock"]:
        raise RuntimeError("Expected original frozen ntpath.realpath before activation")
    payload = (root / "code.bin").read_bytes()
    if digest(payload) != CODE_SHA256[version][settings["variant"]]:
        raise RuntimeError("Unexpected realpath code payload; refusing activation")
    # Keep function identity/globals, including references imported before coverage.
    ntpath.realpath.__code__ = marshal.loads(payload)
    argv = sys.orig_argv
    invocation = argv[argv.index("-m") + 1:] if "-m" in argv else []
    telemetry = invocation[:1] == ["tests.test_telemetry._subprocess"]
    _activation = dict(pid=os.getpid(), activation=f"{os.getpid()}-{perf_counter_ns()}",
                       python_executable=sys.executable, telemetry=telemetry)
    record("activation")
    if telemetry:
        atexit.register(record, "child")


def record_pytest(config):
    if hasattr(config, "workerinput"):
        record("worker", worker=config.workerinput["workerid"])
    else:
        record("controller", workers=len(config.getoption("tx")))


def verify(overlay, variant, requested_workers, files_sha256):
    version = check_runtime()
    root = overlay / "realpath"
    settings = read(root / "settings.json")
    if (settings["variant"] != variant or settings["python_version"] != list(version)
            or not os.path.samefile(settings["python"], sys.executable)):
        raise ValueError("Realpath settings do not match the requested interpreter/variant")
    expected_hash = CODE_SHA256[version][variant]
    source_hash = digest((root / "ntpath.py").read_bytes().replace(b"\r\n", b"\n"))
    if source_hash != SOURCE_SHA256[version][variant]:
        raise ValueError("Realpath source changed after preparation")
    if digest((root / "code.bin").read_bytes()) != expected_hash:
        raise ValueError("Realpath payload changed after preparation")
    rows = [read(path) for path in (root / "receipts").glob("*.json")]
    activations = {}
    for row in rows:
        if (row.get("role") not in ("activation", "controller", "worker", "child")
                or row.get("realpath_code_sha256") != expected_hash
                or row.get("files_sha256") != files_sha256
                or row.get("files_path") != str(overlay / "coverage" / "files.py")
                or not os.path.samefile(settings["python"], row["python_executable"])):
            raise ValueError("A process receipt has mismatched realpath/coverage identity")
        if row["role"] == "activation":
            if row["activation"] in activations:
                raise ValueError("Duplicate realpath activation receipt")
            activations[row["activation"]] = row
    for row in rows:
        activation = activations.get(row["activation"])
        if not activation or any(row[key] != activation[key] for key in ("pid", "python_executable", "telemetry")):
            raise ValueError("A required process missed realpath activation")
    controllers = [row for row in rows if row["role"] == "controller"]
    if len(controllers) != 1:
        raise ValueError(f"Expected one realpath controller receipt, found {len(controllers)}")
    expected = controllers[0]["workers"]
    if type(expected) is not int or expected < 0:
        raise ValueError("Invalid configured realpath worker count")
    workers = [row for row in rows if row["role"] == "worker"]
    worker_ids = [row["worker"] for row in workers]
    if (requested_workers != "auto" and int(requested_workers) != expected
            or len(worker_ids) != expected or set(worker_ids) != {f"gw{i}" for i in range(expected)}):
        raise ValueError(f"Realpath worker receipts do not match {requested_workers} requested / {expected} configured: {worker_ids}")
    roles = [row["activation"] for row in controllers + workers]
    if len(set(roles)) != len(roles):
        raise ValueError("Controller/worker receipts are not distinct processes")
    children = [row for row in rows if row["role"] == "child"]
    expected_children = {key for key, row in activations.items() if row["telemetry"]}
    if len(children) != len(expected_children) or {row["activation"] for row in children} != expected_children:
        raise ValueError("A telemetry child missed its completion receipt")
    return dict(realpath_variant=variant, realpath_code_sha256=expected_hash, realpath_source_sha256=source_hash,
                realpath_workers=len(workers), realpath_telemetry_children=len(children),
                realpath_processes=len(activations))
