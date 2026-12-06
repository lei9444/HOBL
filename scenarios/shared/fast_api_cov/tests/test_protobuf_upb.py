# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Source-only ARM64 build, cache integrity, approved-feed and overlay boundaries."""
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
spec = importlib.util.spec_from_file_location("upb_build_fixture", ROOT / "hobl_protobuf_upb.py")
upb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(upb)
ARM64 = sys.platform == "win32" and sysconfig.get_platform() == "win-arm64"


class ProtobufBuildTests(unittest.TestCase):
    def test_public_sources_and_redirects_rejected_before_network_access(self):
        from urllib.request import Request
        for url in ("https://pypi.org/simple", "https://files.pythonhosted.org/archive.tar.gz",
                    "http://packagefeedproxy.microsoft.io/pypi/simple",
                    "https://packagefeedproxy.microsoft.io.evil.test/pypi/simple",
                    "https://user:secret@packagefeedproxy.microsoft.io/pypi/simple",
                    "https://packagefeedproxy.microsoft.io:444/pypi/simple"):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "approved"):
                upb.approved_url(url, index=True)
        for public_link in ("https://files.pythonhosted.org/protobuf-6.33.5.tar.gz",
                            "https://ms-feed-25.pkgs.visualstudio.com.evil.test/protobuf-6.33.5.tar.gz"):
            page = io.BytesIO(f'<a href="{public_link}">source</a>'.encode())
            opener = Mock()
            opener.open.return_value = page
            with patch("urllib.request.build_opener", return_value=opener), self.assertRaisesRegex(ValueError, "approved"):
                upb.download_source(Path("must-not-exist.tar.gz"), upb.DEFAULT_INDEX)
            self.assertEqual(opener.open.call_count, 1)
        with patch("urllib.request.build_opener", side_effect=RuntimeError("stop before request")) as factory:
            with self.assertRaisesRegex(RuntimeError, "stop"):
                upb.download_source(Path("unused"), upb.DEFAULT_INDEX)
        redirect = factory.call_args.args[0]
        with self.assertRaisesRegex(ValueError, "approved"):
            redirect.redirect_request(Request(upb.DEFAULT_INDEX), None, 303, "", {},
                                      "https://files.pythonhosted.org/protobuf-6.33.5.tar.gz")

    def test_source_hash_rejected_before_extraction_or_disk_write(self):
        with tempfile.TemporaryDirectory(prefix="upb-bad-source-") as temp:
            archive = Path(temp) / "bad.tar.gz"
            archive.write_bytes(b"not the pinned archive")
            with patch("tarfile.open", side_effect=AssertionError("unverified archive opened")):
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    upb.extract_source(archive, Path(temp) / "extracted")
            page = io.BytesIO(b'<a href="https://ms-feed-25.pkgs.visualstudio.com/protobuf-6.33.5.tar.gz">source</a>')
            opener = Mock()
            opener.open.side_effect = [page, io.BytesIO(b"tampered")]
            destination = Path(temp) / "download.tar.gz"
            with patch("urllib.request.build_opener", return_value=opener):
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    upb.download_source(destination, upb.DEFAULT_INDEX)
            self.assertFalse(destination.exists())

    def test_architecture_package_and_development_file_guards(self):
        for platform, architecture in (("darwin", "macosx-11.0-arm64"), ("win32", "win-amd64")):
            with patch.object(upb.sys, "platform", platform), patch.object(upb.sysconfig, "get_platform", return_value=architecture):
                with self.assertRaisesRegex(ValueError, "Windows ARM64"):
                    upb.check_runtime()
        with patch.object(upb.sys, "platform", "win32"), patch.object(upb.sysconfig, "get_platform", return_value="win-arm64"), \
                patch.object(upb, "distribution", return_value=Mock(version="6.33.4")):
            with self.assertRaisesRegex(ValueError, "installed protobuf"):
                upb.check_runtime()
        with tempfile.TemporaryDirectory(prefix="upb-missing-headers-") as temp, patch.object(upb.sys, "base_prefix", temp), \
                patch.object(upb, "find_vs", side_effect=AssertionError("VS invoked without headers")):
            with self.assertRaisesRegex(FileNotFoundError, "development files"):
                upb.build_extension(Path(temp), Path(temp), Path(temp) / "_message.pyd")

    @unittest.skipUnless(ARM64, "Requires native Windows ARM64 compiler and protobuf 6.33.5")
    def test_native_build_cache_corruption_and_tampered_overlay(self):
        with tempfile.TemporaryDirectory(prefix="hobl upb native ") as temp:
            root = Path(temp)
            cache = root / "cache with spaces"
            first = root / "first"
            first.mkdir()
            upb.prepare(first, cache)
            directory, = (path for path in cache.iterdir() if path.is_dir())
            metadata = json.loads((directory / "metadata.json").read_text())
            self.assertEqual(metadata["pyd_sha256"], upb.digest(directory / "_message.pyd"))
            expected = upb.check_runtime()
            self.assertTrue(all(metadata[key] == value for key, value in expected.items()))
            self.assertTrue(Path(metadata["vs_path"]).is_dir())
            # A cache hit requires neither network nor a live compiler.
            second = root / "second"
            second.mkdir()
            with patch.object(upb, "download_source", side_effect=AssertionError("cache downloaded")), \
                    patch.object(upb, "build_extension", side_effect=AssertionError("cache compiled")):
                upb.prepare(second, cache)
            self.assertEqual((first / "google" / "_upb" / "_message.pyd").read_bytes(),
                             (second / "google" / "_upb" / "_message.pyd").read_bytes())
            env = {**os.environ, "PYTHONPATH": str(second)}
            code = ("from google.protobuf.internal.api_implementation import Type\n"
                    "from google.protobuf.struct_pb2 import Struct\n"
                    "assert Type() == 'upb'\ns = Struct(); s.update({'answer': 42})\n"
                    "assert Struct.FromString(s.SerializeToString()) == s\n")
            result = subprocess.run([sys.executable, "-B", "-c", code], env=env, capture_output=True,
                                    encoding="utf-8", errors="replace", timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            for field in ("python_version", "python_abi", "sdist_sha256", "protobuf_version"):
                (directory / "metadata.json").write_text(json.dumps(dict(metadata, **{field: "wrong"})))
                with self.subTest(field=field):
                    self.assertIsNone(upb.cached_metadata(directory, expected))
            (directory / "metadata.json").write_text(json.dumps(metadata))
            (directory / "_message.pyd").write_bytes(b"corrupt cache")
            third = root / "third"
            third.mkdir()
            with patch.object(upb, "build_extension", wraps=upb.build_extension) as build:
                upb.prepare(third, cache)
                build.assert_called_once()
            self.assertFalse(list(cache.glob(".build-*")))
            upb.identity(third)
            for bad_path, kind in ((True, "upb"), (False, "python")):
                target = third / "google" / "_upb" / "_message.pyd"
                module = Mock(__file__=str(first / "google" / "_upb" / "_message.pyd" if bad_path else target))
                api = Mock()
                api.Type.return_value = kind
                with patch.object(upb, "import_module", side_effect=[module, api]):
                    with self.assertRaisesRegex(RuntimeError, "did not activate"):
                        upb.verify_loaded(third)
            (third / "google" / "_upb" / "_message.pyd").write_bytes(b"tampered overlay")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                upb.identity(third)
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                upb.verify_loaded(third)
            self.assertEqual(sorted(p.name for p in (second / "google").iterdir()), ["_upb"])
            self.assertFalse((second / "google" / "__init__.py").exists())
            self.assertFalse((second / "google" / "protobuf").exists())


if __name__ == "__main__":
    unittest.main()
