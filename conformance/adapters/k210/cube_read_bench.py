"""Time verified boot-region reads on an idle Maix Cube. Resets the board.

Example:
  python -m conformance.adapters.k210.cube_read_bench RESULTS.jsonl --port COM5
      --image installed.bin --reader isp_prog_huskylens_headless.bin

The separately supplied read-only SRAM helper must match READER_SHA256.
The image is the raw installed firmware, without its K210 header.
Each trial starts in BootROM. Use --attempts 1 to stop at the first bad block.
Every failed transfer is logged, even if a later attempt succeeds.
Use --mode 1000000 4096 to repeat only one combination.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys
import time
import zlib

from conformance.adapters.k210 import launcher_probe as probe
from conformance.adapters.k210.launcher_probe import hkflash

BOARD = "sipeed-maix-cube"
READER_SHA256 = "b1df168db265a6858f4f77019b57b401d7423d59606de8885d1e5132c0ad99b4"
READ = 0xDA
HEADER = struct.Struct("<IIII")
# Include the original high-speed 32 KiB transfer as a control.
MODES = ((500000, 4096), (1500000, 8192), (1000000, 4096), (500000, 8192),
         (1500000, 4096), (1000000, 8192), (1500000, 32768))


def boot_region(image: bytes) -> bytes:
    board = hkflash.load_board(BOARD)
    part = hkflash.partition_by_name(board.partitions, "firmware")
    if not image or part["offset"] != 0:
        raise ValueError("expected a nonempty firmware image at offset 0")
    payload = hkflash.make_k210_image_payload(image, board.programming["flash_mode"])
    length = hkflash.firmware_erase_length(
        len(payload), flash_address=0, firmware_flash_limit=part["size"],
        flash_erase_size=board.flash["erase_size"])
    # hkflash sends a zero-padded final packet, including the K210 checksum.
    wire = payload.ljust(hkflash.round_up(len(payload), hkflash.FLASH_CHUNK), b"\0")
    return wire.ljust(length, b"\xff")


def start_reader(link, reader: bytes, baud: int):
    isp = hkflash.K210Isp(link)
    hkflash.connect_bootrom_sipeed_goe(isp, link, attempts=4)
    isp.memory_write(hkflash.STUB_ADDRESS, reader)
    isp.boot_sram()
    time.sleep(0.35)
    link.reset_input_buffer()
    isp.flash_greeting(3)
    isp.change_baudrate(baud)
    time.sleep(0.08)
    link.reset_input_buffer()
    isp.flash_greeting(3)
    isp.write_packet(hkflash.request(hkflash.OP_FLASH_INIT, struct.pack("<II", 1, 0)))
    if hkflash.slip_read(link) != bytes.fromhex("ef6018"):
        raise ValueError("unexpected Cube flash ID")
    link.timeout = 1.2
    if sys.platform == "win32":
        # Let Windows return a truncated response after an idle gap instead of
        # paying the full timeout on every lost USB packet.
        link.inter_byte_timeout = 0.08
    return isp


class ReadError(Exception):
    """A failed transfer is a measurement. A setup error aborts the series."""


def read_block(isp, offset: int, size: int) -> bytes:
    isp.write_packet(hkflash.request(READ, struct.pack("<II", offset, size)))
    header = isp.ser.read(HEADER.size)
    if len(header) != HEADER.size:
        raise ReadError(f"short header ({len(header)}/{HEADER.size})")
    # Even a corrupt header can precede a full payload. Drain the requested
    # length before retrying so its tail cannot be read as the next header.
    data = isp.ser.read(size)
    magic, address, count, crc = HEADER.unpack(header)
    if (magic, address, count) != (0x52444C48, offset, size):
        raise ReadError("unexpected block header")
    if len(data) != size:
        raise ReadError(f"short data ({len(data)}/{size})")
    if zlib.crc32(data) != crc:
        raise ReadError("CRC mismatch")
    return data


def measure(isp, expected: bytes, chunk: int, attempts: int) -> dict:
    verified = 0
    digest = hashlib.sha256()
    failures = []
    start = time.perf_counter()
    error = None
    for offset in range(0, len(expected), chunk):
        block = expected[offset:offset + chunk]
        for attempt in range(1, attempts + 1):
            try:
                data = read_block(isp, offset, len(block))
                break
            except ReadError as exc:
                failures.append({"offset": offset, "attempt": attempt, "reason": str(exc)})
                if attempt < attempts:
                    # Allow one frame time (8N1) for delayed fragments.
                    time.sleep(len(block) * 10 / isp.ser.baudrate + 0.05)
                    isp.ser.reset_input_buffer()
        else:
            error = "attempts exhausted"
            break
        if data != block:
            error = "image mismatch"
            break
        digest.update(data)
        verified += len(data)
    seconds = time.perf_counter() - start
    result = {"verified_bytes": verified, "seconds": seconds, "error": error, "failures": failures}
    if error is None:
        result.update(sha256=digest.hexdigest(), kib_s=verified / 1024 / seconds)
    return result


def inventory(port: str, version: str) -> dict:
    with probe.session(port, BOARD, version) as (client, _):
        if client.status().runtime_state != 0:
            raise ValueError("Cube must be idle")
        files = probe.files(client)
        encoded = json.dumps(files, sort_keys=True).encode()
        return {"count": len(files), "sha256": hashlib.sha256(encoded).hexdigest()}


def run(port: str, version: str, reader: bytes, image: bytes, rounds: int, output: Path,
        attempts: int = 4, mode: tuple[int, int] | None = None) -> bool:
    if hashlib.sha256(reader).hexdigest() != READER_SHA256:
        raise ValueError("unexpected SRAM reader SHA-256")
    if rounds < 1 or not 1 <= attempts <= 4:
        raise ValueError("expected at least one round and 1 to 4 attempts per block")
    if mode is not None and mode not in MODES:
        raise ValueError(f"choose one of {MODES}")
    modes = (mode,) if mode is not None else MODES
    expected = boot_region(image)
    with output.open("x", encoding="utf-8") as log:
        def record(**entry):
            print(json.dumps(entry), file=log, flush=True)
            if "round" in entry:
                print(f"Round {entry['round']}: {entry['baud']} baud, {entry['block_bytes']} bytes, "
                      f"{entry['seconds']:.2f}s, {len(entry['failures'])} failed transfers, "
                      f"{entry['error'] or 'verified'}", flush=True)

        before = inventory(port, version)
        record(board=BOARD, version=version, port=port, rounds=rounds, attempts=attempts, modes=modes,
               files_before=before,
               expected_bytes=len(expected), expected_sha256=hashlib.sha256(expected).hexdigest(),
               reader_sha256=READER_SHA256)
        verified = 0
        try:
            for index in range(rounds):
                for baud, chunk in modes if index % 2 == 0 else reversed(modes):
                    with hkflash.open_runtime_serial(hkflash.require_serial(), port, 115200, timeout=0.15) as link:
                        isp = start_reader(link, reader, baud)
                        result = measure(isp, expected, chunk, attempts)
                    record(round=index + 1, baud=baud, block_bytes=chunk, **result)
                    if not result["error"]:
                        verified += 1
                    if result["error"] == "image mismatch":
                        raise ValueError("CRC-valid data differs from installed image")
        finally:
            probe.restore(port, BOARD)
            after = inventory(port, version)
            record(files_after=after, verified=verified, planned=rounds * len(modes))
            if after != before:
                raise ValueError("USERFS changed")
    return verified == rounds * len(modes)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("output", type=Path, help="new JSONL path")
    parser.add_argument("--port", required=True)
    parser.add_argument("--reader", type=Path, required=True)
    parser.add_argument("--image", type=Path, required=True)
    parser.add_argument("--version", default="1.0.0")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--mode", nargs=2, type=int, metavar=("BAUD", "BLOCK_BYTES"),
                        help=f"restrict to one of {MODES}")
    parser.add_argument("--attempts", type=int, choices=range(1, 5), default=4,
                        help="maximum transfers per block, including the first (default: 4)")
    args = parser.parse_args()
    passed = run(args.port, args.version, args.reader.read_bytes(), args.image.read_bytes(),
                 args.rounds, args.output, args.attempts, tuple(args.mode) if args.mode else None)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
