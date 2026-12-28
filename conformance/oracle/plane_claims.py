"""PN-03 for Sky Glide. Check release bindings and the two plane claim orders."""

from __future__ import annotations

import hashlib
import re
import struct


class IncompletePlaneTrace(ValueError):
    """The observation could not be tied to the same release or stimulus."""


def check_release(case: dict, event: dict, image: bytes) -> None:
    """Decode the linked RV64 calls and service table slots from the release bytes."""
    if hashlib.sha256(image).hexdigest() != event["image_sha256"]:
        raise IncompletePlaneTrace("release image does not match the target")
    symbols = event["symbols"]
    base = case["image_base"]

    def symbol(name):
        matches = symbols.get(name, [])
        if len(matches) != 1 or not matches[0][1]:
            raise IncompletePlaneTrace(f"missing or ambiguous {name}")
        return matches[0][:2]

    def read(at, fmt):
        if type(at) is not int or at < base or at + struct.calcsize(fmt) > base + len(image):
            raise IncompletePlaneTrace("reference outside the release image")
        return struct.unpack_from(fmt, image, at - base)

    for caller, callees in case["routes"].items():
        start, size = symbol(caller)
        for callee in callees:
            sites = event["sites"][caller].get(callee, [])
            if not sites:
                raise IncompletePlaneTrace(f"no observed reference from {caller} to {callee}")
            expected, _ = symbol(callee)
            for site in sites:
                pc = site - 4
                if not start <= pc or pc + 8 > start + size or pc % 2:
                    raise IncompletePlaneTrace(f"call site outside {caller}")
                high, low = read(pc, "<II")
                # AUIPC followed by ADDI for a binding address, JALR for a call.
                opcode = 0x13 if callee in case["bindings"] else 0x67
                reg = high >> 7 & 31
                if (high & 127 != 0x17 or low & 0x707f != opcode or not reg
                        or reg != low >> 15 & 31):
                    raise IncompletePlaneTrace("unsupported instruction pair")
                upper = (high & 0xfffff000) - ((high >> 31) << 32)
                lower = (low >> 20) - ((low >> 31) << 12)
                if pc + upper + lower != expected:
                    raise ValueError(f"{caller} does not reference {callee} in the release image")

    for binding, slots in case["bindings"].items():
        address, size = symbol(binding)
        if size < 8 * len(slots):
            raise IncompletePlaneTrace(f"{binding}: incomplete service table")
        words = read(address, "<" + "Q" * len(slots))
        for value, entry in zip(words, slots, strict=True):
            # Two translation units name a local variable s_display. The table
            # selects the actual context. Claim state and entry points are unique.
            if entry == "s_display":
                candidates = {addr for addr, length, kind in symbols[entry] if length > 8 and kind == "b"}
                if len(candidates) != 1:
                    raise IncompletePlaneTrace("ambiguous Display provider state")
            else:
                candidates = {symbol(entry)[0] if isinstance(entry, str) else entry}
            if value not in candidates:
                raise ValueError(f"{binding}: unexpected value for {entry}")


def expected_lines(width: int, height: int):
    """One pixel per transfer. Each overlay release restores the current base."""
    def row(label, result=0, transfers=0, panel=0, shadow=0):
        return f"{label} {result} {transfers} {transfers} {transfers} 0 {panel} {shadow}"

    red, green, held = 0xf800, 0x07e0, 0x1234
    for first, second in ((1, 2), (2, 1)):
        yield f"order {first} {second}"
        for phase in ("open", "peer", "begin", "stage"):
            yield row(phase)
        yield row("duplicate", -6)
        yield "denied_handle 0 0"
        yield row("copied", -8)
        yield row("compete", -6)
        yield row("foreign_abort", -10)
        yield row("screenshot")
        yield "changed 0 0"
        background = red if first == 1 else 0
        yield row("commit", 0, 1, red, background)
        count = 1 if first == 1 else 2
        for phase in ("release", "reopen", "stale", "retry", "retry_fill"):
            yield row(phase, -8 if phase == "stale" else 0, count, background, background)
        if second == 1:
            background = green
        yield row("retry_commit", 0, count + 1, green, background)
        for phase in ("peer_release", "last_release"):
            yield row(phase, 0, 3, background, background)
    yield row("base")
    yield row("borrow")
    for phase in ("dirty", "overlay", "overlay_begin", "overlay_fill", "overlay_abort", "read"):
        yield row(phase, held if phase == "read" else 0, shadow=held)
    yield f"borrowed {width} {height} 18 52"
    for phase in ("publish", "close_overlay", "close_base"):
        yield row(phase, 0, 1, held, held)
    # A regression observed via a second lookup must also fault the first.
    yield "clock 1 0 101 -16 0 -10 0 0"


def check(case, events, target, hashes, image, boundary, source_hashes):
    if len(events) != 1 or events[0]["event"] != "k210_plane_claims":
        raise IncompletePlaneTrace("one Display and Time authority record is required")
    event = events[0]
    if (any(event[k] != target[k] for k in ("board", "image_sha256", "firmware_source_diff_sha256"))
            or event["release_elf_sha256"] != target["dual_execution"]["elf_sha256"]
            or event["release_elf_sha256"] != boundary["full"]["elf_sha256"]
            or any(event[k] != value for k, value in hashes.items())):
        raise IncompletePlaneTrace("release, boundary, collector or stimulus mismatch")
    host = event["host"]
    if (host["backend"] != "host-k210-simulated-lcd-and-clock" or not host["compiler"]
            or host["board_config_sha256"] != case["board_config_sha256"][target["board"]]
            or host["sources"] != {p: source_hashes[p] for p in case["host_sources"]}
            or host["support"] != {p: source_hashes[p] for p in case["host_support"]}
            or any(not re.fullmatch("[0-9a-f]{64}", value) for value in
                   (host["executable_sha256"], host["board_config_sha256"], *host["sources"].values()))):
        raise IncompletePlaneTrace("missing host provenance")
    for service in ("display", "time"):
        path = f"platforms/k210/capabilities/{service}_adapter.c"
        if host["sources"][path] != boundary["full"]["routes"][path]["source_sha256"]:
            raise IncompletePlaneTrace(f"{service} provider differs from the release route")
    check_release(case, event, image)
    expected = list(expected_lines(*case["dimensions"][target["board"]]))
    if len(host["lines"]) != len(expected):
        raise IncompletePlaneTrace("missing one or more plane or clock observations")
    for actual, wanted in zip(host["lines"], expected, strict=True):
        if actual != wanted:
            raise ValueError(f"expected {wanted!r}, received {actual!r}")
