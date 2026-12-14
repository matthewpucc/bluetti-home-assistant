"""Local, bounded BLE diagnostics. No Python log handlers or payload logging."""
from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
from secrets import token_hex
import stat
from time import monotonic

FILE_NAME = "bluetti-ble.jsonl"
MAX_BYTES = 10_000_000
MAX_EVENTS = 2048
_STORE = "bluetti_ble_trace"
_FIELDS = {
    "SOC": "soc_pct",
    "SetCtrlAc": "ac_enabled",
    "ACLoadAllTotalPower": "ac_w",
    "GridAllTotalPower": "grid_w",
    "DCLoadAllTotalPower": "dc_w",
    "PVAllTotalPower": "pv_w",
}
_COMMANDS = set(_FIELDS) | {
    "deviceSn", "DsgFullTime", "ChgFullTime", "ChargingStatus", "iotState",
    "SetCtrlDc", "SetDCECO", "SetACECO", "SetCtrlWorkMode", "InvWorkState",
}


def command_name(command):
    name = getattr(command, "fn_code", None)
    return name if isinstance(name, str) and name in _COMMANDS else "other"


def safe_values(data):
    """Only physical readings from this particular result. Never copy state."""
    values = {}
    if isinstance(data, dict):
        for code, name in _FIELDS.items():
            try:
                value = float(data[code])
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(value) and abs(value) <= 1_000_000:
                values[name] = value
    return values


def _line(row):
    return (json.dumps(row, separators=(",", ":"), allow_nan=False) + "\n").encode()


class _Sink:
    """One writer per HA runtime, shared across entries and reloads."""

    def __init__(self, hass):
        self.hass = hass
        self.path = Path(hass.config.config_dir) / FILE_NAME
        self.session = token_hex(5)
        self.pending = deque(maxlen=MAX_EVENTS)
        self.dropped = 0
        self.task = None
        self.header = None
        self.retry_after = 0.0

    def enqueue(self, row):
        if monotonic() < self.retry_after:
            self.dropped += 1
            return
        if len(self.pending) == MAX_EVENTS:
            self.dropped += 1
        self.pending.append(row)
        if self.task is None or self.task.done():
            self.task = self.hass.async_create_task(self._drain())

    async def _drain(self):
        # Coalesce bursts from callbacks. Never touch disk on the HA loop.
        await asyncio.sleep(0)
        while self.pending:
            batch = list(self.pending)
            self.pending.clear()
            if self.dropped:
                batch[0]["dropped"] = self.dropped
                self.dropped = 0
            try:
                await self.hass.async_add_executor_job(self._write, batch)
            except (OSError, ValueError, TypeError):
                self.dropped += len(batch) + len(self.pending)
                self.pending.clear()
                self.retry_after = monotonic() + 30
                return

    def _write(self, rows):
        root = Path(__file__).parent
        first_batch = self.header is None
        if first_batch:
            fingerprints = {
                name: sha256((root / name).read_bytes()).hexdigest()[:16]
                for name in ("ble/device_reader_v2.py", "models.py", "ble_trace.py")
            }
            self.header = {"event": "build", "session": self.session, "sha256": fingerprints}
        flags = os.O_RDWR | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(self.path, flags, 0o600), "a+b") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise OSError("unsafe diagnostic file")
            if stat.S_IMODE(info.st_mode) != 0o600:
                os.fchmod(stream.fileno(), 0o600)
            size = info.st_size
            header = _line(self.header)
            if first_batch or not size:
                rows.insert(0, self.header)
            for row in rows:
                raw = _line(row)
                if size + len(raw) > MAX_BYTES:
                    stream.seek(0)
                    stream.truncate(0)
                    size = 0
                    if row is not self.header and len(header) + len(raw) <= MAX_BYTES:
                        size = stream.write(header)
                if len(raw) <= MAX_BYTES:
                    size += stream.write(raw)


class Trace:
    """Only call with constant event names, booleans, numbers or safe labels."""

    def __init__(self, sink=None, serial=""):
        self.sink = sink
        self.unit = serial[-4:] if isinstance(serial, str) and re.search(r"[0-9]{4}$", serial) else "unknown"
        self.run = token_hex(4) if sink else ""
        self.poll = 0
        self.started = monotonic()
        self.last_seen = {}

    def event(self, event, **attrs):
        if self.sink is None:
            return
        row = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "session": self.sink.session, "unit": self.unit, "run": self.run,
            "poll": self.poll, "ms": round((monotonic() - self.started) * 1000),
            "event": event,
        }
        # Never serialize arbitrary objects, exception messages or vendor strings.
        for key, value in attrs.items():
            if value is None or type(value) in (bool, int):
                row[key] = value
            elif isinstance(value, float) and math.isfinite(value):
                row[key] = round(value, 3)
            elif isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,48}", value):
                row[key] = value
        self.sink.enqueue(row)

    def begin(self, connected):
        self.poll += 1
        self.started = monotonic()
        self.event("poll.begin", connected=connected)

    def result(self, data, connected):
        now = monotonic()
        values = safe_values(data)
        self.last_seen.update(dict.fromkeys(values, now))
        ages = {name + "_age_s": now - t for name, t in self.last_seen.items()}
        self.event("poll.end", connected=connected, count=len(data or {}),
                   **values, **ages)

    def advertisement(self, info):
        source = getattr(info, "source", None)
        # The cached advertisement source may differ from the selected adapter.
        tag = None
        if source and self.sink:
            tag = sha256(f"{self.sink.session}:{source}".encode()).hexdigest()[:8]
        self.event("advertisement", seen=info is not None, source=tag,
                   rssi=getattr(info, "rssi", None))

    def metadata(self, response, stored_key):
        data = getattr(response, "data", None)
        key = getattr(data, "encryptKey", None)
        url = getattr(data, "protoBufFileUrl", None)
        shape = "missing"
        if isinstance(url, str) and url:
            shape = ("absolute" if "://" in url else
                     "prefixed" if url.lstrip("/").startswith("api/") else "relative")
        code = getattr(response, "msgCode", None)
        self.event("metadata.result", code=code if type(code) is int else None,
                   data=data is not None, key=bool(key), url_shape=shape,
                   key_changed=key != stored_key if key and stored_key else None)


OFF = Trace()


def start_trace(hass, serial):
    if hass is None:
        return OFF
    if _STORE not in hass.data:
        hass.data[_STORE] = _Sink(hass)
    return Trace(hass.data[_STORE], serial)
