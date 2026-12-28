"""Check both application routes and diagnostics against one physical External Link claim."""

from __future__ import annotations

import re


class IncompleteExternalLinkTrace(ValueError):
    """The exact target or an ownership observation is missing."""


MODE_UNOWNED_I2C_TARGET = 3
MODE_UART = 1
MODE_I2C_CONTROLLER = 2


def snapshot(event: dict, key: str) -> tuple[int, ...]:
    match = re.fullmatch(r"Q03EXTOBS((?: \d+){8})", event[key])
    if not match:
        raise IncompleteExternalLinkTrace(f"missing External Link provider snapshot for {key}")
    return tuple(map(int, match[1].split()))


def check(fixture: dict, events: list[dict], target: dict, fixture_sha: str) -> None:
    if len(events) != 1 or events[0]["event"] != "external_link_authority":
        raise IncompleteExternalLinkTrace("expected one complete physical External Link trial")
    event = events[0]
    board = target["board"]
    if (event["board"] != board or event["hello"]["board"] != board or event["hello"]["filesystem_state"] != 5
            or event["fixture_sha256"] != fixture_sha or event["image_sha256"] != target["image_sha256"]
            or event["firmware_source_diff_sha256"] != target["firmware_source_diff_sha256"]
            or any(event.get(key) != value for key, value in target["external_link_authority"].items())):
        raise IncompleteExternalLinkTrace("the External Link observations do not identify the exact build and fixture")

    baseline = snapshot(event, "initial_default")
    if baseline[:6] != (0, MODE_UNOWNED_I2C_TARGET, 1, fixture["default_baud"], 1, 1):
        raise ValueError("the initial configuration did not enter the fixture's unborrowed I2C target mode")
    for route, mode in (("native", MODE_UART), ("script", MODE_I2C_CONTROLLER)):
        active = (1, mode, *baseline[2:])
        if snapshot(event, f"{route}_before") != active or snapshot(event, f"{route}_after") != active:
            raise ValueError(f"{route}: a conflicting operation changed ownership, mode or saved configuration")
        diagnostics = event[f"{route}_diagnostics"]
        commands = fixture["base_diagnostics"] + fixture["connector_diagnostics"].get(board, [])
        expected = {command: "HKLINK ERROR BUSY" for command in commands}
        expected["scan"] = "Q03EXTSCAN -6 0"
        if diagnostics != expected:
            raise ValueError(f"{route}: a competing diagnostic did not reject the occupied connector")
        if snapshot(event, f"{route}_released") != baseline:
            raise ValueError(f"{route}: releasing the lease did not restore the prior connector configuration")

    if event["script_conflict"] != ["Q03EXTTRY binding busy"] or not any(
        line.endswith("result=-6") for line in event["native_conflict"]
    ) or event["native_conflict"][-1] != "HKAPP ERROR":
        raise ValueError("native and script claim conflicts did not both report BUSY")
    if not any(re.fullmatch(r"Q03EXTHOLD retained [01]", line) for line in event["script_retained"]):
        raise ValueError("the script did not retain a usable connector after a competing native launch")
    if snapshot(event, "native_retry") != (1, MODE_UART, *baseline[2:]):
        raise ValueError("the native route could not reacquire the connector after the script exited")
    accepted = snapshot(event, "configured_after_release")
    if (accepted != (0, MODE_UART, 0, fixture["next_baud"], 0, 0, baseline[6], baseline[7] + 1)
            or not re.fullmatch(rf"HKLINKINFO mode=UART pins=\S+ uart={fixture['next_baud']} i2c=0x32 .*",
                                event["accepted_after_release"])):
        raise ValueError("the diagnostic could not change mode and baud after the lease was released")
    if event["userfs_restored"] is not True or event["original_link_settings_restored"] is not True:
        raise ValueError("the original persisted state was not restored")
