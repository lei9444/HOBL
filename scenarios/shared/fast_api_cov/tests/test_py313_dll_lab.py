# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Unit tests for Windows ARM64 Clang-CL 23 PGO+LTO python313.dll builder, patcher, toolset detection and cache."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("py313_dll_lab_fixture", ROOT / "hobl_py313_dll_lab.py")
dll_lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dll_lab)


class Py313DllLabTests(unittest.TestCase):
    def test_pinned_patch_digest_and_source_url_validation(self):
        self.assertEqual(dll_lab.verify_patch_source(), dll_lab.PATCH_SHA256)
        self.assertEqual(dll_lab.validate_src_url(dll_lab.PYTHON_SRC_URL), dll_lab.PYTHON_SRC_URL)
        for bad in (
            "http://www.python.org/ftp/python/3.13.17/Python-3.13.17.tar.xz",
            "https://evil.example/Python-3.13.17.tar.xz",
            "https://user:pass@www.python.org/ftp/python/3.13.17/Python-3.13.17.tar.xz",
            "https://www.python.org:444/ftp/python/3.13.17/Python-3.13.17.tar.xz",
        ):
            with self.subTest(url=bad), self.assertRaisesRegex(ValueError, "URL"):
                dll_lab.validate_src_url(bad)

    def test_detect_platform_toolset_prefers_v143_else_highest_v14x(self):
        with tempfile.TemporaryDirectory(prefix="vs-toolset-") as temp:
            vs = Path(temp)
            with self.assertRaisesRegex(FileNotFoundError, "PlatformToolset"):
                dll_lab.detect_platform_toolset(vs)
            (vs / "MSBuild/Microsoft/VC/v180/Platforms/ARM64/PlatformToolsets/v145").mkdir(parents=True)
            self.assertEqual(dll_lab.detect_platform_toolset(vs), "v145")
            (vs / "MSBuild/Microsoft/VC/v180/Platforms/ARM64/PlatformToolsets/v146").mkdir(parents=True)
            self.assertEqual(dll_lab.detect_platform_toolset(vs), "v146")
            (vs / "MSBuild/Microsoft/VC/v170/Platforms/ARM64/PlatformToolsets/v143").mkdir(parents=True)
            self.assertEqual(dll_lab.detect_platform_toolset(vs), "v143")

    def test_pure_python_unified_patch_applier_exact_match_and_fail_fast(self):
        patch_text = (
            "--- a/dir/sample.c\n"
            "+++ b/dir/sample.c\n"
            "@@ -1,3 +1,4 @@\n"
            " int a = 1;\n"
            "-int b = 2;\n"
            "+int b = 20;\n"
            "+int c = 30;\n"
            " int d = 4;\n"
        )
        with tempfile.TemporaryDirectory(prefix="patch-test-") as temp:
            root = Path(temp)
            target = root / "dir" / "sample.c"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"int a = 1;\r\nint b = 2;\r\nint d = 4;\r\n")
            patched = dll_lab.apply_unified_patch(root, patch_text)
            self.assertEqual(patched, ["dir/sample.c"])
            self.assertEqual(target.read_bytes(), b"int a = 1;\r\nint b = 20;\r\nint c = 30;\r\nint d = 4;\r\n")
            # Re-applying to already patched file must fail fast without modifying disk.
            before = target.read_bytes()
            with self.assertRaisesRegex(ValueError, "mismatch"):
                dll_lab.apply_unified_patch(root, patch_text)
            self.assertEqual(target.read_bytes(), before)
            # Unsafe path traversal rejected.
            bad_patch = "--- a/../escape.c\n+++ b/../escape.c\n@@ -1,1 +1,1 @@\n-a\n+b\n"
            with self.assertRaisesRegex(ValueError, "Unsafe"):
                dll_lab.apply_unified_patch(root, bad_patch)

    def test_runtime_guards_and_cache_key_compatibility(self):
        for bad in ("invalid", "stock_pgo", "hybrid_pgo", "stock_ltcg", "hybrid_ltcg"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "Invalid"):
                dll_lab.check_runtime(bad)
        with patch.object(dll_lab.sys, "platform", "win32"), \
                patch.object(dll_lab.sysconfig, "get_platform", return_value="win-amd64"):
            with self.assertRaisesRegex(ValueError, "Windows ARM64"):
                dll_lab.check_runtime("clang_hybrid_pgo")
        with patch.object(dll_lab.sys, "platform", "win32"), \
                patch.object(dll_lab.sysconfig, "get_platform", return_value="win-arm64"), \
                patch.object(dll_lab.sys, "version_info", (3, 12, 10)):
            with self.assertRaisesRegex(ValueError, "3.13.17"):
                dll_lab.check_runtime("clang_pgo")
        # Preserve exact DUT cache keys for clang_pgo, clang_hybrid_pgo, and distinct key for clang_hybrid_pgo_ng.
        self.assertEqual(dll_lab.cache_key("clang_pgo", "clang23", ""), "3.13.17-clang_pgo-clang23-00000000")
        self.assertEqual(dll_lab.cache_key("clang_hybrid_pgo", "clang23", dll_lab.PATCH_SHA256),
                         f"3.13.17-clang_hybrid_pgo-clang23-{dll_lab.PATCH_SHA256[:8]}")
        self.assertEqual(dll_lab.cache_key("clang_hybrid_pgo_ng", "clang23", dll_lab.PATCH_SHA256),
                         f"3.13.17-clang_hybrid_pgo_ng-{dll_lab.NG_CACHE_TAG}-clang23-{dll_lab.PATCH_SHA256[:8]}")
        self.assertNotEqual(
            dll_lab.cache_key("clang_hybrid_pgo", "clang23", dll_lab.PATCH_SHA256),
            dll_lab.cache_key("clang_hybrid_pgo_ng", "clang23", dll_lab.PATCH_SHA256),
        )

    def test_clang_pgo_url_guards_dependents_cache_and_vcxproj_parser(self):
        from urllib.request import Request
        # Approved initial URL and redirect hosts.
        self.assertEqual(dll_lab.validate_llvm_url(dll_lab.LLVM_MSI_URL), dll_lab.LLVM_MSI_URL)
        for bad in (
            "http://github.com/llvm/llvm-project/releases/download/llvmorg-23.1.7/LLVM-23.1.7-woa64.msi",
            "https://evil.example/LLVM-23.1.7-woa64.msi",
            "https://github.com/other/repo/releases/download/v1/LLVM.msi",
            "https://user:pass@github.com/llvm/llvm-project/releases/download/llvmorg-23.1.7/LLVM-23.1.7-woa64.msi",
        ):
            with self.subTest(url=bad), self.assertRaisesRegex(ValueError, "URL"):
                dll_lab.validate_llvm_url(bad)
        handler = dll_lab._ApprovedLlvmRedirectHandler()
        for ok_host in ("https://objects.githubusercontent.com/abc", "https://release-assets.githubusercontent.com/abc"):
            self.assertEqual(dll_lab.validate_llvm_url(ok_host, allow_redirect_hosts=True), ok_host)
        with self.assertRaisesRegex(ValueError, "Unapproved"):
            handler.redirect_request(
                Request(dll_lab.LLVM_MSI_URL), None, 302, "", {},
                "https://evil.example/LLVM-23.1.7-woa64.msi",
            )

        # verify_no_unexpected_dependents allows Windows/CRT DLLs and rejects clang_rt/llvm/pgort.
        clean_out = (
            "  Image has the following dependencies:\n\n"
            "    VERSION.dll\n"
            "    KERNEL32.dll\n"
            "    VCRUNTIME140.dll\n\n"
            "  Summary\n"
        )
        with patch.object(dll_lab, "_run_in_vs_env", return_value=clean_out):
            deps = dll_lab.verify_no_unexpected_dependents(Path("vs"), Path("python313.dll"), Path("."))
        self.assertEqual(deps, ["VERSION.dll", "KERNEL32.dll", "VCRUNTIME140.dll"])
        dirty_out = clean_out.replace("VERSION.dll", "clang_rt.profile-aarch64.dll")
        with patch.object(dll_lab, "_run_in_vs_env", return_value=dirty_out):
            with self.assertRaisesRegex(RuntimeError, "unexpected runtime/profiler DLL"):
                dll_lab.verify_no_unexpected_dependents(Path("vs"), Path("python313.dll"), Path("."))

        # check_runtime pins patch_sha256 for clang_hybrid_pgo only, and cached_metadata enforces Clang PGO fields.
        with patch.object(dll_lab.sys, "platform", "win32"), \
                patch.object(dll_lab.sysconfig, "get_platform", return_value="win-arm64"), \
                patch.object(dll_lab.sys, "version_info", (3, 13, 17)):
            self.assertEqual(dll_lab.check_runtime("clang_pgo")["patch_sha256"], "")
            self.assertEqual(dll_lab.check_runtime("clang_hybrid_pgo")["patch_sha256"], dll_lab.PATCH_SHA256)

        with tempfile.TemporaryDirectory(prefix="clang-cache-") as temp:
            entry = Path(temp) / "entry"
            entry.mkdir()
            dll = entry / "python313.dll"
            dll.write_bytes(b"fake-clang-pgo-dll")
            expected = {
                "python_version": "3.13.17",
                "architecture": "win-arm64",
                "variant": "clang_hybrid_pgo",
                "src_sha256": dll_lab.PYTHON_SRC_SHA256,
                "patch_sha256": dll_lab.PATCH_SHA256,
                "toolset": "clang23",
            }
            valid = {
                **expected,
                "llvm_version": dll_lab.LLVM_VERSION,
                "dll_sha256": dll_lab.digest(dll),
                "pgo": True,
                "lto": True,
                "ltcg": False,
                "computed_gotos": True,
                "lse": True,
                "profraw_count": 57,
            }
            (entry / "metadata.json").write_text(json.dumps(valid), encoding="utf-8")
            self.assertEqual(dll_lab.cached_metadata(entry, expected)["dll_sha256"], valid["dll_sha256"])
            for field, bad_val in (("pgo", False), ("lto", False), ("computed_gotos", False), ("lse", False),
                                   ("profraw_count", 0), ("llvm_version", "22.0.0"), ("dll_sha256", "0" * 64)):
                (entry / "metadata.json").write_text(json.dumps(dict(valid, **{field: bad_val})), encoding="utf-8")
                with self.subTest(field=field):
                    self.assertIsNone(dll_lab.cached_metadata(entry, expected))

    def test_zlib_ng_url_guards_dependents_and_ng_cache_metadata(self):
        from urllib.request import Request
        self.assertEqual(dll_lab.validate_zlib_ng_url(dll_lab.ZLIB_NG_URL), dll_lab.ZLIB_NG_URL)
        for bad in (
            "http://github.com/zlib-ng/zlib-ng/releases/download/2.3.3/zlib-ng-win-arm64-compat.zip",
            "https://evil.example/zlib-ng-win-arm64-compat.zip",
            "https://github.com/other/repo/releases/download/2.3.3/zlib.zip",
            "https://user:pass@github.com/zlib-ng/zlib-ng/releases/download/2.3.3/zlib-ng-win-arm64-compat.zip",
        ):
            with self.subTest(url=bad), self.assertRaisesRegex(ValueError, "URL"):
                dll_lab.validate_zlib_ng_url(bad)
        handler = dll_lab._ApprovedZlibNgRedirectHandler()
        for ok_host in ("https://objects.githubusercontent.com/z", "https://release-assets.githubusercontent.com/z"):
            self.assertEqual(dll_lab.validate_zlib_ng_url(ok_host, allow_redirect_hosts=True), ok_host)
        with self.assertRaisesRegex(ValueError, "Unapproved"):
            handler.redirect_request(Request(dll_lab.ZLIB_NG_URL), None, 302, "", {}, "https://evil.example/z.zip")

        # verify_no_unexpected_dependents rejects dynamic zlib1.dll as well as clang_rt/llvm/pgort.
        dirty_zlib = (
            "  Image has the following dependencies:\n\n"
            "    KERNEL32.dll\n"
            "    zlib1.dll\n\n"
            "  Summary\n"
        )
        with patch.object(dll_lab, "_run_in_vs_env", return_value=dirty_zlib):
            with self.assertRaisesRegex(RuntimeError, "unexpected runtime/profiler DLL"):
                dll_lab.verify_no_unexpected_dependents(Path("vs"), Path("python313.dll"), Path("."))

        # NG cached_metadata enforces zlib_impl, zlib_ng_sha256, arch_flag, and opt_flag.
        with tempfile.TemporaryDirectory(prefix="ng-cache-") as temp:
            entry = Path(temp) / "ng"
            entry.mkdir()
            dll = entry / "python313.dll"
            dll.write_bytes(b"fake-ng-dll")
            expected = {
                "python_version": "3.13.17",
                "architecture": "win-arm64",
                "variant": "clang_hybrid_pgo_ng",
                "src_sha256": dll_lab.PYTHON_SRC_SHA256,
                "patch_sha256": dll_lab.PATCH_SHA256,
                "toolset": "clang23",
            }
            valid = {
                **expected,
                "llvm_version": dll_lab.LLVM_VERSION,
                "dll_sha256": dll_lab.digest(dll),
                "pgo": True,
                "lto": True,
                "ltcg": False,
                "computed_gotos": True,
                "lse": True,
                "profraw_count": 60,
                "arch_flag": "-mcpu=native",
                "opt_flag": "/clang:-O3",
                "zlib_impl": f"zlib-ng-{dll_lab.ZLIB_NG_VERSION}",
                "zlib_ng_sha256": dll_lab.ZLIB_NG_SHA256,
                "ng_cache_tag": dll_lab.NG_CACHE_TAG,
                "vp_counters": dll_lab.NG_VP_COUNTERS_PER_SITE,
            }
            (entry / "metadata.json").write_text(json.dumps(valid), encoding="utf-8")
            self.assertIsNotNone(dll_lab.cached_metadata(entry, expected))
            for field, bad_val in (("zlib_impl", "zlib-1.3.1"), ("zlib_ng_sha256", "0" * 64),
                                   ("ng_cache_tag", "ng1"), ("vp_counters", "8"),
                                   ("arch_flag", ""), ("opt_flag", "")):
                (entry / "metadata.json").write_text(json.dumps(dict(valid, **{field: bad_val})), encoding="utf-8")
                with self.subTest(field=field):
                    self.assertIsNone(dll_lab.cached_metadata(entry, expected))

    def test_probe_clang_ng_flags_vp_counters_and_fallback(self):
        with tempfile.TemporaryDirectory(prefix="ng-probe-") as temp:
            wd = Path(temp)

            def fake_run_ok(cmd, **kwargs):
                for arg in cmd:
                    if arg.startswith("/Fo"):
                        Path(arg[3:]).write_bytes(b"obj")
                return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

            with patch.object(dll_lab.subprocess, "run", side_effect=fake_run_ok):
                arch, opt, omit_fp, vp = dll_lab.probe_clang_ng_flags(Path("clang-cl.exe"), {}, wd)
            self.assertEqual(arch, "-mcpu=native")
            self.assertEqual(opt, "/clang:-O3")
            self.assertEqual(omit_fp, "-fomit-frame-pointer")
            self.assertEqual(vp, ["-mllvm", f"-vp-counters-per-site={dll_lab.NG_VP_COUNTERS_PER_SITE}"])

            def fake_run_no_vp(cmd, **kwargs):
                if "-vp-counters-per-site=8" in cmd:
                    return type("R", (), {"returncode": 1, "stdout": "", "stderr": "unsupported"})()
                return fake_run_ok(cmd, **kwargs)

            with patch.object(dll_lab.subprocess, "run", side_effect=fake_run_no_vp):
                _, _, _, vp_fallback = dll_lab.probe_clang_ng_flags(Path("clang-cl.exe"), {}, wd)
            self.assertEqual(vp_fallback, [])


if __name__ == "__main__":
    unittest.main()
