# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Source-only Windows ARM64 MSVC PGO/LTCG builder and cache for CPython 3.13.17 python313.dll."""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request


ROOT = Path(__file__).resolve().parent
PYTHON_VERSION = "3.13.17"
PYTHON_SRC_URL = "https://www.python.org/ftp/python/3.13.17/Python-3.13.17.tar.xz"
PYTHON_SRC_SHA256 = "6020bd10aff3bf4821be16f088ebb1591beb7b811dcd8fab1da8f7c22a7b27e7"
PATCH_FILENAME = "cpython-313-win-hybrid-mimalloc-raw.patch"
PATCH_SHA256 = "3d5cd8dfd7c7ed39ad30d5a1a208a842576ae91cd38ff8c1f519310daced2858"
ZLIB_DIR_NAME = "zlib-1.3.1"
PGO_VARIANTS = ("stock_pgo", "hybrid_pgo")
LTCG_VARIANTS = ("stock_ltcg", "hybrid_ltcg")
HYBRID_VARIANTS = ("hybrid_pgo", "hybrid_ltcg")
VALID_VARIANTS = PGO_VARIANTS + LTCG_VARIANTS
VSWHERE = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_TOOLSET_RE = re.compile(r"^v14(\d+)$", re.IGNORECASE)


def digest(path):
    hasher = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def text_digest(path):
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def patch_file():
    return ROOT / PATCH_FILENAME


def verify_patch_source():
    path = patch_file()
    if not path.is_file():
        raise FileNotFoundError(f"Missing CPython hybrid mimalloc patch: {path}")
    actual = text_digest(path)
    if actual != PATCH_SHA256:
        raise ValueError(f"Unexpected SHA-256 for {path.name}: {actual} != {PATCH_SHA256}")
    return actual


def check_runtime(variant, runtime_dir=None):
    if variant not in VALID_VARIANTS:
        raise ValueError(f"Invalid python_dll_build variant {variant!r}; expected one of {VALID_VARIANTS}")
    if sys.platform != "win32" or sysconfig.get_platform() != "win-arm64":
        raise ValueError(f"python_dll_build={variant} requires Windows ARM64, not {sys.platform}/{sysconfig.get_platform()}")
    version = ".".join(map(str, sys.version_info[:3]))
    if version != PYTHON_VERSION:
        raise ValueError(f"python_dll_build={variant} requires Python {PYTHON_VERSION}, got {version}")
    if runtime_dir is not None:
        rt = Path(runtime_dir)
        if not (rt / "python.exe").is_file() or not (rt / "python313.dll").is_file():
            raise FileNotFoundError(f"Private Python {PYTHON_VERSION} runtime missing python.exe or python313.dll: {rt}")
    patch_hash = verify_patch_source() if variant in HYBRID_VARIANTS else ""
    return {
        "python_version": PYTHON_VERSION,
        "architecture": "win-arm64",
        "variant": variant,
        "src_sha256": PYTHON_SRC_SHA256,
        "patch_sha256": patch_hash,
    }


def find_vs():
    if not VSWHERE.is_file():
        raise FileNotFoundError(f"Visual Studio locator missing: {VSWHERE}")
    command = [str(VSWHERE), "-latest", "-products", "*",
               "-requires", "Microsoft.VisualStudio.Component.VC.Tools.ARM64",
               "-property", "installationPath"]
    output = subprocess.check_output(command, encoding="utf-8", errors="replace").strip()
    path = Path(output.splitlines()[0].strip()) if output else Path()
    if not output or not (path / "Common7" / "Tools" / "VsDevCmd.bat").is_file():
        raise FileNotFoundError("Visual Studio ARM64 C++ build tools were not found via vswhere")
    return path


def detect_platform_toolset(vs_root):
    vs_root = Path(vs_root)
    vc_root = vs_root / "MSBuild" / "Microsoft" / "VC"
    candidates = {}
    if vc_root.is_dir():
        patterns = (
            "v*/Platforms/ARM64/PlatformToolsets/v14*",
            "v*/PlatformToolsets/v14*",
        )
        for pattern in patterns:
            for entry in vc_root.glob(pattern):
                if not entry.is_dir():
                    continue
                match = _TOOLSET_RE.match(entry.name)
                if match:
                    name = entry.name.lower()
                    candidates[name] = int(match.group(1))
    if not candidates:
        raise FileNotFoundError(
            f"No ARM64 v14x MSBuild PlatformToolset found under {vc_root}"
        )
    if "v143" in candidates:
        return "v143"
    return max(candidates.items(), key=lambda item: item[1])[0]


def _is_arm64_pe(path):
    try:
        with Path(path).open("rb") as handle:
            dos = handle.read(64)
            if len(dos) < 64 or dos[:2] != b"MZ":
                return False
            pe_offset = int.from_bytes(dos[60:64], "little")
            handle.seek(pe_offset)
            pe_hdr = handle.read(6)
            if len(pe_hdr) < 6 or pe_hdr[:4] != b"PE\x00\x00":
                return False
            machine = int.from_bytes(pe_hdr[4:6], "little")
            return machine == 0xAA64
    except OSError:
        return False


def find_pgort140(vs_root, toolset):
    msvc_root = Path(vs_root) / "VC" / "Tools" / "MSVC"
    if not msvc_root.is_dir():
        raise FileNotFoundError(f"MSVC tools directory missing under {vs_root}")
    found = []
    for candidate in msvc_root.glob("*/bin/arm64/pgort140.dll"):
        if candidate.is_file() and "onecore" not in {p.lower() for p in candidate.parts} and _is_arm64_pe(candidate):
            found.append(("arm64", candidate.parents[2].name, candidate))
    for host in ("Hostarm64", "Hostx64", "Hostx86"):
        for candidate in msvc_root.glob(f"*/bin/{host}/arm64/pgort140.dll"):
            if candidate.is_file() and "onecore" not in {p.lower() for p in candidate.parts} and _is_arm64_pe(candidate):
                found.append((host, candidate.parents[3].name, candidate))
    if not found:
        raise FileNotFoundError(f"pgort140.dll for ARM64 not found under {msvc_root}")
    # Prefer matching MSVC major/minor family for v143 (14.3x/14.4x) vs v145 (14.5x), then Hostarm64/arm64, then highest version.
    def sort_key(item):
        host, ver, _ = item
        parts = tuple(int(p) for p in ver.split(".") if p.isdigit())
        minor = parts[1] if len(parts) > 1 else 0
        if toolset == "v143":
            family_match = 1 if (30 <= minor <= 49) else 0
        elif toolset == "v145":
            family_match = 1 if minor >= 50 else 0
        else:
            family_match = 0
        host_pref = 2 if host in ("Hostarm64", "arm64") else (1 if host == "Hostx64" else 0)
        return (family_match, host_pref, parts)
    found.sort(key=sort_key, reverse=True)
    return found[0][2]


def cache_key(variant, toolset, patch_hash):
    patch_tag = patch_hash[:8] if patch_hash else "00000000"
    return f"{PYTHON_VERSION}-{variant}-{toolset}-{patch_tag}"


def cached_metadata(directory, expected):
    dll = Path(directory) / "python313.dll"
    meta_path = Path(directory) / "metadata.json"
    if not dll.is_file() or not meta_path.is_file():
        return None
    try:
        metadata = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(metadata, dict):
        return None
    if any(metadata.get(key) != value for key, value in expected.items()):
        return None
    if expected["variant"] in PGO_VARIANTS:
        if not metadata.get("pgo_verified") or not metadata.get("pgu_header"):
            return None
        if not isinstance(metadata.get("pgc_count"), int) or metadata["pgc_count"] < 1:
            return None
    else:
        if metadata.get("pgo") is not False or metadata.get("ltcg") is not True or not metadata.get("ltcg_header"):
            return None
    if metadata.get("dll_sha256") != digest(dll):
        return None
    return metadata


@contextlib.contextmanager
def cache_lock(cache_root):
    import msvcrt
    cache_root = Path(cache_root)
    cache_root.mkdir(parents=True, exist_ok=True)
    lock_path = cache_root / ".py313-dll.lock"
    with lock_path.open("a+b") as handle:
        handle.seek(0)
        while True:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                break
            except OSError:
                time.sleep(0.25)
        try:
            yield
        finally:
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass


def validate_src_url(url):
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != "www.python.org" or parsed.port is not None:
        raise ValueError(f"Unexpected CPython source URL (must be https://www.python.org): {url}")
    if parsed.username or parsed.password:
        raise ValueError(f"Credentials not allowed in CPython source URL: {url}")
    return url


def ensure_source_tarball(cache_root, url=PYTHON_SRC_URL):
    validate_src_url(url)
    src_dir = Path(cache_root) / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    tarball = src_dir / f"Python-{PYTHON_VERSION}.tar.xz"
    if tarball.is_file():
        if digest(tarball) == PYTHON_SRC_SHA256:
            return tarball
        print(f"py313_dll_lab: cached source tarball digest mismatch; re-downloading {tarball}", flush=True)
        tarball.unlink(missing_ok=True)
    part = src_dir / f".Python-{PYTHON_VERSION}.tar.xz.{os.getpid()}.part"
    print(f"py313_dll_lab: downloading {url}", flush=True)
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "HOBL-py313-dll-lab"})
        with urllib.request.urlopen(request, timeout=180) as response, part.open("wb") as output:
            shutil.copyfileobj(response, output)
        actual = digest(part)
        if actual != PYTHON_SRC_SHA256:
            raise ValueError(f"Downloaded Python-{PYTHON_VERSION}.tar.xz SHA-256 mismatch: {actual} != {PYTHON_SRC_SHA256}")
        os.replace(part, tarball)
    finally:
        part.unlink(missing_ok=True)
    return tarball


def extract_source(tarball, dest):
    actual = digest(tarball)
    if actual != PYTHON_SRC_SHA256:
        raise ValueError(f"CPython source tarball SHA-256 mismatch: {actual} != {PYTHON_SRC_SHA256}")
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tarball, "r:xz") as archive:
        archive.extractall(dest, filter="data")
    extracted = dest / f"Python-{PYTHON_VERSION}"
    if not (extracted / "PCbuild" / "pythoncore.vcxproj").is_file():
        raise FileNotFoundError(f"Extracted CPython source missing PCbuild/pythoncore.vcxproj: {extracted}")
    return extracted


def ensure_zlib_external(cache_root, src_root):
    externals = Path(cache_root) / "src" / "externals"
    zlib_dir = externals / ZLIB_DIR_NAME
    if (zlib_dir / "zlib.h").is_file():
        return externals
    externals.mkdir(parents=True, exist_ok=True)
    if zlib_dir.exists():
        shutil.rmtree(zlib_dir)
    get_ext = Path(src_root) / "PCbuild" / "get_external.py"
    if not get_ext.is_file():
        raise FileNotFoundError(f"Missing CPython get_external.py: {get_ext}")
    print(f"py313_dll_lab: fetching {ZLIB_DIR_NAME} via PCbuild/get_external.py", flush=True)
    result = subprocess.run(
        [sys.executable, str(get_ext), "-O", "python", "-e", str(externals), ZLIB_DIR_NAME],
        capture_output=True, encoding="utf-8", errors="replace", timeout=300,
    )
    if result.returncode != 0 or not (zlib_dir / "zlib.h").is_file():
        raise RuntimeError(
            f"Failed to fetch {ZLIB_DIR_NAME} (rc={result.returncode}): "
            f"{(result.stdout + result.stderr).strip()[:4000]}"
        )
    return externals


def parse_unified_patch(patch_text):
    lines = patch_text.replace("\r\n", "\n").splitlines()
    files = []
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        if line.startswith("--- "):
            if idx + 1 >= len(lines) or not lines[idx + 1].startswith("+++ "):
                raise ValueError(f"Malformed patch header at line {idx + 1}")
            old_header = line[4:].split("\t", 1)[0].strip()
            new_header = lines[idx + 1][4:].split("\t", 1)[0].strip()
            rel = new_header[2:] if new_header.startswith("b/") else new_header
            if not rel or rel.startswith("/") or ".." in Path(rel).parts:
                raise ValueError(f"Unsafe target path in patch: {new_header!r}")
            idx += 2
            hunks = []
            while idx < len(lines) and lines[idx].startswith("@@ "):
                match = _HUNK_RE.match(lines[idx])
                if not match:
                    raise ValueError(f"Malformed hunk header at line {idx + 1}: {lines[idx]!r}")
                old_start = int(match.group(1))
                old_count = int(match.group(2)) if match.group(2) is not None else 1
                new_start = int(match.group(3))
                new_count = int(match.group(4)) if match.group(4) is not None else 1
                idx += 1
                body = []
                seen_old = 0
                seen_new = 0
                while idx < len(lines) and (seen_old < old_count or seen_new < new_count):
                    row = lines[idx]
                    if not row:
                        raise ValueError(f"Unexpected empty line inside hunk at line {idx + 1}")
                    tag = row[0]
                    text = row[1:]
                    if tag == " ":
                        seen_old += 1
                        seen_new += 1
                    elif tag == "-":
                        seen_old += 1
                    elif tag == "+":
                        seen_new += 1
                    else:
                        raise ValueError(f"Unexpected hunk line prefix {tag!r} at line {idx + 1}")
                    body.append((tag, text))
                    idx += 1
                if seen_old != old_count or seen_new != new_count:
                    raise ValueError(
                        f"Hunk line count mismatch in {rel}: old {seen_old}/{old_count}, new {seen_new}/{new_count}"
                    )
                hunks.append((old_start, old_count, new_start, new_count, body))
            if not hunks:
                raise ValueError(f"No hunks found for patched file {rel}")
            files.append((old_header, rel, hunks))
        else:
            idx += 1
    if not files:
        raise ValueError("Patch contains no file hunks")
    return files


def apply_unified_patch(src_root, patch_text):
    src_root = Path(src_root)
    parsed = parse_unified_patch(patch_text)
    pending_writes = []
    for _, rel, hunks in parsed:
        target = src_root / rel
        if not target.is_file():
            raise FileNotFoundError(f"Patch target missing: {target}")
        raw = target.read_bytes()
        newline = "\r\n" if b"\r\n" in raw else "\n"
        had_trailing_nl = raw.endswith(b"\n")
        orig_lines = raw.decode("utf-8").replace("\r\n", "\n").splitlines()
        out_lines = []
        cursor = 0
        for old_start, old_count, _, _, body in hunks:
            start_idx = old_start - 1
            if start_idx < cursor or start_idx > len(orig_lines):
                raise ValueError(f"Hunk out of bounds in {rel} at line {old_start}")
            out_lines.extend(orig_lines[cursor:start_idx])
            pos = start_idx
            for tag, text in body:
                if tag in (" ", "-"):
                    if pos >= len(orig_lines) or orig_lines[pos] != text:
                        actual = orig_lines[pos] if pos < len(orig_lines) else "<EOF>"
                        raise ValueError(
                            f"Patch hunk mismatch in {rel} line {pos + 1}: expected {text!r}, got {actual!r}"
                        )
                    if tag == " ":
                        out_lines.append(orig_lines[pos])
                    pos += 1
                elif tag == "+":
                    out_lines.append(text)
            if pos - start_idx != old_count:
                raise ValueError(f"Internal hunk length mismatch in {rel} at line {old_start}")
            cursor = pos
        out_lines.extend(orig_lines[cursor:])
        rendered = newline.join(out_lines) + (newline if had_trailing_nl else "")
        pending_writes.append((target, rendered.encode("utf-8")))
    for target, data in pending_writes:
        target.write_bytes(data)
    return [rel for _, rel, _ in parsed]


def _run_in_vs_env(vs_root, commands, cwd, env_extra=None, timeout=900, label="vs-cmd"):
    vsdevcmd = Path(vs_root) / "Common7" / "Tools" / "VsDevCmd.bat"
    with tempfile.NamedTemporaryFile("w", suffix=".cmd", encoding="ascii", delete=False, dir=str(cwd)) as script:
        script.write("@echo off\r\n")
        script.write(f'call "{vsdevcmd}" -no_logo -arch=arm64 -host_arch=arm64 || exit /b 1\r\n')
        for cmd in commands:
            script.write(f"{cmd} || exit /b 1\r\n")
        script_path = Path(script.name)
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    try:
        result = subprocess.run(
            [os.environ.get("ComSpec", "cmd.exe"), "/d", "/c", str(script_path)],
            cwd=str(cwd), env=env, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
    finally:
        script_path.unlink(missing_ok=True)
    if result.returncode != 0:
        tail = (result.stdout + "\n" + result.stderr)[-6000:]
        raise RuntimeError(f"{label} failed (rc={result.returncode}):\n{tail}")
    return result.stdout + "\n" + result.stderr


def verify_pgu_header(vs_root, dll_path, cwd):
    output = _run_in_vs_env(
        vs_root,
        [f'dumpbin /headers "{dll_path}"'],
        cwd=cwd, timeout=120, label="dumpbin /headers",
    )
    # MSVC PGUpdate emits "(PGU)" in the COFF group debug directory; PGInstrument emits PGI.
    if not re.search(r"\bPGU\b", output):
        raise RuntimeError(
            f"Built python313.dll does not show PGU header marker in dumpbin /headers: {dll_path}"
        )
    return True


def verify_ltcg_header(vs_root, dll_path, cwd):
    output = _run_in_vs_env(
        vs_root,
        [f'dumpbin /headers "{dll_path}"'],
        cwd=cwd, timeout=120, label="dumpbin /headers",
    )
    if not re.search(r"\bLTCG\b", output):
        raise RuntimeError(
            f"Built python313.dll does not show LTCG header marker in dumpbin /headers: {dll_path}"
        )
    return True


def pin_pyproject_pgd_paths(src_root):
    props_path = Path(src_root) / "PCbuild" / "pyproject.props"
    if not props_path.is_file():
        raise FileNotFoundError(f"Missing CPython PCbuild/pyproject.props: {props_path}")
    text = props_path.read_text(encoding="utf-8")
    replacements = (
        (
            ">/GENPROFILE %(AdditionalOptions)<",
            '>/GENPROFILE:PGD="$(OutDir)$(TargetName).pgd" %(AdditionalOptions)<',
        ),
        (
            ">/USEPROFILE %(AdditionalOptions)<",
            '>/USEPROFILE:PGD="$(OutDir)$(TargetName).pgd" %(AdditionalOptions)<',
        ),
    )
    for old, new in replacements:
        count = text.count(old)
        if count != 1:
            raise ValueError(
                f"Expected 1 occurrence of {old!r} in {props_path}, found {count}"
            )
        text = text.replace(old, new, 1)
    props_path.write_text(text, encoding="utf-8")
    return props_path


def verify_pgi_instrumented(vs_root, inst_dir, inst_dll, cwd, build_root=None, pgi_build_log=""):
    inst_dir = Path(inst_dir)
    inst_dll = Path(inst_dll)
    imports_out = _run_in_vs_env(
        vs_root,
        [f'dumpbin /imports "{inst_dll}"'],
        cwd=cwd, timeout=120, label="dumpbin /imports (PGInstrument)",
    )
    headers_out = _run_in_vs_env(
        vs_root,
        [f'dumpbin /headers "{inst_dll}"'],
        cwd=cwd, timeout=120, label="dumpbin /headers (PGInstrument)",
    )
    pgd_path = inst_dir / "python313.pgd"
    if not pgd_path.is_file() and build_root is not None:
        other_pgds = sorted(
            (p for p in Path(build_root).rglob("*.pgd") if p.is_file()),
            key=lambda p: (0 if p.name.lower() == "python313.pgd" else 1, str(p)),
        )
        if other_pgds:
            src_pgd = other_pgds[0]
            print(
                f"py313_dll_lab: found PGD outside inst_dir at {src_pgd}; copying to {pgd_path}",
                flush=True,
            )
            shutil.copy2(src_pgd, pgd_path)
    if not pgd_path.is_file():
        entries = sorted(p.name for p in inst_dir.iterdir()) if inst_dir.is_dir() else []
        imp_lines = [l.strip() for l in imports_out.splitlines() if re.search(r"pgort|python313|\.dll", l, re.IGNORECASE)]
        hdr_lines = [
            l.strip() for l in headers_out.splitlines()
            if re.search(r"\bPGI\b|\bPGU\b|\bPOGO\b|coffgrp|Debug Directories", l, re.IGNORECASE)
        ]
        log_tail = pgi_build_log[-2000:] if pgi_build_log else "<no build log>"
        raise FileNotFoundError(
            f"PGInstrument did not produce {pgd_path}; inst_dir contains: {entries}\n"
            f"dumpbin /imports: {imp_lines[:15]}\n"
            f"dumpbin /headers (debug): {hdr_lines[:15]}\n"
            f"PGInstrument build log tail:\n{log_tail}"
        )
    pgort_import = bool(re.search(r"pgort140", imports_out, re.IGNORECASE))
    pgi_header = bool(re.search(r"\bPGI\b", headers_out) or re.search(r"\bcoffgrp\b", headers_out, re.IGNORECASE))
    pgd_size = pgd_path.stat().st_size
    print(
        f"py313_dll_lab: verified PGInstrument output (pgd_size={pgd_size}, "
        f"pgort_import={pgort_import}, pgi_header={pgi_header})",
        flush=True,
    )
    if not (pgort_import or pgi_header):
        raise RuntimeError(
            f"Instrumented python313.dll lacks PGO instrumentation (pgort_import={pgort_import}, "
            f"pgi_header={pgi_header}): {inst_dll}"
        )
    return {
        "pgd_size": pgd_size,
        "pgort_import": pgort_import,
        "pgi_header": pgi_header,
        "imports_out": imports_out,
        "headers_out": headers_out,
    }


def _ignore_runtime_entries(directory, names):
    ignored = set()
    for name in names:
        lower = name.lower()
        if lower.endswith(".stock.bak") or lower.endswith(".swap.lock") or name == "__pycache__":
            ignored.add(name)
    return ignored


def stage_runtime_into_dir(runtime_dir, src_root, dest_dir):
    """Copy runtime files into inst_dir without overwriting PGInstrument outputs, and install full Lib/test."""
    runtime_dir = Path(runtime_dir)
    src_root = Path(src_root)
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    preserve_names = {"python313.dll", "python313.pgd"}
    preserve_suffixes = {".pdb", ".lib", ".exp", ".pgc", ".iobj", ".ipdb"}

    for entry in runtime_dir.iterdir():
        lower = entry.name.lower()
        if lower.endswith(".stock.bak") or lower.endswith(".swap.lock") or entry.name == "__pycache__":
            continue
        target = dest_dir / entry.name
        if entry.is_dir():
            if lower == "lib":
                def ignore_lib_test(directory, names):
                    ignored = _ignore_runtime_entries(directory, names)
                    if Path(directory).resolve() == entry.resolve() and "test" in names:
                        ignored.add("test")
                    return ignored
                shutil.copytree(entry, target, ignore=ignore_lib_test, dirs_exist_ok=True)
            else:
                shutil.copytree(entry, target, ignore=_ignore_runtime_entries, dirs_exist_ok=True)
        elif entry.is_file():
            if lower in preserve_names or entry.suffix.lower() in preserve_suffixes or target.exists():
                continue
            shutil.copy2(entry, target)

    src_test = src_root / "Lib" / "test"
    if not src_test.is_dir():
        raise FileNotFoundError(f"CPython source missing Lib/test: {src_test}")
    lib_test = dest_dir / "Lib" / "test"
    if lib_test.exists():
        shutil.rmtree(lib_test)
    lib_test.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src_test, lib_test)
    return dest_dir


def copy_temp_runtime(runtime_dir, src_root, dest_dir, include_test=False):
    runtime_dir = Path(runtime_dir)
    dest_dir = Path(dest_dir)
    shutil.copytree(runtime_dir, dest_dir, ignore=_ignore_runtime_entries)
    if include_test:
        src_test = Path(src_root) / "Lib" / "test"
        if not src_test.is_dir():
            raise FileNotFoundError(f"CPython source missing Lib/test: {src_test}")
        lib_test = dest_dir / "Lib" / "test"
        if lib_test.exists():
            shutil.rmtree(lib_test)
        shutil.copytree(src_test, lib_test)
    return dest_dir


def _find_pgc_files(build_root, inst_dir):
    found = {}
    for search_root, pattern in ((Path(inst_dir), "*.pgc"), (Path(build_root), "**/*.pgc")):
        if not search_root.is_dir():
            continue
        for pgc in search_root.glob(pattern):
            if pgc.is_file():
                found[str(pgc.resolve()).lower()] = pgc
    return sorted(found.values(), key=lambda p: str(p))


def _format_pgo_diagnostics(inst_dir, build_root, attempts, imports_out="", headers_out=""):
    inst_dir = Path(inst_dir)
    lines = [f"inst_dir={inst_dir}"]
    for label, rc, out, err in attempts:
        lines.append(f"[{label}] rc={rc}")
        if out.strip():
            lines.append(f"  stdout: {out.strip()[-1500:]}")
        if err.strip():
            lines.append(f"  stderr: {err.strip()[-1500:]}")
    if inst_dir.is_dir():
        files = sorted(
            f"{p.name} ({p.stat().st_size}B)" if p.is_file() else f"{p.name}/"
            for p in inst_dir.iterdir()
        )
        lines.append(f"inst_dir files: {', '.join(files[:80])}")
    if imports_out:
        imp_lines = [l.strip() for l in imports_out.splitlines() if re.search(r"pgort|python313", l, re.IGNORECASE)]
        lines.append(f"dumpbin /imports (pgort): {imp_lines[:12]}")
    if headers_out:
        hdr_lines = [
            l.strip() for l in headers_out.splitlines()
            if re.search(r"\bPGI\b|\bPGU\b|\bPOGO\b|coffgrp|Debug Directories", l, re.IGNORECASE)
        ]
        lines.append(f"dumpbin /headers (debug): {hdr_lines[:12]}")
    build_pgcs = [str(p) for p in _find_pgc_files(build_root, inst_dir)]
    temp_dir = Path(tempfile.gettempdir())
    temp_pgcs = [str(p) for p in temp_dir.glob("*.pgc") if p.is_file()] if temp_dir.is_dir() else []
    lines.append(f"build_root *.pgc: {build_pgcs}")
    lines.append(f"TEMP *.pgc: {temp_pgcs[:20]}")
    return "\n".join(lines)


def run_pgo_precheck(inst_dir, build_root, imports_out="", headers_out=""):
    inst_dir = Path(inst_dir)
    python_exe = inst_dir / "python.exe"
    base_env = {k: v for k, v in os.environ.items() if k.upper() != "VCPROFILE_PATH"}
    base_env["PYTHONUTF8"] = "1"
    base_env["PYTHONDONTWRITEBYTECODE"] = "1"
    cmd = [str(python_exe), "-I", "-c", "import sys; print('PGO_PRECHECK', sys.executable, sys.version)"]

    attempt_specs = (
        ("with VCPROFILE_PATH", {**base_env, "VCPROFILE_PATH": str(inst_dir)}),
        ("without VCPROFILE_PATH", dict(base_env)),
    )
    attempts = []
    for label, env in attempt_specs:
        res = subprocess.run(
            cmd, cwd=str(inst_dir), env=env,
            capture_output=True, encoding="utf-8", errors="replace", timeout=60,
        )
        attempts.append((label, res.returncode, res.stdout, res.stderr))
        pgcs = _find_pgc_files(build_root, inst_dir)
        if res.returncode == 0 and pgcs:
            print(
                f"py313_dll_lab: PGO precheck succeeded ({label}, pgc_count={len(pgcs)}): "
                f"{res.stdout.strip().splitlines()[-1] if res.stdout.strip() else ''}",
                flush=True,
            )
            for pgc in pgcs:
                pgc.unlink(missing_ok=True)
            return env
    diag = _format_pgo_diagnostics(inst_dir, build_root, attempts, imports_out=imports_out, headers_out=headers_out)
    raise RuntimeError(f"PGO precheck produced zero *.pgc files.\n{diag}")


def smoke_test_dll(temp_runtime, dll_path):
    shutil.copy2(dll_path, Path(temp_runtime) / "python313.dll")
    code = (
        "import ast, sys, tracemalloc, zlib; "
        "assert sys.version_info[:3] == (3, 13, 17), sys.version_info; "
        "tracemalloc.start(); "
        "tree = ast.parse('x = sum(i * i for i in range(100))\\n'); "
        "blob = zlib.compress(b'hobl-pgo-smoke' * 200); "
        "assert zlib.decompress(blob) == b'hobl-pgo-smoke' * 200; "
        "cur, peak = tracemalloc.get_traced_memory(); "
        "tracemalloc.stop(); "
        "assert peak > 0 and tree is not None; "
        "print(f'SMOKE_OK {sys.version_info[:3]} peak={peak}')"
    )
    result = subprocess.run(
        [str(Path(temp_runtime) / "python.exe"), "-I", "-B", "-c", code],
        capture_output=True, encoding="utf-8", errors="replace", timeout=60,
    )
    if result.returncode != 0 or "SMOKE_OK" not in result.stdout:
        raise RuntimeError(
            f"Built python313.dll smoke test failed (rc={result.returncode}): "
            f"{(result.stdout + result.stderr).strip()[:4000]}"
        )
    return result.stdout.strip()


def build_pgo_dll(variant, cache_root, runtime_dir, vs_root, toolset, src_tarball):
    started = time.perf_counter()
    # Keep MSBuild obj/.tlog paths comfortably under Windows 260-char MAX_PATH.
    if len(str(cache_root)) <= 80:
        build_root = Path(tempfile.mkdtemp(prefix=".b-", dir=str(cache_root)))
    else:
        build_root = Path(tempfile.mkdtemp(prefix="h313-"))
    try:
        src_root = extract_source(src_tarball, build_root)
        externals = ensure_zlib_external(cache_root, src_root)
        if variant in HYBRID_VARIANTS:
            patched = apply_unified_patch(src_root, patch_file().read_text(encoding="utf-8"))
            print(f"py313_dll_lab: applied {PATCH_FILENAME} to {', '.join(patched)}", flush=True)

        pcbuild = src_root / "PCbuild"
        externals_prop = str(externals).rstrip("\\/")
        py_for_build = sys.executable
        common_props = (
            f'/p:Platform=ARM64 /p:PlatformToolset={toolset} /p:KillPython=false /p:UseEnv=false '
            f'/p:PythonForBuild="{py_for_build}" /p:ExternalsDir="{externals_prop}" '
            f'/m /nologo /v:minimal'
        )

        if variant in LTCG_VARIANTS:
            print(f"py313_dll_lab: [1/2] building _freeze_module (toolset={toolset})", flush=True)
            _run_in_vs_env(
                vs_root,
                [f'msbuild "{pcbuild / "_freeze_module.vcxproj"}" /p:Configuration=Release {common_props}'],
                cwd=src_root, timeout=600, label="msbuild _freeze_module",
            )

            print(f"py313_dll_lab: [2/2] building pythoncore Release LTCG (variant={variant}, toolset={toolset})", flush=True)
            _run_in_vs_env(
                vs_root,
                [f'msbuild "{pcbuild / "pythoncore.vcxproj"}" /p:Configuration=Release {common_props}'],
                cwd=src_root, timeout=900, label="msbuild pythoncore Release",
            )

            final_dll = pcbuild / "arm64" / "python313.dll"
            if not final_dll.is_file():
                raise FileNotFoundError(f"Release LTCG build did not produce {final_dll}")

            ltcg_ok = verify_ltcg_header(vs_root, final_dll, cwd=build_root)
            temp_rt = copy_temp_runtime(runtime_dir, src_root, build_root / "temp_runtime", include_test=False)
            smoke_out = smoke_test_dll(temp_rt, final_dll)
            print(f"py313_dll_lab: Release LTCG DLL verified (LTCG={ltcg_ok}; {smoke_out})", flush=True)

            dll_bytes = final_dll.read_bytes()
            dll_sha256 = hashlib.sha256(dll_bytes).hexdigest()
            elapsed = round(time.perf_counter() - started, 3)
            return {
                "dll_bytes": dll_bytes,
                "dll_sha256": dll_sha256,
                "pgo": False,
                "ltcg": True,
                "pgo_verified": False,
                "pgc_count": 0,
                "pgu_header": False,
                "ltcg_header": bool(ltcg_ok),
                "build_seconds": elapsed,
            }

        print(f"py313_dll_lab: [1/4] building _freeze_module (toolset={toolset})", flush=True)
        _run_in_vs_env(
            vs_root,
            [f'msbuild "{pcbuild / "_freeze_module.vcxproj"}" /p:Configuration=Release {common_props}'],
            cwd=src_root, timeout=600, label="msbuild _freeze_module",
        )

        pin_pyproject_pgd_paths(src_root)
        print(f"py313_dll_lab: [2/4] building pythoncore PGInstrument (variant={variant}, toolset={toolset})", flush=True)
        pgi_build_log = _run_in_vs_env(
            vs_root,
            [f'msbuild "{pcbuild / "pythoncore.vcxproj"}" /p:Configuration=PGInstrument {common_props}'],
            cwd=src_root, timeout=900, label="msbuild pythoncore PGInstrument",
        )
        if re.search(r"\bLNK4256\b", pgi_build_log):
            suggested = "hybrid_ltcg" if variant == "hybrid_pgo" else "stock_ltcg"
            raise RuntimeError(
                f"PGInstrument hit LNK4256 (Profile Guided Optimization is not available in this "
                f"Visual Studio edition at {vs_root}, toolset={toolset}); refusing to mislabel LTCG as PGO. "
                f"Use python_dll_build={suggested} (or stock_ltcg/hybrid_ltcg) on this DUT."
            )

        inst_dir = pcbuild / "arm64" / "instrumented"
        inst_dll = inst_dir / "python313.dll"
        if not inst_dll.is_file():
            raise FileNotFoundError(f"PGInstrument did not produce {inst_dll}")
        pgi_info = verify_pgi_instrumented(
            vs_root, inst_dir, inst_dll, cwd=build_root,
            build_root=build_root, pgi_build_log=pgi_build_log,
        )

        print("py313_dll_lab: [3/4] staging PGO runtime directly into instrumented dir and profiling", flush=True)
        stage_runtime_into_dir(runtime_dir, src_root, inst_dir)
        pgort = find_pgort140(vs_root, toolset)
        shutil.copy2(pgort, inst_dir / "pgort140.dll")
        print(f"py313_dll_lab: staged {pgort} into {inst_dir}", flush=True)

        pgo_env = run_pgo_precheck(
            inst_dir, build_root,
            imports_out=pgi_info["imports_out"],
            headers_out=pgi_info["headers_out"],
        )

        pgo_res = subprocess.run(
            [str(inst_dir / "python.exe"), "-I", "-m", "test", "--pgo"],
            cwd=str(inst_dir), env=pgo_env,
            capture_output=True, encoding="utf-8", errors="replace", timeout=1200,
        )
        out_lines = [l.strip() for l in pgo_res.stdout.splitlines() if l.strip()]
        err_lines = [l.strip() for l in pgo_res.stderr.splitlines() if l.strip()]
        tail_lines = (out_lines + err_lines)[-3:]
        print(
            f"py313_dll_lab: test --pgo finished (rc={pgo_res.returncode}); tail: {' | '.join(tail_lines)}",
            flush=True,
        )
        if pgo_res.returncode != 0:
            raise RuntimeError(
                f"python -I -m test --pgo failed (rc={pgo_res.returncode}):\n"
                f"{(pgo_res.stdout + '\n' + pgo_res.stderr)[-4000:]}"
            )

        # Collect any *.pgc generated under build_root into inst_dir for CopyPGCFiles.
        for pgc in _find_pgc_files(build_root, inst_dir):
            target_pgc = inst_dir / pgc.name
            if pgc.resolve() != target_pgc.resolve() and not target_pgc.exists():
                shutil.copy2(pgc, target_pgc)
        pgc_files = sorted(inst_dir.glob("*.pgc"))
        if not pgc_files:
            diag = _format_pgo_diagnostics(
                inst_dir, build_root,
                [("test --pgo", pgo_res.returncode, pgo_res.stdout, pgo_res.stderr)],
                imports_out=pgi_info["imports_out"],
                headers_out=pgi_info["headers_out"],
            )
            raise RuntimeError(f"PGO profiling produced zero *.pgc files in {inst_dir}.\n{diag}")
        print(f"py313_dll_lab: collected {len(pgc_files)} PGO profile file(s) in {inst_dir}", flush=True)

        print(f"py313_dll_lab: [4/4] building pythoncore PGUpdate (variant={variant}, toolset={toolset})", flush=True)
        _run_in_vs_env(
            vs_root,
            [f'msbuild "{pcbuild / "pythoncore.vcxproj"}" /p:Configuration=PGUpdate {common_props}'],
            cwd=src_root, timeout=900, label="msbuild pythoncore PGUpdate",
        )

        final_dll = pcbuild / "arm64" / "python313.dll"
        if not final_dll.is_file():
            raise FileNotFoundError(f"PGUpdate did not produce {final_dll}")

        pgu_ok = verify_pgu_header(vs_root, final_dll, cwd=build_root)
        # Smoke test in a clean separate runtime (without pgort140.dll) to prove no PGO runtime dep.
        temp_rt = copy_temp_runtime(runtime_dir, src_root, build_root / "temp_runtime", include_test=False)
        (temp_rt / "pgort140.dll").unlink(missing_ok=True)
        smoke_out = smoke_test_dll(temp_rt, final_dll)
        print(f"py313_dll_lab: PGUpdate DLL verified (PGU={pgu_ok}; {smoke_out})", flush=True)

        dll_bytes = final_dll.read_bytes()
        dll_sha256 = hashlib.sha256(dll_bytes).hexdigest()
        elapsed = round(time.perf_counter() - started, 3)
        return {
            "dll_bytes": dll_bytes,
            "dll_sha256": dll_sha256,
            "pgo": True,
            "ltcg": False,
            "pgo_verified": True,
            "pgc_count": len(pgc_files),
            "pgu_header": bool(pgu_ok),
            "ltcg_header": False,
            "build_seconds": elapsed,
        }
    finally:
        shutil.rmtree(build_root, ignore_errors=True)


def prepare(variant, cache_root, runtime_dir, src_url=PYTHON_SRC_URL):
    base_expected = check_runtime(variant, runtime_dir)
    vs_root = find_vs()
    toolset = detect_platform_toolset(vs_root)
    expected = {**base_expected, "toolset": toolset}
    cache_root = Path(cache_root).resolve()
    key = cache_key(variant, toolset, expected["patch_sha256"])
    entry_dir = cache_root / key

    with cache_lock(cache_root):
        metadata = cached_metadata(entry_dir, expected)
        if metadata is not None:
            dll_path = entry_dir / "python313.dll"
            print(
                f"py313_dll_lab: verified cache hit {entry_dir} "
                f"(variant={variant}, toolset={toolset}, sha256={metadata['dll_sha256']})",
                flush=True,
            )
            return {
                "variant": variant,
                "dll_path": str(dll_path),
                "dll_sha256": metadata["dll_sha256"],
                "toolset": toolset,
                "vs_path": metadata.get("vs_path", str(vs_root)),
                "pgo": bool(metadata.get("pgo", variant in PGO_VARIANTS)),
                "ltcg": bool(metadata.get("ltcg", variant in LTCG_VARIANTS)),
                "pgc_count": metadata.get("pgc_count", 0),
                "pgu_header": bool(metadata.get("pgu_header", False)),
                "ltcg_header": bool(metadata.get("ltcg_header", False)),
                "cache_hit": True,
                "build_seconds": 0.0,
            }

        if entry_dir.exists():
            print(f"py313_dll_lab: invalidating incomplete/mismatched cache at {entry_dir}", flush=True)
            shutil.rmtree(entry_dir)

        tarball = ensure_source_tarball(cache_root, url=src_url)
        built = build_pgo_dll(
            variant, cache_root, runtime_dir, vs_root, toolset, tarball
        )

        staging = Path(tempfile.mkdtemp(prefix=f".stage-{key}-", dir=str(cache_root)))
        try:
            staged_dll = staging / "python313.dll"
            staged_dll.write_bytes(built["dll_bytes"])
            metadata = {
                **expected,
                "vs_path": str(vs_root),
                "dll_sha256": built["dll_sha256"],
                "pgo": built["pgo"],
                "ltcg": built["ltcg"],
                "pgo_verified": built["pgo_verified"],
                "pgc_count": built["pgc_count"],
                "pgu_header": built["pgu_header"],
                "ltcg_header": built["ltcg_header"],
                "build_seconds": built["build_seconds"],
            }
            (staging / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
            os.replace(staging, entry_dir)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise

        dll_path = entry_dir / "python313.dll"
        print(
            f"py313_dll_lab: cached {dll_path} in {built['build_seconds']:.1f}s "
            f"(variant={variant}, toolset={toolset}, pgo={built['pgo']}, ltcg={built['ltcg']}, "
            f"pgc_count={built['pgc_count']}, sha256={built['dll_sha256']})",
            flush=True,
        )
        return {
            "variant": variant,
            "dll_path": str(dll_path),
            "dll_sha256": built["dll_sha256"],
            "toolset": toolset,
            "vs_path": str(vs_root),
            "pgo": built["pgo"],
            "ltcg": built["ltcg"],
            "pgc_count": built["pgc_count"],
            "pgu_header": built["pgu_header"],
            "ltcg_header": built["ltcg_header"],
            "cache_hit": False,
            "build_seconds": built["build_seconds"],
        }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build/cache Windows ARM64 MSVC PGO python313.dll.")
    sub = parser.add_subparsers(dest="command", required=True)
    prep = sub.add_parser("prepare")
    prep.add_argument("--variant", required=True, choices=VALID_VARIANTS)
    prep.add_argument("--cache", required=True)
    prep.add_argument("--runtime", required=True)
    prep.add_argument("--src-url", default=PYTHON_SRC_URL)
    prep.add_argument("--json-out", default="")
    args = parser.parse_args(argv)
    if args.command == "prepare":
        info = prepare(args.variant, args.cache, args.runtime, src_url=args.src_url)
        if args.json_out:
            out = Path(args.json_out)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(info, indent=2), encoding="utf-8")
        else:
            print(json.dumps(info))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
