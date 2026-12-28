"""Wait for terminal state and the script bytes retained for the current run."""

from __future__ import annotations

import time

from conformance.adapters.k210.launcher_probe import ACTIVE
from conformance.adapters.k210.micropython_pressure import observe
from hmpy_protocol import MessageType


def terminal_output(client, run_id: int, timeout: float):
    """Read a short trial from its start. HMPY has its own output cursor."""
    until = time.monotonic() + timeout
    status = observe(client, lambda s: s.run_id == run_id and s.runtime_state not in ACTIVE, timeout)
    while True:
        events = [e for e in client.events if e.run_id == run_id]
        if status.output_dropped or any(e.type == MessageType.DROPPED for e in events):
            raise RuntimeError("dropped output during the measured run")
        data = b"".join(e.data for e in events if e.type == MessageType.STDOUT)
        # output_pending is relative to the local console reader. Receiving
        # a USB event does not decrement that counter on the device.
        if len(data) >= status.output_pending:
            return status, data.decode("utf-8", errors="replace")
        if time.monotonic() >= until:
            raise TimeoutError(f"received {len(data)} of {status.output_pending} script bytes")
        client.poll(0.1)
