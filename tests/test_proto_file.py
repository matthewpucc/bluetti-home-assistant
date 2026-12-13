"""Decoder cache tests that do not require Home Assistant or a device."""

import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch


MODULE = (
    Path(__file__).resolve().parents[1]
    / "custom_components/bluetti/api/proto_file.py"
)
spec = importlib.util.spec_from_file_location("proto_file", MODULE)
proto_file = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proto_file)

HOST = "https://gw.bluettipower.com"
PREFIX = "/api/bluiotcodec"


class ProtoFileTests(TestCase):
    def test_decoder_paths_are_not_double_prefixed(self):
        for value in (
            "gprotobuf/file.bin?sig=a%2Fb",
            "/gprotobuf/file.bin?sig=a%2Fb",
            "api/bluiotcodec/gprotobuf/file.bin?sig=a%2Fb",
            "/api/bluiotcodec/gprotobuf/file.bin?sig=a%2Fb",
            HOST + PREFIX + "/gprotobuf/file.bin?sig=a%2Fb",
        ):
            with self.subTest(value=value):
                self.assertEqual(
                    proto_file.resolve_proto_file_url(HOST, PREFIX, value),
                    HOST + PREFIX + "/gprotobuf/file.bin?sig=a%2Fb",
                )

    def test_missing_malformed_and_off_origin_urls_fail(self):
        for value in (
            None, "", " https://gw.bluettipower.com/file.bin", "../",
            "//elsewhere.example/file.bin",
            "https://elsewhere.example/file.bin",
            "http://gw.bluettipower.com/file.bin",
            HOST + "@elsewhere.example/file.bin",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                proto_file.resolve_proto_file_url(HOST, PREFIX, value)

    def test_empty_cache_is_miss_and_download_replaces_it(self):
        with TemporaryDirectory() as directory:
            dest = Path(directory) / "decoder.bin"
            self.assertFalse(proto_file.has_cached_proto(str(dest)))
            dest.touch()
            self.assertFalse(proto_file.has_cached_proto(str(dest)))
            proto_file.write_proto_file(str(dest), [b"abc", b"def"])
            self.assertTrue(proto_file.has_cached_proto(str(dest)))
            self.assertEqual(dest.read_bytes(), b"abcdef")

    def test_empty_and_failed_writes_leave_original_untouched(self):
        with TemporaryDirectory() as directory:
            dest = Path(directory) / "decoder.bin"
            dest.write_bytes(b"known-good")
            with self.assertRaises(ValueError):
                proto_file.write_proto_file(str(dest), [b""])
            with (
                patch.object(Path, "replace", side_effect=OSError),
                self.assertRaises(OSError),
            ):
                proto_file.write_proto_file(str(dest), [b"new"])
            self.assertEqual(list(Path(directory).iterdir()), [dest])
            self.assertEqual(dest.read_bytes(), b"known-good")


if __name__ == "__main__":
    main()
