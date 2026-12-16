# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Source-only ARM64 Argon2 NEON build, cache integrity, KAT, approved-feed and overlay tests."""
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import sysconfig
import tempfile
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("argon2_neon_fixture", ROOT / "hobl_argon2_neon.py")
argon2_neon = importlib.util.module_from_spec(spec)
spec.loader.exec_module(argon2_neon)
ARM64 = sys.platform == "win32" and sysconfig.get_platform() == "win-arm64"


def _has_argon2_bindings():
    try:
        from importlib.metadata import distribution
        return distribution("argon2-cffi-bindings").version == argon2_neon.ARGON2_VERSION
    except Exception:
        return False


class Argon2NeonTests(unittest.TestCase):
    def test_public_sources_and_redirects_rejected_before_network_access(self):
        from urllib.request import Request
        for url in ("https://pypi.org/simple", "https://files.pythonhosted.org/archive.tar.gz",
                    "http://packagefeedproxy.microsoft.io/pypi/simple",
                    "https://packagefeedproxy.microsoft.io.evil.test/pypi/simple",
                    "https://user:secret@packagefeedproxy.microsoft.io/pypi/simple",
                    "https://packagefeedproxy.microsoft.io:444/pypi/simple"):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "approved"):
                argon2_neon.approved_url(url, index=True)
        for public_link in ("https://files.pythonhosted.org/argon2_cffi_bindings-25.1.0.tar.gz",
                            "https://ms-feed-25.pkgs.visualstudio.com.evil.test/argon2_cffi_bindings-25.1.0.tar.gz"):
            page = io.BytesIO(f'<a href="{public_link}">source</a>'.encode())
            opener = Mock()
            opener.open.return_value = page
            with patch("urllib.request.build_opener", return_value=opener), self.assertRaisesRegex(ValueError, "approved"):
                argon2_neon.download_source(Path("must-not-exist.tar.gz"), argon2_neon.DEFAULT_INDEX)
            self.assertEqual(opener.open.call_count, 1)
        with patch("urllib.request.build_opener", side_effect=RuntimeError("stop before request")) as factory:
            with self.assertRaisesRegex(RuntimeError, "stop"):
                argon2_neon.download_source(Path("unused"), argon2_neon.DEFAULT_INDEX)
        redirect = factory.call_args.args[0]
        with self.assertRaisesRegex(ValueError, "approved"):
            redirect.redirect_request(Request(argon2_neon.DEFAULT_INDEX), None, 303, "", {},
                                      "https://files.pythonhosted.org/argon2_cffi_bindings-25.1.0.tar.gz")

    def test_source_hash_and_core_c_patch_guards(self):
        with tempfile.TemporaryDirectory(prefix="argon2-bad-source-") as temp:
            archive = Path(temp) / "bad.tar.gz"
            archive.write_bytes(b"not the pinned archive")
            with patch("tarfile.open", side_effect=AssertionError("unverified archive opened")):
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    argon2_neon.extract_source(archive, Path(temp) / "extracted")
            # core.c replacement must fail fast if SecureZeroMemory count != 1.
            for content in ("no match here", "SecureZeroMemory(v, n);\nSecureZeroMemory(v, n);\n"):
                src_root = Path(temp) / f"src-{abs(hash(content))}"
                (src_root / "extras" / "libargon2" / "src" / "blake2").mkdir(parents=True)
                (src_root / "extras" / "libargon2" / "src" / "core.c").write_text(content, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "Expected 1 occurrence"):
                    argon2_neon.patch_sources(src_root)
            # pool mode fails fast if core.c memory or fill_memory_blocks anchor is missing.
            pool_bad = Path(temp) / "src-pool-bad"
            (pool_bad / "extras" / "libargon2" / "src" / "blake2").mkdir(parents=True)
            (pool_bad / "extras" / "libargon2" / "src" / "core.c").write_text("SecureZeroMemory(v, n);\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Expected 1 occurrence of allocate_memory/free_memory"):
                argon2_neon.patch_sources(pool_bad, variant="pool")
            with self.assertRaisesRegex(ValueError, "Unknown Argon2 NEON variant"):
                argon2_neon.check_runtime(variant="invalid")

    def test_architecture_package_and_development_file_guards(self):
        for platform, architecture in (("darwin", "macosx-11.0-arm64"), ("win32", "win-amd64")):
            with patch.object(argon2_neon.sys, "platform", platform), \
                    patch.object(argon2_neon.sysconfig, "get_platform", return_value=architecture):
                with self.assertRaisesRegex(ValueError, "Windows ARM64"):
                    argon2_neon.check_runtime()
        with patch.object(argon2_neon.sys, "platform", "win32"), \
                patch.object(argon2_neon.sysconfig, "get_platform", return_value="win-arm64"), \
                patch.object(argon2_neon, "distribution", return_value=Mock(version="21.2.0")):
            with self.assertRaisesRegex(ValueError, "installed argon2-cffi-bindings"):
                argon2_neon.check_runtime()
        with tempfile.TemporaryDirectory(prefix="argon2-missing-headers-") as temp, \
                patch.object(argon2_neon.sys, "base_prefix", temp), \
                patch.object(argon2_neon, "find_vs", side_effect=AssertionError("VS invoked without headers")):
            with self.assertRaisesRegex(FileNotFoundError, "development files"):
                argon2_neon.build_extension(Path(temp), Path(temp), Path(temp) / "_ffi.pyd")

    @unittest.skipUnless(ARM64 and _has_argon2_bindings(), "Requires native Windows ARM64 compiler and argon2-cffi-bindings 25.1.0")
    def test_native_build_cache_hit_kat_and_tamper_detection(self):
        with tempfile.TemporaryDirectory(prefix="hobl argon2 native ") as temp:
            root = Path(temp)
            cache = root / "cache with spaces"
            first = root / "first"
            first.mkdir()
            argon2_neon.prepare(first, cache)
            directory, = (path for path in cache.iterdir() if path.is_dir())
            metadata = json.loads((directory / "metadata.json").read_text())
            self.assertEqual(metadata["pyd_sha256"], argon2_neon.digest(directory / "_ffi.pyd"))
            expected = argon2_neon.check_runtime(check_sources=True)
            self.assertTrue(all(metadata[key] == value for key, value in expected.items()))
            self.assertTrue(Path(metadata["vs_path"]).is_dir())
            # Cache hit needs neither network nor compiler.
            second = root / "second"
            second.mkdir()
            with patch.object(argon2_neon, "download_source", side_effect=AssertionError("cache downloaded")), \
                    patch.object(argon2_neon, "build_extension", side_effect=AssertionError("cache compiled")):
                argon2_neon.prepare(second, cache)
            self.assertEqual((first / "_argon2_cffi_bindings" / "_ffi.pyd").read_bytes(),
                             (second / "_argon2_cffi_bindings" / "_ffi.pyd").read_bytes())
            # Subprocess verifies real overlay load + KAT.
            code = (
                f"import importlib.util, pathlib\n"
                f"spec = importlib.util.spec_from_file_location('a2', {str(ROOT / 'hobl_argon2_neon.py')!r})\n"
                f"mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)\n"
                f"res = mod.verify_loaded(pathlib.Path({str(second)!r}))\n"
                f"assert res['argon2_neon'] == 'on'\n"
            )
            result = subprocess.run([sys.executable, "-B", "-c", code],
                                    env={**os.environ, "PYTHONPATH": str(second)},
                                    capture_output=True, encoding="utf-8", errors="replace", timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            # Metadata mismatch invalidates cache.
            for field in ("python_version", "python_abi", "sdist_sha256", "neon_hdr_sha256", "neon_src_sha256", "argon2_version"):
                (directory / "metadata.json").write_text(json.dumps(dict(metadata, **{field: "wrong"})))
                with self.subTest(field=field):
                    self.assertIsNone(argon2_neon.cached_metadata(directory, expected))
            (directory / "metadata.json").write_text(json.dumps(metadata))
            # Tampered overlay fails identity & verify_loaded.
            (second / "_argon2_cffi_bindings" / "_ffi.pyd").write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                argon2_neon.identity(second)
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                argon2_neon.verify_loaded(second)

    @unittest.skipUnless(ARM64 and _has_argon2_bindings(), "Requires native Windows ARM64 compiler and argon2-cffi-bindings 25.1.0")
    def test_pool_variant_distinct_cache_consecutive_and_concurrent_kat(self):
        with tempfile.TemporaryDirectory(prefix="hobl argon2 pool ") as temp:
            root = Path(temp)
            cache = root / "cache"
            on_dir = root / "on"
            pool_dir = root / "pool"
            pool_hit_dir = root / "pool_hit"
            for d in (on_dir, pool_dir, pool_hit_dir):
                d.mkdir()
            argon2_neon.prepare(on_dir, cache, variant="on")
            argon2_neon.prepare(pool_dir, cache, variant="pool")
            cache_dirs = sorted(p.name for p in cache.iterdir() if p.is_dir())
            self.assertEqual(len(cache_dirs), 2)
            self.assertTrue(any(name.endswith("-pool") for name in cache_dirs))
            self.assertTrue(any(not name.endswith("-pool") for name in cache_dirs))
            self.assertNotEqual(
                (on_dir / "_argon2_cffi_bindings" / "_ffi.pyd").read_bytes(),
                (pool_dir / "_argon2_cffi_bindings" / "_ffi.pyd").read_bytes(),
            )
            # Cache hit for pool mode requires neither download nor compilation.
            with patch.object(argon2_neon, "download_source", side_effect=AssertionError("pool cache downloaded")), \
                    patch.object(argon2_neon, "build_extension", side_effect=AssertionError("pool cache compiled")):
                argon2_neon.prepare(pool_hit_dir, cache, variant="pool")
            self.assertEqual(
                (pool_dir / "_argon2_cffi_bindings" / "_ffi.pyd").read_bytes(),
                (pool_hit_dir / "_argon2_cffi_bindings" / "_ffi.pyd").read_bytes(),
            )
            # Variant mismatch guard rejects 'on' when 'pool' is staged.
            with self.assertRaisesRegex(ValueError, "mismatch"):
                argon2_neon.identity(pool_hit_dir, expected_variant="on")
            # Subprocess runs consecutive m=65536,t=3,p=4 KAT + concurrent fallback + varying parallelism.
            code = (
                f"import importlib.util, pathlib\n"
                f"spec = importlib.util.spec_from_file_location('a2', {str(ROOT / 'hobl_argon2_neon.py')!r})\n"
                f"mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)\n"
                f"res = mod.verify_loaded(pathlib.Path({str(pool_hit_dir)!r}), expected_variant='pool')\n"
                f"assert res['argon2_neon'] == 'pool'\n"
                f"import _argon2_cffi_bindings as b\n"
                f"mod.verify_pool_kat(b)\n"
                f"# Also verify varying parallelism (p=2 after p=4, then p=6) works cleanly.\n"
                f"for p in (2, 4, 6, 4):\n"
                f"    rc, enc = mod._run_argon2id(b, b'password', b'somesalt12345678', 1, 1024, p, 32)\n"
                f"    assert rc == b.lib.ARGON2_OK and enc is not None, (p, rc)\n"
            )
            result = subprocess.run([sys.executable, "-B", "-c", code],
                                    env={**os.environ, "PYTHONPATH": str(pool_hit_dir)},
                                    capture_output=True, encoding="utf-8", errors="replace", timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
