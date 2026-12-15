# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Build and attest a private, cached Windows ARM64 NEON argon2-cffi-bindings extension."""
from contextlib import contextmanager
import hashlib
from importlib import import_module
from importlib.metadata import distribution
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import tempfile


ARGON2_VERSION = "25.1.0"
ARGON2_SDIST_SHA256 = "b957f3e6ea4d55d820e40ff76f450952807013d361a65d7f28acc0acbf29229d"
NEON_HDR_FILE = "argon2-blamka-round-neon.h"
NEON_SRC_FILE = "argon2-opt-neon.c"
NEON_HDR_SHA256 = "735daab4fc9464dd5f5c6702ad65f2bc51c90b853aac509ec25dec1122e92a7e"
NEON_SRC_SHA256 = "bd50c2f3dcf35dafd59b753cdf8076da22c660eedbdc6a68ebb45e462952129c"
INIT_PY_SHA256 = "6fa0daebf442b0c5ca6c0f50cb32a6786aa6f5c6228e6b64009a8d395d95e746"
ARGON2ID_KAT_EXPECTED = b"$argon2id$v=19$m=8,t=1,p=1$c29tZXNhbHQ$8Tf44YakA6Z5zNBgblq13Nr+Q8FkCFWsjG4z6b1j7rM"
DEFAULT_INDEX = "https://packagefeedproxy.microsoft.io/pypi/simple"

_CORE_C_OLD = "SecureZeroMemory(v, n);"
_CORE_C_NEW = "static void *(*const volatile memset_sec)(void *, int, size_t) = &memset; memset_sec(v, 0, n);"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def lf_digest(path):
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def check_neon_sources():
    root = Path(__file__).resolve().parent
    hdr = root / NEON_HDR_FILE
    src = root / NEON_SRC_FILE
    if not hdr.is_file() or lf_digest(hdr) != NEON_HDR_SHA256:
        raise ValueError(f"Unexpected Argon2 NEON header at {hdr}")
    if not src.is_file() or lf_digest(src) != NEON_SRC_SHA256:
        raise ValueError(f"Unexpected Argon2 NEON source at {src}")
    return hdr, src


def check_runtime(check_sources=False):
    if sys.platform != "win32" or sysconfig.get_platform() != "win-arm64":
        raise ValueError("Native Argon2 NEON overlay requires Windows ARM64 (win-arm64)")
    if sys.implementation.name != "cpython" or sysconfig.get_config_var("Py_GIL_DISABLED") or sysconfig.get_config_var("Py_DEBUG"):
        raise ValueError("Native Argon2 NEON overlay requires a release, GIL-enabled CPython runtime")
    if distribution("argon2-cffi-bindings").version != ARGON2_VERSION:
        raise ValueError(f"Native Argon2 NEON overlay requires installed argon2-cffi-bindings {ARGON2_VERSION}")
    if check_sources:
        check_neon_sources()
    return dict(
        argon2_version=ARGON2_VERSION,
        sdist_sha256=ARGON2_SDIST_SHA256,
        neon_hdr_sha256=NEON_HDR_SHA256,
        neon_src_sha256=NEON_SRC_SHA256,
        python_version=sys.version.split()[0],
        python_abi=f"cp{sys.version_info.major}{sys.version_info.minor}",
    )


def approved_url(url, index=False):
    import re
    from urllib.parse import urlsplit
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    allowed = host == "packagefeedproxy.microsoft.io"
    if not index:
        allowed |= bool(re.fullmatch(r"ms-feed-\d+\.pkgs\.visualstudio\.com", host))
        allowed |= host.endswith(".vsblob.vsassets.io")
    if (parsed.scheme != "https" or not allowed or parsed.username or parsed.password
            or parsed.port not in (None, 443)
            or (index and (parsed.path.rstrip("/") != "/pypi/simple" or parsed.query or parsed.fragment))):
        raise ValueError("Argon2 downloads require the approved package-feed proxy and its internal artifact links")
    return url


def download_source(destination, index_url):
    from html.parser import HTMLParser
    from urllib.parse import urljoin, urlsplit, urldefrag
    from urllib.request import HTTPRedirectHandler, Request, build_opener

    index_url = approved_url(index_url, index=True).rstrip("/") + "/argon2-cffi-bindings/"

    class InternalRedirects(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            approved_url(newurl)
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    suffixes = (
        f"/argon2_cffi_bindings-{ARGON2_VERSION}.tar.gz",
        f"/argon2-cffi-bindings-{ARGON2_VERSION}.tar.gz",
    )

    class Links(HTMLParser):
        def __init__(self):
            super().__init__()
            self.urls = []

        def handle_starttag(self, tag, attrs):
            if tag == "a":
                href = dict(attrs).get("href", "")
                if urlsplit(href).path.endswith(suffixes):
                    self.urls.append(urljoin(index_url, href))

    opener = build_opener(InternalRedirects())
    with opener.open(Request(index_url, headers={"Accept": "text/html"}), timeout=60) as response:
        page = response.read(16 * 1024 * 1024 + 1)
        if len(page) > 16 * 1024 * 1024:
            raise ValueError("Approved argon2-cffi-bindings index response exceeds the size limit")
    links = Links()
    links.feed(page.decode("utf-8"))
    urls = set(links.urls)
    if len(urls) != 1:
        raise ValueError(f"Expected one argon2-cffi-bindings {ARGON2_VERSION} source archive in approved index")
    url, = urls
    approved_url(url)
    with opener.open(urldefrag(url)[0], timeout=60) as response:
        archive = response.read(16 * 1024 * 1024 + 1)
    if hashlib.sha256(archive).hexdigest() != ARGON2_SDIST_SHA256:
        raise ValueError("Argon2 source SHA-256 mismatch; refusing extraction")
    destination.write_bytes(archive)


def extract_source(archive, destination):
    import tarfile
    if digest(archive) != ARGON2_SDIST_SHA256:
        raise ValueError("Argon2 source SHA-256 mismatch; refusing extraction")
    with tarfile.open(archive) as source:
        source.extractall(destination, filter="data")
    for candidate in (f"argon2_cffi_bindings-{ARGON2_VERSION}", f"argon2-cffi-bindings-{ARGON2_VERSION}"):
        root = destination / candidate
        if root.is_dir():
            return root
    raise ValueError("Argon2 source archive is missing its versioned root")


def patch_sources(source):
    hdr, src = check_neon_sources()
    lib_src = source / "extras" / "libargon2" / "src"
    shutil.copyfile(hdr, lib_src / "blake2" / "blamka-round-neon.h")
    shutil.copyfile(src, lib_src / "opt_neon.c")
    core = lib_src / "core.c"
    text = core.read_text(encoding="utf-8")
    if text.count(_CORE_C_OLD) != 1:
        raise ValueError(f"Expected 1 occurrence of '{_CORE_C_OLD}' in {core}, found {text.count(_CORE_C_OLD)}")
    core.write_text(text.replace(_CORE_C_OLD, _CORE_C_NEW, 1), encoding="utf-8")


def emit_ffi_c(source, destination):
    script = source / "src" / "_argon2_cffi_bindings" / "_ffi_build.py"
    if not script.is_file():
        raise FileNotFoundError(f"Argon2 CFFI build script missing: {script}")
    previous_cwd = os.getcwd()
    previous_system = os.environ.pop("ARGON2_CFFI_USE_SYSTEM", None)
    try:
        os.chdir(source)
        spec = spec_from_file_location("_hobl_argon2_ffi_build", script)
        module = module_from_spec(spec)
        spec.loader.exec_module(module)
        module.ffi.emit_c_code(str(destination))
    finally:
        os.chdir(previous_cwd)
        if previous_system is not None:
            os.environ["ARGON2_CFFI_USE_SYSTEM"] = previous_system
    if not destination.is_file():
        raise FileNotFoundError(f"CFFI did not emit {destination}")


def find_vs():
    vswhere = shutil.which("vswhere.exe")
    if not vswhere:
        program_files = os.environ.get("ProgramFiles(x86)")
        if program_files:
            candidate = Path(program_files) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
            if candidate.is_file():
                vswhere = str(candidate)
    if not vswhere:
        raise FileNotFoundError("vswhere.exe is required to discover ARM64 Visual Studio Build Tools")
    result = subprocess.run(
        [vswhere, "-latest", "-products", "*", "-requires",
         "Microsoft.VisualStudio.Component.VC.Tools.ARM64", "-property", "installationPath", "-utf8"],
        check=True, capture_output=True, encoding="utf-8", errors="replace",
    )
    paths = result.stdout.strip().splitlines()
    if len(paths) != 1 or not paths[0]:
        raise FileNotFoundError("No Visual Studio installation with VC.Tools.ARM64 was found")
    root = Path(paths[0])
    if not (root / "Common7" / "Tools" / "VsDevCmd.bat").is_file():
        raise FileNotFoundError(f"VsDevCmd.bat is missing from discovered Visual Studio: {root}")
    return root


def build_extension(source, work, output):
    from time import perf_counter
    include, libs = Path(sys.base_prefix) / "include", Path(sys.base_prefix) / "libs"
    library = f"python{sys.version_info.major}{sys.version_info.minor}.lib"
    for required in (include / "Python.h", libs / library):
        if not required.is_file():
            raise FileNotFoundError(f"Native Argon2 NEON build requires runtime development files: {required}")
    vs = find_vs()
    print(f"Argon2 NEON: using VS {vs}; Python include {include}; library {libs / library}", flush=True)
    patch_sources(source)
    ffi_c = work / "_ffi.c"
    emit_ffi_c(source, ffi_c)
    lib_root = source / "extras" / "libargon2"
    lib_src = lib_root / "src"
    sources = [
        ffi_c,
        lib_src / "argon2.c",
        lib_src / "core.c",
        lib_src / "blake2" / "blake2b.c",
        lib_src / "encoding.c",
        lib_src / "thread.c",
        lib_src / "opt_neon.c",
    ]
    for path in sources:
        if not path.is_file():
            raise FileNotFoundError(f"Missing Argon2 C source: {path}")
    obj_dir = work / "obj"
    obj_dir.mkdir()
    limited_api = f"0x{sys.version_info.major:02x}{sys.version_info.minor:02x}0000"
    response = work / "build.rsp"
    options = [
        "/nologo", "/O2", "/DNDEBUG", "/MD", "/LD",
        "/DARGON2_NEON_USE_TBL", f"/DPy_LIMITED_API={limited_api}",
        f'/I"{lib_root / "include"}"',
        f'/I"{lib_src}"',
        f'/I"{include}"',
        f'/Fo"{obj_dir}\\\\"',
        f'/Fe"{output}"',
        *[f'"{path}"' for path in sources],
        f'/link /NOLOGO /OPT:REF /OPT:ICF /LIBPATH:"{libs}" "{libs / library}"',
    ]
    response.write_text("\n".join(options), encoding="utf-16")
    developer = vs / "Common7" / "Tools" / "VsDevCmd.bat"
    batch = work / "build.cmd"
    if any("%" in str(path) or '"' in str(path) for path in (developer, work, output)):
        raise ValueError("Native build command paths cannot contain percent signs or quotes")
    batch.write_text(
        "@echo off\nchcp 65001 >nul\n"
        f'call "{developer}" -no_logo -arch=arm64 -host_arch=arm64\n'
        "if errorlevel 1 exit /b %errorlevel%\n"
        f'cl.exe @"{response}"\n'
        "if errorlevel 1 exit /b %errorlevel%\n",
        encoding="utf-8",
    )
    command = os.environ.get("COMSPEC")
    if not command or not Path(command).is_file():
        raise FileNotFoundError("COMSPEC must identify the Windows command processor")
    start = perf_counter()
    result = subprocess.run([command, "/d", "/v:off", "/c", batch.name], cwd=work,
                            capture_output=True, encoding="utf-8", errors="replace")
    if result.returncode:
        raise RuntimeError(f"Native Argon2 NEON compilation failed ({result.returncode}):\n{result.stdout}\n{result.stderr}")
    if not output.is_file():
        raise FileNotFoundError("Compiler succeeded without producing the Argon2 _ffi.pyd extension")
    print(f"Argon2 NEON: native compilation completed in {perf_counter() - start:.3f}s (outside Build/Test)", flush=True)
    return str(vs)


@contextmanager
def cache_lock(path):
    import msvcrt
    import time
    with path.open("a+b") as stream:
        if stream.seek(0, 2) == 0:
            stream.write(b"\0")
            stream.flush()
        deadline = time.monotonic() + 180
        while True:
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as error:
                if error.errno not in (13, 36) or time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def cached_metadata(directory, expected):
    if not directory.exists():
        return None
    try:
        metadata = json.loads((directory / "metadata.json").read_text(encoding="utf-8"))
        if (not isinstance(metadata, dict)
                or any(metadata.get(key) != value for key, value in expected.items())
                or not isinstance(metadata.get("vs_path"), str) or not metadata["vs_path"]
                or metadata.get("pyd_sha256") != digest(directory / "_ffi.pyd")):
            raise ValueError("metadata or extension digest does not match the current runtime/source")
        return metadata
    except (OSError, ValueError) as error:
        print(f"Argon2 NEON: invalid cache at {directory}; rebuilding: {error}", flush=True)
        return None


def installed_init_py():
    dist = distribution("argon2-cffi-bindings")
    path = Path(dist.locate_file("_argon2_cffi_bindings/__init__.py")).resolve(strict=True)
    if lf_digest(path) != INIT_PY_SHA256:
        raise ValueError(f"Unexpected _argon2_cffi_bindings/__init__.py SHA-256 at {path}")
    return path


def prepare(overlay, cache=None, index_url=None):
    expected = check_runtime(check_sources=True)
    index_url = approved_url(index_url or os.environ.get("PIP_INDEX_URL") or DEFAULT_INDEX, index=True)
    init_src = installed_init_py()
    cache = (cache or overlay.parent / "argon2-neon-cache").resolve()
    cache.mkdir(parents=True, exist_ok=True)
    key = f"{ARGON2_VERSION}-{expected['python_abi']}-win_arm64"
    directory = cache / key
    with cache_lock(cache / (key + ".lock")):
        metadata = cached_metadata(directory, expected)
        if metadata is None:
            with tempfile.TemporaryDirectory(prefix=f".build-{key}-", dir=cache) as temporary:
                work = Path(temporary)
                archive = work / f"argon2_cffi_bindings-{ARGON2_VERSION}.tar.gz"
                download_source(archive, index_url)
                source = extract_source(archive, work)
                ready = work / "ready"
                ready.mkdir()
                vs_path = build_extension(source, work, ready / "_ffi.pyd")
                metadata = dict(expected, vs_path=vs_path, pyd_sha256=digest(ready / "_ffi.pyd"))
                (ready / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
                if directory.exists():
                    directory.rename(work / "invalid-cache")
                ready.rename(directory)
            print(f"Argon2 NEON: built cache {directory}", flush=True)
        else:
            print(f"Argon2 NEON: verified cache hit {directory}; no compilation", flush=True)
        package_dir = overlay / "_argon2_cffi_bindings"
        package_dir.mkdir(parents=True)
        shutil.copyfile(init_src, package_dir / "__init__.py")
        shutil.copyfile(directory / "_ffi.pyd", package_dir / "_ffi.pyd")
    settings = dict(
        variant="on",
        pyd_sha256=metadata["pyd_sha256"],
        init_sha256=INIT_PY_SHA256,
        sdist_sha256=ARGON2_SDIST_SHA256,
        neon_hdr_sha256=NEON_HDR_SHA256,
        neon_src_sha256=NEON_SRC_SHA256,
        argon2_version=ARGON2_VERSION,
        python=sys.executable,
    )
    root = overlay / "_argon2_neon"
    root.mkdir()
    (root / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    return identity(overlay)


def identity(overlay):
    check_runtime(check_sources=False)
    settings = json.loads((overlay / "_argon2_neon" / "settings.json").read_text(encoding="utf-8"))
    target = overlay / "_argon2_cffi_bindings" / "_ffi.pyd"
    init_file = overlay / "_argon2_cffi_bindings" / "__init__.py"
    if (settings.get("variant") != "on"
            or settings.get("sdist_sha256") != ARGON2_SDIST_SHA256
            or settings.get("neon_hdr_sha256") != NEON_HDR_SHA256
            or settings.get("neon_src_sha256") != NEON_SRC_SHA256
            or settings.get("argon2_version") != ARGON2_VERSION
            or not os.path.samefile(settings["python"], sys.executable)
            or lf_digest(init_file) != INIT_PY_SHA256
            or digest(target) != settings.get("pyd_sha256")):
        raise ValueError("Argon2 NEON overlay identity or extension SHA-256 mismatch")
    return dict(
        argon2_neon="on",
        argon2_neon_sha256=settings["pyd_sha256"],
        argon2_neon_path=str(target),
        argon2_sdist_sha256=ARGON2_SDIST_SHA256,
    )


def verify_kat(binding):
    ffi, lib = binding.ffi, binding.lib
    pwd = b"password"
    salt = b"somesalt"
    t_cost, m_cost, parallelism, hash_len = 1, 8, 1, 32
    enc_len = lib.argon2_encodedlen(t_cost, m_cost, parallelism, len(salt), hash_len, lib.Argon2_id)
    enc = ffi.new("char[]", enc_len)
    raw = ffi.new("uint8_t[]", hash_len)
    rc = lib.argon2_hash(
        t_cost, m_cost, parallelism,
        pwd, len(pwd), salt, len(salt),
        raw, hash_len, enc, enc_len,
        lib.Argon2_id, lib.ARGON2_VERSION_NUMBER,
    )
    actual = ffi.string(enc) if rc == lib.ARGON2_OK else None
    if rc != lib.ARGON2_OK or actual != ARGON2ID_KAT_EXPECTED:
        raise RuntimeError(f"Argon2id KAT verification failed (rc={rc}, got={actual!r})")


def verify_loaded(overlay):
    expected = identity(overlay)
    binding = import_module("_argon2_cffi_bindings")
    module = import_module("_argon2_cffi_bindings._ffi")
    if Path(module.__file__).resolve(strict=True) != Path(expected["argon2_neon_path"]):
        raise RuntimeError("The requested native Argon2 NEON overlay did not activate")
    verify_kat(binding)
    return expected
