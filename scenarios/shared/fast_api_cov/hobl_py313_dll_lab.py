# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Source-only Windows ARM64 Clang-CL 23 PGO+LTO builder and cache for CPython 3.13.17 python313.dll."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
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
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parent
PYTHON_VERSION = "3.13.17"
PYTHON_SRC_URL = "https://www.python.org/ftp/python/3.13.17/Python-3.13.17.tar.xz"
PYTHON_SRC_SHA256 = "6020bd10aff3bf4821be16f088ebb1591beb7b811dcd8fab1da8f7c22a7b27e7"
PATCH_FILENAME = "cpython-313-win-hybrid-mimalloc-raw.patch"
PATCH_SHA256 = "3d5cd8dfd7c7ed39ad30d5a1a208a842576ae91cd38ff8c1f519310daced2858"
ZLIB_DIR_NAME = "zlib-1.3.1"
ZLIB_NG_VERSION = "2.3.3"
ZLIB_NG_URL = "https://github.com/zlib-ng/zlib-ng/releases/download/2.3.3/zlib-ng-win-arm64-compat.zip"
ZLIB_NG_SHA256 = "8e844859591d27fd1d7ddf6c20ea8eadfc41c48f5abde0de9480d87cc852a859"
ZLIB_NG_DIR_NAME = "zlib-ng-2.3.3-arm64-compat"
NG_CACHE_TAG = "ng2"
NG_VP_COUNTERS_PER_SITE = 8
LLVM_VERSION = "23.1.7"
LLVM_TOOLSET = "clang23"
LLVM_MSI_URL = "https://github.com/llvm/llvm-project/releases/download/llvmorg-23.1.7/LLVM-23.1.7-woa64.msi"
LLVM_MSI_SHA256 = "27bc304f1e9244c48c057f97170a7414e6b620bd5d7b9cdcfb137836d554f325"
LLVM_ALLOWED_REDIRECT_HOSTS = frozenset({
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
})
CLANG_PGO_VARIANTS = ("clang_pgo", "clang_hybrid_pgo", "clang_hybrid_pgo_ng")
HYBRID_VARIANTS = ("clang_hybrid_pgo", "clang_hybrid_pgo_ng")
NG_VARIANTS = ("clang_hybrid_pgo_ng",)
VALID_VARIANTS = CLANG_PGO_VARIANTS
VSWHERE = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_TOOLSET_RE = re.compile(r"^v14(\d+)$", re.IGNORECASE)
_MSBUILD_NS = {"ms": "http://schemas.microsoft.com/developer/msbuild/2003"}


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


def cache_key(variant, toolset, patch_hash):
    patch_tag = patch_hash[:8] if patch_hash else "00000000"
    if variant in NG_VARIANTS:
        return f"{PYTHON_VERSION}-{variant}-{NG_CACHE_TAG}-{toolset}-{patch_tag}"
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
    if (metadata.get("pgo") is not True or metadata.get("lto") is not True
            or metadata.get("computed_gotos") is not True or metadata.get("lse") is not True):
        return None
    if metadata.get("llvm_version") != LLVM_VERSION:
        return None
    if not isinstance(metadata.get("profraw_count"), int) or metadata["profraw_count"] < 1:
        return None
    if expected.get("variant") in NG_VARIANTS:
        if (metadata.get("zlib_impl") != f"zlib-ng-{ZLIB_NG_VERSION}"
                or metadata.get("zlib_ng_sha256") != ZLIB_NG_SHA256
                or metadata.get("ng_cache_tag") != NG_CACHE_TAG
                or not isinstance(metadata.get("vp_counters"), int)
                or not isinstance(metadata.get("arch_flag"), str) or not metadata["arch_flag"]
                or not isinstance(metadata.get("opt_flag"), str) or not metadata["opt_flag"]):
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


def validate_llvm_url(url, allow_redirect_hosts=False):
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.port is not None:
        raise ValueError(f"Unexpected LLVM release URL (must be https without custom port): {url}")
    if parsed.username or parsed.password:
        raise ValueError(f"Credentials not allowed in LLVM release URL: {url}")
    host = (parsed.hostname or "").lower()
    if not allow_redirect_hosts:
        if host != "github.com" or not parsed.path.startswith("/llvm/llvm-project/releases/download/"):
            raise ValueError(
                f"Unexpected LLVM release URL (must be https://github.com/llvm/llvm-project/releases/download/...): {url}"
            )
    elif host not in LLVM_ALLOWED_REDIRECT_HOSTS:
        raise ValueError(f"Unapproved LLVM download redirect host {host!r}: {url}")
    return url


class _ApprovedLlvmRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        validate_llvm_url(resolved, allow_redirect_hosts=True)
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def validate_zlib_ng_url(url, allow_redirect_hosts=False):
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.port is not None:
        raise ValueError(f"Unexpected zlib-ng release URL (must be https without custom port): {url}")
    if parsed.username or parsed.password:
        raise ValueError(f"Credentials not allowed in zlib-ng release URL: {url}")
    host = (parsed.hostname or "").lower()
    if not allow_redirect_hosts:
        if host != "github.com" or not parsed.path.startswith("/zlib-ng/zlib-ng/releases/download/"):
            raise ValueError(
                f"Unexpected zlib-ng release URL (must be https://github.com/zlib-ng/zlib-ng/releases/download/...): {url}"
            )
    elif host not in LLVM_ALLOWED_REDIRECT_HOSTS:
        raise ValueError(f"Unapproved zlib-ng download redirect host {host!r}: {url}")
    return url


class _ApprovedZlibNgRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        validate_zlib_ng_url(resolved, allow_redirect_hosts=True)
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def _verify_zlib_ng_dir(zlib_ng_dir):
    zlib_ng_dir = Path(zlib_ng_dir)
    meta_path = zlib_ng_dir / "metadata.json"
    inc_dir = zlib_ng_dir / "include"
    static_lib = zlib_ng_dir / "lib" / "zlibstatic.lib"
    if not (meta_path.is_file() and static_lib.is_file()
            and (inc_dir / "zlib.h").is_file()
            and (inc_dir / "zconf.h").is_file()
            and (inc_dir / "zlib_name_mangling.h").is_file()):
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(meta, dict):
        return None
    if (meta.get("zlib_ng_version") != ZLIB_NG_VERSION
            or meta.get("zip_sha256") != ZLIB_NG_SHA256
            or meta.get("lib_sha256") != digest(static_lib)):
        return None
    return {
        "root": zlib_ng_dir,
        "include_dir": inc_dir,
        "static_lib": static_lib,
        "version": ZLIB_NG_VERSION,
        "lib_sha256": meta["lib_sha256"],
    }


def ensure_zlib_ng(cache_root, url=ZLIB_NG_URL):
    import zipfile
    validate_zlib_ng_url(url, allow_redirect_hosts=False)
    src_dir = Path(cache_root) / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    target_dir = src_dir / ZLIB_NG_DIR_NAME
    verified = _verify_zlib_ng_dir(target_dir)
    if verified is not None:
        print(f"py313_dll_lab: verified cached zlib-ng {ZLIB_NG_VERSION} at {target_dir}", flush=True)
        return verified
    if target_dir.exists():
        print(f"py313_dll_lab: removing incomplete zlib-ng cache at {target_dir}", flush=True)
        shutil.rmtree(target_dir)

    zip_path = src_dir / f".zlib-ng-{ZLIB_NG_VERSION}.{os.getpid()}.zip"
    staging_dir = Path(tempfile.mkdtemp(prefix=f".zlib-ng-stage-{ZLIB_NG_VERSION}-", dir=str(src_dir)))
    try:
        print(f"py313_dll_lab: downloading zlib-ng {ZLIB_NG_VERSION} ARM64 compat from {url}", flush=True)
        opener = urllib.request.build_opener(_ApprovedZlibNgRedirectHandler())
        request = urllib.request.Request(url, headers={"User-Agent": "HOBL-py313-dll-lab"})
        with opener.open(request, timeout=180) as response, zip_path.open("wb") as output:
            shutil.copyfileobj(response, output, length=262144)
        actual = digest(zip_path)
        if actual != ZLIB_NG_SHA256:
            raise ValueError(
                f"Downloaded zlib-ng-win-arm64-compat.zip SHA-256 mismatch: {actual} != {ZLIB_NG_SHA256}"
            )
        inc_dst = staging_dir / "include"
        lib_dst = staging_dir / "lib"
        inc_dst.mkdir(parents=True, exist_ok=True)
        lib_dst.mkdir(parents=True, exist_ok=True)
        wanted = {
            "include/zlib.h": inc_dst / "zlib.h",
            "include/zconf.h": inc_dst / "zconf.h",
            "include/zlib_name_mangling.h": inc_dst / "zlib_name_mangling.h",
            "lib/zlibstatic.lib": lib_dst / "zlibstatic.lib",
        }
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = {name.lstrip("./"): name for name in zf.namelist()}
            for rel, dst in wanted.items():
                if rel not in names:
                    raise FileNotFoundError(f"zlib-ng archive missing expected entry {rel!r}")
                dst.write_bytes(zf.read(names[rel]))
        lib_sha = digest(lib_dst / "zlibstatic.lib")
        (staging_dir / "metadata.json").write_text(
            json.dumps({
                "zlib_ng_version": ZLIB_NG_VERSION,
                "zip_sha256": ZLIB_NG_SHA256,
                "lib_sha256": lib_sha,
            }, indent=2),
            encoding="utf-8",
        )
        os.replace(staging_dir, target_dir)
    except Exception:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise
    finally:
        zip_path.unlink(missing_ok=True)

    verified = _verify_zlib_ng_dir(target_dir)
    if verified is None:
        raise RuntimeError(f"Staged zlib-ng {ZLIB_NG_VERSION} failed verification at {target_dir}")
    print(f"py313_dll_lab: staged zlib-ng {ZLIB_NG_VERSION} ARM64 compat at {target_dir}", flush=True)
    return verified


def _verify_llvm_dir(llvm_dir):
    llvm_dir = Path(llvm_dir)
    meta_path = llvm_dir / "metadata.json"
    if not meta_path.is_file():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(meta, dict):
        return None
    if meta.get("llvm_version") != LLVM_VERSION or meta.get("msi_sha256") != LLVM_MSI_SHA256:
        return None
    clang_cl = llvm_dir / "bin" / "clang-cl.exe"
    lld_link = llvm_dir / "bin" / "lld-link.exe"
    llvm_profdata = llvm_dir / "bin" / "llvm-profdata.exe"
    if not (clang_cl.is_file() and lld_link.is_file() and llvm_profdata.is_file()):
        return None
    prof_libs = sorted(llvm_dir.glob("lib/clang/*/lib/windows/clang_rt.profile-aarch64.lib"))
    clang_incs = sorted(p for p in llvm_dir.glob("lib/clang/*/include") if p.is_dir())
    if not prof_libs or not clang_incs:
        return None
    return {
        "root": llvm_dir,
        "clang_cl": clang_cl,
        "lld_link": lld_link,
        "llvm_profdata": llvm_profdata,
        "profile_lib": prof_libs[-1],
        "clang_include": clang_incs[-1],
    }


def ensure_llvm_toolchain(cache_root, url=LLVM_MSI_URL):
    validate_llvm_url(url, allow_redirect_hosts=False)
    cache_root = Path(cache_root)
    llvm_dir = cache_root / f"llvm-{LLVM_VERSION}"
    verified = _verify_llvm_dir(llvm_dir)
    if verified is not None:
        print(f"py313_dll_lab: verified cached LLVM {LLVM_VERSION} toolchain at {llvm_dir}", flush=True)
        return verified

    if llvm_dir.exists():
        print(f"py313_dll_lab: removing incomplete LLVM cache at {llvm_dir}", flush=True)
        shutil.rmtree(llvm_dir)

    msi_path = cache_root / f".LLVM-{LLVM_VERSION}-woa64.{os.getpid()}.msi"
    extract_dir = Path(tempfile.mkdtemp(prefix=f".llvm-ext-{LLVM_VERSION}-", dir=str(cache_root)))
    staging_dir = Path(tempfile.mkdtemp(prefix=f".llvm-stage-{LLVM_VERSION}-", dir=str(cache_root)))
    try:
        print(f"py313_dll_lab: downloading LLVM {LLVM_VERSION} ARM64 MSI from {url}", flush=True)
        opener = urllib.request.build_opener(_ApprovedLlvmRedirectHandler())
        request = urllib.request.Request(url, headers={"User-Agent": "HOBL-py313-dll-lab"})
        with opener.open(request, timeout=300) as response, msi_path.open("wb") as output:
            shutil.copyfileobj(response, output, length=1024 * 1024)
        actual = digest(msi_path)
        if actual != LLVM_MSI_SHA256:
            raise ValueError(
                f"Downloaded LLVM-{LLVM_VERSION}-woa64.msi SHA-256 mismatch: {actual} != {LLVM_MSI_SHA256}"
            )
        print(f"py313_dll_lab: verified LLVM MSI SHA-256 ({actual}); extracting non-admin via msiexec /a", flush=True)
        res = subprocess.run(
            ["msiexec.exe", "/a", str(msi_path), "/qn", f"TARGETDIR={extract_dir}"],
            capture_output=True, encoding="utf-8", errors="replace", timeout=600,
        )
        if res.returncode != 0:
            raise RuntimeError(
                f"msiexec /a failed for LLVM {LLVM_VERSION} (rc={res.returncode}): "
                f"{(res.stdout + res.stderr).strip()[:2000]}"
            )
        # Immediately remove the ~550 MB MSI installer once extracted.
        msi_path.unlink(missing_ok=True)

        clang_hits = list(extract_dir.rglob("bin/clang-cl.exe"))
        if not clang_hits:
            raise FileNotFoundError(f"Extracted LLVM {LLVM_VERSION} MSI missing bin/clang-cl.exe under {extract_dir}")
        extracted_root = clang_hits[0].parents[1]
        src_bin = extracted_root / "bin"
        dst_bin = staging_dir / "bin"
        dst_bin.mkdir(parents=True, exist_ok=True)
        for tool_name in ("clang-cl.exe", "lld-link.exe", "llvm-profdata.exe", "llvm-rc.exe"):
            src_tool = src_bin / tool_name
            if src_tool.is_file():
                shutil.copy2(src_tool, dst_bin / tool_name)
        src_clang_lib = extracted_root / "lib" / "clang"
        if not src_clang_lib.is_dir():
            raise FileNotFoundError(f"Extracted LLVM {LLVM_VERSION} missing lib/clang under {extracted_root}")
        shutil.copytree(src_clang_lib, staging_dir / "lib" / "clang")
        (staging_dir / "metadata.json").write_text(
            json.dumps({"llvm_version": LLVM_VERSION, "msi_sha256": LLVM_MSI_SHA256}, indent=2),
            encoding="utf-8",
        )
        os.replace(staging_dir, llvm_dir)
    except Exception:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise
    finally:
        msi_path.unlink(missing_ok=True)
        shutil.rmtree(extract_dir, ignore_errors=True)

    verified = _verify_llvm_dir(llvm_dir)
    if verified is None:
        raise RuntimeError(f"Extracted LLVM {LLVM_VERSION} toolchain failed verification at {llvm_dir}")
    print(f"py313_dll_lab: staged private LLVM {LLVM_VERSION} toolchain at {llvm_dir}", flush=True)
    return verified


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


def verify_no_unexpected_dependents(vs_root, dll_path, cwd):
    output = _run_in_vs_env(
        vs_root,
        [f'dumpbin /dependents "{dll_path}"'],
        cwd=cwd, timeout=120, label="dumpbin /dependents",
    )
    dependents = []
    in_section = False
    for line in output.splitlines():
        stripped = line.strip()
        if "Image has the following dependencies:" in stripped:
            in_section = True
            continue
        if in_section:
            if not stripped:
                if dependents:
                    break
                continue
            if stripped.lower().startswith("summary"):
                break
            dependents.append(stripped)
    bad = [d for d in dependents if re.search(r"clang_rt|llvm|pgort|zlib", d, re.IGNORECASE)]
    if bad:
        raise RuntimeError(
            f"Built python313.dll has unexpected runtime/profiler DLL dependencies {bad} (all: {dependents})"
        )
    return dependents


def capture_vs_env(vs_root, cwd):
    output = _run_in_vs_env(vs_root, ["set"], cwd=cwd, timeout=120, label="capture VsDevCmd env")
    env = {}
    for line in output.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key and not key.startswith("="):
            env[key] = value
    if not any(k.upper() == "INCLUDE" for k in env) or not any(k.upper() == "LIB" for k in env):
        raise RuntimeError(f"VsDevCmd environment missing INCLUDE or LIB under {vs_root}")
    return env


def compute_field3_value(src_root):
    patchlevel = (Path(src_root) / "Include" / "patchlevel.h").read_text(encoding="utf-8")
    micro = int(re.search(r"define\s+PY_MICRO_VERSION\s+(\d+)", patchlevel).group(1))
    level_name = re.search(r"define\s+PY_RELEASE_LEVEL\s+PY_RELEASE_LEVEL_(\w+)", patchlevel).group(1)
    serial = int(re.search(r"define\s+PY_RELEASE_SERIAL\s+(\d+)", patchlevel).group(1))
    level_map = {"ALPHA": 10, "BETA": 11, "GAMMA": 12, "FINAL": 15}
    return micro * 1000 + level_map[level_name] * 10 + serial


def parse_pythoncore_sources(src_root, externals, zlib_ng_include=None):
    src_root = Path(src_root)
    pcbuild = src_root / "PCbuild"
    vcxproj = pcbuild / "pythoncore.vcxproj"
    if not vcxproj.is_file():
        raise FileNotFoundError(f"Missing CPython PCbuild/pythoncore.vcxproj: {vcxproj}")
    zlib_dir = (Path(externals) / ZLIB_DIR_NAME).resolve()
    zlib_dir_str = str(zlib_dir)
    zlib_inc_str = str(Path(zlib_ng_include).resolve()) if zlib_ng_include is not None else zlib_dir_str
    frozen_dir = str(pcbuild / "obj" / "313_frozen") + "\\"

    def expand_vars(text, for_include=False):
        return (
            text.replace("$(zlibDir)", zlib_inc_str if for_include else zlib_dir_str)
            .replace("$(GeneratedFrozenModulesDir)", frozen_dir)
            .replace("$(PyVPath)", r"..\\..")
            .replace("$(PyDebugExt)", "")
        )

    tree = ET.parse(vcxproj)
    root = tree.getroot()
    sources = []
    for group in root.findall("ms:ItemGroup", _MSBUILD_NS):
        cond = (group.attrib.get("Condition") or "").strip()
        if cond and cond != "$(IncludeExternals)":
            continue
        for item in group.findall("ms:ClCompile", _MSBUILD_NS):
            excl = item.find("ms:ExcludedFromBuild", _MSBUILD_NS)
            if excl is not None and (excl.text or "").strip().lower() == "true":
                continue
            inc = item.attrib.get("Include", "").strip()
            if not inc:
                continue
            expanded = expand_vars(inc, for_include=False)
            src_path = Path(expanded)
            if not src_path.is_absolute():
                src_path = (pcbuild / src_path).resolve()
            else:
                src_path = src_path.resolve()
            if zlib_ng_include is not None and (src_path == zlib_dir or zlib_dir in src_path.parents):
                continue
            if not src_path.is_file():
                raise FileNotFoundError(f"pythoncore.vcxproj ClCompile source missing: {src_path} (from {inc!r})")
            defines = []
            defs_el = item.find("ms:PreprocessorDefinitions", _MSBUILD_NS)
            if defs_el is not None and defs_el.text:
                for token in expand_vars(defs_el.text, for_include=False).split(";"):
                    token = token.strip()
                    if token and not token.startswith("%("):
                        defines.append(token)
            if src_path.stem.lower() == "getbuildinfo":
                defines.extend(['GITVERSION=""', 'GITTAG=""', 'GITBRANCH=""'])
            includes = []
            incs_el = item.find("ms:AdditionalIncludeDirectories", _MSBUILD_NS)
            if incs_el is not None and incs_el.text:
                for token in expand_vars(incs_el.text, for_include=True).split(";"):
                    token = token.strip()
                    if token and not token.startswith("%("):
                        inc_path = Path(token)
                        if not inc_path.is_absolute():
                            inc_path = (pcbuild / inc_path).resolve()
                        includes.append(inc_path)
            sources.append({"source": src_path, "defines": defines, "includes": includes})
    min_expected = 165 if zlib_ng_include is not None else 180
    if len(sources) < min_expected:
        raise ValueError(f"Parsed unexpectedly few ClCompile entries from {vcxproj}: {len(sources)}")
    return sources


def probe_clang_ng_flags(clang_cl, vs_env, work_dir):
    work_dir = Path(work_dir)
    probe_c = work_dir / "_hobl_isa_probe.c"
    probe_obj = work_dir / "_hobl_isa_probe.obj"
    probe_c.write_text("int hobl_probe(int x) { return x * 3 + 1; }\n", encoding="utf-8")

    def try_flags(extra):
        probe_obj.unlink(missing_ok=True)
        cmd = [
            str(clang_cl), "--target=aarch64-pc-windows-msvc",
            "/nologo", "/c", "/DNDEBUG", "/MD", *extra,
            f"/Fo{probe_obj}", str(probe_c),
        ]
        res = subprocess.run(cmd, env=vs_env, capture_output=True, encoding="utf-8", errors="replace", timeout=60)
        return res.returncode == 0 and probe_obj.is_file()

    arch_flag = "-march=armv8.2-a+lse"
    for cand in ("-mcpu=native", "-march=armv8.4-a+lse+crc+dotprod+rcpc+crypto", "-march=armv8.2-a+lse"):
        if try_flags(["/O2", cand]):
            arch_flag = cand
            break

    opt_flag = "/O2"
    for cand in ("/clang:-O3", "/O2"):
        if try_flags([cand, arch_flag]):
            opt_flag = cand
            break

    omit_fp = "-fomit-frame-pointer" if try_flags([opt_flag, arch_flag, "-fomit-frame-pointer"]) else ""
    vp_flags = (
        ["-mllvm", f"-vp-counters-per-site={NG_VP_COUNTERS_PER_SITE}"]
        if try_flags([opt_flag, arch_flag, f"-fprofile-generate={work_dir}", "-mllvm", f"-vp-counters-per-site={NG_VP_COUNTERS_PER_SITE}"])
        else []
    )
    probe_c.unlink(missing_ok=True)
    probe_obj.unlink(missing_ok=True)
    return arch_flag, opt_flag, omit_fp, vp_flags


_NG_PGO_TRAIN_SCRIPT = r'''
import ast, asyncio, dataclasses, inspect, io, json, pathlib, re, sqlite3, sys, time, typing, zlib
try:
    import _tokenize
except ImportError:
    _tokenize = None

t0 = time.perf_counter()
deadline = t0 + 25.0

# 1. ast.parse + compile + _tokenize.TokenizerIter on stdlib modules
lib_dir = pathlib.Path(ast.__file__).resolve().parent
py_files = [p for p in sorted(lib_dir.glob("*.py"))[:35] if p.stat().st_size < 120_000]
sources = [(p.name, p.read_text(encoding="utf-8", errors="ignore")) for p in py_files]
for name, src in sources:
    tree = ast.parse(src, filename=name)
    compile(tree, name, "exec", dont_inherit=True)
    if _tokenize is not None:
        for _ in _tokenize.TokenizerIter(io.StringIO(src).readline, extra_tokens=False):
            pass

# 2. json + re + zlib (level=6, level=9, crc32, adler32)
payload = {
    "items": [
        {"id": i, "name": f"item_{i:04d}", "tags": ["fast", "api", "arm64", str(i % 7)], "nested": {"ok": i % 2 == 0, "v": i * 1.25}}
        for i in range(400)
    ]
}
jtext = json.dumps(payload)
jbytes = jtext.encode("utf-8") * 4
pat = re.compile(r'"name":\s*"(item_\d+)"|(?:#\s*pragma[:\s]*no\s*cover)', re.MULTILINE)
for _ in range(12):
    obj = json.loads(jtext)
    _ = json.dumps(obj)
    _ = sum(1 for _ in pat.finditer(jtext))
    c6 = zlib.compress(jbytes, level=6)
    assert zlib.decompress(c6) == jbytes
    c9 = zlib.compress(jbytes, level=9)
    assert zlib.decompress(c9) == jbytes
    _ = zlib.crc32(jbytes)
    _ = zlib.adler32(jbytes)

# 3. sqlite3 transactions & indexed lookups
conn = sqlite3.connect(":memory:")
conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, k TEXT, v BLOB)")
conn.execute("CREATE INDEX idx_k ON t(k)")
rows = [(i, f"key_{i % 64}", b"\xff\x01\x02" * 8) for i in range(3000)]
with conn:
    conn.executemany("INSERT INTO t VALUES (?, ?, ?)", rows)
for i in range(64):
    cur = conn.execute("SELECT id, v FROM t WHERE k = ?", (f"key_{i}",))
    assert len(cur.fetchall()) > 0
conn.close()

# 4. asyncio ProactorEventLoop tasks & queues
async def _async_work():
    q = asyncio.Queue()
    async def producer():
        for i in range(400):
            await q.put(i)
            if i % 8 == 0:
                await asyncio.sleep(0)
        await q.put(None)
    async def consumer():
        acc = 0
        while True:
            v = await q.get()
            if v is None:
                return acc
            acc += v
    _, total = await asyncio.gather(producer(), consumer())
    assert total == 400 * 399 // 2

for _ in range(8):
    asyncio.run(_async_work())

# 5. inspect + typing + dataclasses
@dataclasses.dataclass
class _Rec:
    x: int
    y: typing.List[str]
    z: typing.Optional[typing.Dict[str, int]] = None

def _typed_fn(a: int, b: typing.Sequence[_Rec], c: typing.Optional[str] = None) -> typing.Tuple[int, str]:
    return (a + len(b), c or "")

for _ in range(300):
    _ = inspect.signature(_typed_fn)
    _ = typing.get_type_hints(_typed_fn)
    _ = dataclasses.fields(_Rec)
    _ = dataclasses.asdict(_Rec(1, ["a", "b"], {"k": 2}))

# 6. sys.monitoring LINE events
def _mon_target(n):
    s = 0
    for i in range(n):
        s += (i * 3) ^ (i >> 1)
    return s

tool_id = 4
hits = 0
def _on_line(code, line):
    global hits
    hits += 1
    return sys.monitoring.DISABLE

sys.monitoring.use_tool_id(tool_id, "hobl_pgo_train")
try:
    sys.monitoring.register_callback(tool_id, sys.monitoring.events.LINE, _on_line)
    sys.monitoring.set_events(tool_id, sys.monitoring.events.LINE)
    for _ in range(40):
        _mon_target(200)
        sys.monitoring.restart_events()
finally:
    sys.monitoring.set_events(tool_id, 0)
    sys.monitoring.register_callback(tool_id, sys.monitoring.events.LINE, None)
    sys.monitoring.free_tool_id(tool_id)

# Run 150 balanced rounds (~3.5s on N1X) so PGO hot-path counters are well-weighted
rounds = 0
while time.perf_counter() < deadline and rounds < 150:
    for name, src in sources[:8]:
        tree = ast.parse(src, filename=name)
        compile(tree, name, "exec", dont_inherit=True)
    c6 = zlib.compress(jbytes, level=6)
    zlib.decompress(c6)
    json.loads(jtext)
    rounds += 1

print(f"NG_PGO_TRAIN_OK elapsed={time.perf_counter()-t0:.2f}s hits={hits} rounds={rounds}")
'''


def _compile_clang_sources(clang_cl, sources, common_args, obj_dir, vs_env, stage_label):
    obj_dir = Path(obj_dir)
    obj_dir.mkdir(parents=True, exist_ok=True)
    jobs = []
    for idx, entry in enumerate(sources):
        src = entry["source"]
        obj = obj_dir / f"{idx:03d}_{src.stem}.obj"
        cmd = [str(clang_cl), *common_args]
        for inc in entry["includes"]:
            cmd.append(f"/I{inc}")
        for d in entry["defines"]:
            cmd.append(f"-D{d}")
        cmd.extend([f"/Fo{obj}", str(src)])
        jobs.append((src, obj, cmd))

    max_workers = max(1, os.cpu_count() or 4)
    def run_one(job):
        src, obj, cmd = job
        res = subprocess.run(
            cmd, env=vs_env, capture_output=True, encoding="utf-8", errors="replace", timeout=300,
        )
        if res.returncode != 0:
            raise RuntimeError(
                f"clang-cl failed ({stage_label}) on {src.name} (rc={res.returncode}):\n"
                f"{(res.stdout + res.stderr)[-3000:]}"
            )
        return obj

    objs = [None] * len(jobs)
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        future_map = {pool.submit(run_one, job): i for i, job in enumerate(jobs)}
        for fut in as_completed(future_map):
            objs[future_map[fut]] = fut.result()
    return objs


def _link_clang_dll(lld_link, objs, res_file, out_dll, out_lib, extra_libs, vs_env, stage_label):
    out_dll = Path(out_dll)
    out_dll.parent.mkdir(parents=True, exist_ok=True)
    rsp_path = out_dll.parent / f".{out_dll.stem}_{stage_label}.rsp"
    libs = [
        "version.lib", "ws2_32.lib", "pathcch.lib", "bcrypt.lib",
        "advapi32.lib", "shell32.lib", "ole32.lib", "oleaut32.lib",
        *[str(lib) for lib in extra_libs],
    ]
    rsp_lines = [
        "/NOLOGO",
        "/DLL",
        "/MACHINE:ARM64",
        "/SUBSYSTEM:WINDOWS",
        "/DYNAMICBASE",
        "/NXCOMPAT",
        "/OPT:REF",
        "/OPT:NOICF",
        "/NODEFAULTLIB:LIBC",
        f'/OUT:"{out_dll}"',
        f'/IMPLIB:"{out_lib}"',
        *[f'"{obj}"' for obj in objs],
        f'"{res_file}"',
        *[f'"{lib}"' if (" " in lib or "\\" in lib) else lib for lib in libs],
    ]
    rsp_path.write_text("\n".join(rsp_lines) + "\n", encoding="utf-8")
    res = subprocess.run(
        [str(lld_link), f"@{rsp_path}"],
        env=vs_env, capture_output=True, encoding="utf-8", errors="replace", timeout=900,
    )
    if res.returncode != 0 or not out_dll.is_file():
        raise RuntimeError(
            f"lld-link failed ({stage_label}, rc={res.returncode}):\n"
            f"{(res.stdout + res.stderr)[-4000:]}"
        )
    return out_dll


def build_clang_pgo_dll(variant, cache_root, runtime_dir, vs_root, msbuild_toolset, src_tarball, llvm_info, zlib_ng_info=None):
    started = time.perf_counter()
    is_ng = variant in NG_VARIANTS
    if is_ng and zlib_ng_info is None:
        raise ValueError(f"Variant {variant!r} requires provisioned zlib-ng info")
    if len(str(cache_root)) <= 80:
        build_root = Path(tempfile.mkdtemp(prefix=".c-", dir=str(cache_root)))
    else:
        build_root = Path(tempfile.mkdtemp(prefix="h313c-"))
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
            f'/p:Platform=ARM64 /p:PlatformToolset={msbuild_toolset} /p:KillPython=false /p:UseEnv=false '
            f'/p:PythonForBuild="{py_for_build}" /p:ExternalsDir="{externals_prop}" '
            f'/m /nologo /v:minimal'
        )

        print(f"py313_dll_lab: [1/4] generating frozen modules and pyconfig.h (msbuild={msbuild_toolset})", flush=True)
        _run_in_vs_env(
            vs_root,
            [
                f'msbuild "{pcbuild / "_freeze_module.vcxproj"}" /p:Configuration=Release {common_props}',
                f'msbuild "{pcbuild / "pythoncore.vcxproj"}" /t:_UpdatePyconfig /p:Configuration=Release {common_props}',
            ],
            cwd=src_root, timeout=600, label="msbuild _freeze_module + _UpdatePyconfig",
        )
        gen_pyconfig_dir = pcbuild / "obj" / "313arm64_Release" / "pythoncore"
        if not (gen_pyconfig_dir / "pyconfig.h").is_file():
            raise FileNotFoundError(f"Generated pyconfig.h missing at {gen_pyconfig_dir / 'pyconfig.h'}")

        vs_env = capture_vs_env(vs_root, cwd=build_root)
        vs_path = next((v for k, v in vs_env.items() if k.upper() == "PATH"), "")
        rc_exe = shutil.which("rc.exe", path=vs_path)
        if not rc_exe:
            raise FileNotFoundError("rc.exe not found on Visual Studio ARM64 PATH")
        zlib_include = zlib_ng_info["include_dir"] if is_ng else (Path(externals) / ZLIB_DIR_NAME)
        sources = parse_pythoncore_sources(src_root, externals, zlib_ng_include=(zlib_ng_info["include_dir"] if is_ng else None))
        field3 = compute_field3_value(src_root)
        res_file = build_root / "python_nt.res"
        rc_cmd = [
            rc_exe, "/nologo", "/l", "0x0409", "/DNDEBUG",
            '/DORIGINAL_FILENAME="python313.dll"',
            f"/DFIELD3={field3}",
            f"/I{src_root / 'PC'}",
            f"/I{src_root / 'Include'}",
            f"/I{gen_pyconfig_dir}",
            f"/fo{res_file}",
            str(src_root / "PC" / "python_nt.rc"),
        ]
        rc_res = subprocess.run(rc_cmd, env=vs_env, capture_output=True, encoding="utf-8", errors="replace", timeout=120)
        if rc_res.returncode != 0 or not res_file.is_file():
            raise RuntimeError(f"rc.exe failed (rc={rc_res.returncode}):\n{(rc_res.stdout + rc_res.stderr)[-2000:]}")

        common_includes = [
            src_root / "Modules" / "_hacl" / "include",
            src_root / "Modules" / "_hacl" / "internal",
            src_root / "Python",
            zlib_include,
            src_root / "Include",
            src_root / "Include" / "internal",
            src_root / "Include" / "internal" / "mimalloc",
            gen_pyconfig_dir,
            src_root / "PC",
        ]
        common_defines = [
            "WIN32",
            "_WIN32",
            "NDEBUG",
            'PY3_DLLNAME=L"python3"',
            "_USRDLL",
            "Py_BUILD_CORE",
            "Py_BUILD_CORE_BUILTIN",
            "Py_ENABLE_SHARED",
            'MS_DLL_ID="3.13-arm64"',
            "_Py_HAVE_ZLIB",
            "_ARM64_WINAPI_PARTITION_DESKTOP_SDK_AVAILABLE=1",
            "HAVE_COMPUTED_GOTOS=1",
            "_Py_USING_PGO=1",
        ]
        if is_ng:
            arch_flag, opt_flag, omit_fp, vp_flags = probe_clang_ng_flags(llvm_info["clang_cl"], vs_env, build_root)
            vp_counters = NG_VP_COUNTERS_PER_SITE if vp_flags else 0
            print(
                f"py313_dll_lab: probed NG flags: arch={arch_flag} opt={opt_flag} omit_fp={omit_fp or 'none'} "
                f"vp_counters={vp_counters} zlib=zlib-ng-{ZLIB_NG_VERSION}",
                flush=True,
            )
            extra_ng_flags = [opt_flag, arch_flag] + ([omit_fp] if omit_fp else [])
            zlib_extra_libs = [zlib_ng_info["static_lib"]]
            zlib_impl = f"zlib-ng-{ZLIB_NG_VERSION}"
        else:
            arch_flag = "-march=armv8.2-a+lse"
            opt_flag = "/O2"
            vp_flags = []
            vp_counters = 0
            extra_ng_flags = [opt_flag, arch_flag]
            zlib_extra_libs = []
            zlib_impl = ZLIB_DIR_NAME

        base_clang_args = [
            "--target=aarch64-pc-windows-msvc",
            "/nologo", "/c", "/DNDEBUG", "/MD", "/utf-8",
            *extra_ng_flags,
            "-Wno-deprecated-non-prototype",
            "-Wno-unused-label",
            "-Wno-pointer-sign",
            "-Wno-incompatible-pointer-types",
            "-Wno-incompatible-pointer-types-discards-qualifiers",
            "-Wno-unused-function",
            "-Wno-ignored-attributes",
            "-Wno-visibility",
            *[f"/I{inc}" for inc in common_includes],
            *[f"-D{d}" for d in common_defines],
        ]

        profraw_dir = build_root / "profraw"
        profraw_dir.mkdir(parents=True, exist_ok=True)
        print(
            f"py313_dll_lab: [2/4] Clang-CL {LLVM_VERSION} Stage-1 instrumented compile ({len(sources)} C files, variant={variant})",
            flush=True,
        )
        stage1_args = [*base_clang_args, f"-fprofile-generate={profraw_dir}", *vp_flags]
        stage1_objs = _compile_clang_sources(
            llvm_info["clang_cl"], sources, stage1_args, build_root / "obj_s1", vs_env, "stage1-pgo-gen",
        )
        stage1_dll = _link_clang_dll(
            llvm_info["lld_link"], stage1_objs, res_file,
            build_root / "stage1" / "python313.dll",
            build_root / "stage1" / "python313.lib",
            extra_libs=[llvm_info["profile_lib"], *zlib_extra_libs],
            vs_env=vs_env, stage_label="stage1",
        )

        print("py313_dll_lab: [3/4] PGO training Stage-1 Clang-CL python313.dll with python -I -m test --pgo", flush=True)
        pgo_rt = copy_temp_runtime(runtime_dir, src_root, build_root / "pgo_runtime", include_test=True)
        shutil.copy2(stage1_dll, pgo_rt / "python313.dll")
        train_env = os.environ.copy()
        train_env["PYTHONUTF8"] = "1"
        train_env["PYTHONDONTWRITEBYTECODE"] = "1"
        train_env["LLVM_PROFILE_FILE"] = str(profraw_dir / "py313_%p_%m.profraw")
        pgo_res = subprocess.run(
            [str(pgo_rt / "python.exe"), "-I", "-m", "test", "--pgo"],
            cwd=str(pgo_rt), env=train_env,
            capture_output=True, encoding="utf-8", errors="replace", timeout=1200,
        )
        out_lines = [l.strip() for l in pgo_res.stdout.splitlines() if l.strip()]
        err_lines = [l.strip() for l in pgo_res.stderr.splitlines() if l.strip()]
        tail_lines = (out_lines + err_lines)[-3:]
        print(
            f"py313_dll_lab: Clang PGO test --pgo finished (rc={pgo_res.returncode}); tail: {' | '.join(tail_lines)}",
            flush=True,
        )
        if pgo_res.returncode != 0:
            raise RuntimeError(
                f"Clang PGO python -I -m test --pgo failed (rc={pgo_res.returncode}):\n"
                f"{(pgo_res.stdout + '\n' + pgo_res.stderr)[-4000:]}"
            )
        if is_ng:
            train_script = build_root / "_hobl_ng_pgo_train.py"
            train_script.write_text(_NG_PGO_TRAIN_SCRIPT, encoding="utf-8")
            print("py313_dll_lab: [3b/4] running general-purpose stdlib/interpreter PGO training (~12s)", flush=True)
            ng_res = subprocess.run(
                [str(pgo_rt / "python.exe"), "-I", str(train_script)],
                cwd=str(pgo_rt), env=train_env,
                capture_output=True, encoding="utf-8", errors="replace", timeout=300,
            )
            if ng_res.returncode != 0 or "NG_PGO_TRAIN_OK" not in ng_res.stdout:
                raise RuntimeError(
                    f"NG general-purpose PGO training failed (rc={ng_res.returncode}):\n"
                    f"{(ng_res.stdout + '\n' + ng_res.stderr)[-3000:]}"
                )
            print(f"py313_dll_lab: {ng_res.stdout.strip()}", flush=True)
        profraw_files = sorted(p for p in profraw_dir.glob("*.profraw") if p.is_file() and p.stat().st_size > 0)
        if not profraw_files:
            raise RuntimeError(f"Clang PGO training produced zero non-empty *.profraw files in {profraw_dir}")
        merged_profdata = build_root / "python313.profdata"
        merge_res = subprocess.run(
            [str(llvm_info["llvm_profdata"]), "merge", f"-output={merged_profdata}", *[str(p) for p in profraw_files]],
            capture_output=True, encoding="utf-8", errors="replace", timeout=300,
        )
        if merge_res.returncode != 0 or not merged_profdata.is_file() or merged_profdata.stat().st_size == 0:
            raise RuntimeError(
                f"llvm-profdata merge failed (rc={merge_res.returncode}):\n"
                f"{(merge_res.stdout + merge_res.stderr)[-2000:]}"
            )
        print(
            f"py313_dll_lab: merged {len(profraw_files)} profraw file(s) into {merged_profdata.name} "
            f"({merged_profdata.stat().st_size} bytes)",
            flush=True,
        )

        print(
            f"py313_dll_lab: [4/4] Clang-CL {LLVM_VERSION} Stage-2 Full-LTO + PGO + {arch_flag} + {opt_flag} + Computed Gotos compile & link",
            flush=True,
        )
        stage2_args = [
            *base_clang_args,
            "-flto",
            f"-fprofile-use={merged_profdata}",
            "-Wno-profile-instr-unprofiled",
            "-Wno-profile-instr-out-of-date",
        ]
        stage2_objs = _compile_clang_sources(
            llvm_info["clang_cl"], sources, stage2_args, build_root / "obj_s2", vs_env, "stage2-pgo-lto",
        )
        final_dll = _link_clang_dll(
            llvm_info["lld_link"], stage2_objs, res_file,
            build_root / "stage2" / "python313.dll",
            build_root / "stage2" / "python313.lib",
            extra_libs=zlib_extra_libs,
            vs_env=vs_env, stage_label="stage2",
        )

        dependents = verify_no_unexpected_dependents(vs_root, final_dll, cwd=build_root)
        smoke_rt = copy_temp_runtime(runtime_dir, src_root, build_root / "smoke_runtime", include_test=True)
        smoke_out = smoke_test_dll(smoke_rt, final_dll, expect_zlib_ng=is_ng)
        tm_res = subprocess.run(
            [str(smoke_rt / "python.exe"), "-I", "-m", "test", "test_tracemalloc", "-q"],
            cwd=str(smoke_rt),
            env={**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"},
            capture_output=True, encoding="utf-8", errors="replace", timeout=300,
        )
        if tm_res.returncode != 0:
            raise RuntimeError(
                f"Clang PGO DLL test_tracemalloc failed (rc={tm_res.returncode}):\n"
                f"{(tm_res.stdout + '\n' + tm_res.stderr)[-3000:]}"
            )
        print(
            f"py313_dll_lab: Clang-CL PGO+LTO DLL verified (dependents={dependents}; {smoke_out}; test_tracemalloc=OK)",
            flush=True,
        )

        dll_bytes = final_dll.read_bytes()
        dll_sha256 = hashlib.sha256(dll_bytes).hexdigest()
        elapsed = round(time.perf_counter() - started, 3)
        result = {
            "dll_bytes": dll_bytes,
            "dll_sha256": dll_sha256,
            "llvm_version": LLVM_VERSION,
            "pgo": True,
            "lto": True,
            "ltcg": False,
            "computed_gotos": True,
            "lse": True,
            "pgo_verified": True,
            "pgc_count": 0,
            "profraw_count": len(profraw_files),
            "pgu_header": False,
            "ltcg_header": False,
            "arch_flag": arch_flag,
            "opt_flag": opt_flag,
            "zlib_impl": zlib_impl,
            "dependents": dependents,
            "build_seconds": elapsed,
        }
        if is_ng:
            result["zlib_ng_sha256"] = ZLIB_NG_SHA256
            result["ng_cache_tag"] = NG_CACHE_TAG
            result["vp_counters"] = vp_counters
        return result
    finally:
        shutil.rmtree(build_root, ignore_errors=True)


def _ignore_runtime_entries(directory, names):
    ignored = set()
    for name in names:
        lower = name.lower()
        if lower.endswith(".stock.bak") or lower.endswith(".swap.lock") or name == "__pycache__":
            ignored.add(name)
    return ignored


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


def smoke_test_dll(temp_runtime, dll_path, expect_zlib_ng=False):
    shutil.copy2(dll_path, Path(temp_runtime) / "python313.dll")
    ng_check = (
        "assert 'zlib-ng' in zlib.ZLIB_VERSION and 'zlib-ng' in zlib.ZLIB_RUNTIME_VERSION, "
        "(zlib.ZLIB_VERSION, zlib.ZLIB_RUNTIME_VERSION); "
        if expect_zlib_ng else ""
    )
    code = (
        "import ast, gzip, sys, tracemalloc, zlib; "
        "assert sys.version_info[:3] == (3, 13, 17), sys.version_info; "
        f"{ng_check}"
        "tracemalloc.start(); "
        "tree = ast.parse('x = sum(i * i for i in range(100))\\n'); "
        "data = b'hobl-pgo-smoke' * 200; "
        "assert zlib.decompress(zlib.compress(data, level=6)) == data; "
        "assert zlib.decompress(zlib.compress(data, level=9)) == data; "
        "assert gzip.decompress(gzip.compress(data)) == data; "
        "assert zlib.crc32(b'123456789') == 0xCBF43926; "
        "assert zlib.adler32(b'Wikipedia') == 0x11E60398; "
        "cur, peak = tracemalloc.get_traced_memory(); "
        "tracemalloc.stop(); "
        "assert peak > 0 and tree is not None; "
        "print(f'SMOKE_OK {sys.version_info[:3]} zlib={zlib.ZLIB_VERSION}/{zlib.ZLIB_RUNTIME_VERSION} peak={peak}')"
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


def prepare(variant, cache_root, runtime_dir, src_url=PYTHON_SRC_URL, llvm_url=LLVM_MSI_URL, zlib_ng_url=ZLIB_NG_URL):
    base_expected = check_runtime(variant, runtime_dir)
    vs_root = find_vs()
    msbuild_toolset = detect_platform_toolset(vs_root)
    toolset = LLVM_TOOLSET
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
                "pgo": True,
                "lto": True,
                "computed_gotos": True,
                "lse": True,
                "arch_flag": metadata.get("arch_flag", "-march=armv8.2-a+lse"),
                "opt_flag": metadata.get("opt_flag", "/O2"),
                "zlib_impl": metadata.get("zlib_impl", ZLIB_DIR_NAME),
                "profraw_count": metadata.get("profraw_count", 0),
                "cache_hit": True,
                "build_seconds": 0.0,
            }

        if entry_dir.exists():
            print(f"py313_dll_lab: invalidating incomplete/mismatched cache at {entry_dir}", flush=True)
            shutil.rmtree(entry_dir)

        tarball = ensure_source_tarball(cache_root, url=src_url)
        llvm_info = ensure_llvm_toolchain(cache_root, url=llvm_url)
        zlib_ng_info = ensure_zlib_ng(cache_root, url=zlib_ng_url) if variant in NG_VARIANTS else None
        built = build_clang_pgo_dll(
            variant, cache_root, runtime_dir, vs_root, msbuild_toolset, tarball, llvm_info, zlib_ng_info=zlib_ng_info,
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
                "lto": built["lto"],
                "ltcg": False,
                "computed_gotos": built["computed_gotos"],
                "lse": built["lse"],
                "pgo_verified": built["pgo_verified"],
                "pgc_count": 0,
                "profraw_count": built["profraw_count"],
                "pgu_header": False,
                "ltcg_header": False,
                "arch_flag": built["arch_flag"],
                "opt_flag": built["opt_flag"],
                "zlib_impl": built["zlib_impl"],
                "build_seconds": built["build_seconds"],
                "llvm_version": built["llvm_version"],
                "dependents": built["dependents"],
            }
            if "zlib_ng_sha256" in built:
                metadata["zlib_ng_sha256"] = built["zlib_ng_sha256"]
            if "ng_cache_tag" in built:
                metadata["ng_cache_tag"] = built["ng_cache_tag"]
            if "vp_counters" in built:
                metadata["vp_counters"] = built["vp_counters"]
            (staging / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
            os.replace(staging, entry_dir)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise

        dll_path = entry_dir / "python313.dll"
        print(
            f"py313_dll_lab: cached {dll_path} in {built['build_seconds']:.1f}s "
            f"(variant={variant}, toolset={toolset}, pgo=True, lto=True, "
            f"profraw_count={built['profraw_count']}, sha256={built['dll_sha256']})",
            flush=True,
        )
        return {
            "variant": variant,
            "dll_path": str(dll_path),
            "dll_sha256": built["dll_sha256"],
            "toolset": toolset,
            "vs_path": str(vs_root),
            "pgo": True,
            "lto": True,
            "computed_gotos": True,
            "lse": True,
            "arch_flag": built["arch_flag"],
            "opt_flag": built["opt_flag"],
            "zlib_impl": built["zlib_impl"],
            "profraw_count": built["profraw_count"],
            "cache_hit": False,
            "build_seconds": built["build_seconds"],
        }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build/cache Windows ARM64 Clang-CL 23 PGO+LTO python313.dll.")
    sub = parser.add_subparsers(dest="command", required=True)
    prep = sub.add_parser("prepare")
    prep.add_argument("--variant", required=True, choices=VALID_VARIANTS)
    prep.add_argument("--cache", required=True)
    prep.add_argument("--runtime", required=True)
    prep.add_argument("--src-url", default=PYTHON_SRC_URL)
    prep.add_argument("--llvm-url", default=LLVM_MSI_URL)
    prep.add_argument("--zlib-ng-url", default=ZLIB_NG_URL)
    prep.add_argument("--json-out", default="")
    args = parser.parse_args(argv)
    if args.command == "prepare":
        info = prepare(
            args.variant, args.cache, args.runtime,
            src_url=args.src_url, llvm_url=args.llvm_url, zlib_ng_url=args.zlib_ng_url,
        )
        if args.json_out:
            out = Path(args.json_out)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(info, indent=2), encoding="utf-8")
        else:
            print(json.dumps(info))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
