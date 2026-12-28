"""Check physical transfer, delayed retirement and reuse in DVP traces."""

from __future__ import annotations

import re


class IncompleteDvpTrace(ValueError):
    """An identified target or a required hardware observation is missing."""


DVP_ENABLED = 0x00010000
FRAME_FINISH = 0x00000100
REGISTER = r"([0-9A-F]{8})"
SAMPLES = r"(\d+)/(\d+)/(\d+)"


def row(lines: list[str], pattern: str) -> tuple[str, ...]:
    matches = [match.groups() for line in lines if (match := re.fullmatch(pattern, line))]
    if len(matches) != 1:
        raise IncompleteDvpTrace(f"expected one DVP observation matching {pattern}")
    return matches[0]


def active(status: str) -> bool:
    bits = int(status, 16)
    return bool(bits & DVP_ENABLED) and not bits & FRAME_FINISH


def check_rgb(lines: list[str], fixture: dict) -> None:
    if row(lines, r"Q03DVP result=(\d+)") != ("0",):
        raise ValueError("the packed RGB565 retirement probe failed")
    before, stopped, retained, reopen, stale, early, before_samples = row(
        lines, rf"Q03DVP close before={REGISTER} after={REGISTER} retained=(\d) reopen=(-?\d+)"
        r" stale=(-?\d+) arena=(\d) tail=(\d+)"
    )
    if not active(before) or not active(stopped) or (retained, reopen, stale, early) != ("1", "-6", "-8", "0"):
        raise ValueError("packed frame storage or ownership changed before hardware completion")
    end, elapsed, after_samples = row(lines, rf"Q03DVP retire last={REGISTER} elapsed_us=(\d+) tail=(\d+)")
    if (not int(end, 16) & FRAME_FINISH or not 0 < int(elapsed) <= fixture["maximum_wait_us"]
            or not 0 <= int(before_samples) < int(after_samples) <= fixture["samples_per_plane"]):
        raise ValueError("the frame tail did not record physical writes followed by FRAME_FINISH within the window")
    row(lines, r"Q03DVP successor stable=1")
    width, height, old, new = map(int, row(lines, r"Q03DVP resume size=(\d+)x(\d+) old=(\d+) new=(\d+)"))
    if [width, height] != fixture["frame_size"] or not old or not new or old == new:
        raise ValueError("the restarted packed capture did not return a fresh lease and the expected geometry")


def check_planar(lines: list[str], fixture: dict) -> None:
    if row(lines, r"Q03PLANAR terminal=(\d+)") != ("0",):
        raise ValueError("the direct RGB888 retirement probe failed")
    for closed in (0, 1):
        prefix = rf"Q03PLANAR {{}} closed={closed}"
        before, stopped, enabled, blocked, stale, *initial = row(
            lines, prefix.format("release") + rf" active={REGISTER} after={REGISTER} ai=(\d)"
            rf" blocked=(\d) old_inaccessible=(\d) samples={SAMPLES}"
        )
        if not active(before) or not active(stopped) or (enabled, blocked, stale) != ("1", "1", "1"):
            raise ValueError(f"direct capture (closed={closed}) allowed early reuse or access by the old owner")
        finished, elapsed, *final = row(lines, prefix.format("finish") + rf" finish=(\d) elapsed_us=(\d+) samples={SAMPLES}")
        if (finished != "1" or not 0 < int(elapsed) <= fixture["maximum_wait_us"]
                or not all(0 <= int(start) < int(end) <= fixture["samples_per_plane"]
                           for start, end in zip(initial, final, strict=True))):
            raise ValueError(f"direct capture (closed={closed}) did not report writes in each plane then finish")
        capture, preview = map(int, row(lines, prefix.format("successor") + r" capture=(\d+) preview=(\d+)"))
        if not capture or not preview or row(lines, prefix.format("result") + r" result=(\d+)") != ("0",):
            raise ValueError(f"direct capture (closed={closed}) did not restore preview and allow a successor capture")


def check(fixture: dict, events: list[dict], target: dict, fixture_sha: str) -> None:
    if len(events) != 1 or events[0]["event"] != "dvp_retirement":
        raise IncompleteDvpTrace("expected one physical DVP retirement trial per board")
    event = events[0]
    if (any(event[field] != target[field] for field in ("board", "image_sha256", "firmware_source_diff_sha256"))
            or event["hello"]["board"] != target["board"] or event["hello"]["filesystem_state"] != 5
            or event["fixture_sha256"] != fixture_sha
            or any(event.get(key) != value for key, value in target["dvp_retirement"].items())):
        raise IncompleteDvpTrace("the DVP trace does not identify the exact target and probe")
    if event["userfs_restored"] is not True:
        raise ValueError("the original USERFS contents were not restored after the DVP observations")
    lines = event["lines"]
    check_rgb(lines, fixture)
    if target["board"] in fixture["planar_boards"]:
        check_planar(lines, fixture)
