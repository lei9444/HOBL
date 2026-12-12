# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Lazy Windows stdlib experiments: no imports of platform/mimetypes until used."""
import sys
from importlib.machinery import PathFinder


_flags = {}
_patched = {}
_finder = None
_query_key = None


def _registry_extension(key):
    """Read key spelling without enumeration: HKCR lookup itself is case-insensitive."""
    import ctypes
    from ctypes import wintypes

    global _query_key
    if _query_key is None:
        query = ctypes.WinDLL("ntdll").NtQueryKey
        query.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG))
        query.restype = ctypes.c_long
        _query_key = query
    needed = wintypes.ULONG()
    buffer = ctypes.create_string_buffer(2048)
    status = _query_key(int(key), 3, buffer, len(buffer), ctypes.byref(needed))
    if status and 2048 < needed.value <= 65536:
        buffer = ctypes.create_string_buffer(needed.value)
        status = _query_key(int(key), 3, buffer, len(buffer), ctypes.byref(needed))
    if status:
        raise OSError(f"Cannot read registry key spelling (NTSTATUS {status:#x})")
    length = int.from_bytes(buffer.raw[:4], "little")
    if length % 2 or length > len(buffer) - 4:
        raise OSError("Invalid registry key name length")
    return buffer.raw[4:4 + length].decode("utf-16-le").rsplit("\\", 1)[-1]


def _patch_platform(module):
    import os
    import winreg

    original_version = module._win32_ver
    original_machine = module._get_machine_win32
    original_processor = module._Processor.get_win32

    def version(version, csd, ptype):
        original = version, csd, ptype
        try:
            winver = sys.getwindowsversion()
            numbers = winver.platform_version or winver[:3]
            with winreg.OpenKeyEx(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as key:
                ptype, kind = winreg.QueryValueEx(key, "CurrentType")
                # platform_version can lag the actual build on Windows Insider images.
                if numbers != winver[:3]:
                    numbers = (winreg.QueryValueEx(key, "CurrentMajorVersionNumber")[0],
                               winreg.QueryValueEx(key, "CurrentMinorVersionNumber")[0],
                               int(winreg.QueryValueEx(key, "CurrentBuildNumber")[0]))
            if (len(numbers) != 3 or not all(isinstance(n, int) and n >= 0 for n in numbers)
                    or not numbers[0] or kind != winreg.REG_SZ or not isinstance(ptype, str) or not ptype):
                raise AttributeError("Incomplete Windows version data")
            csd = f"SP{winver.service_pack_major}"
            if winver.service_pack_minor:
                csd += f".{winver.service_pack_minor}"
            return ".".join(map(str, numbers)), csd, ptype, getattr(winver, "product_type", 1) == 1
        except (OSError, AttributeError, TypeError, ValueError):
            return original_version(*original)

    def machine():
        return os.environ.get("PROCESSOR_ARCHITEW6432") or os.environ.get("PROCESSOR_ARCHITECTURE") or original_machine()

    def processor():
        return os.environ.get("PROCESSOR_IDENTIFIER") or original_processor()

    module._win32_ver = version
    module._get_machine_win32 = machine
    module._Processor.get_win32 = staticmethod(processor)
    module._uname_cache = None
    module._platform_cache.clear()
    return {"_win32_ver": version, "_get_machine_win32": machine, "_Processor.get_win32": processor}


def _patch_mimetypes(module):
    import os
    import posixpath
    import threading
    import winreg

    cls = module.MimeTypes
    original_init = module.init
    original_add = cls.add_type
    original_read = cls.read_windows_registry
    original_reverse = cls.guess_all_extensions
    init_lock = threading.RLock()

    def materialize(db):
        if not getattr(db, "_hobl_winreg_deferred", False):
            return
        with db._hobl_winreg_lock:
            if not db._hobl_winreg_deferred:
                return
            # Rebuild registry insertion order before replaying knownfiles/user overrides.
            full = cls()
            full.types_map = tuple(dict(mapping) for mapping in db._hobl_winreg_initial)
            full.types_map_inv = tuple({key: list(exts) for key, exts in mapping.items()} for mapping in db._hobl_winreg_inverse)
            original_read(full)
            for args in db._hobl_winreg_overrides:
                original_add(full, *args)
            for old, new in zip(db.types_map, full.types_map):
                old.clear()
                old.update(new)
            for old, new in zip(db.types_map_inv, full.types_map_inv):
                old.clear()
                old.update(new)
            db._hobl_winreg_deferred = False
            db._hobl_winreg_initial = db._hobl_winreg_inverse = db._hobl_winreg_overrides = None

    def add_type(db, mtype, ext, strict=True):
        if getattr(db, "_hobl_winreg_deferred", False):
            with db._hobl_winreg_lock:
                if db._hobl_winreg_deferred and mtype:
                    db._hobl_winreg_overrides.append((mtype, ext, strict))
                    if strict and ext == ext.lower():
                        db._hobl_winreg_queried.add(ext.lower())
                return original_add(db, mtype, ext, strict)
        return original_add(db, mtype, ext, strict)

    def query(db, path, splitext):
        if not getattr(db, "_hobl_winreg_deferred", False):
            return
        base, ext = splitext(path)
        while ext.lower() in db.suffix_map:
            base, ext = splitext(base + db.suffix_map[ext.lower()])
        if ext in db.encodings_map:
            _, ext = splitext(base)
        ext = ext.lower()
        if not ext.startswith(".") or "\0" in ext:
            return
        with db._hobl_winreg_lock:
            if not db._hobl_winreg_deferred or ext in db._hobl_winreg_queried:
                return
            try:
                with winreg.OpenKeyEx(winreg.HKEY_CLASSES_ROOT, ext) as key:
                    mtype, kind = winreg.QueryValueEx(key, "Content Type")
                    if kind == winreg.REG_SZ:
                        try:
                            spelling = _registry_extension(key)
                        except OSError:
                            materialize(db)
                            return
                        original_add(db, mtype, spelling, True)
            except OSError:
                pass  # Missing/unreadable registry entries are ignored by the stock scanner too.
            db._hobl_winreg_queried.add(ext)

    def init(files=None):
        with init_lock:
            if files is not None:
                if module._db is not None:
                    materialize(module._db)
                return original_init(files)
            module.inited = True
            db = cls()
            db._hobl_winreg_lock = threading.RLock()
            db._hobl_winreg_queried = set()
            db._hobl_winreg_overrides = []
            db._hobl_winreg_initial = tuple(dict(mapping) for mapping in db.types_map)
            db._hobl_winreg_inverse = tuple({key: list(exts) for key, exts in mapping.items()} for mapping in db.types_map_inv)
            db._hobl_winreg_deferred = True
            for file in module.knownfiles:
                if os.path.isfile(file):
                    db.read(file)
            module.encodings_map = db.encodings_map
            module.suffix_map = db.suffix_map
            module.types_map = db.types_map[True]
            module.common_types = db.types_map[False]
            module._db = db

    def read_registry(db, strict=True):
        materialize(db)
        return original_read(db, strict)

    def reverse(db, mtype, strict=True):
        materialize(db)
        return original_reverse(db, mtype, strict)

    patched = {"init": init, "MimeTypes.add_type": add_type,
               "MimeTypes.read_windows_registry": read_registry, "MimeTypes.guess_all_extensions": reverse}
    if hasattr(cls, "_guess_file_type"):
        original_guess = cls._guess_file_type

        def guess_file(db, path, strict, splitext):
            query(db, path, splitext)
            return original_guess(db, path, strict, splitext)

        cls._guess_file_type = guess_file
        patched["MimeTypes._guess_file_type"] = guess_file
    else:
        original_guess = cls.guess_type

        def guess_type(db, url, strict=True):
            url = os.fspath(url)
            parsed = module.urllib.parse.urlparse(url)
            if parsed.scheme and len(parsed.scheme) > 1:
                if parsed.scheme != "data":
                    query(db, parsed.path, posixpath.splitext)
            else:
                query(db, os.path.splitdrive(url)[1], posixpath.splitext)
            return original_guess(db, url, strict)

        cls.guess_type = guess_type
        patched["MimeTypes.guess_type"] = guess_type
    cls.add_type = add_type
    cls.read_windows_registry = read_registry
    cls.guess_all_extensions = reverse
    module.init = init
    return patched


class _Loader:
    def __init__(self, loader, name):
        self.loader, self.name = loader, name

    def create_module(self, spec):
        return self.loader.create_module(spec)

    def exec_module(self, module):
        self.loader.exec_module(module)
        _patched[self.name] = (_patch_platform if self.name == "platform" else _patch_mimetypes)(module)

    def __getattr__(self, name):
        return getattr(self.loader, name)


class _Finder:
    def find_spec(self, fullname, path=None, target=None):
        if not _flags.get(fullname):
            return None
        spec = PathFinder.find_spec(fullname, path, target)
        if spec is None or spec.loader is None or not hasattr(spec.loader, "exec_module"):
            raise RuntimeError(f"Cannot install Windows stdlib overlay for {fullname}")
        spec.loader = _Loader(spec.loader, fullname)
        return spec


def activate(win_fast_platform=False, win_lazy_mimetypes=False):
    global _finder
    if sys.platform != "win32":
        raise ValueError("Windows stdlib overlays require native Windows")
    wanted = {"platform": win_fast_platform, "mimetypes": win_lazy_mimetypes}
    if _finder is not None:
        if wanted != _flags:
            raise RuntimeError("Windows stdlib overlay selections changed after activation")
        return
    _flags.update(wanted)
    _finder = _Finder()
    index = sys.meta_path.index(PathFinder)
    sys.meta_path.insert(index, _finder)
    for name, enabled in wanted.items():
        if enabled and name in sys.modules:
            _patched[name] = (_patch_platform if name == "platform" else _patch_mimetypes)(sys.modules[name])


def verify(win_fast_platform, win_lazy_mimetypes):
    if _flags != {"platform": win_fast_platform, "mimetypes": win_lazy_mimetypes} or _finder not in sys.meta_path:
        raise RuntimeError("Windows stdlib startup selections do not match")
    for name, functions in _patched.items():
        module = sys.modules.get(name)
        if module is None:
            continue  # A subsequent import is handled by the still-installed finder.
        for dotted, expected in functions.items():
            actual = module
            for part in dotted.split("."):
                actual = getattr(actual, part, None)
            if actual is not expected:
                raise RuntimeError(f"Windows stdlib hook was replaced: {name}.{dotted}")
