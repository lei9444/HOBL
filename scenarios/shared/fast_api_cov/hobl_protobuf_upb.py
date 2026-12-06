# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Build and attest a private, cached Windows ARM64 protobuf upb extension."""
from contextlib import contextmanager
import hashlib
from importlib import import_module
from importlib.metadata import distribution
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import tempfile


PROTOBUF_VERSION = "6.33.5"
PROTOBUF_SDIST_SHA256 = "6ddcac2a081f8b7b9642c09406bc6a4290128fce5f471cddd165960bb9119e5c"
DEFAULT_INDEX = "https://packagefeedproxy.microsoft.io/pypi/simple"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_runtime():
    if sys.platform != "win32" or sysconfig.get_platform() != "win-arm64":
        raise ValueError("Native protobuf overlay requires Windows ARM64 (win-arm64)")
    if sys.implementation.name != "cpython" or sysconfig.get_config_var("Py_GIL_DISABLED") or sysconfig.get_config_var("Py_DEBUG"):
        raise ValueError("Native protobuf overlay requires a release, GIL-enabled CPython runtime")
    if distribution("protobuf").version != PROTOBUF_VERSION:
        raise ValueError(f"Native protobuf overlay requires installed protobuf {PROTOBUF_VERSION}")
    return dict(protobuf_version=PROTOBUF_VERSION, sdist_sha256=PROTOBUF_SDIST_SHA256,
                python_version=sys.version.split()[0], python_abi=f"cp{sys.version_info.major}{sys.version_info.minor}")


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
        raise ValueError("Protobuf downloads require the approved package-feed proxy and its internal artifact links")
    return url


def download_source(destination, index_url):
    from html.parser import HTMLParser
    from urllib.parse import urljoin, urlsplit, urldefrag
    from urllib.request import HTTPRedirectHandler, Request, build_opener

    index_url = approved_url(index_url, index=True).rstrip("/") + "/protobuf/"

    class InternalRedirects(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            approved_url(newurl)
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    class Links(HTMLParser):
        def __init__(self):
            super().__init__()
            self.urls = []

        def handle_starttag(self, tag, attrs):
            if tag == "a":
                href = dict(attrs).get("href", "")
                if urlsplit(href).path.endswith(f"/protobuf-{PROTOBUF_VERSION}.tar.gz"):
                    self.urls.append(urljoin(index_url, href))

    opener = build_opener(InternalRedirects())
    with opener.open(Request(index_url, headers={"Accept": "text/html"}), timeout=60) as response:
        page = response.read(16 * 1024 * 1024 + 1)
        if len(page) > 16 * 1024 * 1024:
            raise ValueError("Approved protobuf index response exceeds the size limit")
    links = Links()
    links.feed(page.decode("utf-8"))
    urls = set(links.urls)
    if len(urls) != 1:
        raise ValueError(f"Expected one protobuf {PROTOBUF_VERSION} source archive in approved index")
    url, = urls
    approved_url(url)
    with opener.open(urldefrag(url)[0], timeout=60) as response:
        archive = response.read(8 * 1024 * 1024 + 1)
    if hashlib.sha256(archive).hexdigest() != PROTOBUF_SDIST_SHA256:
        raise ValueError("Protobuf source SHA-256 mismatch; refusing extraction")
    destination.write_bytes(archive)


def extract_source(archive, destination):
    import tarfile
    if digest(archive) != PROTOBUF_SDIST_SHA256:
        raise ValueError("Protobuf source SHA-256 mismatch; refusing extraction")
    with tarfile.open(archive) as source:
        source.extractall(destination, filter="data")
    root = destination / f"protobuf-{PROTOBUF_VERSION}"
    if not root.is_dir():
        raise ValueError("Protobuf source archive is missing its versioned root")
    return root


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
    result = subprocess.run([vswhere, "-latest", "-products", "*", "-requires",
                             "Microsoft.VisualStudio.Component.VC.Tools.ARM64", "-property", "installationPath", "-utf8"],
                            check=True, capture_output=True, encoding="utf-8", errors="replace")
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
            raise FileNotFoundError(f"Native protobuf build requires runtime development files: {required}")
    vs = find_vs()
    print(f"Protobuf upb: using VS {vs}; Python include {include}; library {libs / library}", flush=True)
    sources = sorted([*(source / "google" / "protobuf").glob("*.c"), *(source / "python").glob("*.c"),
                      *(source / "upb").rglob("*.c"), *(source / "utf8_range").glob("*.c")])
    sources = [path for path in sources if "decode_fast" not in path.name]
    if len(sources) != 73:
        raise ValueError(f"Expected 73 C sources in pinned protobuf archive, found {len(sources)}")
    (work / "msvc_compat.h").write_text("#ifdef _MSC_VER\n#define __attribute__(x)\n#endif\n", encoding="ascii")
    groups = {}
    for path in sources:
        groups.setdefault(path.parent, []).append(path)
    commands = []
    objects = []
    for number, files in enumerate(groups.values()):
        directory = work / f"g{number}"
        directory.mkdir()
        response = work / f"g{number}.rsp"
        object_path = str(directory) + "\\\\"
        options = ["/nologo", "/c", "/O2", "/DNDEBUG", "/MD", "/std:c11", "/MP",
                   f'/I"{source}"', f'/I"{source / "utf8_range"}"', f'/I"{include}"',
                   f'/FI"{work / "msvc_compat.h"}"', f'/Fo"{object_path}"']
        response.write_text("\n".join(options + [f'"{path}"' for path in files]), encoding="utf-16")
        commands.append(f'cl.exe @"{response}"')
        objects.extend(directory / (path.stem + ".obj") for path in files)
    link = work / "link.rsp"
    link.write_text("\n".join(["/NOLOGO", "/DLL", "/OPT:REF", "/OPT:ICF", f'/LIBPATH:"{libs}"',
                              f'/OUT:"{output}"', library, *[f'"{path}"' for path in objects]]), encoding="utf-16")
    commands.append(f'link.exe @"{link}"')
    developer = vs / "Common7" / "Tools" / "VsDevCmd.bat"
    batch = work / "build.cmd"
    # cmd expands percent signs even inside quotes; reject such paths rather than miscompile.
    if any("%" in str(path) or '"' in str(path) for path in (developer, work)):
        raise ValueError("Native build command paths cannot contain percent signs or quotes")
    batch.write_text("@echo off\nchcp 65001 >nul\n" + f'call "{developer}" -no_logo -arch=arm64 -host_arch=arm64\n'
                     + "if errorlevel 1 exit /b %errorlevel%\n"
                     + "\n".join(command + "\nif errorlevel 1 exit /b %errorlevel%" for command in commands) + "\n",
                     encoding="utf-8")
    command = os.environ.get("COMSPEC")
    if not command or not Path(command).is_file():
        raise FileNotFoundError("COMSPEC must identify the Windows command processor")
    start = perf_counter()
    result = subprocess.run([command, "/d", "/v:off", "/c", batch.name], cwd=work,
                            capture_output=True, encoding="utf-8", errors="replace")
    if result.returncode:
        raise RuntimeError(f"Native protobuf compilation failed ({result.returncode}):\n{result.stdout}\n{result.stderr}")
    if not output.is_file():
        raise FileNotFoundError("Compiler succeeded without producing the protobuf extension")
    print(f"Protobuf upb: native compilation completed in {perf_counter() - start:.3f}s (outside Build/Test)", flush=True)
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
        if (not isinstance(metadata, dict) or any(metadata.get(key) != value for key, value in expected.items())
                or not isinstance(metadata.get("vs_path"), str) or not metadata["vs_path"]
                or metadata.get("pyd_sha256") != digest(directory / "_message.pyd")):
            raise ValueError("metadata or extension digest does not match the current runtime/source")
        return metadata
    except (OSError, ValueError) as error:
        print(f"Protobuf upb: invalid cache at {directory}; rebuilding: {error}", flush=True)
        return None


def prepare(overlay, cache=None, index_url=None):
    expected = check_runtime()
    index_url = approved_url(index_url or os.environ.get("PIP_INDEX_URL") or DEFAULT_INDEX, index=True)
    cache = (cache or overlay.parent / "protobuf-upb-cache").resolve()
    cache.mkdir(parents=True, exist_ok=True)
    key = f"{PROTOBUF_VERSION}-{expected['python_abi']}-win_arm64"
    directory = cache / key
    with cache_lock(cache / (key + ".lock")):
        metadata = cached_metadata(directory, expected)
        if metadata is None:
            with tempfile.TemporaryDirectory(prefix=f".build-{key}-", dir=cache) as temporary:
                work = Path(temporary)
                archive = work / f"protobuf-{PROTOBUF_VERSION}.tar.gz"
                download_source(archive, index_url)
                source = extract_source(archive, work)
                ready = work / "ready"
                ready.mkdir()
                vs_path = build_extension(source, work, ready / "_message.pyd")
                metadata = dict(expected, vs_path=vs_path, pyd_sha256=digest(ready / "_message.pyd"))
                (ready / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
                if directory.exists():
                    directory.rename(work / "invalid-cache")
                ready.rename(directory)
            print(f"Protobuf upb: built cache {directory}", flush=True)
        else:
            print(f"Protobuf upb: verified cache hit {directory}; no compilation", flush=True)
        target = overlay / "google" / "_upb" / "_message.pyd"
        target.parent.mkdir(parents=True)
        shutil.copyfile(directory / "_message.pyd", target)
    settings = dict(variant="on", pyd_sha256=metadata["pyd_sha256"], sdist_sha256=PROTOBUF_SDIST_SHA256,
                    protobuf_version=PROTOBUF_VERSION, python=sys.executable)
    root = overlay / "_protobuf_upb"
    root.mkdir()
    (root / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    return identity(overlay)


def identity(overlay):
    check_runtime()
    settings = json.loads((overlay / "_protobuf_upb" / "settings.json").read_text(encoding="utf-8"))
    target = overlay / "google" / "_upb" / "_message.pyd"
    if (settings.get("variant") != "on" or settings.get("sdist_sha256") != PROTOBUF_SDIST_SHA256
            or settings.get("protobuf_version") != PROTOBUF_VERSION
            or not os.path.samefile(settings["python"], sys.executable)
            or digest(target) != settings.get("pyd_sha256")):
        raise ValueError("Protobuf overlay identity or extension SHA-256 mismatch")
    return dict(protobuf_upb="on", protobuf_upb_impl="upb", protobuf_upb_sha256=settings["pyd_sha256"],
                protobuf_upb_path=str(target), protobuf_sdist_sha256=PROTOBUF_SDIST_SHA256)


def verify_loaded(overlay):
    expected = identity(overlay)
    module = import_module("google._upb._message")
    api = import_module("google.protobuf.internal.api_implementation")
    if Path(module.__file__).resolve(strict=True) != Path(expected["protobuf_upb_path"]) or api.Type() != "upb":
        raise RuntimeError("The requested native protobuf upb overlay did not activate")
    return expected
