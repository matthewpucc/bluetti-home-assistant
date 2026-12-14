"""Exercise the shipped reader against an in-process fake BLE client."""

import asyncio
import importlib.util
import sys
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from test_ble_trace import ROOT, diag


class Read:
    def __init__(self, name):
        self.fn_code = name


class Decoder:
    """Always accepts the synthetic greeting. There is no real crypto here."""
    def __init__(self, oak):
        self.oak = oak
        self.load_device_proto = AsyncMock(return_value=True)
        self.encrypt_link_clear = Mock()
        self.start = Mock()
        self.encrypt_link = Mock(return_value=(4, b""))
        self.is_device_key_ok = Mock(return_value=1)

    def get_read_cmd_message(self, cmd):
        return (0, b"") if cmd.fn_code == "empty" else (1, b"Q")

    def message_handle(self, cmd, payload):
        return {cmd.fn_code: 73}


class Client:
    def __init__(self, early=False):
        self.early = early
        self.is_connected = False
        self.subscriptions = 0
        self.writes = []
        self.handler = None

    async def connect(self):
        self.is_connected = True

    async def start_notify(self, uuid, handler):
        self.subscriptions += 1
        self.handler = handler
        if self.early:
            handler(0, bytearray(b"hello"))
        else:
            asyncio.get_running_loop().call_soon(handler, 0, bytearray(b"hello"))

    async def stop_notify(self, uuid):
        self.handler = None

    async def disconnect(self):
        self.handler = None
        self.is_connected = False

    async def write_gatt_char(self, uuid, data):
        self.writes.append(data)
        if self.handler is not None:
            self.handler(0, bytearray(b"reply"))


def load_reader():
    path = ROOT / "ble/device_reader_v2.py"
    spec = importlib.util.spec_from_file_location("lab.ble.reader", path)
    mod = importlib.util.module_from_spec(spec)
    stubs = {
        "lab.ble_trace": diag,
        "async_timeout": NS(timeout=asyncio.timeout),
        "bleak": NS(BleakClient=Client, BleakScanner=object,
                    BleakError=type("BleakError", (Exception,), {})),
        "lab.ble.devices.base_device.oak_device": NS(OakDevice=object),
        "lab.ble.exceptions": NS(**{k: type(k, (Exception,), {}) for k in
                               ("BadConnectionError", "ModbusError", "ParseError")}),
        "lab.ble.ble_decoder": NS(bleDecoder=Decoder),
        "lab.ble.utils.commands": NS(OakReadCmd=Read, OakWriteCmd=object),
    }
    with patch.dict(sys.modules, stubs):
        spec.loader.exec_module(mod)
    mod.FRAGMENT_QUIET_SECONDS = 0.001
    return mod


def reader(events, early=False):
    mod = load_reader()
    trace = diag.Trace(NS(session="offline", enqueue=events.append), "EL300TEST1234")
    oak = NS(bluetti_device=NS(trace=trace), sn="SIM", proto_file_path="fixture", polling_commands=[Read("SOC")],
             parse_oak_state_data=lambda data: data)
    obj = mod.DeviceReaderV2(Client(early), oak, asyncio.get_running_loop().create_future,
                             polling_timeout=0.10, max_retries=1)
    obj.enable_crypt = True
    return obj


class ReaderTests(IsolatedAsyncioTestCase):
    async def test_ordered_success(self):
        rows = []
        obj = reader(rows)
        self.assertEqual(await obj.read_data(), {"SOC": 73})
        events = [r["event"] for r in rows]
        for name in ("decoder.load", "connect.start", "connect.end", "notify.start",
                     "notify.ready", "handshake.start", "handshake.input",
                     "handshake.status", "handshake.end", "command.write"):
            self.assertIn(name, events)
        self.assertEqual(rows[-1]["event"], "command.result")
        self.assertEqual(rows[-1]["soc_pct"], 73)
        self.assertNotIn("hello", str(rows))
        self.assertNotIn("reply", str(rows))

    async def test_early_greeting(self):
        rows = []
        obj = reader(rows, early=True)
        with patch("logging.Logger.warning"), patch("logging.Logger.error"):
            data = await obj.read_data()
        events = [r["event"] for r in rows]
        self.assertLess(events.index("notify.rx"), events.index("notify.ready"))
        self.assertNotIn("notify.late", events)
        self.assertIn("handshake.input", events)
        self.assertNotIn("reader.timeout", events)
        self.assertEqual(data, {"SOC": 73})

    async def test_reconnect(self):
        rows = []
        obj = reader(rows)
        self.assertEqual(await obj.read_data(), {"SOC": 73})
        await obj.client.disconnect()
        rows.clear()
        with patch("logging.Logger.error"):
            data = await obj.read_data()
        events = [r["event"] for r in rows]
        self.assertIn("connect.end", events)
        self.assertIn("notify.start", events)
        self.assertIn("link.reset", events)
        self.assertEqual(obj.client.subscriptions, 2)
        self.assertEqual(data, {"SOC": 73})

    async def test_empty_command(self):
        rows = []
        obj = reader(rows)
        await obj.read_data()
        rows.clear()
        await obj._async_send_command(Read("empty"))
        self.assertEqual(obj.client.writes.count(b""), 0)
        self.assertEqual([r["event"] for r in rows], ["command.empty"])
