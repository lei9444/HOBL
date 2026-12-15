# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Unit tests for Windows ARM64 MSVC PGO python313.dll builder, patcher, toolset detection and cache."""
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

    @staticmethod
    def _fake_pe(machine=0xAA64):
        header = bytearray(64)
        header[0:2] = b"MZ"
        header[60:64] = (64).to_bytes(4, "little")
        return bytes(header) + b"PE\x00\x00" + machine.to_bytes(2, "little")

    def test_find_pgort140_matches_toolset_family_and_host_preference(self):
        arm64_pe = self._fake_pe(0xAA64)
        x64_pe = self._fake_pe(0x8664)
        with tempfile.TemporaryDirectory(prefix="vs-pgort-") as temp:
            vs = Path(temp)
            p143_x64 = vs / "VC/Tools/MSVC/14.42.34433/bin/Hostx64/arm64/pgort140.dll"
            p143_arm = vs / "VC/Tools/MSVC/14.42.34433/bin/Hostarm64/arm64/pgort140.dll"
            p145_arm = vs / "VC/Tools/MSVC/14.52.37025/bin/Hostarm64/arm64/pgort140.dll"
            p145_wrong_arch = vs / "VC/Tools/MSVC/14.59.99999/bin/Hostarm64/arm64/pgort140.dll"
            for p in (p143_x64, p143_arm, p145_arm):
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(arm64_pe)
            p145_wrong_arch.parent.mkdir(parents=True, exist_ok=True)
            p145_wrong_arch.write_bytes(x64_pe)
            self.assertEqual(dll_lab.find_pgort140(vs, "v143"), p143_arm)
            self.assertEqual(dll_lab.find_pgort140(vs, "v145"), p145_arm)

    def test_find_pgort140_supports_vs2022_bin_arm64_layout_without_host_dir(self):
        arm64_pe = self._fake_pe(0xAA64)
        with tempfile.TemporaryDirectory(prefix="vs2022-pgort-") as temp:
            vs = Path(temp)
            p_older = vs / "VC/Tools/MSVC/14.42.34433/bin/arm64/pgort140.dll"
            p_newer = vs / "VC/Tools/MSVC/14.44.35207/bin/arm64/pgort140.dll"
            for p in (p_older, p_newer):
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(arm64_pe)
            self.assertEqual(dll_lab.find_pgort140(vs, "v143"), p_newer)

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

    def test_runtime_guards_pgu_header_and_cache_validation(self):
        with self.assertRaisesRegex(ValueError, "Invalid"):
            dll_lab.check_runtime("invalid")
        with patch.object(dll_lab.sys, "platform", "win32"), \
                patch.object(dll_lab.sysconfig, "get_platform", return_value="win-amd64"):
            with self.assertRaisesRegex(ValueError, "Windows ARM64"):
                dll_lab.check_runtime("hybrid_pgo")
        with patch.object(dll_lab.sys, "platform", "win32"), \
                patch.object(dll_lab.sysconfig, "get_platform", return_value="win-arm64"), \
                patch.object(dll_lab.sys, "version_info", (3, 14, 10)):
            with self.assertRaisesRegex(ValueError, "3.13.17"):
                dll_lab.check_runtime("stock_pgo")

        # PGU header check accepts (PGU) and rejects PGI-only output.
        with patch.object(dll_lab, "_run_in_vs_env", return_value="6B20B263 coffgrp 400 50475500 (PGU)"):
            self.assertTrue(dll_lab.verify_pgu_header(Path("vs"), Path("python313.dll"), Path(".")))
        with patch.object(dll_lab, "_run_in_vs_env", return_value="6B20B263 coffgrp 400 50474900 (PGI) POGO"):
            with self.assertRaisesRegex(RuntimeError, "PGU"):
                dll_lab.verify_pgu_header(Path("vs"), Path("python313.dll"), Path("."))

        # Cache metadata validation checks every required field and DLL digest.
        with tempfile.TemporaryDirectory(prefix="cache-meta-") as temp:
            entry = Path(temp) / "entry"
            entry.mkdir()
            dll = entry / "python313.dll"
            dll.write_bytes(b"fake-pgu-dll")
            expected = {
                "python_version": "3.13.17",
                "architecture": "win-arm64",
                "variant": "hybrid_pgo",
                "src_sha256": dll_lab.PYTHON_SRC_SHA256,
                "patch_sha256": dll_lab.PATCH_SHA256,
                "toolset": "v145",
            }
            valid = {
                **expected,
                "dll_sha256": dll_lab.digest(dll),
                "pgo_verified": True,
                "pgc_count": 2,
                "pgu_header": True,
            }
            (entry / "metadata.json").write_text(json.dumps(valid), encoding="utf-8")
            self.assertEqual(dll_lab.cached_metadata(entry, expected)["dll_sha256"], valid["dll_sha256"])
            for field, bad_val in (("toolset", "v143"), ("variant", "stock_pgo"), ("pgc_count", 0),
                                   ("pgu_header", False), ("dll_sha256", "0" * 64)):
                (entry / "metadata.json").write_text(json.dumps(dict(valid, **{field: bad_val})), encoding="utf-8")
                with self.subTest(field=field):
                    self.assertIsNone(dll_lab.cached_metadata(entry, expected))


if __name__ == "__main__":
    unittest.main()
