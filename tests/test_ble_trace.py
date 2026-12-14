"""Local file, privacy, overload and field freshness checks without HA."""
import asyncio
import importlib.util
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1] / "custom_components/bluetti"
spec = importlib.util.spec_from_file_location("test_trace", ROOT / "ble_trace.py")
diag = importlib.util.module_from_spec(spec)
spec.loader.exec_module(diag)


class TraceTests(IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.hass = SimpleNamespace(
            data={}, config=SimpleNamespace(config_dir=directory.name),
            async_create_task=asyncio.create_task, async_add_executor_job=asyncio.to_thread,
        )
        self.serial = "EL300TEST12345678"
        self.trace = diag.start_trace(self.hass, self.serial)
        self.file = Path(directory.name) / diag.FILE_NAME

    async def rows(self):
        await self.trace.sink.task
        return [json.loads(line) for line in self.file.read_text().splitlines()]

    async def test_private_file_and_field_age(self):
        handlers = list(logging.getLogger().handlers)
        trace = self.trace
        trace.begin(False)
        trace.metadata(SimpleNamespace(msgCode=0, data=SimpleNamespace(
            encryptKey="do-not-store", protoBufFileUrl="/api/vendor?key=secret"
        )), "stored")
        trace.advertisement(SimpleNamespace(source="aa:bb:cc:dd:ee:ff", rssi=-52))
        trace.result({"SOC": "99", "ACLoadAllTotalPower": 0, "deviceSn": self.serial}, True)
        trace.begin(True)
        trace.result({"SOC": 98, "GridAllTotalPower": "nan", "extra": "do-not-store"}, True)
        rows = await self.rows()
        self.assertEqual(rows[0]["event"], "build")
        self.assertEqual(rows[2]["url_shape"], "prefixed")
        self.assertTrue(rows[2]["key_changed"])
        self.assertEqual(rows[4]["ac_w"], 0)
        self.assertEqual(rows[-1]["poll"], 2)
        self.assertEqual(rows[-1]["unit"], "5678")
        self.assertEqual(rows[-1]["soc_pct"], 98)
        self.assertIn("ac_w_age_s", rows[-1])
        self.assertNotIn("ac_w", rows[-1])
        self.assertNotIn("grid_w", rows[-1])
        for secret in ("aa:bb", "do-not-store", "stored", self.serial, "secret", "vendor"):
            self.assertNotIn(secret, self.file.read_text())
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(handlers, logging.getLogger().handlers)

    async def test_truncates_at_ten_megabytes_without_backups(self):
        self.trace.event("old")
        await self.rows()
        with self.file.open("ab") as stream:
            stream.truncate(9_999_999)
        self.trace.event("fresh")
        rows = await self.rows()
        self.assertEqual([r["event"] for r in rows], ["build", "fresh"])
        self.assertLessEqual(self.file.stat().st_size, 10_000_000)
        self.assertEqual(list(self.file.parent.iterdir()), [self.file])

    async def test_single_writer_and_backpressure(self):
        other = diag.start_trace(self.hass, "EL300TEST0000")
        self.assertIs(self.trace.sink, other.sink)
        for i in range(diag.MAX_EVENTS + 10):
            (self.trace if i % 2 else other).event("notify.rx", seq=i)
        rows = await self.rows()
        self.assertEqual(rows[1]["dropped"], 10)
        self.assertEqual(rows[-1]["seq"], diag.MAX_EVENTS + 9)
        self.assertEqual({r["unit"] for r in rows[1:]}, {"5678", "0000"})

    async def test_io_failure_does_not_break_ble(self):
        with patch.object(self.trace.sink, "_write", side_effect=OSError("offline")):
            self.trace.event("sample")
            await self.trace.sink.task
        self.assertGreater(self.trace.sink.dropped, 0)
        self.assertFalse(self.file.exists())

    async def test_refuses_symlinks(self):
        target = self.file.parent / "unrelated"
        target.write_text("unchanged")
        self.file.symlink_to(target)
        self.trace.event("sample")
        await self.trace.sink.task
        self.assertEqual(target.read_text(), "unchanged")
