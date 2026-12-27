"""Read complete USERFS inventories with the real HMPY decoder and a simulated board."""
from __future__ import annotations

from collections import Counter
import hashlib
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / "tests"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from conformance.adapters.k210.launcher_probe import INVENTORY_READ_SIZE, files
from hmpy_client import FILE_MAX, FileInfo, HmpyClient, HmpyClientError
from hmpy_protocol import MessageType
from test_hmpy_client import FakeDeviceTransport


class SerialDevice(FakeDeviceTransport):
    """Expose partial availability and detect reads that would wait for a timeout."""

    def __init__(self):
        super().__init__()
        self.calls = Counter()
        self.waits = 0
        self.first = False
        self.first_reads = []

    def handle(self, frame):
        self.calls[frame.type] += 1
        self.first = True
        super().handle(frame)

    @property
    def in_waiting(self):
        return 0 if self.first else min(len(self.rx), 137)

    def read(self, size=1):
        if self.first:
            self.first_reads.append(size)
            self.first = False
        elif size > self.in_waiting:
            self.waits += 1
        return super().read(size)


class InventoryTests(unittest.TestCase):
    def test_all_bytes_flags_and_bounded_requests(self):
        transport = SerialDevice()
        client = HmpyClient(transport)
        client.open()
        transport.files = {
            "empty.py": b"",
            "main.py": b"a" * 8985,
            "exact.py": b"b" * INVENTORY_READ_SIZE,
            "tail.py": b"c" * (INVENTORY_READ_SIZE + 1),
            "max.py": bytes(range(256)) * (FILE_MAX // 256),
        }
        transport.startup = "main.py"
        self.assertEqual(files(client), {
            name: {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                   "startup": name == "main.py"}
            for name, data in transport.files.items()
        })
        self.assertEqual(transport.calls, {
            MessageType.LIST: 1, MessageType.STAT: 5,
            MessageType.READ: 1 + 1 + 2 + FILE_MAX // INVENTORY_READ_SIZE,
        })
        self.assertEqual(set(transport.first_reads), {1})
        self.assertEqual(transport.waits, 0)

    def test_second_inventory_rechecks_bytes_and_startup_even_when_sizes_match(self):
        transport = FakeDeviceTransport()  # Only the required read/write interface.
        client = HmpyClient(transport)
        client.open()
        transport.files = {"main.py": b"print(1)", "other.py": b"print(2)"}
        transport.startup = "main.py"
        before = files(client)
        transport.files["other.py"] = b"print(3)"
        transport.startup = "other.py"
        after = files(client)
        self.assertFalse(after["main.py"]["startup"])
        self.assertTrue(after["other.py"]["startup"])
        self.assertNotEqual(before["other.py"]["sha256"], after["other.py"]["sha256"])

    def test_size_change_or_short_tail_fails_the_inventory(self):
        client = Mock()
        entry = FileInfo("main.py", INVENTORY_READ_SIZE + 1)
        client.list_files.return_value = [entry]
        client.stat.return_value = FileInfo(entry.name, 0)
        with self.assertRaisesRegex(ValueError, "length changed"):
            files(client)
        client.read_file.assert_not_called()
        client.stat.return_value = entry
        client.read_file.side_effect = [b"x" * INVENTORY_READ_SIZE, b""]
        with self.assertRaisesRegex(ValueError, "read ended"):
            files(client)

    def test_malformed_continuation_is_rejected(self):
        class Gap(SerialDevice):
            def handle(self, frame):
                if frame.type == MessageType.READ:
                    self.send(frame, struct.pack("<II", 0, 1024) + bytes(512), more=True)
                    self.send(frame, struct.pack("<II", 513, 1024) + bytes(511))
                else:
                    super().handle(frame)

        transport = Gap()
        client = HmpyClient(transport)
        client.open()
        transport.files["main.py"] = bytes(1024)
        with self.assertRaisesRegex(HmpyClientError, "non-contiguous"):
            files(client)
