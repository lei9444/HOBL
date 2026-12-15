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

    def test_verify_pgi_instrumented_and_stage_runtime_into_inst_dir(self):
        with tempfile.TemporaryDirectory(prefix="pgi-stage-") as temp:
            root = Path(temp)
            inst_dir = root / "instrumented"
            inst_dir.mkdir()
            inst_dll = inst_dir / "python313.dll"
            inst_dll.write_bytes(b"INSTRUMENTED_DLL")
            (inst_dir / "python313.pdb").write_bytes(b"INST_PDB")

            with patch.object(dll_lab, "_run_in_vs_env", side_effect=["pgort140.dll\n", "coffgrp (PGI)\n"]):
                with self.assertRaises(FileNotFoundError) as ctx:
                    dll_lab.verify_pgi_instrumented(
                        Path("vs"), inst_dir, inst_dll, root,
                        build_root=root, pgi_build_log="LINK : warning LNK0001 sample",
                    )
            self.assertIn("python313.pgd", str(ctx.exception))
            self.assertIn("pgort140.dll", str(ctx.exception))
            self.assertIn("LNK0001 sample", str(ctx.exception))

            # Fallback finds *.pgd elsewhere under build_root and copies it into inst_dir.
            alt_dir = root / "obj" / "pythoncore"
            alt_dir.mkdir(parents=True)
            (alt_dir / "python313.pgd").write_bytes(b"PGD_DATA")
            with patch.object(dll_lab, "_run_in_vs_env", side_effect=["pgort140.dll\n", "coffgrp (PGI)\n"]):
                info = dll_lab.verify_pgi_instrumented(Path("vs"), inst_dir, inst_dll, root, build_root=root)
            self.assertEqual((inst_dir / "python313.pgd").read_bytes(), b"PGD_DATA")
            self.assertTrue(info["pgort_import"])
            self.assertTrue(info["pgi_header"])
            self.assertEqual(info["pgd_size"], 8)

            with patch.object(dll_lab, "_run_in_vs_env", side_effect=["kernel32.dll\n", "no pgo info\n"]):
                with self.assertRaisesRegex(RuntimeError, "lacks PGO instrumentation"):
                    dll_lab.verify_pgi_instrumented(Path("vs"), inst_dir, inst_dll, root)

            # stage_runtime_into_dir preserves PGInstrument outputs and replaces partial Lib/test with full src Lib/test.
            runtime_dir = root / "runtime"
            (runtime_dir / "Lib" / "test").mkdir(parents=True)
            (runtime_dir / "Lib" / "test" / "partial.txt").write_text("stale", encoding="utf-8")
            (runtime_dir / "Lib" / "os.py").write_text("# os", encoding="utf-8")
            (runtime_dir / "DLLs").mkdir()
            (runtime_dir / "DLLs" / "_ssl.pyd").write_bytes(b"ssl")
            (runtime_dir / "python.exe").write_bytes(b"pyexe")
            (runtime_dir / "python313.dll").write_bytes(b"STOCK_DLL")
            (runtime_dir / "python313.dll.stock.bak").write_bytes(b"BAK")
            src_root = root / "src"
            (src_root / "Lib" / "test").mkdir(parents=True)
            (src_root / "Lib" / "test" / "__main__.py").write_text("# full test suite", encoding="utf-8")

            dll_lab.stage_runtime_into_dir(runtime_dir, src_root, inst_dir)
            self.assertEqual((inst_dir / "python313.dll").read_bytes(), b"INSTRUMENTED_DLL")
            self.assertEqual((inst_dir / "python313.pgd").read_bytes(), b"PGD_DATA")
            self.assertEqual((inst_dir / "python313.pdb").read_bytes(), b"INST_PDB")
            self.assertEqual((inst_dir / "python.exe").read_bytes(), b"pyexe")
            self.assertTrue((inst_dir / "DLLs" / "_ssl.pyd").is_file())
            self.assertTrue((inst_dir / "Lib" / "os.py").is_file())
            self.assertTrue((inst_dir / "Lib" / "test" / "__main__.py").is_file())
            self.assertFalse((inst_dir / "Lib" / "test" / "partial.txt").exists())
            self.assertFalse((inst_dir / "python313.dll.stock.bak").exists())

    def test_run_pgo_precheck_fallback_without_vcprofile_path_and_diagnostics(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory(prefix="pgo-precheck-") as temp:
            root = Path(temp)
            inst_dir = root / "instrumented"
            inst_dir.mkdir()
            (inst_dir / "python.exe").write_bytes(b"exe")
            (inst_dir / "python313.pgd").write_bytes(b"pgd")

            # Attempt 1 produces no .pgc, attempt 2 (without VCPROFILE_PATH) writes python313!1.pgc.
            seen_envs = []
            def fake_run_fallback(cmd, cwd, env, **kwargs):
                seen_envs.append(dict(env))
                if "VCPROFILE_PATH" not in env:
                    (inst_dir / "python313!1.pgc").write_bytes(b"pgc")
                return SimpleNamespace(returncode=0, stdout="PGO_PRECHECK ok\n", stderr="")

            with patch.object(dll_lab.subprocess, "run", side_effect=fake_run_fallback):
                working_env = dll_lab.run_pgo_precheck(inst_dir, root)
            self.assertEqual(len(seen_envs), 2)
            self.assertIn("VCPROFILE_PATH", seen_envs[0])
            self.assertNotIn("VCPROFILE_PATH", working_env)
            self.assertEqual(list(inst_dir.glob("*.pgc")), [])

            # Both attempts produce 0 .pgc -> fails immediately with full diagnostics.
            def fake_run_empty(cmd, cwd, env, **kwargs):
                return SimpleNamespace(returncode=0, stdout="PGO_PRECHECK empty\n", stderr="warn")

            with patch.object(dll_lab.subprocess, "run", side_effect=fake_run_empty):
                with self.assertRaises(RuntimeError) as ctx:
                    dll_lab.run_pgo_precheck(
                        inst_dir, root,
                        imports_out="    pgort140.dll\n",
                        headers_out="    50474900 (PGI)\n",
                    )
            msg = str(ctx.exception)
            self.assertIn("with VCPROFILE_PATH", msg)
            self.assertIn("without VCPROFILE_PATH", msg)
            self.assertIn("python313.pgd", msg)
            self.assertIn("pgort140.dll", msg)
            self.assertIn("PGI", msg)

    def test_pin_pyproject_pgd_paths_exact_replacement_and_fail_fast(self):
        sample = (
            "<Project>\n"
            "  <ItemDefinitionGroup Condition=\"'$(Configuration)' == 'PGInstrument'\">\n"
            "    <Link><AdditionalOptions>/GENPROFILE %(AdditionalOptions)</AdditionalOptions></Link>\n"
            "  </ItemDefinitionGroup>\n"
            "  <ItemDefinitionGroup Condition=\"'$(Configuration)' == 'PGUpdate'\">\n"
            "    <Link><AdditionalOptions>/USEPROFILE %(AdditionalOptions)</AdditionalOptions></Link>\n"
            "  </ItemDefinitionGroup>\n"
            "</Project>\n"
        )
        with tempfile.TemporaryDirectory(prefix="pgd-pin-") as temp:
            root = Path(temp)
            props = root / "PCbuild" / "pyproject.props"
            props.parent.mkdir(parents=True)
            props.write_text(sample, encoding="utf-8")
            dll_lab.pin_pyproject_pgd_paths(root)
            updated = props.read_text(encoding="utf-8")
            self.assertIn('>/GENPROFILE:PGD="$(OutDir)$(TargetName).pgd" %(AdditionalOptions)<', updated)
            self.assertIn('>/USEPROFILE:PGD="$(OutDir)$(TargetName).pgd" %(AdditionalOptions)<', updated)
            # Re-running must fail fast since exact strings no longer appear once.
            with self.assertRaisesRegex(ValueError, "Expected 1 occurrence"):
                dll_lab.pin_pyproject_pgd_paths(root)

    def test_ltcg_variants_header_cache_and_lnk4256_fail_fast(self):
        # verify_ltcg_header accepts LTCG and rejects missing marker.
        with patch.object(dll_lab, "_run_in_vs_env", return_value="6B20B263 coffgrp 400 4C544347 (LTCG)"):
            self.assertTrue(dll_lab.verify_ltcg_header(Path("vs"), Path("python313.dll"), Path(".")))
        with patch.object(dll_lab, "_run_in_vs_env", return_value="6B20B263 coffgrp 400 50475500 (PGU)"):
            with self.assertRaisesRegex(RuntimeError, "LTCG"):
                dll_lab.verify_ltcg_header(Path("vs"), Path("python313.dll"), Path("."))

        # check_runtime pins patch_sha256 only for hybrid_pgo / hybrid_ltcg.
        with patch.object(dll_lab.sys, "platform", "win32"), \
                patch.object(dll_lab.sysconfig, "get_platform", return_value="win-arm64"), \
                patch.object(dll_lab.sys, "version_info", (3, 13, 17)):
            self.assertEqual(dll_lab.check_runtime("stock_ltcg")["patch_sha256"], "")
            self.assertEqual(dll_lab.check_runtime("hybrid_ltcg")["patch_sha256"], dll_lab.PATCH_SHA256)

        # LTCG cache metadata checks pgo=False, ltcg=True, ltcg_header=True and DLL digest.
        with tempfile.TemporaryDirectory(prefix="ltcg-cache-") as temp:
            entry = Path(temp) / "entry"
            entry.mkdir()
            dll = entry / "python313.dll"
            dll.write_bytes(b"fake-ltcg-dll")
            expected = {
                "python_version": "3.13.17",
                "architecture": "win-arm64",
                "variant": "hybrid_ltcg",
                "src_sha256": dll_lab.PYTHON_SRC_SHA256,
                "patch_sha256": dll_lab.PATCH_SHA256,
                "toolset": "v143",
            }
            valid = {
                **expected,
                "dll_sha256": dll_lab.digest(dll),
                "pgo": False,
                "ltcg": True,
                "pgo_verified": False,
                "pgc_count": 0,
                "pgu_header": False,
                "ltcg_header": True,
            }
            (entry / "metadata.json").write_text(json.dumps(valid), encoding="utf-8")
            self.assertEqual(dll_lab.cached_metadata(entry, expected)["dll_sha256"], valid["dll_sha256"])
            for field, bad_val in (("pgo", True), ("ltcg", False), ("ltcg_header", False), ("dll_sha256", "0" * 64)):
                (entry / "metadata.json").write_text(json.dumps(dict(valid, **{field: bad_val})), encoding="utf-8")
                with self.subTest(field=field):
                    self.assertIsNone(dll_lab.cached_metadata(entry, expected))

        # Mocked build_pgo_dll for hybrid_ltcg vs stock_ltcg and LNK4256 fail-fast on hybrid_pgo.
        with tempfile.TemporaryDirectory(prefix="ltcg-build-") as temp:
            root = Path(temp)
            cache = root / "cache"
            cache.mkdir()
            runtime = root / "runtime"
            runtime.mkdir()
            (runtime / "python.exe").write_bytes(b"py")
            (runtime / "python313.dll").write_bytes(b"stock")
            tarball = root / "Python-3.13.17.tar.xz"
            tarball.write_bytes(b"xz")

            def fake_extract(tb, dest):
                src = Path(dest) / "Python-3.13.17"
                (src / "PCbuild" / "arm64").mkdir(parents=True)
                (src / "PCbuild" / "pyproject.props").write_text(
                    ">/GENPROFILE %(AdditionalOptions)<\n>/USEPROFILE %(AdditionalOptions)<\n",
                    encoding="utf-8",
                )
                return src

            for variant, expect_patch in (("stock_ltcg", False), ("hybrid_ltcg", True)):
                calls = []
                def fake_vs(vs_root, cmds, cwd, **kw):
                    calls.append(cmds[0])
                    if "pythoncore.vcxproj" in cmds[0]:
                        (Path(cwd) / "PCbuild" / "arm64" / "python313.dll").write_bytes(b"LTCG_DLL")
                    return "ok"

                with patch.object(dll_lab, "extract_source", side_effect=fake_extract), \
                        patch.object(dll_lab, "ensure_zlib_external", return_value=root / "ext"), \
                        patch.object(dll_lab, "apply_unified_patch", return_value=["Objects/obmalloc.c"]) as m_patch, \
                        patch.object(dll_lab, "_run_in_vs_env", side_effect=fake_vs), \
                        patch.object(dll_lab, "verify_ltcg_header", return_value=True), \
                        patch.object(dll_lab, "smoke_test_dll", return_value="SMOKE_OK"):
                    res = dll_lab.build_pgo_dll(variant, cache, runtime, Path("vs"), "v143", tarball)
                self.assertEqual(m_patch.called, expect_patch)
                self.assertFalse(res["pgo"])
                self.assertTrue(res["ltcg"])
                self.assertTrue(res["ltcg_header"])
                self.assertEqual(res["pgc_count"], 0)
                self.assertTrue(any("/p:Configuration=Release" in c and "pythoncore.vcxproj" in c for c in calls))

            # LNK4256 on hybrid_pgo fails fast and suggests hybrid_ltcg.
            def fake_vs_lnk4256(vs_root, cmds, cwd, **kw):
                if "PGInstrument" in cmds[0]:
                    return "LINK : warning LNK4256: Profile Guided Optimization is not available in this edition"
                return "ok"

            with patch.object(dll_lab, "extract_source", side_effect=fake_extract), \
                    patch.object(dll_lab, "ensure_zlib_external", return_value=root / "ext"), \
                    patch.object(dll_lab, "apply_unified_patch", return_value=["Objects/obmalloc.c"]), \
                    patch.object(dll_lab, "_run_in_vs_env", side_effect=fake_vs_lnk4256):
                with self.assertRaises(RuntimeError) as ctx:
                    dll_lab.build_pgo_dll("hybrid_pgo", cache, runtime, Path("vs"), "v143", tarball)
            self.assertIn("LNK4256", str(ctx.exception))
            self.assertIn("hybrid_ltcg", str(ctx.exception))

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


if __name__ == "__main__":
    unittest.main()
