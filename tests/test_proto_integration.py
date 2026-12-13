"""Exercise the decoder setup and poll boundary without HA or a BLE device."""

import importlib
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch


class DecoderDownloadError(Exception):
    def __init__(self, status):
        self.status = status


def load_models():
    """Import the production module with narrow stubs for runtime dependencies."""
    def module(name, **members):
        result = ModuleType(name)
        vars(result).update(members)
        return result

    root = "_bluetti_proto_test"
    package = module(
        root,
        __path__=[str(Path(__file__).resolve().parents[1] / "custom_components/bluetti")],
    )
    stubs = {
        root: package,
        root + ".api": module(root + ".api", __path__=[str(Path(package.__path__[0]) / "api")]),
        root + ".api.bluetti": module(
            root + ".api.bluetti",
            APPLICATION_PROFILE=SimpleNamespace(
                config={"server": {"gateway": "https://gw.bluettipower.com"}}
            ),
        ),
        root + ".api.product_client": module(
            root + ".api.product_client", DecoderDownloadError=DecoderDownloadError
        ),
        root + ".model.product": module(root + ".model.product", UserProduct=object),
        "homeassistant.util": module("homeassistant.util", Throttle=object, dt=None),
        "homeassistant.helpers": module(
            "homeassistant.helpers", device_registry=None, entity_registry=None
        ),
        "homeassistant.components": module(
            "homeassistant.components", persistent_notification=None
        ),
        "homeassistant.core": module("homeassistant.core", HomeAssistant=object),
    }
    with patch.dict(sys.modules, stubs):
        return importlib.import_module(root + ".models")


models = load_models()


class DecoderFlowTests(IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name).resolve()
        self.hass = SimpleNamespace(
            data={models.DOMAIN: {models.DOWNDIR_DATA_KEY: str(self.directory)}},
            async_add_executor_job=AsyncMock(side_effect=lambda function, *args: function(*args)),
        )
        self.client = SimpleNamespace(
            get_decrypt_info=AsyncMock(
                return_value=SimpleNamespace(
                    data=SimpleNamespace(protoBufFileUrl="/api/bluiotcodec/file.bin?sig=fixture")
                )
            ),
            async_download_and_save_file=AsyncMock(side_effect=DecoderDownloadError(404)),
        )
        self.reader = SimpleNamespace(
            oak_device=SimpleNamespace(proto_file_path=""),
            read_data=AsyncMock(return_value={"power": 275}),
        )
        self.device = SimpleNamespace(
            control_mode=models.ControlMode.BLE,
            sn="EL300TEST1234",
            model="EL300",
            local_down_path="",
            _api_client=self.client,
            device_reader=self.reader,
            check_ble_server_key=AsyncMock(),
        )

    async def initialize_decoder(self):
        await models.BluettiData.async_download_and_save_file(
            None, self.hass, self.device, "proto"
        )

    async def poll(self):
        return await models.BluettiDevice.read_data_from_ble(self.device)

    async def test_cache_hit_reaches_reader_without_cloud(self):
        path = self.directory / "proto" / (self.device.sn + ".bin")
        path.parent.mkdir()
        path.write_bytes(b"decoder fixture")
        await self.initialize_decoder()

        self.client.get_decrypt_info.assert_not_awaited()
        self.client.async_download_and_save_file.assert_not_awaited()
        self.assertEqual(await self.poll(), {"power": 275})
        self.assertEqual(self.reader.oak_device.proto_file_path, str(path))
        self.device.check_ble_server_key.assert_awaited_once_with({"power": 275})

    async def test_download_404_logs_once_and_never_reaches_reader_or_key_check(self):
        with self.assertLogs(models.__name__, level="WARNING") as logs:
            await self.initialize_decoder()
            self.assertIsNone(await self.poll())
            self.assertIsNone(await self.poll())

        self.client.get_decrypt_info.assert_awaited_once_with(self.device.sn)
        self.client.async_download_and_save_file.assert_awaited_once_with(
            "https://gw.bluettipower.com/api/bluiotcodec/file.bin?sig=fixture",
            str(self.directory / "proto"),
            self.device.sn + ".bin",
        )
        self.assertEqual(len(logs.output), 1)
        self.assertIn("HTTP 404", logs.output[0])
        self.assertNotIn("sig=fixture", logs.output[0])
        self.assertNotIn(self.device.sn, logs.output[0])
        self.assertFalse(self.device.local_down_path)
        self.reader.read_data.assert_not_awaited()
        self.device.check_ble_server_key.assert_not_awaited()
