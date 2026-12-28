"""PN-02 for the five operations in the versioned Sky Glide declaration."""

from __future__ import annotations

import zlib

from conformance.oracle import sky_glide


OPERATIONS = {
    "display": ["dimensions", "full RGB565 background", "ordered filled rectangles", "frame presentation"],
    "time": ["monotonic microseconds"],
}
OBSERVATION = "k210-sky-glide-operation-semantics"
SCOPE = ("Sky Glide burst only: dimensions, full RGB565 background, ordered filled rectangles, "
         "frame presentation and monotonic microseconds")


def panel_crc(case: dict, width: int, frame: int) -> str:
    """Independent row-major RGB565 reference, including the physical margins.

    Work in half-open viewport extents. Each gate has an absolute position
    on the replay timeline, independent of either application's wrap logic.
    Only the zero and one glyphs occur during the declared burst.
    """
    y, _, score, phase = sky_glide.expected(case, frame)
    time_step = 1 + (frame * case["steps_per_frame"] - 1) % case["cycle_steps"]
    elapsed = min(time_step, case["impact_step"])
    offset = (width - 240) // 2
    pixels = bytearray(b"\x08\x65" * (width * 240))

    def paint(color, left, top, right, bottom):
        left, right = max(0, left), min(240, right)
        if left >= right:
            return
        row = color.to_bytes(2, "big") * (right - left)
        for line in range(top, bottom):
            pos = 2 * (line * width + offset + left)
            pixels[pos:pos + len(row)] = row

    paint(0x112b, 0, 0, 240, 240)
    paint(0x19cf, 0, 26, 240, 218)
    for left, top, right in ((18, 57, 58), (145, 72, 203), (110, 157, 176), (0, 216, 240)):
        paint(0x2a94, left, top, right, top + 2)
    for x0, center in ((240, 108), (372, 118), (504, 132)):
        x = x0 - 2 * elapsed
        paint(0x1453, x, 26, x + 22, center - 41)
        paint(0x1453, x, center + 41, x + 22, 218)
        for top in (center - 45, center + 41):
            paint(0x4fff, x + 3, top, x + 19, top + 4)
    # The last white stripe overlaps the previous white stripe.
    for left, top, right, bottom in ((54, 0, 58, 3), (58, 2, 64, 4), (56, 4, 72, 6)):
        paint(0xffff, left, y + top, right, y + bottom)
    paint(0x9f7f, 59, y + 6, 68, y + 8)
    paint(0x9f7f, 62, y + 8, 66, y + 10)
    crashed = phase == "crashed"
    paint(0xf9cb if crashed else 0x4fff, 14, 228, 58, 231)
    if crashed:
        paint(0x112b, 93, 165, 147, 187)
        paint(0xf9cb, 107, 170, 115, 182)
        paint(0x112b, 109, 172, 113, 180)
        paint(0xf9cb, 121, 170, 123, 182)
        paint(0xf9cb, 125, 174, 127, 178)
        for top in (170, 178):
            paint(0xf9cb, 127, top, 129, top + 4)
    for left, digit in ((103, 0), (115, 0), (127, score)):
        for top in (7, 14):
            paint(0xf7ff, left + 8, top, left + 10, top + 5)
            if digit == 0:
                paint(0xf7ff, left, top, left + 2, top + 5)
        if digit == 0:
            for top in (5, 19):
                paint(0xf7ff, left + 2, top, left + 8, top + 2)
    return f"{zlib.crc32(pixels):08x}"


def check(case: dict, events: list[dict], target: dict, fixture_sha: str, domain: dict) -> None:
    if (domain.get("workload") != "sky-glide" or domain.get("shared_operations") != OPERATIONS
            or (case["mode"], case["presentation"], case["frames"], case["cycle_steps"],
                case["steps_per_frame"]) != ("burst", "combined", 350, 256, 2)
            or case["routes"] != ["native", "prototype", "prototype", "native"]):
        raise sky_glide.IncompleteSkyTrace("unsupported matched operation domain or replay")
    for key in ("display_correspondence", "display_limits", "time_correspondence"):
        if target.get(key, {}).get("release_elf_sha256") != target["dual_execution"]["elf_sha256"]:
            raise sky_glide.IncompleteSkyTrace(f"{key}: missing or mismatched release ELF")
    sky_glide.check(case, events, target, fixture_sha)
    width, height = case["dimensions"][target["board"]]
    if width not in (240, 320) or height != 240:
        raise sky_glide.IncompleteSkyTrace("unsupported viewport")
    check_effects(case, events[0]["runs"], width)


def check_effects(case: dict, runs: list[dict], width: int) -> None:
    """Check the already parsed, complete four-run stream against independent expectations."""
    period = case["cycle_steps"] // case["steps_per_frame"]
    reference = [panel_crc(case, width, i + 1) for i in range(period)]
    last = 0
    for run in runs:
        route = run["route"]
        for index, line in enumerate(run["frames"]):
            if line.split()[3] != reference[index % period]:
                raise ValueError(f"{route}: frame {index + 1} differs from the reference RGB565 panel bytes")
        _, _, start, finish, _ = run["result"].split()
        start, finish = int(start), int(finish)
        if not last < start < finish:
            raise ValueError(f"{route}: timestamps are not ordered on the common monotonic clock")
        last = finish
        if route == "prototype":
            status = run["terminal"]
            if not 0 < status["started_us"] <= start < finish <= status["heartbeat_us"] < status["deadline_us"]:
                raise ValueError("prototype clock interval falls outside the runtime's microsecond bracket")
